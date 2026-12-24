"""Run the real worker while every in-process HTTP client is closed.

Only provider I/O and the market clock are replaced. No explicit evaluation
or manual writes to any database, and all data lives under pytest's tmp_path.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from threading import Event

import httpx
import pytest

from cagent_os.research import g1_market
from cagent_os.research.g1_demo import create_goal_app

API = "/api/v2/research"
G1 = API + "/g1"
MU = "NASDAQ:MU"
FRIDAY_OPEN = datetime(2024, 9, 27, 12, tzinfo=UTC)
FRIDAY_CLOSE = datetime(2024, 9, 27, 21, tzinfo=UTC)
MONDAY_CLOSE = datetime(2024, 9, 30, 21, tzinfo=UTC)


class Tape:
    def __init__(self):
        self.now = FRIDAY_OPEN
        self.reads = []
        self.sec = []
        self.failure = None

    def clock(self):
        return self.now

    def collect(self, symbol, cursor):
        self.sec.append((symbol, cursor))
        return {"events": [], "cursor": "offline-1", "has_more": False}

    def fetch(self, symbol, start):
        now = self.now
        self.reads.append((symbol, now))
        if self.failure == "outage" and symbol == MU:
            raise g1_market.FeedError("行情请求超时")
        if self.failure == "process" and symbol == MU:
            raise RuntimeError("internal-only-test-detail")
        rows = []
        day = max(start, date(2024, 3, 1))
        while day <= now.date():
            span = g1_market.session(symbol, day)
            if span and span[1] <= now:
                close = 110 if day == FRIDAY_CLOSE.date() else 95
                rows.append([day.isoformat(), close, close + 1, close - 1, close, 500])
            day += timedelta(days=1)
        return rows


@pytest.fixture
def tape(monkeypatch):
    fixture = Tape()
    monkeypatch.setattr(g1_market, "_fetch", fixture.fetch)
    monkeypatch.setattr(g1_market, "_now", fixture.clock)
    return fixture


@asynccontextmanager
async def running(root, tape, *, interval=3600, offline=False):
    app, key = create_goal_app(
        root,
        clock=tape.clock,
        collector=tape.collect,
        interval=interval,
        offline=offline,
        seed=False,
    )
    async with app.router.lifespan_context(app):
        yield app, key
    assert not hasattr(app.state, "g1")


@asynccontextmanager
async def page(app, key, actor="a"):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", trust_env=False
    ) as client:
        login = await client.post(API + "/demo/session", json={"actor": actor, "key": key})
        login.raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["token"]
        yield client


async def settled(app, tape, *, failed=False):
    """Observe the service timer, without polling any endpoint or waking a worker."""
    desk = app.state.g1
    async with asyncio.timeout(5):
        while True:
            reached = desk.problem if failed else desk.last_cycle == tape.now.isoformat()
            if reached and not desk.updating:
                return
            await asyncio.sleep(0.005)


async def snapshot(client):
    response = await client.get(API + "/daily")
    response.raise_for_status()
    assert "no-store" in response.headers["cache-control"]
    return response.json()["g1"]


async def add_holding_and_plan(client):
    task = {
        "action": "create",
        "request_id": "create-task",
        "task_id": "background-mu",
        "spec": {"kind": "manual", "instrument": MU, "question": "订单交付？", "judgment": "观察"},
    }
    (await client.post(API + "/commands", json=task)).raise_for_status()
    holding = {
        "format": "manual",
        "request_id": "holding",
        "expected_version": 0,
        "content": json.dumps(
            {
                "instrument": MU,
                "quantity": "2",
                "cost_price": "80",
                "currency": "USD",
                "as_of": FRIDAY_OPEN.isoformat(),
            }
        ),
    }
    (await client.post(G1 + "/portfolio", json=holding)).raise_for_status()
    plan = {
        "action": "create",
        "task_id": task["task_id"],
        "request_id": "plan",
        "expected_version": 0,
        "instrument": MU,
        "threshold": "100",
        "period": "1d",
        "relation": "close_above",
        "expires_at": "2024-10-15T00:00:00Z",
        "thesis": "仅甲可见的观察",
        "invalidation": "客户未验收",
        "next_question": "核对交付时间",
    }
    (await client.post(G1 + "/plan", json=plan)).raise_for_status()


@pytest.mark.asyncio
async def test_closed_pages_keep_collecting_and_reopen_after_pullback(tmp_path, tape):
    root = tmp_path / "desk"
    async with running(root, tape, interval=0.15) as (app, key):
        await settled(app, tape)
        async with page(app, key) as client:
            await add_holding_and_plan(client)
            initial = await snapshot(client)
            assert initial["quotes"][MU]["price"] == 95
            assert not initial["plan"]["triggers"]
        assert client.is_closed

        # No client, login, HTTP poll, direct evaluate() or manual check across
        # either close. Monday's read cannot retroactively create Friday's mark.
        await settled(app, tape)
        for close in (FRIDAY_CLOSE, MONDAY_CLOSE):
            tape.now = close
            await settled(app, tape)
            assert {s for s, at in tape.reads if at == close} == set(g1_market.SYMBOLS)
        assert (MU, "offline-1") in tape.sec

        async with page(app, key) as reopened:
            state = await snapshot(reopened)
            (hit,) = state["plan"]["triggers"]
            assert hit["at"] == FRIDAY_CLOSE.isoformat() and hit["value"] == 110
            assert hit["still_met"] is False and hit["task_id"] == "background-mu"
            assert state["last_cycle"] == MONDAY_CLOSE.isoformat()
            assert state["book"]["positions"][0]["market_value"] == 190
            history = {day["date"]: day["totals"][0] for day in state["book"]["history"]}
            assert history["2024-09-27"]["market_value"] == 220
            assert history["2024-09-30"]["market_value"] == 190

        async with page(app, key, actor="b") as peer:
            other = await snapshot(peer)
            assert not other["book"]["positions"] and not other["plan"]["triggers"]
            assert other["quotes"][MU]["price"] == 95

    # Recreate the whole host offline. No new provider reads or alert delivery.
    counts = len(tape.reads), len(tape.sec)
    async with running(root, tape, offline=True) as (app, key):
        async with page(app, key) as client:
            cached = await snapshot(client)
            assert cached["offline"] and cached["plan"] == state["plan"]
            assert cached["quotes"][MU] == state["quotes"][MU]
            assert (await client.post(G1 + "/check")).status_code == 409
        tape.now += timedelta(days=1)
        async with page(app, key) as client:
            aged = await snapshot(client)
            assert aged["quotes"][MU]["status"] == "stale"
            assert aged["plan"]["triggers"][0]["still_met"] is None
            assert aged["plan"]["triggers"][0]["trigger_id"] == hit["trigger_id"]
    assert counts == (len(tape.reads), len(tape.sec))


@pytest.mark.asyncio
async def test_manual_wake_failure_last_good_and_recovery(tmp_path, tape):
    tape.failure = "outage"
    async with running(tmp_path / "manual", tape) as (app, key):
        await settled(app, tape)
        async with page(app, key) as client:
            before = await snapshot(client)
            assert before["quotes"][MU]["status"] == "error"
            assert before["quotes"][MU]["price"] is None
            assert before["quotes"]["NASDAQ:NVDA"]["status"] == "ok"
            await add_holding_and_plan(client)

            async def check(at, failure=None):
                tape.now, tape.failure = at, failure
                response = await client.post(G1 + "/check")
                response.raise_for_status()
                assert response.json()["accepted"]
                await settled(app, tape, failed=failure == "process")
                return await snapshot(client)

            initial = await check(FRIDAY_OPEN + timedelta(minutes=1))
            assert initial["quotes"][MU]["price"] == 95
            failed = await check(FRIDAY_CLOSE, "outage")
            quote = failed["quotes"][MU]
            assert quote["status"] == "stale" and "超时" in quote["reason"]
            assert quote["price"] == 95 and not failed["plan"]["triggers"]
            assert failed["plan"]["plans"][0]["state"] == "stale"
            assert failed["book"]["positions"][0]["market_value"] is None
            error = await check(FRIDAY_CLOSE + timedelta(minutes=1), "process")
            assert MU in error["issue"] and "internal-only-test-detail" not in str(error)
            assert not error["updating"] and not error["plan"]["triggers"]
            recovered = await check(MONDAY_CLOSE)
            assert not recovered["issue"] and recovered["quotes"][MU]["status"] == "ok"
            (hit,) = recovered["plan"]["triggers"]
            assert hit["ends_at"].startswith("2024-09-27") and not hit["still_met"]
            duplicate = await check(MONDAY_CLOSE + timedelta(minutes=1))
            assert duplicate["plan"] == recovered["plan"]


@pytest.mark.asyncio
async def test_history_is_authenticated_complete_and_not_an_egress_proxy(tmp_path, tape):
    async with running(tmp_path / "history", tape) as (app, key):
        await settled(app, tape)
        starts = list(tape.reads)
        async with page(app, key) as client:
            desk = await snapshot(client)
            quote = desk["quotes"][MU]
            assert len(quote["periods"]["1d"]) == 36 < quote["counts"]["1d"]
            for period in ("1d", "1w", "1mo"):
                response = await client.get(f"{G1}/bars/{MU}/{period}")
                response.raise_for_status()
                assert "no-store" in response.headers["cache-control"]
                payload = response.json()
                assert payload["period"] == period and payload["instrument"] == MU
                assert payload["indicators"] == quote["indicators"][period]
                bars = payload["bars"]
                assert bars[-36:] == quote["periods"][period]
                assert len(bars) == quote["counts"][period] > 0
                assert all(b["closed"] and b["revision"] == 1 for b in bars)
                assert all(datetime.fromisoformat(b["available_at"]) <= tape.now for b in bars)
                assert [b["ends_at"] for b in bars] == sorted({b["ends_at"] for b in bars})
            assert (await client.get(f"{G1}/bars/NYSE:OTHER/1d")).status_code == 404
            assert (await client.get(f"{G1}/bars/{MU}/1h")).status_code == 422
            client.headers.pop("Authorization")
            assert (await client.post(G1 + "/check")).status_code == 401
            assert (await client.get(f"{G1}/bars/{MU}/1d")).status_code == 401
        assert tape.reads == starts


@pytest.mark.asyncio
async def test_reopen_while_provider_waits_does_not_wait_for_that_feed(tmp_path, tape, monkeypatch):
    started, release = Event(), Event()

    def slow(symbol, start):
        if symbol == MU:
            started.set()
            if not release.wait(5):
                raise AssertionError("The page should be readable before the provider responds")
        return tape.fetch(symbol, start)

    monkeypatch.setattr(g1_market, "_fetch", slow)
    async with running(tmp_path / "waiting", tape) as (app, key):
        try:
            assert await asyncio.to_thread(started.wait, 3)
            async with page(app, key) as client:
                state = await snapshot(client)
                assert state["updating"] and state["last_cycle"] is None
                assert state["quotes"][MU]["status"] == "pending"
                assert state["quotes"][MU]["price"] is None
                assert (await client.get(f"{G1}/bars/{MU}/1d")).json()["bars"] == []
        finally:
            release.set()
        await settled(app, tape)
        async with page(app, key) as client:
            ready = await snapshot(client)
            assert ready["quotes"][MU]["status"] == "ok"
            assert not ready["updating"]
