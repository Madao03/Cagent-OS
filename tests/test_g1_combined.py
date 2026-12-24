"""The complete public worker wiring under local deterministic providers."""

import asyncio
from datetime import UTC, datetime

import pytest
from test_g1_background import G1, Tape, page, settled, snapshot
from test_g1_hourly import BTC, candle

from cagent_os.interfaces.http import routes_brief
from cagent_os.research import g1_calendar, g1_hourly, g1_market
from cagent_os.research.g1_demo import create_goal_app


@pytest.mark.asyncio
async def test_public_mode_and_offline_restart_preserve_hourly_and_calendar(
    tmp_path, monkeypatch
):
    tape = Tape()
    tape.now = datetime(2026, 12, 22, 14, 30, tzinfo=UTC)
    monkeypatch.setattr(routes_brief, "fetch_public", tape.collect)
    monkeypatch.setattr(g1_market, "_now", tape.clock)
    monkeypatch.setattr(g1_market, "_fetch", tape.fetch)
    monkeypatch.setattr(g1_hourly, "_now", tape.clock)
    monkeypatch.setattr(
        g1_hourly,
        "_fetch",
        lambda _: [candle(1, 130, "0"), candle(0, 128), candle(-1, 112)],
    )
    monkeypatch.setattr(
        g1_calendar,
        "_fetch",
        lambda: {"MU": "2027-01-04", "NVDA": "unknown", "AMD": "tba"},
    )
    root = tmp_path / "host"
    for cached in (False, True):
        if cached:
            monkeypatch.setattr(
                g1_market, "_fetch", lambda *_: pytest.fail("offline daily egress")
            )
            monkeypatch.setattr(
                g1_hourly, "_fetch", lambda *_: pytest.fail("offline hourly egress")
            )
            monkeypatch.setattr(
                g1_calendar, "_fetch", lambda *_: pytest.fail("offline calendar egress")
            )
        app, key = create_goal_app(root, clock=tape.clock, offline=cached, seed=False)
        async with app.router.lifespan_context(app):
            if not cached:
                await settled(app, tape)
            async with page(app, key) as client:
                snap = await snapshot(client)
                assert snap["offline"] == cached
                assert not snap["issue"]
                assert snap["quotes"][BTC]["hourly"]["price"] == 128
                assert snap["quotes"][BTC]["price"] == 95
                events = snap["calendar"]["events"]
                assert (
                    events[0]["instrument"] == "NASDAQ:MU"
                    and "预估" in events[0]["status"]
                )
                assert "AMD 待公布" in snap["calendar"]["status"]
                hour = (
                    (await client.get(G1 + "/bars/" + BTC + "/1h"))
                    .raise_for_status()
                    .json()
                )
                assert len(hour["bars"]) == 2 and all(b["closed"] for b in hour["bars"])
                wrong = await client.get(G1 + "/bars/NASDAQ:NVDA/1h")
                assert wrong.status_code == 422
                if cached:
                    assert (await client.post(G1 + "/check")).status_code == 409
                    assert snap["last_cycle"] is None
            await asyncio.sleep(0.03)
