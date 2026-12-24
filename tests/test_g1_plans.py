"""Private reminders checked against synthetic exchange sessions, with no provider."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import TypeAdapter, ValidationError

from cagent_os.research import g1_market
from cagent_os.research.g1_market import bounds
from cagent_os.research.g1_plans import PlanAction, Plans
from cagent_os.research.portfolio import Portfolio, Position
from cagent_os.research.store import Conflict, NotFound, ResearchStore, StoreError

SYMBOL = "NASDAQ:MU"
FRIDAY = date(2024, 9, 27)
MONDAY = date(2024, 9, 30)
TUESDAY = date(2024, 10, 1)
START = datetime(2024, 9, 27, 12, tzinfo=UTC)
ACTION = TypeAdapter(PlanAction)


def create(**extras):
    return ACTION.validate_python(
        {
            "action": "create",
            "request_id": "start",
            "expected_version": 0,
            "task_id": "t",
            "instrument": SYMBOL,
            "relation": "close_above",
            "period": "1d",
            "threshold": "100.00",
            "expires_at": "2024-11-01T08:00:00+08:00",
            "thesis": "预期改善",
            "invalidation": "下调预期",
            "next_question": "查哪份说明？",
            **extras,
        }
    )


def bar(day, close, *, period="1d", symbol=SYMBOL, revision=1, **extras):
    start, end = bounds(symbol, period, day)
    return {
        "opened_at": start.isoformat(),
        "ends_at": end.isoformat(),
        "available_at": (end + timedelta(minutes=revision)).isoformat(),
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 100,
        "closed": True,
        "revision": revision,
        **extras,
    }


def quote(*daily, symbol=SYMBOL, weekly=(), monthly=(), **extras):
    latest = max(daily, key=lambda b: (b["ends_at"], b["revision"]))
    return {
        symbol: {
            "instrument": symbol,
            "source": "synthetic",
            "status": "ok",
            "currency": g1_market.metadata(symbol)["currency"],
            "as_of": latest["ends_at"],
            "price": latest["close"],
            "periods": {"1d": list(daily), "1w": list(weekly), "1mo": list(monthly)},
            **extras,
        }
    }


def after(day, symbol=SYMBOL):
    return bounds(symbol, "1d", day)[1] + timedelta(hours=1)


def task(store, owner="a", tid="t", symbol=SYMBOL):
    return store.create_task(
        owner,
        tid,
        {"kind": "manual", "instrument": symbol, "question": "要核对什么？", "judgment": "待定"},
        "new",
    )


@pytest.fixture
def plans(tmp_path):
    with ResearchStore.create(tmp_path / "lab", "plans") as store:
        task(store)
        yield Plans(store)


def test_private_lifecycle_closed_page_restart_and_pullback(tmp_path):
    root = tmp_path / "lab"
    now = after(MONDAY)
    market = quote(bar(MONDAY, 80), bar(FRIDAY, 110))
    with ResearchStore.create(root, "plans") as store:
        plans = Plans(store)
        for who in ("a", "b"):
            task(store, who)
        first = plans.submit("a", create(), {}, now=START)
        plans.submit("b", create(threshold="112"), {}, now=START)
        with ThreadPoolExecutor(3) as pool:
            hits = list(pool.map(lambda _: plans.evaluate(market, now=now), range(3)))
        assert sorted(hits) == [0, 0, 1]
    with ResearchStore.open(root, "plans") as store:
        plans = Plans(store)
        assert plans.evaluate(market, now=now) == 0
        response = plans.read("a", market, now=now)
        assert response["version"] == 2
        (plan,) = response["plans"]
        (trigger,) = response["triggers"]
        assert plan["state"] == "triggered" and plan["distance_pct"] == 25
        assert plan["threshold"] == "100" and plan["price"] == 80
        assert trigger["task_id"] == plan["task_id"] == "t"
        assert trigger["plan_id"] == plan["plan_id"] == 1
        assert trigger["value"] == 110 and trigger["still_met"] is False
        assert trigger["ends_at"] == bar(FRIDAY, 110)["ends_at"]
        assert trigger["available_at"] < trigger["at"] == now.isoformat()
        assert trigger["source"] == "synthetic" and trigger["action"] is None
        assert plans.read("b", market, now=now)["triggers"] == []
        assert plans.submit("a", create(), market, now=now) == first
        with pytest.raises(Conflict):
            plans.submit("a", create(threshold="101"), market, now=now)
        wait = {
            "action": "wait",
            "request_id": "act",
            "trigger_id": 2,
            "expected_version": 1,
            "note": "继续核对",
        }
        with pytest.raises(NotFound):
            plans.submit("b", ACTION.validate_python(wait), market, now=now)
        with pytest.raises(Conflict):
            plans.submit("a", ACTION.validate_python(wait), market, now=now)
        command = ACTION.validate_python(wait | {"expected_version": 2})
        resolved = plans.submit("a", command, market, now=now)
        assert resolved["plans"][0]["state"] == "wait"
        assert resolved["triggers"][0]["note"] == "继续核对"
        assert plans.evaluate(market, now=now) == 0
        latest = quote(bar(TUESDAY, 105))
        assert plans.evaluate(latest, now=after(TUESDAY)) == 1
        fresh, old = plans.read("a", latest, now=after(TUESDAY))["triggers"]
        assert fresh["trigger_id"] != old["trigger_id"]
        assert fresh["action"] is None and old["action"] == "wait"
        assert plans.submit("a", command, latest, now=after(TUESDAY)) == resolved


@pytest.mark.parametrize(
    ("relation", "close", "field"),
    [
        ("touch_above", 99, "high"),
        ("touch_below", 101, "low"),
        ("close_above", 100, None),
        ("close_below", 100, None),
        ("close_above", 101, "close"),
        ("close_below", 99, "close"),
    ],
)
def test_relation_and_equality(plans, relation, close, field):
    plans.submit("a", create(relation=relation), {}, now=START)
    market = quote(bar(FRIDAY, close))
    assert plans.evaluate(market, now=after(FRIDAY)) == int(field is not None)
    if field:
        assert plans.read("a", market, now=after(FRIDAY))["triggers"][0]["field"] == field


def test_precision_and_precreation_evidence(plans):
    plans.submit(
        "a",
        create(relation="touch_above", threshold="100.000000000001"),
        {},
        now=START + timedelta(hours=3),
    )
    # Yesterday arrived late. Today's high could also be from before creation.
    yesterday = bar(FRIDAY - timedelta(days=1), 105, available_at=after(FRIDAY).isoformat())
    friday = bar(FRIDAY, 100, high=115)
    assert plans.evaluate(quote(yesterday, friday), now=after(FRIDAY)) == 0
    assert plans.evaluate(quote(friday, bar(MONDAY, 101)), now=after(MONDAY)) == 1


@pytest.mark.parametrize(("period", "day"), [("1w", FRIDAY), ("1mo", MONDAY)])
def test_confirmed_period_only(plans, period, day):
    plans.submit("a", create(period=period), {}, now=START)
    daily = bar(day, 105)
    candidate = bar(day, 105, period=period)
    market = quote(daily)
    market[SYMBOL]["periods"][period] = [candidate | {"closed": False}]
    now = after(day)
    assert plans.evaluate(market, now=now) == 0
    market[SYMBOL]["periods"][period] = [
        candidate | {"available_at": (now + timedelta(hours=1)).isoformat()}
    ]
    assert plans.evaluate(market, now=now) == 0
    market[SYMBOL]["periods"][period] = [candidate]
    assert plans.evaluate(market, now=now) == 1
    (hit,) = plans.read("a", market, now=now)["triggers"]
    assert hit["opened_at"] == candidate["opened_at"] and hit["still_met"]


def test_utc_week_end_and_distinct_venue(plans):
    symbol = "OKX:BTC-USDT"
    task(plans.store, tid="coin", symbol=symbol)
    plans.submit("a", create(task_id="coin", instrument=symbol, period="1w"), {}, now=START)
    sunday = MONDAY - timedelta(days=1)
    weekly = bar(sunday, 103, period="1w", symbol=symbol)
    market = quote(bar(sunday, 103, symbol=symbol), symbol=symbol, weekly=[weekly])
    now = after(sunday, symbol)
    assert plans.evaluate(market, now=now - timedelta(hours=2)) == 0
    market[symbol]["instrument"] = "OKX:BTC-USDT-SWAP"
    assert plans.evaluate(market, now=now) == 0
    market[symbol]["instrument"] = symbol
    assert plans.evaluate(market, now=now) == 1


def test_missing_and_stale_coverage_never_claim_quiet_or_trigger(plans):
    plans.submit("a", create(), {}, now=START)
    friday, monday = bar(FRIDAY, 101), bar(MONDAY, 99)
    for market, state in [
        ({}, "gap"),
        (quote(monday), "gap"),
        (quote(friday), "stale"),
        (quote(friday, monday, status="stale"), "stale"),
        (quote(friday, monday, status="error"), "gap"),
        (quote(friday, monday, status="pending"), "pending"),
        (quote(friday, monday, instrument="NASDAQ:NVDA"), "gap"),
        (quote(friday | {"symbol": "NASDAQ:NVDA"}, monday), "gap"),
        (quote(friday | {"timeframe": "1w"}, monday), "gap"),
        (quote(friday, monday, currency="USDT"), "gap"),
        (quote(friday, monday, gaps=[friday["ends_at"]]), "gap"),
        (quote(friday, monday, price=float("nan")), "gap"),
        (quote(friday | {"closed": False}, monday), "gap"),
        (quote(friday | {"high": 95}, monday), "gap"),
        (quote(friday, bar(FRIDAY, 98), monday), "gap"),
    ]:
        assert plans.evaluate(market, now=after(MONDAY)) == 0
        result = plans.read("a", market, now=after(MONDAY))
        assert result["plans"][0]["state"] == state
        assert result["version"] == 1 and not result["triggers"]
    assert plans.evaluate(quote(monday, friday), now=after(MONDAY)) == 1


def test_contiguous_hits_correction_and_action_history(plans):
    plans.submit("a", create(), {}, now=START)
    friday, monday = bar(FRIDAY, 110), bar(MONDAY, 101)
    market = quote(friday, monday)
    now = after(MONDAY)
    assert plans.evaluate(market, now=now) == 1
    decision = ACTION.validate_python(
        {
            "action": "ack",
            "request_id": "seen",
            "expected_version": 2,
            "trigger_id": 2,
        }
    )
    plans.submit("a", decision, market, now=now)
    corrected = quote(friday, bar(FRIDAY, 98, revision=2), monday)
    # Friday was invalidated. Monday independently satisfies the condition.
    assert plans.evaluate(corrected, now=now) == 1
    fresh, original = plans.read("a", corrected, now=now)["triggers"]
    assert fresh["value"] == 101 and fresh["action"] is None
    assert original["corrected"] and original["action"] == "ack"
    assert original["value"] == 110 and original["revision"] == 1
    assert original["correction"]["value"] == 98
    assert plans.evaluate(market, now=now) == plans.evaluate(corrected, now=now) == 0
    assert plans.read("a", market, now=now)["plans"][0]["state"] == "gap"
    assert plans.read("a", corrected, now=now)["version"] == 5


def test_rolling_history_must_keep_one_price_basis(plans):
    plans.submit("a", create(), {}, now=START)
    assert plans.evaluate(quote(bar(FRIDAY, 90)), now=after(FRIDAY)) == 0
    mixed = quote(bar(MONDAY, 110), source="different-price-basis")
    assert plans.evaluate(mixed, now=after(MONDAY)) == 0
    assert plans.read("a", mixed, now=after(MONDAY))["plans"][0]["state"] == "gap"
    assert plans.evaluate(quote(bar(MONDAY, 110)), now=after(MONDAY)) == 1


def test_read_cannot_issue_or_dismiss_alert_before_worker_commits(plans):
    plans.submit("a", create(), {}, now=START)
    market = quote(bar(FRIDAY, 104))
    now = after(FRIDAY)
    pending = plans.read("a", market, now=now)
    assert pending["version"] == 1 and pending["plans"][0]["state"] == "pending"
    assert pending["triggers"] == []
    with plans.store._access(write=True) as db:
        db.execute("""CREATE TEMP TRIGGER fail_first BEFORE INSERT ON g1_plan_events
                      WHEN NEW.kind='trigger' BEGIN SELECT RAISE(ABORT,'offline fixture'); END""")
    with pytest.raises(StoreError):
        plans.evaluate(market, now=now)
    assert plans.read("a", market, now=now) == pending
    with plans.store._access(write=True) as db:
        db.execute("DROP TRIGGER fail_first")
    assert plans.evaluate(market, now=now) == 1
    revised = quote(bar(FRIDAY, 98, revision=2))
    assert plans.evaluate(revised, now=now) == 0
    result = plans.read("a", revised, now=now)
    assert result["triggers"][0]["corrected"] and result["version"] == 3
    decision = ACTION.validate_python(
        {
            "action": "ack",
            "request_id": "review",
            "trigger_id": 2,
            "expected_version": 3,
        }
    )
    with pytest.raises(Conflict):
        plans.submit("a", decision, revised, now=now)
    assert plans.read("a", revised, now=now) == result


def test_create_topic_rolls_back_task_and_event_if_plan_receipt_fails(plans):
    cmd = create(create_topic=True, task_id="new")
    with plans.store._access(write=True) as db:
        db.execute("""CREATE TEMP TRIGGER fail_commit BEFORE INSERT ON g1_plan_receipts
                      BEGIN SELECT RAISE(ABORT,'offline fixture'); END""")
    with pytest.raises(StoreError):
        plans.submit("a", cmd, {}, now=START)
    with pytest.raises(NotFound):
        plans.store.get_task("a", "new")
    assert plans.read("a", {}, now=START)["version"] == 0
    with plans.store._access(write=True) as db:
        db.execute("DROP TRIGGER fail_commit")
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda _: plans.submit("a", cmd, {}, now=START), range(3)))
    assert results[0] == results[1] == results[2]
    assert len(plans.store.events("a", "new")) == 1
    assert plans.store.get_task("a", "new")["spec"] == {
        "kind": "manual",
        "instrument": SYMBOL,
        "judgment": cmd.thesis,
        "question": cmd.next_question,
    }


@pytest.mark.parametrize("quality", ["gap", "stale"])
def test_unrelated_missing_close_cannot_resurrect_a_retracted_alert(plans, quality):
    plans.submit("a", create(), {}, now=START)
    assert plans.evaluate(quote(bar(FRIDAY, 103)), now=after(FRIDAY)) == 1
    revised, last = bar(FRIDAY, 90, revision=2), bar(TUESDAY, 104)
    partial = quote(revised, last) if quality == "gap" else quote(revised, status="stale")
    now = after(TUESDAY)
    assert plans.evaluate(partial, now=now) == 0
    view = plans.read("a", partial, now=now)
    assert view["version"] == 2 and view["plans"][0]["state"] == quality
    (alert,) = view["triggers"]
    assert alert["corrected"] and alert["correction"]["pending"]
    ack = ACTION.validate_python(
        {
            "action": "ack",
            "request_id": "late",
            "trigger_id": 2,
            "expected_version": 2,
        }
    )
    with pytest.raises(Conflict):
        plans.submit("a", ack, partial, now=now)
    complete = quote(revised, bar(MONDAY, 91), last)
    assert plans.evaluate(complete, now=now) == 1
    new, original = plans.read("a", complete, now=now)["triggers"]
    assert new["value"] == 104 and original["corrected"] and original["action"] is None


def test_closed_lot_does_not_follow_reopening_or_another_owner(plans):
    portfolio = Portfolio(plans.store)

    def position(owner, version, quantity):
        return portfolio.submit(
            owner,
            Position(
                action="position",
                request_id=f"p{version}",
                expected_version=version,
                instrument=SYMBOL,
                lot="观察仓",
                label="MU",
                quantity=quantity,
                currency="USD",
                as_of=START - timedelta(days=3 - version),
            ),
        )

    position("b", 0, "50")
    with pytest.raises(NotFound):
        plans.submit("a", create(lot_id=1), {}, now=START)
    position("a", 0, "1")
    with pytest.raises(Conflict):
        plans.submit("a", create(lot_id=1), quote(bar(FRIDAY, 105), currency="HKD"), now=START)
    plans.submit("a", create(lot_id=1), {}, now=START)
    position("a", 1, "0")
    position("a", 2, "2")
    market = quote(bar(FRIDAY, 105))
    assert plans.evaluate(market, now=after(FRIDAY)) == 0
    assert plans.read("a", market, now=after(FRIDAY))["plans"][0]["state"] == "lot_closed"


def test_cancel_and_expiry_are_scoped(plans):
    task(plans.store, "b", "private")
    with pytest.raises(NotFound):
        plans.submit("a", create(task_id="private"), {}, now=START)
    with pytest.raises(Conflict):
        plans.submit("a", create(instrument="NYSE:MU"), {}, now=START)
    with pytest.raises(Conflict):
        plans.submit("a", create(expires_at=START), {}, now=START)
    plans.submit("a", create(), {}, now=START)
    plans.submit(
        "a",
        ACTION.validate_python(
            {
                "action": "cancel",
                "request_id": "end",
                "expected_version": 1,
                "plan_id": 1,
            }
        ),
        {},
        now=START,
    )
    plans.submit(
        "a",
        create(request_id="short", expected_version=2, expires_at=START + timedelta(hours=1)),
        {},
        now=START,
    )
    market = quote(bar(FRIDAY, 105))
    assert plans.evaluate(market, now=after(FRIDAY)) == 0
    result = plans.read("a", market, now=after(FRIDAY))
    assert [p["state"] for p in result["plans"]] == ["expired", "cancelled"]
    assert not result["triggers"]


def test_strict_owner_command_boundary():
    for fields in [
        {"owner": "b"},
        {"lot_id": True},
        {"thesis": "  "},
        {"invalidation": ""},
        {"next_question": ""},
        {"expected_version": False},
        {"expires_at": 1792560000},
        {"expires_at": "2028-02-03T12:00:00"},
        {"action": "buy"},
        {"relation": "touch_above", "period": "1w"},
        {"period": "1h"},
        {"dimensions": {"owner": "b"}},
        {"dimensions": {"timing": "a" * 2001}},
        *[{"threshold": x} for x in [0, 1, True, "-1", "0", "NaN", "1e6", "0.0000000000001"]],
    ]:
        with pytest.raises(ValidationError):
            create(**fields)


def test_restart_after_expiry_catches_only_in_window_then_tracks_corrections(tmp_path):
    path = tmp_path / "history"
    deadline = after(FRIDAY) + timedelta(hours=1)
    now = after(TUESDAY)
    with ResearchStore.create(path, "lab") as store:
        for who in ("a", "b"):
            task(store, who)
            Plans(store).submit(who, create(expires_at=deadline), {}, now=START)
    with ResearchStore.open(path, "lab") as store:
        desk = Plans(store)
        # Read after a missed weekend. The first arrival is late, while
        # Tuesday would have formed an entirely new hit outside validity.
        friday = bar(FRIDAY, 110, available_at=after(MONDAY).isoformat())
        monday, tuesday = bar(MONDAY, 90), bar(TUESDAY, 120)
        market = quote(friday, monday, tuesday)
        assert desk.evaluate(market, now=now) == 2
        assert desk.evaluate(market, now=now) == 0
        for who in ("a", "b"):
            result = desk.read(who, market, now=now)
            assert result["plans"][0]["state"] == "expired"
            (original,) = result["triggers"]
            assert original["value"] == 110 and original["action"] is None
        reply = ACTION.validate_python(
            {
                "action": "ack",
                "request_id": "ok",
                "expected_version": 2,
                "trigger_id": 2,
            }
        )
        desk.submit("a", reply, market, now=now)
        revised = quote(bar(FRIDAY, 85, revision=2, available_at=now.isoformat()), monday, tuesday)
        assert desk.evaluate(revised, now=now) == 0
        for who, action in (("a", "ack"), ("b", None)):
            (saved,) = desk.read(who, revised, now=now)["triggers"]
            assert saved["action"] == action and saved["corrected"]
            assert saved["correction"]["value"] == 85
        with pytest.raises(Conflict):
            desk.submit("b", reply.model_copy(update={"expected_version": 3}), revised, now=now)


def test_decision_fields_and_private_task_stop(plans):
    receipt = plans.submit("a", create(dimensions={"timing": "待核对"}), {}, now=START)
    assert receipt["plans"][0]["dimensions"] == {
        "conviction": "",
        "margin": "",
        "reward": "",
        "timing": "待核对",
        "exposure": "",
        "alternative": "",
    }
    plans.store.cancel("a", "t", "stop", plans.store.get_task("a", "t")["version"])
    market = quote(bar(FRIDAY, 105))
    assert plans.evaluate(market, now=after(FRIDAY)) == 0
    assert plans.read("a", market, now=after(FRIDAY))["plans"][0]["state"] == "cancelled"


def test_market_archive_to_weekly_trigger_offline(plans, tmp_path, monkeypatch):
    rows = [
        [(FRIDAY - timedelta(days=i)).isoformat(), 99, 112, 96, 110, 10] for i in range(4, -1, -1)
    ]
    rows.append([MONDAY.isoformat(), 99, 101, 85, 90, 9])
    now = after(MONDAY)
    monkeypatch.setattr(g1_market, "_fetch", lambda *_: rows)
    monkeypatch.setattr(g1_market, "_now", lambda: now)
    archive = g1_market.Market(tmp_path / "synthetic.db")
    try:
        plans.submit("a", create(period="1w"), archive.snapshot(START), now=START)
        assert archive.refresh(SYMBOL, now) == 6
        market = archive.snapshot(now)
        assert plans.evaluate(market, now=now) == 1
        (hit,) = plans.read("a", market, now=now)["triggers"]
        assert hit["period"] == "1w" and hit["currency"] == "USD"
        assert hit["value"] == 110 and hit["still_met"] is False
        assert plans.evaluate(archive.snapshot(now), now=now) == 0
    finally:
        archive.close()
