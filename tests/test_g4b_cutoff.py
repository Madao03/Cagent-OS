"""Exercise the real portfolio, execution and review logs around midnight UTC."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research import g1_portfolio, g4b_demo
from cagent_os.research.g1_portfolio import G1Portfolio, PortfolioUpdate
from cagent_os.research.g4b_import import Batch
from cagent_os.research.g4b_ledger import Ledger, Review
from cagent_os.research.store import Conflict, ResearchStore

END = datetime(2026, 12, 23, tzinfo=UTC)
TICK = timedelta(microseconds=1)
LATE_FILL = END + timedelta(minutes=8)
NOW = END + timedelta(hours=12)
OWNER = "demo-a"
BTC08 = {"plan": 4, "revision": 1, "account": "paper", "venue": "OKX"}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    class Clock(datetime):
        instant = END - timedelta(days=29)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    # The portfolio log stamps receipt itself. Use an independent clock for
    # each submission so neither axis of a replay depends on the host date.
    monkeypatch.setattr(g1_portfolio, "datetime", Clock)
    with ResearchStore.create(tmp_path / "book", g4b_demo.IDENTITY) as store:
        g4b_demo.seed(store, clock=lambda: NOW)
        Clock.instant = NOW
        yield Ledger(store, clock=lambda: Clock.instant)


def _snapshot(ledger, effective, received, quantity):
    g1_portfolio.datetime.instant = received
    book = G1Portfolio(ledger.store)
    state = book.snapshot(OWNER, {}, now=received)
    pos = {
        "instrument": g4b_demo.BTC,
        "lot": "晚到回报仓",
        "currency": "USDT",
        "quantity": quantity,
        "as_of": effective.isoformat(),
    }
    book.submit(
        OWNER,
        PortfolioUpdate(
            request_id=f"snapshot-{state['version']}",
            expected_version=state["version"],
            format="manual",
            content=json.dumps(pos),
        ),
    )


def _read(ledger, at=NOW, known=NOW):
    return ledger.read(OWNER, **BTC08, at=at, known_at=known)


def _comparison(outcome, valid):
    assert outcome["due"]
    if valid:
        assert not outcome["gaps"]
        assert outcome["category"] == "executed"
        assert float(outcome["actual_pct"]) == pytest.approx(100 * 120 / 1050)
        assert float(outcome["hold_pct"]) == pytest.approx(100 * 135 / 1050)
        assert outcome["benchmark_pct"] == "9"
    else:
        assert outcome["category"] == "pending" and outcome["gaps"]
        for key in (
            "actual_pct",
            "hold_pct",
            "benchmark_pct",
            "vs_hold_pp",
            "vs_benchmark_pp",
            "opportunity_cost_pp",
        ):
            assert outcome[key] is None


@pytest.mark.parametrize("quantity", ["6", "8"])
@pytest.mark.parametrize(
    "received", [END - TICK, END, LATE_FILL + TICK], ids=["before", "at", "late"]
)
def test_pre_expiry_snapshot_arrival_and_late_fill_are_independent(
    ledger, quantity, received
):
    known_then = _read(ledger, END, received - TICK)
    _snapshot(ledger, END - TICK, received, quantity)
    assert _read(ledger, END, received - TICK) == known_then
    assert _read(ledger, END, received)["anchor"]["quantity"] == quantity
    _comparison(_read(ledger, END, END)["outcome"], False)
    # Once both receipts are visible, compare the snapshot and the ledger.
    closing = _read(ledger, END, max(LATE_FILL, received))
    assert closing["anchor"]["position"] == quantity
    assert closing["execution"]["position"] == "6"
    assert closing["execution"]["reconciled"] is (quantity == "6")
    _comparison(closing["outcome"], quantity == "6")
    assert _read(ledger)["outcome"] == closing["outcome"]


@pytest.mark.parametrize(("closing", "later"), [("6", "8"), ("8", "6")])
def test_one_microsecond_after_expiry_cannot_clear_or_create_a_past_gap(
    ledger, closing, later
):
    _snapshot(ledger, END, LATE_FILL + TICK, closing)
    original = _read(ledger, END)
    _comparison(original["outcome"], closing == "6")
    _snapshot(ledger, END + TICK, NOW, later)
    assert _read(ledger, END) == original
    current = _read(ledger)
    assert current["anchor"]["position"] == later
    assert current["execution"]["reconciled"] is (later == "6")
    assert current["outcome"] == original["outcome"]


def test_three_reviews_pin_missing_received_and_corrected_fill_separately(ledger):
    # Replay the original observations in a separate account, pausing for a
    # personal assessment before each new receipt.
    scope = BTC08 | {"account": "rehearsal"}
    rows = [
        {k: v for k, v in event.items() if k not in ("ingested_at", "seq")}
        for event in _read(ledger, END, END)["events"]
    ]
    batch = Batch(
        **scope,
        request_id="original",
        format="json",
        expected_version=0,
        content=json.dumps(rows),
    )
    ledger.submit(OWNER, batch, at=END)

    def save(received, label, judgment):
        g1_portfolio.datetime.instant = received
        view = ledger.read(OWNER, **scope)
        review = Review(
            **scope,
            request_id=f"review-{judgment}",
            expected_version=view["version"],
            review_version=len(view["reviews"]),
            research="unclear",
            planning="fit",
            execution=judgment,
            reason=label,
        )
        receipt = ledger.review(OWNER, review)
        assert receipt["number"] == len(view["reviews"]) + 1
        return ledger.read(OWNER, **scope)["reviews"][0]

    early = save(LATE_FILL - TICK, "未收到成交", "unclear")
    event = {
        "kind": "fill",
        "event_id": "F8",
        "order_id": "O8",
        "at": (END - timedelta(days=2)).isoformat(),
        "qty": "4",
        "price": "115",
        "fee": "1",
    }
    first = Batch(
        **scope,
        request_id="fill",
        format="manual",
        expected_version=early["basis"]["version"],
        content=json.dumps(event),
    )
    ledger.submit(OWNER, first, at=LATE_FILL)
    arrived = save(LATE_FILL, "核过迟到成交", "matched")
    _comparison(early["basis"]["outcome"], False)
    _comparison(arrived["basis"]["outcome"], True)
    event.update(event_id="F8-v2", replaces="F8", price="113")
    command = Batch(
        **scope,
        request_id="amend",
        format="manual",
        expected_version=arrived["basis"]["version"],
        content=json.dumps(event),
    )
    ledger.submit(OWNER, command, at=LATE_FILL + TICK)
    amended = save(NOW, "成交价低于计划", "deviated")
    assert float(amended["basis"]["outcome"]["actual_pct"]) == pytest.approx(
        100 * 112 / 1050
    )
    assert amended["basis"]["outcome"]["deviation"]["vs_plan_price"] == "-1"
    assert ledger.read(OWNER, **scope)["reviews"] == [amended, arrived, early]
    assert ledger.read(OWNER, **scope, known_at=LATE_FILL)["reviews"] == [
        arrived,
        early,
    ]
    assert not ledger.read(OWNER, **scope, at=END)["reviews"]


def _review(view, key, **kwargs):
    return Review(
        **BTC08,
        request_id=key,
        expected_version=view["version"],
        review_version=len(view["reviews"]),
        research="unclear",
        planning="fit",
        execution="unclear",
        reason="核对模拟成交依据。",
        **kwargs,
    )


def test_external_snapshot_invalidates_an_open_review_without_new_fills(ledger):
    old = _read(ledger)
    _snapshot(ledger, END, NOW, "8")
    current = _read(ledger)
    assert current["version"] == old["version"]
    assert current["basis_id"] != old["basis_id"]
    _comparison(old["outcome"], True)
    _comparison(current["outcome"], False)
    with pytest.raises(Conflict):
        ledger.review(OWNER, _review(old, "stale", expected_basis=old["basis_id"]))
    assert _read(ledger) == current
    command = _review(current, "stale", expected_basis=current["basis_id"])
    receipt = ledger.review(OWNER, command)
    assert receipt["number"] == 1
    assert ledger.review(OWNER, command) == receipt
    (review,) = _read(ledger)["reviews"]
    assert review["basis"]["anchor"] == current["anchor"]
    assert review["basis"]["outcome"] == current["outcome"]


@pytest.mark.parametrize("latest", ["fill", "review"])
def test_review_clock_rollback_cannot_insert_a_backdated_version(ledger, latest):
    if latest == "review":
        ledger.review(OWNER, _review(_read(ledger), "first"))
    before = _read(ledger)
    backdated = (NOW if latest == "review" else LATE_FILL) - TICK
    g1_portfolio.datetime.instant = backdated
    historical = _read(ledger, backdated, backdated)
    with pytest.raises(Conflict):
        ledger.review(OWNER, _review(historical, "backdated"))
    assert _read(ledger) == before


def test_touching_the_limit_after_a_correction_cannot_prove_a_fill(ledger):
    scope = BTC08 | {"plan": 3}
    original = ledger.read(OWNER, **scope)
    event = {
        "kind": "outcome",
        "event_id": "revised7",
        "replaces": "end1",
        "at": END.isoformat(),
        "low": "100",
        "price": "119",
        "benchmark_price": "55",
    }
    command = Batch(
        **scope,
        request_id="touch",
        format="manual",
        expected_version=original["version"],
        content=json.dumps(event),
    )
    ledger.submit(OWNER, command)
    current = ledger.read(OWNER, **scope)
    assert (
        current["execution"]["state"] == "expired" and not current["execution"]["fills"]
    )
    result = current["outcome"]
    assert result["low"] == "100" and result["category"] == "unfilled"
    assert result["cash_result"] == "0" and result["deviation"]["filled_qty"] == "0"
    assert (
        result["benchmark_start"]
        is result["opportunity_cost_pp"]
        is result["actual_pct"]
        is None
    )
    assert (
        ledger.read(OWNER, **scope, known_at=NOW - TICK)["outcome"]
        == original["outcome"]
    )


@pytest.mark.parametrize("last", ["duplicate", "review"])
def test_clock_rollback_cannot_backdate_receipts(ledger, last):
    view = _read(ledger)
    if last == "review":
        ledger.review(OWNER, _review(view, "saved"))
    else:
        original = next(e for e in view["events"] if e["event_id"] == "F8")
        event = {k: v for k, v in original.items() if k not in {"seq", "ingested_at"}}
        ledger.submit(
            OWNER,
            Batch(
                **BTC08,
                request_id="repeat",
                expected_version=view["version"],
                format="manual",
                content=json.dumps(event),
            ),
        )
    prior = _read(ledger)
    command = Batch(
        **BTC08,
        request_id="receipt",
        expected_version=view["version"],
        format="manual",
        content=json.dumps(
            {
                "kind": "balance",
                "event_id": "later-balance",
                "qty": "6",
                "at": END.isoformat(),
            }
        ),
    )
    with pytest.raises(Conflict, match="时间倒退"):
        ledger.submit(OWNER, command, at=NOW - TICK)
    assert _read(ledger) == prior
    assert ledger.submit(OWNER, command)["added"] == 1
