"""Known indicator vectors and time/coverage failures, no external data."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import localcontext
from zoneinfo import ZoneInfo

import pytest

from cagent_os.research.market_demo import (
    DEMO_AS_OF,
    DEMO_BEFORE,
    DEMO_GAP,
    expected_ends,
    seed_market,
)
from cagent_os.research.market_indicators import compute_snapshot
from cagent_os.research.market_store import Bar, MarketStore

BTC = "COINBASE:BTCUSD"
MU = "NASDAQ:MU"


def weeks(closes):
    rows = []
    for i, price in enumerate(closes):
        end = datetime(2023, 1, 9, tzinfo=UTC) + timedelta(weeks=i)
        rows.append(
            Bar(
                symbol=BTC,
                timeframe="1w",
                opened_at=end - timedelta(weeks=1),
                ends_at=end,
                published_at=end,
                received_at=end,
                available_at=end,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=i,
                closed=True,
                revision=1,
            )
        )
    return rows


def snapshot(rows, *, calendar=None, as_of=None):
    if calendar is None:
        calendar = [r.ends_at for r in rows]
    result = compute_snapshot(BTC, "1w", as_of or calendar[-1], rows, calendar)
    json.dumps(result, allow_nan=False)
    return result


def assert_gap(result):
    assert result["status"] == result["rule"]["state"] == "gap"
    assert result["reason"] and result["rule"]["reason"]
    assert result["last_end"] is None and result["trace"]["digest"] is None
    assert not any(value is not None for value in result["values"].values())


def test_seed_and_smoothed_values_against_rational_reference():
    # Reference computed by expanding each seeded EMA as a geometric sum
    # with rational weights 2/(n+1), and 1/14 for Wilder smoothing.
    rows = weeks([(1000 + 4 * i + 6 * ((i * 13) % 17 - 8)) / 10 for i in range(53)])
    first = snapshot(rows[:34])
    assert first["status"] == "ok"
    assert first["values"] == pytest.approx(
        {
            "close": 110.8,
            "volume": 33,
            "sma20": 109.4,
            "ema20": 109.53740631072748,
            "rsi14": 54.303710317451284,
            "macd": 2.804612682137533,
            "signal": 2.845372463583066,
            "histogram": -0.04075978144553308,
        },
        abs=1e-12,
    )
    with localcontext() as ctx:
        ctx.prec = 3
        last = snapshot(rows)
    assert last["values"] == pytest.approx(
        {
            "close": 123.8,
            "volume": 52,
            "sma20": 116.79,
            "ema20": 117.00539664020181,
            "rsi14": 59.01183535428876,
            "macd": 2.7500155889398727,
            "signal": 2.8079761656324034,
            "histogram": -0.05796057669253075,
        },
        abs=1e-12,
    )
    assert (
        last["trace"]["algorithm"]
        and last["trace"]["formulas"].keys() == last["values"].keys()
    )
    assert last["rule"]["state"] == "hit"


@pytest.mark.parametrize("n", [1, 14, 15, 19, 20, 25, 26, 33, 34])
def test_warmup_each_indicator_has_its_own_window(n):
    result = snapshot(weeks(range(100, 100 + n)))
    assert result["status"] == ("partial" if n < 34 else "ok")
    assert result["rule"]["state"] == ("gap" if n < 20 else "hit")
    assert result["values"] == {
        "close": 99 + n,
        "volume": n - 1,
        "rsi14": 100 if n >= 15 else None,
        "sma20": 89.5 + n if n >= 20 else None,
        "ema20": 89.5 + n if n >= 20 else None,
        "macd": 7 if n >= 26 else None,
        "signal": 7 if n >= 34 else None,
        "histogram": 0 if n >= 34 else None,
    }


def test_equality_is_not_a_hit_and_undefined_is_not_zero():
    rows = weeks([0.1] * 34)
    result = snapshot(rows)
    assert result["rule"]["state"] == "miss"
    assert result["values"]["rsi14"] is None and "无定义" in result["reason"]
    assert result["status"] == "partial"
    assert result["values"]["histogram"] == 0
    down = snapshot(weeks(range(100, 66, -1)))
    assert down["values"]["rsi14"] == 0 and down["rule"]["state"] == "miss"
    near = snapshot(weeks([0.1] * 33 + [0.100000000001]))
    assert near["rule"]["state"] == "hit"


def test_gaps_are_not_compressed_or_filled_from_stale_closes():
    rows = weeks(range(100, 140))
    calendar = [b.ends_at for b in rows]
    for idx in [0, 20, 39]:
        missing = snapshot(rows[:idx] + rows[idx + 1 :], calendar=calendar)
        assert_gap(missing)
        assert missing["trace"]["missing_end"] == calendar[idx].isoformat()
    assert_gap(snapshot(rows[::-1], calendar=calendar))
    assert_gap(snapshot(rows + rows[-1:], calendar=calendar))
    assert_gap(snapshot([], calendar=[], as_of=calendar[0]))
    assert_gap(
        snapshot(rows, calendar=calendar, as_of=calendar[-1] - timedelta(seconds=1))
    )


def test_intraday_and_future_revision_cannot_change_a_past_result():
    rows = weeks(range(100, 140))
    end = rows[-1].ends_at
    cutoff = end - timedelta(hours=1)
    prior = rows[:-1]
    expected = [b.ends_at for b in prior]
    provisional = replace(
        rows[-1],
        high=900,
        close=900,
        closed=False,
        published_at=cutoff,
        received_at=cutoff,
        available_at=cutoff,
    )
    later_fix = replace(prior[-1], revision=2, high=500, close=500, available_at=end)
    base = snapshot(prior, as_of=cutoff)
    assert (
        snapshot(prior + [later_fix, provisional], calendar=expected, as_of=cutoff)
        == base
    )
    assert_gap(snapshot(prior + [provisional], as_of=end))
    for field in ("published_at", "received_at", "available_at"):
        future = replace(rows[-1], **{field: end + timedelta(seconds=1)})
        assert_gap(snapshot([*prior, future]))
    with pytest.raises(ValueError, match="时区"):
        snapshot(rows, as_of=end.replace(tzinfo=None))


@pytest.mark.parametrize(
    "bad",
    [
        {"symbol": "KRAKEN:BTCUSD"},
        {"timeframe": "1d"},
        {"source": "other"},
        {"adjustment": "split"},
        {"close": float("nan")},
        {"volume": -1},
        {"low": 200},
        {"closed": 1},
        {"revision": 0},
    ],
)
def test_one_mixed_or_invalid_record_prevents_a_signal(bad):
    rows = weeks(range(100, 140))
    rows[2] = replace(rows[2], **bad)
    assert_gap(snapshot(rows))


def test_trace_covers_revisions_even_outside_last_twenty_bars():
    rows = weeks(range(100, 140))
    cutoff = rows[-1].ends_at + timedelta(days=1)
    original = snapshot(rows, as_of=cutoff)
    other_zone = cutoff.astimezone(timezone(timedelta(hours=8)))
    assert original == snapshot(rows, as_of=other_zone)
    fix = replace(rows[0], revision=2, available_at=cutoff)
    revised = snapshot([fix, *rows[1:]], as_of=cutoff)
    assert revised["available_at"] == cutoff.isoformat()
    assert revised["last_revision"] == 1 and revised["trace"]["revisions"] == 1
    assert revised["values"] == original["values"]
    assert revised["trace"]["digest"] != original["trace"]["digest"]
    assert revised["trace"]["start"] == rows[0].ends_at.isoformat()
    assert revised["trace"]["end"] == rows[-1].ends_at.isoformat()


def test_repeated_hour_does_not_expose_a_late_revision():
    eastern = ZoneInfo("America/New_York")
    early = datetime(2024, 11, 3, 1, 50, tzinfo=eastern, fold=0)  # 05:50 UTC
    later = datetime(2024, 11, 3, 1, 10, tzinfo=eastern, fold=1)  # 06:10 UTC
    rows = weeks(range(100, 140))
    rows[0] = replace(rows[0], published_at=early, received_at=early, available_at=later)
    rows[1] = replace(rows[1], available_at=early)
    assert_gap(snapshot(rows, as_of=datetime(2024, 11, 3, 6, tzinfo=UTC)))
    assert snapshot(rows, as_of=later)["available_at"] == "2024-11-03T06:10:00+00:00"


def test_replay_synthetic_revisions_and_insufficient_window(tmp_path):
    path = tmp_path / "market.db"
    with MarketStore(path) as store:
        seed_market(store)

    def replay(symbol, frame, cutoff):
        return compute_snapshot(
            symbol,
            frame,
            cutoff,
            store.history(symbol, frame, cutoff),
            expected_ends(symbol, frame, cutoff),
        )

    with MarketStore(path) as store:
        mu = replay(MU, "1d", DEMO_AS_OF)
        before = replay(MU, "1d", DEMO_BEFORE)
        short = replay(MU, "1d", DEMO_GAP)
        btc = replay(BTC, "1w", DEMO_AS_OF)
        assert mu["last_revision"] == 2 and mu["values"]["sma20"] == 106.25
        assert before["last_revision"] == 1 and before["values"]["sma20"] == 105.95
        assert mu["rule"]["state"] == "hit" and before["rule"]["state"] == "miss"
        assert short["rule"]["state"] == "gap" and short["sample_count"] == 10
        assert btc["rule"]["state"] == "miss" and btc["values"]["sma20"] == 56600.1
        assert btc["volume_unit"] == "BTC" and mu["volume_unit"] == "shares"
        assert mu["status"] == btc["status"] == "ok"
        assert_gap(replay(MU, "1d", DEMO_AS_OF + timedelta(days=1)))
