"""Walk-forward checks must preserve exactly what was known at each check."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from cagent_os.research.market_demo import (
    DEMO_AS_OF,
    DEMO_BEFORE,
    DEMO_GAP,
    expected_ends,
    seed_market,
)
from cagent_os.research.market_replay import replay_signals
from cagent_os.research.market_store import MarketStore

MU = "NASDAQ:MU"
BTC = "COINBASE:BTCUSD"


@pytest.fixture
def store(tmp_path):
    with MarketStore(tmp_path / "market.db") as db:
        seed_market(db)
        yield db


def test_first_check_uses_v1_and_later_replay_keeps_the_old_tally(store):
    before = replay_signals(store, MU, "1d", DEMO_BEFORE)
    after = replay_signals(store, MU, "1d", DEMO_AS_OF)
    assert json.loads(json.dumps(after, allow_nan=False)) == after
    assert after["rule_version"] and after["rule_id"] == "close_above_sma20"
    assert after["synthetic"] is True and after["delay_minutes"] == 30
    assert before["counts"] == {"hit": 9, "miss": 3, "gap": 0, "changed": 0}
    assert after["counts"] == {**before["counts"], "changed": 1}
    rows = after["rows"]
    assert [r["end"] for r in rows] == [
        end.isoformat() for end in expected_ends(MU, "1d", DEMO_AS_OF)[-12:]
    ]
    assert all(
        datetime.fromisoformat(r["checked_at"]) - datetime.fromisoformat(r["end"])
        == timedelta(minutes=30)
        for r in rows
    )
    assert before["rows"][:-1] == rows[:-1]
    first, fixed = rows[-1]["then"], rows[-1]["revised"]
    assert first == before["rows"][-1]["then"] == before["rows"][-1]["revised"]
    assert (first["close"], first["sma20"], first["state"], first["revision"]) == (
        103,
        105.95,
        "miss",
        1,
    )
    assert (fixed["close"], fixed["sma20"], fixed["state"], fixed["revision"]) == (
        109,
        106.25,
        "hit",
        2,
    )
    assert first["digest"] and first["digest"] != fixed["digest"]
    assert replay_signals(store, MU, "1d", DEMO_BEFORE) == before


def test_only_due_checks_and_short_windows(store):
    first = datetime(2024, 1, 26, 21, 30, tzinfo=UTC)
    early = replay_signals(store, MU, "1d", first - timedelta(microseconds=1))
    assert early["rows"] == [] and not any(early["counts"].values())
    assert len(replay_signals(store, MU, "1d", first)["rows"]) == 1
    short = replay_signals(store, MU, "1d", DEMO_GAP)
    assert short["counts"] == {"hit": 0, "miss": 0, "gap": 10, "changed": 0}
    assert all(
        row["then"]["sma20"] is None and row["then"]["reason"] for row in short["rows"]
    )
    almost = replay_signals(store, MU, "1d", DEMO_BEFORE - timedelta(seconds=1))
    assert almost["rows"][-1]["end"] == "2024-05-03T20:00:00+00:00"
    utc_plus_8 = DEMO_GAP.astimezone(timezone(timedelta(hours=8)))
    assert replay_signals(store, MU, "1d", utc_plus_8) == short


def test_unavailable_weekly_correction_is_invisible_until_its_exact_release(store):
    original = replay_signals(store, BTC, "1w", DEMO_AS_OF)
    assert original["counts"] == {"hit": 1, "miss": 11, "gap": 0, "changed": 0}
    assert original["rows"][-1]["checked_at"] == "2024-05-06T00:30:00+00:00"
    close = store.history(BTC, "1w", DEMO_AS_OF)[-1]
    fixed = replace(
        close,
        revision=2,
        high=71_000,
        close=70_000,
        published_at=DEMO_BEFORE,
        received_at=DEMO_BEFORE,
        available_at=DEMO_AS_OF,
    )
    store.ingest([fixed])
    cutoff = DEMO_AS_OF - timedelta(microseconds=1)
    early = replay_signals(store, BTC, "1w", cutoff)
    assert early["rows"] == original["rows"]
    now = replay_signals(store, BTC, "1w", DEMO_AS_OF)
    assert now["rows"][:-1] == original["rows"][:-1]
    assert now["rows"][-1]["then"] == original["rows"][-1]["then"]
    assert now["rows"][-1]["revised"]["state"] == "hit"
    assert now["counts"] == {**original["counts"], "changed": 1}


def test_missing_period_blocks_later_windows_and_backfill_never_changes_then(
    store, tmp_path
):
    bars = store.history(MU, "1d", DEMO_BEFORE)
    with MarketStore(tmp_path / "sparse.db") as sparse:
        sparse.ingest(bars[:-2] + bars[-1:])
        missing = replay_signals(sparse, MU, "1d", DEMO_AS_OF)
        assert missing["counts"]["gap"] == 2
        for row in missing["rows"][-2:]:
            assert row["then"] == row["revised"]
            assert row["then"]["state"] == "gap" and row["then"]["close"] is None
            assert row["then"]["digest"] is None and row["then"]["sma20"] is None
        sparse.ingest(
            [replace(bars[-2], received_at=DEMO_AS_OF, available_at=DEMO_AS_OF)]
        )
        repaired = replay_signals(sparse, MU, "1d", DEMO_AS_OF)
        assert repaired["counts"]["changed"] == 2
        assert repaired["counts"]["gap"] == 2
        for row in repaired["rows"][-2:]:
            assert row["then"]["state"] == "gap"
            assert row["revised"]["state"] in {"hit", "miss"}
        assert repaired["rows"][-1]["revised"]["sma20"] == 105.95


def test_digest_change_alone_is_not_a_rule_change(store):
    original = replay_signals(store, BTC, "1w", DEMO_AS_OF)
    old = store.history(BTC, "1w", DEMO_AS_OF)[0]
    store.ingest(
        [replace(old, revision=2, volume=old.volume + 1, available_at=DEMO_AS_OF)]
    )
    revised = replay_signals(store, BTC, "1w", DEMO_AS_OF)
    assert revised["counts"] == original["counts"]
    assert all(r["then"]["digest"] != r["revised"]["digest"] for r in revised["rows"])


def test_bad_query_fails_even_if_no_period_due(store):
    empty = datetime(2022, 1, 1, tzinfo=UTC)
    for pair in [(MU, "1w"), ("BTC/USD:perp", "1w"), ("NASDAQ:OTHER", "1d")]:
        with pytest.raises(ValueError):
            replay_signals(store, *pair, empty)
    with pytest.raises(ValueError, match="时区"):
        replay_signals(store, BTC, "1w", DEMO_AS_OF.replace(tzinfo=None))
