"""P2b acceptance: point-in-time constituents and monitoring across display windows."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from cagent_os.research.g1_universe import Universe
from cagent_os.research.g2_desk import Intelligence
from cagent_os.research.g2_strategy import P2bConfig, run_strategy
from cagent_os.research.g2_strategy_data import (
    AMD,
    MU,
    NVDA,
    SPY,
    _synthetic_quotes,
    calendar,
)
from cagent_os.research.store import ResearchStore

AVGO = "NASDAQ:AVGO"
NOW = datetime(2026, 12, 17, 22, tzinfo=UTC)
BASE = P2bConfig()


class Market:
    """Only requested symbols are returned, including valid fourth-stock bars."""

    def __init__(self):
        self.quotes = _synthetic_quotes(calendar(NOW, 210))
        self.quotes[AVGO] = dict(self.quotes[MU], instrument=AVGO)
        self.calls = []

    def daily_slice(self, cutoff, symbols, count):
        self.calls.append((cutoff, tuple(symbols)))
        result = {}
        for sym in symbols:
            q = self.quotes[sym]
            bars = [
                r
                for r in q["periods"]["1d"]
                if datetime.fromisoformat(r["available_at"]) <= cutoff
            ][-count:]
            result[sym] = dict(q, as_of=bars[-1]["ends_at"], periods={"1d": bars})
        return result


def _pool(tmp_path: Path, versions):
    snapshots = []
    for revision, (available, symbols) in enumerate(versions, 1):
        members = [
            {
                "instrument": s,
                "industry": "test",
                "index": "NDX",
                "listed_on": "2018-01-02",
            }
            for s in symbols
        ]
        snapshots.append(
            {
                "effective_on": "2026-01-01",
                "available_at": available,
                "revision": revision,
                "members": members,
            }
        )
    path = tmp_path / "sample_membership.json"
    path.write_text(json.dumps({"version": 1, "name": "test", "snapshots": snapshots}))
    return Universe(path)


def test_active_membership_drives_the_symbols_before_loading_quotes(tmp_path):
    market = Market()
    pool = _pool(
        tmp_path,
        [
            ("2026-01-01T00:00:00Z", [MU, NVDA, AMD]),
            ("2026-12-15T20:00:00Z", [MU, NVDA, AMD, AVGO]),
        ],
    )
    result = run_strategy(
        BASE, source="local", now=NOW, market=market, universe=pool, sessions=10
    )
    latest = result["days"][-1]
    assert latest["coverage"] == "4/4"
    assert latest["br100_pct"] == 75
    assert result["summary"]["complete"]
    assert all(
        (AVGO in request) == (when >= datetime.fromisoformat("2026-12-15T20:00:00Z"))
        for when, request in market.calls
    )
    assert all({SPY, BASE.etf}.issubset(request) for _, request in market.calls)
    fixed = run_strategy(BASE, source="sample", now=NOW, market=market, sessions=10)
    assert AVGO not in market.calls[-1][1]
    assert fixed["days"][-1]["coverage"] == "3/3"


def _amd(day):
    signals = [
        (s["signal_date"], s["state"], s["age"])
        for s in day["signals"]
        if s["instrument"] == AMD
    ]
    positions = [p["entry_date"] for p in day["positions"] if p["instrument"] == AMD]
    return signals, positions


def test_friday_age_five_is_monday_age_six_even_when_service_restarts(tmp_path):
    market = Market()
    where = tmp_path / "db"
    owner = "member-one"

    def run(store, date):
        desk = SimpleNamespace(
            clock=lambda: NOW.replace(day=date),
            offline=False,
            market=market,
            universe=None,
        )
        service = Intelligence(store, tmp_path, desk, None)
        return service._strategy(owner)

    with ResearchStore.create(where, "monitor-check") as store:
        friday = run(store, 4)
        assert _amd(friday["latest"]) == ([("2026-11-27", "watching", 5)], [])
    with ResearchStore.open(where, "monitor-check") as store:
        monday = run(store, 7)
        assert _amd(monday["latest"]) == ([("2026-11-27", "watching", 6)], [])
        assert run(store, 7)["edition"] == monday["edition"]
    # An independent 40-session run deliberately starts from its own cash.
    fresh = run_strategy(
        BASE, source="sample", now=NOW.replace(day=7), market=market, sessions=40
    )
    assert _amd(fresh["days"][-1]) == ([], ["2026-10-30"])


def test_lock_factors_and_current_factors_are_separate():
    today = run_strategy(BASE, source="demo", now=NOW)["days"][-1]
    signal = next(row for row in today["signals"] if row["instrument"] == MU)
    current = next(row for row in today["candidates"] if row["instrument"] == MU)
    assert signal["signal_date"] == "2026-12-11" and today["date"] == "2026-12-17"
    for factor in ("clenow90", "sharpe90"):
        assert signal[factor] != current[factor]
        assert signal["today_factors"][factor] == current[factor]


def _roundtrip(value):
    return json.loads(json.dumps(value, allow_nan=False))


def _without_quotes(days):
    return [
        {k: v for k, v in d.items() if k not in {"timing", "quotes", "exits"}}
        for d in days
    ]


def test_changes_of_display_window_do_not_reassign_positions_waiting_or_pause():
    from cagent_os.research.g4c_frames import replay

    market = Market()
    tape = []
    locked = run_strategy(
        BASE,
        source="sample",
        now=NOW.replace(month=11, day=2),
        market=market,
        capture=tape,
    )
    assert _amd(locked["days"][-1])[1] == ["2026-10-30"]
    original = _roundtrip(tape)
    after = []
    through = NOW.replace(month=11, day=18)
    continued = run_strategy(
        BASE,
        source="sample",
        now=through,
        market=market,
        capture=after,
        previous_capture=tape,
        sessions=10,
    )
    assert original == tape
    assert continued["days"][:40] == locked["days"]
    assert _amd(continued["days"][-1])[1] == ["2026-10-30"]
    assert continued["days"][-1]["pause_left"] == 4
    assert (
        len(continued["days"]) > 40 and continued["monitor"]["display_sessions"] == 10
    )
    assert _without_quotes(replay(_roundtrip(after), BASE)) == continued["days"]
    assert (
        sum(
            t["instrument"] == NVDA and t["entry_date"] == "2026-11-03"
            for t in continued["trades"]
        )
        == 1
    )
    final = []
    advanced = run_strategy(
        BASE,
        source="sample",
        now=NOW,
        market=market,
        capture=final,
        previous_capture=_roundtrip(after),
        sessions=120,
    )
    assert advanced["days"][: len(continued["days"])] == continued["days"]
    assert [d["pause_left"] for d in advanced["days"] if d["pause_left"]] == [
        5,
        4,
        3,
        2,
        1,
    ]
    assert len(advanced["days"]) == 72
    reference = run_strategy(BASE, source="sample", market=market, now=NOW, sessions=72)
    assert advanced["trades"] == reference["trades"]
    assert advanced["summary"] == reference["summary"]
    assert _without_quotes(replay(_roundtrip(final), BASE)) == advanced["days"]


def test_no_monday_correction_can_rewrite_a_friday_lock():
    market = Market()
    tape = []
    friday = run_strategy(
        BASE, source="sample", now=NOW.replace(day=4), market=market, capture=tape
    )
    prior = _roundtrip(tape)
    for bar in market.quotes[AMD]["periods"]["1d"]:
        if bar["ends_at"].startswith("2026-11-27"):
            bar.update(close=10, low=9, revision=2, available_at="2026-12-07T21:10:00Z")
    monday = run_strategy(
        BASE,
        source="sample",
        now=NOW.replace(day=7),
        market=market,
        previous_capture=tape,
    )
    assert monday["days"][:-1] == friday["days"]
    assert tape == prior


def test_previous_capture_cannot_cross_rule_version_source_or_cutoff():
    import pytest

    tape = []
    market = Market()
    run_strategy(BASE, source="sample", now=NOW, market=market, capture=tape)
    for cfg, src, at in (
        (BASE, "local", NOW),
        (P2bConfig(wait_days=3), "sample", NOW),
        (BASE, "sample", NOW.replace(day=16)),
    ):
        with pytest.raises(ValueError):
            run_strategy(cfg, source=src, now=at, market=market, previous_capture=tape)


def test_legacy_capture_replays_without_emitting_new_signal_fields():
    from cagent_os.research.g4c_frames import replay

    tape = []
    run = run_strategy(BASE, now=NOW, source="demo", capture=tape)
    original = _roundtrip(run["days"])
    for day in original:
        for signal in day["signals"] + day["candidates"]:
            signal.pop("today_factors", None)
    tape[0]["format"] = "P2b-frames-1"
    assert _without_quotes(replay(tape, BASE)) == original


def test_no_price_history_then_offline_recovery_keeps_old_and_rebuilds_new():
    tape = []
    blank = run_strategy(BASE, source="sample", now=NOW.replace(day=4), capture=tape)
    assert not blank["summary"]["complete"]
    prior = _roundtrip(tape)
    market = Market()
    result = run_strategy(
        BASE,
        source="sample",
        now=NOW.replace(day=7),
        market=market,
        previous_capture=tape,
    )
    assert result["summary"]["complete"]
    assert prior == tape


def test_unsupported_code_vs_missing_bars_and_real_three_stock_denominator(tmp_path):
    from cagent_os.research.g1_market import Market as HostMarket

    pool = _pool(tmp_path, [("2026-01-01T00:00:00Z", [MU, NVDA, AMD, AVGO])])
    provider = HostMarket(tmp_path / "public.sqlite")
    try:
        result = run_strategy(
            BASE, source="local", now=NOW, market=provider, universe=pool, sessions=10
        )
    finally:
        provider.close()
    day = result["days"][-1]
    reasons = {item["instrument"]: " ".join(item["reasons"]) for item in day["pending"]}
    assert "不支持" in reasons[AVGO] and "缺当时可见" in reasons[MU]
    assert day["coverage"] == "0/4" and day["br100_pct"] is None
    # A provider refusing only one symbol must not suppress accepted peers.
    rejecting = Market()
    del rejecting.quotes[AVGO]
    result = run_strategy(
        BASE, source="local", now=NOW, market=rejecting, universe=pool, sessions=10
    )
    day = result["days"][-1]
    assert day["coverage"] == "3/4" and day["br100_pct"] is None
    assert any(
        p["instrument"] == AVGO and "不支持" in p["reasons"][0] for p in day["pending"]
    )


def test_recovered_tail_includes_the_trigger_inside_the_outage_only_once(tmp_path):
    """A missing week may already be part of the latest stored time window."""
    from cagent_os.research.strategy_alerts import Acknowledge, acknowledge

    path = tmp_path / "db"
    clock = [NOW.replace(month=10, day=28)]
    desk = SimpleNamespace(
        clock=lambda: clock[0], market=Market(), universe=None, offline=False
    )
    actor = "member-one"
    with ResearchStore.create(path, "catch-up") as store:
        service = Intelligence(store, tmp_path, desk, None)
        service._strategy(actor)
        assert not service.read(actor)["strategy_alerts"]
        clock[0] = NOW.replace(month=11, day=4)
        desk.market = None
        missing = service._strategy(actor)
        assert missing["latest"]["br100_pct"] is None
        assert not service.read(actor)["strategy_alerts"]
    with ResearchStore.open(path, "catch-up") as store:
        service = Intelligence(store, tmp_path, desk, None)
        clock[0] = NOW.replace(month=11, day=6)
        desk.market = Market()
        after = service._strategy(actor)
        assert after["summary"]["complete"]
        assert _amd(after["latest"]) == ([], ["2026-10-30"])
        assert [(t["instrument"], t["trigger_date"]) for t in after["trades"]] == [
            (AMD, "2026-10-29")
        ]
        (event,) = service.read(actor)["strategy_alerts"]
        assert event["instrument"] == AMD and event["triggered"] == "2026-10-29"
        assert event["state"] == "held" and not event["handled"]
        assert event["edition"] == after["edition"]
        assert service._strategy(actor)["edition"] == after["edition"]
        assert service.read(actor)["strategy_alerts"] == [event]
        response = acknowledge(
            service,
            actor,
            Acknowledge(request_id="handled", event_id=event["event_id"]),
        )
    with ResearchStore.open(path, "catch-up") as store:
        service = Intelligence(store, tmp_path, desk, None)
        clock[0] = NOW.replace(month=11, day=9)
        service._strategy(actor)
        assert not service.read(actor)["strategy_alerts"]
        assert (
            acknowledge(
                service,
                actor,
                Acknowledge(request_id="repeat", event_id=event["event_id"]),
            )
            == response
        )
        assert not service.read("member-two")["strategy_alerts"]


def test_same_day_revised_trigger_retains_original_and_marks_changed(tmp_path):
    from cagent_os.research.g4c_evidence import binding

    market = Market()
    desk = SimpleNamespace(
        clock=lambda: NOW, market=market, universe=None, offline=False
    )
    actor = "member-one"
    with ResearchStore.create(tmp_path / "db", "same-day") as store:
        service = Intelligence(store, tmp_path, desk, None)
        start = service._strategy(actor)
        (old,) = service.read(actor)["strategy_alerts"]
        assert old["close"] == 150 and old["state"] == "triggered"
        market.quotes[MU]["periods"]["1d"][-1].update(close=151, high=152, revision=2)
        revised = service._strategy(actor)
        assert revised["edition"] > start["edition"]
        day = revised["latest"] | {"version": revised["version"]}
        current = next(s for s in day["signals"] if s["instrument"] == MU)
        assert current["close"] == 151 and current["state"] == "triggered"
        assert binding(day, current)["candidate_id"] != old["candidate_id"]
        (record,) = service.read(actor)["strategy_alerts"]
        assert (
            record["event_id"] == old["event_id"]
            and record["edition"] == old["edition"]
        )
        assert record["candidate_id"] == old["candidate_id"] and record["close"] == 150
        assert record["state"] == "revised" and not record["handled"]
        assert service._strategy(actor)["edition"] == revised["edition"]
        assert service.read(actor)["strategy_alerts"] == [record]


def test_interior_local_outage_recovers_trigger_without_refreshing_sealed_days(
    tmp_path,
):
    from cagent_os.research.g4c_frames import _restore, replay

    class Outage(Market):
        def daily_slice(self, cutoff, symbols, count):
            # The New York session closes on Oct 29. Its cutoff is early Oct 30 UTC.
            if cutoff.date().isoformat() == "2026-10-30":
                return {}
            return super().daily_slice(cutoff, symbols, count)

    pool = _pool(tmp_path, [("2026-01-01T00:00:00Z", [MU, NVDA, AMD])])

    def run(market, month, day, prior=None):
        tape = []
        result = run_strategy(
            BASE,
            source="local",
            now=NOW.replace(month=month, day=day),
            market=market,
            universe=pool,
            capture=tape,
            previous_capture=prior,
        )
        return result, tape

    _, initial = run(Market(), 10, 28)
    broken, partial = run(Outage(), 11, 4, initial)
    assert not broken["summary"]["complete"] and not broken["trades"]
    previous = _roundtrip(partial)
    recovered = Market()
    repaired, tape = run(recovered, 11, 6, partial)
    assert repaired["summary"]["complete"]
    assert [(t["instrument"], t["trigger_date"]) for t in repaired["trades"]] == [
        (AMD, "2026-10-29")
    ]
    assert partial == previous
    assert _without_quotes(replay(_roundtrip(tape), BASE)) == repaired["days"]
    assert _without_quotes(replay(partial, BASE)) == broken["days"]
    gap = next(d for d in partial if d["date"] == "2026-10-29")
    assert [when.isoformat() for when, _ in recovered.calls] == [
        gap["as_of"],
        tape[-2]["as_of"],
        tape[-1]["as_of"],
    ]
    for before, after in zip(_restore(previous, BASE), _restore(tape, BASE)):
        if before[0]["date"] != "2026-10-29":
            assert before == after

    # An old archive lacks the gap flag and must still support continued monitoring.
    legacy = _roundtrip(partial)
    legacy[0]["format"] = "P2b-frames-1"
    for d in legacy:
        d.pop("missing_breadth", None)
    assert run(Market(), 11, 6, legacy)[0]["days"] == repaired["days"]


def test_repair_uses_original_cutoff_and_member_set_and_keeps_valid_peers(tmp_path):
    from cagent_os.research.g4c_frames import _restore

    class Incomplete(Market):
        def daily_slice(self, cutoff, symbols, count):
            result = super().daily_slice(cutoff, symbols, count)
            if cutoff == first:
                result.pop(MU, None)
            return result

    class Late(Market):
        def daily_slice(self, cutoff, symbols, count):
            result = super().daily_slice(cutoff, symbols, count)
            # Even if the provider leaks a correction, that edition was not visible.
            if cutoff == first and MU in result:
                result[MU]["periods"]["1d"][-1] = dict(
                    result[MU]["periods"]["1d"][-1],
                    available_at="2026-12-14T23:00:00+00:00",
                    revision=2,
                )
            return result

    first = NOW.replace(day=14)
    pool = _pool(
        tmp_path,
        [
            ("2026-01-01T00:00:00Z", [MU, NVDA, AMD]),
            ("2026-12-15T20:00:00Z", [MU, NVDA, AMD, AVGO]),
        ],
    )

    def advance(day, provider, previous=None):
        tape = []
        run_strategy(
            BASE,
            source="local",
            now=NOW.replace(day=day),
            market=provider,
            universe=pool,
            capture=tape,
            previous_capture=previous,
            sessions=10,
        )
        return tape

    partial = advance(14, Incomplete())
    assert partial[-1]["missing_breadth"]
    retry = advance(15, Late(), partial)
    assert retry[-2]["as_of"] == first.isoformat() and retry[-2]["missing_breadth"]
    assert not retry[-1].get("missing_breadth")
    market = Market()
    for bar in market.quotes[AMD]["periods"]["1d"]:
        if bar["ends_at"].startswith("2026-12-14"):
            bar.update(close=10, low=9, revision=2)
    result = advance(17, market, retry)
    assert not result[-4].get("missing_breadth")
    assert len(market.calls) == 3 and market.calls[0] == (first, (MU,))
    before = list(_restore(partial, BASE))[-1]
    after = list(_restore(result, BASE))[-4]
    assert before[0]["members"] == after[0]["members"] and AVGO not in after[1]
    assert before[1][AMD] == after[1][AMD]
    assert len(after[1][MU]) == 100


def test_recover_sale_quote_for_a_removed_member_with_complete_breadth(tmp_path):
    class Partial(Market):
        def daily_slice(self, cutoff, symbols, count):
            result = super().daily_slice(cutoff, symbols, count)
            if cutoff.date().isoformat() == "2026-11-04":
                result.pop(AMD, None)
            return result

    pool = _pool(
        tmp_path,
        [
            ("2026-01-01T00:00:00Z", [MU, NVDA, AMD]),
            ("2026-11-03T00:00:00Z", [MU, NVDA]),
        ],
    )
    tape, partial = [], []
    args = {"source": "local", "universe": pool}
    run_strategy(
        BASE, **args, now=NOW.replace(month=10, day=28), market=Market(), capture=tape
    )
    halted = run_strategy(
        BASE,
        **args,
        now=NOW.replace(month=11, day=4),
        market=Partial(),
        previous_capture=tape,
        capture=partial,
    )
    assert not halted["summary"]["complete"]
    assert halted["days"][-2]["coverage"] == "2/2"
    assert halted["trades"][0]["exit_date"] is None
    provider = Market()
    repaired = run_strategy(
        BASE,
        **args,
        now=NOW.replace(month=11, day=6),
        market=provider,
        previous_capture=partial,
    )
    assert repaired["summary"]["complete"]
    assert len(provider.calls) == 3 and provider.calls[0][1] == (AMD,)
    assert repaired["trades"][0]["exit_date"] == "2026-11-03"
    assert AMD not in repaired["days"][-1]["members"]
