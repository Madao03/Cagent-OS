"""Market archive checks run entirely against temporary files and synthetic inputs."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta, timezone
from statistics import mean

import pytest

from cagent_os.research.market_demo import (
    DEMO_AS_OF,
    DEMO_BEFORE,
    DEMO_GAP,
    expected_ends,
    seed_market,
)
from cagent_os.research.market_store import MarketStore

MU = ("NASDAQ:MU", "1d")
BTC = ("COINBASE:BTCUSD", "1w")


@pytest.fixture
def market(tmp_path):
    with MarketStore(tmp_path / "market.db") as store:
        assert seed_market(store) == 141
        yield store


def test_immutable_cutoff_persists_on_restart(tmp_path):
    path = tmp_path / "行情 #1.db"
    with MarketStore(path) as market:
        assert seed_market(market) == 141
        short = market.history(*MU, DEMO_GAP)
        before = market.history(*MU, DEMO_BEFORE)
        latest = market.history(*MU, DEMO_AS_OF)
        btc = market.history(*BTC, DEMO_AS_OF)
        assert len(short) == 10 and len(before) == len(latest) == len(btc) == 70
        assert latest[:-1] == before[:-1] and latest[:10] == short
        assert [b.revision for b in (before[-1], latest[-1])] == [1, 2]
        assert [mean(b.close for b in series[-20:]) for series in (before, latest, btc)] == [
            105.95,
            106.25,
            56600.1,
        ]
        assert [series[-1].close for series in (before, latest, btc)] == [
            103,
            109,
            53400,
        ]
        assert latest[-1].volume_unit == "shares" and btc[-1].volume_unit == "BTC"
        assert latest[-1].currency == btc[-1].currency == "USD"
        assert latest[-1].timezone == "America/New_York" and btc[-1].timezone == "UTC"
        cutoff = latest[-1].available_at
        assert market.history(*MU, cutoff - timedelta(microseconds=1)) == before
        assert market.history(*MU, cutoff.astimezone(timezone(timedelta(hours=8)))) == latest
        assert market.history(*MU, before[-1].received_at) == before[:-1]
    with MarketStore(path) as reopened:
        assert seed_market(reopened) == 0
        assert reopened.history(*MU, DEMO_BEFORE) == before
        assert reopened.history(*MU, DEMO_AS_OF) == latest


def test_calendar_follows_dst_skips_closures_and_reports_first_missing(market):
    daily = market.history(*MU, DEMO_AS_OF)
    hours = {bar.ends_at.date(): bar.ends_at.hour for bar in daily}
    assert hours[date(2024, 3, 8)] == 21 and hours[date(2024, 3, 11)] == 20
    assert not {date(2024, 2, 19), date(2024, 3, 29)}.intersection(hours)
    for key in (MU, BTC):
        ends = expected_ends(*key, DEMO_AS_OF)
        assert ends == [bar.ends_at for bar in market.history(*key, DEMO_AS_OF)]
        assert expected_ends(*key, DEMO_AS_OF + timedelta(days=7))[:-1] == ends
        with pytest.raises(ValueError):
            market.history(*key, DEMO_AS_OF.replace(tzinfo=None))
    with pytest.raises(ValueError):
        market.history("NASDAQ:MU", "1w", DEMO_AS_OF)


def test_provisional_only_visible_from_receipt_qualified_cutoff(market, tmp_path):
    final = market.history(*BTC, DEMO_AS_OF)[-1]
    early = final.ends_at - timedelta(minutes=10)
    partial = replace(
        final,
        closed=False,
        close=57_000,
        published_at=early,
        received_at=early + timedelta(seconds=2),
        available_at=early + timedelta(seconds=3),
    )
    final = replace(final, revision=2)
    with MarketStore(tmp_path / "second.db") as store:
        assert store.ingest([partial, final]) == 2
        assert not store.history(*BTC, partial.received_at)
        assert store.history(*BTC, partial.available_at) == [partial]
        assert store.history(*BTC, final.ends_at) == [partial]
        assert store.history(*BTC, final.available_at) == [final]
        with pytest.raises(ValueError):
            store.ingest([replace(partial, revision=3)])


def test_batch_atomicity_and_nonmonotone_or_conflicting_revisions(market, tmp_path):
    old = market.history(*MU, DEMO_BEFORE)[-1]
    current = market.history(*MU, DEMO_AS_OF)[-1]
    with MarketStore(tmp_path / "empty.db") as store:
        with pytest.raises(ValueError):
            store.ingest([old, replace(old, close=104)])
        assert not store.history(*MU, DEMO_AS_OF)
        assert store.ingest([current]) == 1
        with pytest.raises(ValueError):
            store.ingest([old])
        with pytest.raises(ValueError):
            store.ingest([replace(current, revision=3)])
        with pytest.raises(ValueError):
            store.ingest([replace(old, revision=4, available_at=DEMO_AS_OF)])
        assert store.history(*MU, DEMO_AS_OF) == [current]


def test_malformed_or_mixed_market_values_rejected(market):
    bar = market.history(*BTC, DEMO_AS_OF)[-1]
    cases = [
        {"symbol": "COINBASE:BTCUSDT"},
        {"symbol": "KRAKEN:BTCUSD"},
        {"timeframe": "1d"},
        {"source": "other"},
        {"adjustment": "split"},
        {"revision": True},
        {"revision": 0},
        {"open": float("nan")},
        {"close": float("inf")},
        {"close": 0},
        {"high": 2},
        {"low": 0},
        {"volume": -1},
        {"volume": True},
        {"closed": 1},
        {"ends_at": bar.ends_at.replace(tzinfo=None)},
        {"opened_at": bar.opened_at + timedelta(hours=1)},
        {"ends_at": bar.ends_at + timedelta(days=1)},
        {"received_at": bar.ends_at},
        {"available_at": bar.published_at},
        {"published_at": bar.ends_at - timedelta(minutes=1)},
    ]
    for fields in cases:
        with pytest.raises(ValueError):
            market.ingest([replace(bar, **fields)])
    assert market.history(*BTC, DEMO_AS_OF)[-1] == bar


def test_concurrent_retries_publish_one_whole_batch(tmp_path):
    with MarketStore(tmp_path / "market.db") as market, ThreadPoolExecutor(4) as pool:
        updates = list(pool.map(seed_market, [market] * 4))
        assert sorted(updates) == [0, 0, 0, 141]
        assert len(market.history(*MU, DEMO_AS_OF)) == 70


def test_does_not_adopt_another_file_or_link(tmp_path):
    path = tmp_path / "research.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE private (name TEXT NOT NULL)")
    db.close()
    original = path.read_bytes()
    with pytest.raises(ValueError):
        MarketStore(path)
    link = tmp_path / "market.db"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        MarketStore(link)
    assert path.read_bytes() == original
