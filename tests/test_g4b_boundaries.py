"""Cross-revision reservations and late absolute snapshots in a temporary book."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from cagent_os.research import g1_portfolio, g4b_demo
from cagent_os.research.g1_plans import Plans
from cagent_os.research.g1_portfolio import G1Portfolio, PortfolioUpdate
from cagent_os.research.g4_decisions import Confirm, Decisions, Terms
from cagent_os.research.g4b_import import Batch
from cagent_os.research.g4b_ledger import Ledger
from cagent_os.research.store import Conflict, ResearchStore

OWNER = "demo-a"
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(g1_portfolio, "datetime", Clock)
    with ResearchStore.create(tmp_path / "exercise", g4b_demo.IDENTITY) as store:
        g4b_demo.seed(store, clock=lambda: NOW)
        yield Ledger(store, clock=lambda: NOW)


def _read(ledger, revision=1, *, plan=1, account="alternate", at=NOW, known=None):
    return ledger.read(
        OWNER, plan, revision, account, "OKX", at=at, known_at=known or at
    )


def _event(kind, ref, minute, **details):
    return {
        "kind": kind,
        "event_id": ref,
        "at": (NOW + minute * MINUTE).isoformat(),
        **details,
    }


def _record(
    ledger, request_id, events, *, minute=0, revision=1, account="alternate", plan=1
):
    at = NOW + minute * MINUTE
    before = _read(ledger, revision, plan=plan, account=account, at=at)
    return ledger.submit(
        OWNER,
        Batch(
            request_id=request_id,
            expected_version=before["version"],
            plan=plan,
            revision=revision,
            account=account,
            venue="OKX",
            format="json",
            content=json.dumps(events),
        ),
        at=at,
    )


def _reconfirm(ledger):
    desk = SimpleNamespace(
        book=G1Portfolio(ledger.store),
        plans=Plans(ledger.store),
        quotes=g4b_demo.ExerciseMarket().snapshot,
    )
    book = desk.book.snapshot(OWNER, desk.quotes(NOW), now=NOW)
    decision = Decisions(ledger.store, desk, exercise=True)
    command = Confirm(
        action="confirm",
        request_id="revise",
        plan=1,
        expected_version=2,
        book_version=book["version"],
        choice="reduce",
        terms=Terms(thesis="重新核对本批可卖数量"),
        reason="根据新记录修改减仓计划。",
    )
    decision.submit(OWNER, command, at=NOW + MINUTE)


def test_later_revision_can_sell_the_prior_purchase_only_once(ledger):
    buy = _event("order", "buy", -50, side="buy", qty="3")
    fill = _event("fill", "b1", -40, order_id="buy", qty="3", price="117")
    _record(ledger, "purchase", [buy, fill])
    _reconfirm(ledger)
    at = NOW + 3 * MINUTE
    new = _read(ledger, 2, at=at)
    assert new["execution"]["opening"] == "13" and not new["execution"]["fills"]
    assert _read(ledger, 2, at=at, account="paper")["execution"]["opening"] == "10"
    sell = _event("order", "sale", 2, side="sell", qty="13")
    sold = _event("fill", "s1", 3, order_id="sale", qty="13", price="118")
    _record(ledger, "sale", [sell, sold], revision=2, minute=3)
    closed = _read(ledger, 2, at=at)
    assert closed["execution"]["position"] == closed["anchor"]["position"] == "0"
    assert closed["execution"]["bought"] == "0"
    assert _read(ledger, at=at)["execution"]["position"] == "13"


@pytest.mark.parametrize("offset", [False, True], ids=["standalone", "offsetting-buy"])
def test_upstream_correction_cannot_leave_the_next_revision_short(ledger, offset):
    order = _event("order", "first", -50, side="sell", qty="10")
    partial = _event("fill", "first-fill", -40, order_id="first", qty="4", price="117")
    cancel = _event("cancel", "cancel", -30, order_id="first")
    first = [order, partial, cancel]
    if offset:
        first.append(_event("order", "buy", -20, side="buy", qty="1"))
    _record(ledger, "partial", first)
    _reconfirm(ledger)
    if offset:
        # This purchase can mask the shortfall in the aggregate, but occurred
        # after revision 2 started and belongs to the previous revision.
        buy = _event("fill", "bought", 2, order_id="buy", qty="1", price="116")
        _record(ledger, "bought", [buy], minute=2)
    sell = _event("order", "second", 3, side="sell", qty="6")
    fill = _event("fill", "last-fill", 4, order_id="second", qty="6", price="118")
    _record(ledger, "close", [sell, fill], revision=2, minute=4)
    at = NOW + 5 * MINUTE
    prior, current = _read(ledger, at=at), _read(ledger, 2, at=at)
    assert current["execution"]["position"] == "0"
    correction = partial | {
        "event_id": "corrected",
        "replaces": "first-fill",
        "qty": "5",
    }
    with pytest.raises((ValueError, Conflict)):
        _record(ledger, "fix", [correction], minute=5)
    assert _read(ledger, at=at) == prior
    assert _read(ledger, 2, at=at) == current
    # A smaller correction can be accepted without reassigning the later sale.
    _record(ledger, "fix", [correction | {"qty": "3"}], minute=5)
    revised = _read(ledger, 2, at=at)
    assert revised["execution"]["opening"] == "7"
    assert revised["execution"]["position"] == "1"
    assert revised["anchor"]["position"] == ("2" if offset else "1")
    assert (
        _read(ledger, 2, at=at, known=at - MINUTE)["execution"] == current["execution"]
    )


def test_reservation_survives_reconfirmation_until_the_old_order_is_cancelled(ledger):
    _record(ledger, "old", [_event("order", "old", -50, side="sell", qty="8")])
    _reconfirm(ledger)
    next_order = _event("order", "next", 3, side="sell", qty="4")
    with pytest.raises(ValueError):
        _record(ledger, "next", [next_order], revision=2, minute=3)
    _record(ledger, "cancel", [_event("cancel", "cancel", 2, order_id="old")], minute=4)
    _record(ledger, "next", [next_order], revision=2, minute=5)
    new = _read(ledger, 2, at=NOW + 5 * MINUTE)
    assert new["execution"]["orders"][0]["remaining"] == "4"


def test_report_from_another_lot_cannot_use_its_order(ledger):
    foreign = _event("fill", "misfiled", -30, order_id="O6", qty="1", price="117")
    before = _read(ledger, account="paper")
    with pytest.raises((ValueError, Conflict)):
        _record(ledger, "wrong-lot", [foreign], account="paper")
    assert _read(ledger, account="paper") == before


def _snapshot(ledger, minute, quantity, *, lot="增量仓"):
    book = G1Portfolio(ledger.store)
    prior = book.snapshot(OWNER, {}, now=NOW)
    snapshot = {
        "instrument": g4b_demo.BTC,
        "lot": lot,
        "currency": "USDT",
        "as_of": (NOW + minute * MINUTE).isoformat(),
        "quantity": quantity,
    }
    book.submit(
        OWNER,
        PortfolioUpdate(
            request_id=f"snapshot-{minute}",
            expected_version=prior["version"],
            format="manual",
            content=json.dumps(snapshot, ensure_ascii=False),
        ),
    )


@pytest.mark.parametrize(
    ("minute", "qty", "position"), [(-1, "8", "8"), (-40, "3", None)]
)
def test_snapshot_conflict_cannot_create_a_short_or_overwrite_settled_trades(
    ledger, minute, qty, position
):
    # F1 sells four at minute -34. A backfilled snapshot before F1 covers
    # none of that sale. A later absolute snapshot already includes it.
    _snapshot(ledger, minute, qty)
    known_then = _read(ledger, plan=2, account="paper", known=NOW - MINUTE)
    assert known_then["anchor"]["position"] == "6"
    corrected = _read(ledger, plan=2, account="paper")
    assert corrected["anchor"]["quantity"] == qty
    assert corrected["anchor"]["position"] == position
    assert corrected["anchor"]["gap"] in corrected["execution"]["gaps"]
    assert corrected["execution"]["position"] == "6"
    assert not corrected["execution"]["reconciled"]


def test_reopening_a_closed_label_never_revives_the_previous_lot(ledger):
    _snapshot(ledger, -2, "0")
    _snapshot(ledger, -1, "9")
    old = _read(ledger, plan=2, account="paper")
    assert old["anchor"]["position"] == "0"
    assert old["execution"]["position"] == "6"
    late = _event("order", "reused", 0, side="sell", qty="1")
    with pytest.raises((ValueError, Conflict)):
        _record(ledger, "wrong-lifetime", [late], plan=2, account="paper")


@pytest.mark.parametrize("relative_minute", [-1, 0, 1])
def test_only_an_absolute_snapshot_effective_by_expiry_blocks_the_review(
    ledger, relative_minute
):
    original = _read(ledger, plan=4, account="paper")
    assert original["outcome"]["actual_pct"] is not None
    _snapshot(ledger, -12 * 60 + relative_minute, "7", lot="晚到回报仓")
    changed = _read(ledger, plan=4, account="paper")
    assert changed["execution"]["state"] == "mismatch"
    assert not changed["execution"]["reconciled"]
    assert changed["anchor"]["gap"] in changed["execution"]["gaps"]
    if relative_minute <= 0:
        assert changed["anchor"]["gap"] in changed["outcome"]["gaps"]
        assert changed["outcome"]["actual_pct"] is None
    else:
        assert changed["outcome"] == original["outcome"]
