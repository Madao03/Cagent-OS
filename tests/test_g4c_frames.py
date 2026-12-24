"""Point-in-time replay of the real P2b state machine on generated prices."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from itertools import pairwise

import pytest
from test_g2_strategy import DailyArchive

from cagent_os.research import g2_strategy
from cagent_os.research.g1_universe import Universe
from cagent_os.research.g2_strategy import P2bConfig, run_strategy
from cagent_os.research.g2_strategy_data import AMD, MU, NVDA, SPY
from cagent_os.research.g4c_frames import replay

NOW = datetime(2026, 12, 17, 22, tzinfo=UTC)
BASE = P2bConfig()
TRIAL = P2bConfig(wait_days=3)


def _stored(data):
    return json.loads(json.dumps(data, allow_nan=False))


def _original(days):
    return [
        {k: v for k, v in d.items() if k not in {"quotes", "timing", "exits"}}
        for d in days
    ]


@pytest.fixture(scope="module")
def sample():
    tape = []
    run = run_strategy(BASE, now=NOW, capture=tape)
    return _stored(tape), run


def test_one_read_reproduces_baseline_and_trial_after_json_roundtrip(
    sample, monkeypatch
):
    tape, run = sample
    original = run_strategy(BASE, now=NOW)
    changed = run_strategy(TRIAL, now=NOW)
    assert original == run
    assert len(tape) == len(run["days"]) + BASE.pause_days + 5
    assert len(tape[0]["prices"][SPY]) == BASE.min_listing_days
    assert all(isinstance(x["prices"][SPY], dict) for x in tape[1:])

    def forbidden(*a, **kw):
        pytest.fail("replay requested fresh market data")

    monkeypatch.setattr(g2_strategy, "frames", forbidden)
    baseline = replay(tape, BASE)
    trial = replay(tape, TRIAL)
    assert _original(baseline) == original["days"]
    assert _original(trial) == changed["days"]
    assert baseline[-1]["signals"][0]["instrument"] == MU
    assert baseline[-1]["signals"][0]["state"] == "triggered"
    assert not any(r["instrument"] == MU for r in trial[-1]["signals"])
    assert trial != baseline and replay(tape, BASE) == baseline


def test_visible_quotes_and_exits_are_for_the_same_day(sample):
    tape, run = sample
    result = replay(tape, BASE)
    assert result == _stored(result)
    assert all(
        day["timing"]
        == {
            "br_low_pct": 30,
            "br_high_pct": 50,
            "high_slots": 8,
            "medium_slots": 5,
            "low_slots": 2,
        }
        for day in result
    )
    for yesterday, today in pairwise(result):
        for symbol in (MU, AMD, NVDA, SPY):
            quote = today["quotes"][symbol]
            assert quote["previous_close"] == yesterday["quotes"][symbol]["close"]
            assert all(quote[k] > 0 for k in ("open", "volume", "close"))
        for trade in run["trades"]:
            symbol = trade["instrument"]
            if trade["entry_date"] == today["date"]:
                assert trade["entry_price"] == today["quotes"][symbol]["open"]
            if trade["exit_date"] == today["date"]:
                assert yesterday["exits"][symbol] == trade["reason"]
                assert trade["exit_price"] == today["quotes"][symbol]["open"]
                assert symbol not in today["exits"]
    assert sum(len(d["exits"]) for d in result) == 2


def test_held_out_interval_keeps_market_pause_but_discards_orders_and_positions(sample):
    tape, run = sample
    start = "2026-11-10"
    result = replay(tape, BASE, start=start)
    whole = [d for d in run["days"] if d["date"] >= start]
    assert len(whole) == len(result)
    assert whole[0]["positions"] and not result[0]["positions"]
    assert result[0]["cash"] == result[0]["equity"] == 100_000
    assert result[0]["pause_left"] == 4
    assert result[0]["signals"] == []
    for actual, expected in zip(result, whole, strict=True):
        for name in ["date", "br100_pct", "pause_left", "br_change_pp", "slots"]:
            assert actual[name] == expected[name]
    assert all(sig["signal_date"] >= start for d in result for sig in d["signals"])


def test_held_out_interval_matches_fresh_g2_window_for_both_versions():
    tape = []
    out = run_strategy(BASE, now=NOW, sessions=80, capture=tape)
    start = out["days"][-40]["date"]
    for config in BASE, TRIAL:
        fresh = run_strategy(config, now=NOW, sessions=40)
        assert _original(replay(tape, config, start=start)) == fresh["days"]


@pytest.mark.parametrize("source", ["local", "sample"])
def test_missing_history_never_falls_back_to_synthetic_prices(source):
    tape = []
    run = run_strategy(BASE, now=NOW, source=source, sessions=10, capture=tape)
    days = replay(_stored(tape), BASE)
    assert _original(days) == run["days"]
    assert all(not d["quotes"] and d["equity"] is None and d["pending"] for d in days)
    assert all(not d["exits"] and not d["signals"] for d in days)


def _manifest(tmp_path):
    u = Universe(tmp_path / "sample_membership.json")
    base = {
        "instrument": MU,
        "index": "SPX",
        "industry": "存储",
        "listed_on": "2019-01-01",
    }
    versions = [
        {
            "revision": 1,
            "effective_on": "2025-01-01",
            "available_at": "2025-01-01T10:00:00Z",
            "members": [base],
        }
    ]
    versions.append(
        dict(
            versions[0],
            revision=2,
            available_at="2026-12-16T21:05:00Z",
            members=[dict(base, instrument=AMD)],
        )
    )
    versions.append(
        dict(
            versions[0],
            revision=3,
            available_at="2026-12-17T22:00:01Z",
            members=[dict(base, instrument=NVDA)],
        )
    )
    u.path.write_text(
        json.dumps({"version": 1, "name": "时点复核", "snapshots": versions})
    )
    return u


def test_late_revisions_never_replace_past_close_or_membership(tmp_path):
    class Revised(DailyArchive):
        calls = 0

        def daily_slice(self, cutoff, symbols, count):
            self.calls += 1
            data = super().daily_slice(cutoff, symbols, count)
            # Provider reuses dicts. A later change must not leak into an
            # earlier window even when both days refer to the same bar.
            if cutoff >= NOW:
                data[MU]["periods"]["1d"][-2].update(
                    close=50, low=49, revision=2, available_at=NOW.isoformat()
                )
            return data

    archive = Revised()
    universe = _manifest(tmp_path)
    tape = []
    run = run_strategy(
        BASE,
        now=NOW,
        source="local",
        market=archive,
        universe=universe,
        sessions=10,
        capture=tape,
    )
    assert archive.calls == 10 + BASE.pause_days + 5
    universe.path.unlink()
    archive.quotes.clear()
    restored = replay(_stored(tape), BASE)
    assert archive.calls == 10 + BASE.pause_days + 5
    assert _original(restored) == run["days"]
    assert restored[-3]["members"] == [MU]
    assert restored[-2]["members"] == restored[-1]["members"] == [AMD]
    assert restored[-2]["quotes"][MU]["close"] > 100
    assert restored[-1]["quotes"][MU]["previous_close"] == 50
    assert (
        restored[-1]["quotes"][SPY]["previous_close"]
        == restored[-2]["quotes"][SPY]["close"]
    )
    assert replay(tape[:-1], BASE) == restored[:-1]


def test_gap_before_one_visible_bar_does_not_supply_an_older_previous_close():
    archive = DailyArchive()
    archive.quotes[SPY]["periods"]["1d"].pop(-2)
    tape = []
    run = run_strategy(BASE, now=NOW, market=archive, source="sample", capture=tape)
    restored = replay(_stored(tape), BASE)
    assert _original(restored) == run["days"]
    assert SPY not in restored[-2]["quotes"]
    assert restored[-1]["quotes"][SPY]["previous_close"] is None
    assert restored[-1]["benchmark"] is None
    assert all(d["as_of"] == NOW.isoformat() for d in restored)


@pytest.mark.parametrize(
    "bad", ["warmup", "weekend", "outside", "empty", "rule", "out-of-range", "append"]
)
def test_reject_invalid_windows_and_mixed_configs(sample, bad):
    tape, _ = sample
    frozen = deepcopy(tape)
    with pytest.raises(ValueError):
        if bad == "empty":
            replay([], BASE)
        elif bad == "rule":
            replay(tape, P2bConfig(wait_days=5, cost_bps=0))
        elif bad == "out-of-range":
            replay(tape, BASE.model_copy(update={"wait_days": 0}))
        elif bad == "append":
            run_strategy(BASE, now=NOW, capture=tape)
        else:
            replay(
                tape,
                BASE,
                start={
                    "warmup": tape[0]["date"],
                    "weekend": "2026-11-07",
                    "outside": "2027-01-01",
                }[bad],
            )
    assert tape == frozen


@pytest.mark.parametrize("issue", ["bar", "calendar", "order", "pool"])
def test_reject_altered_lookahead_in_a_stored_capture(sample, issue):
    tape = deepcopy(sample[0])
    if issue == "bar":
        tape[-1]["prices"][MU]["available_at"] = "2028-01-01T00:00:00Z"
    elif issue == "calendar":
        tape[-1]["close_time"] = tape[-2]["close_time"]
    elif issue == "order":
        del tape[-4]
    else:
        tape[0]["pool"]["available_at"] = "2028-01-01T00:00:00Z"
    with pytest.raises(ValueError):
        replay(tape, BASE)
