"""Only deterministic OKX-shaped pages, local clocks, temporary archives."""

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cagent_os.research import g1_hourly as hourly
from cagent_os.research.g1_market import Market

BTC, ETH = hourly.SYMBOLS
NOW = datetime(2026, 12, 22, 13, 15, tzinfo=UTC)
HOUR = timedelta(hours=1)


def candle(offset, price=100, confirmed="1"):
    stamp = NOW.replace(minute=0) + offset * HOUR
    return [
        str(int(stamp.timestamp()) * 1000),
        str(price),
        str(price + 1),
        str(price - 1),
        str(price),
        "3.25",
        "300",
        "300",
        confirmed,
    ]


def refresh(monkeypatch, db, rows, at=NOW):
    monkeypatch.setattr(hourly, "_now", lambda: at)
    monkeypatch.setattr(hourly, "_fetch", lambda symbol: rows)
    return db.refresh(BTC, at)


def test_confirmed_only_incremental_revisions_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "hourly.sqlite"
    db = hourly.Hourly(path)
    assert db.snapshot(NOW)[BTC]["status"] == "pending"
    rows = [candle(0, 999, "0"), *[candle(-i, 200 - i) for i in range(1, 121)]]
    assert refresh(monkeypatch, db, rows) == 120
    first = db.snapshot(NOW)[BTC]
    assert first["status"] == "ok" and first["price"] == 199
    assert first["previous_close"] == 198 and first["period"] == "1h"
    assert first["currency"] == "USDT" and first["volume_unit"] == "BTC"
    assert first["as_of"] == "2026-12-22T13:00:00+00:00"
    assert first["indicators"]["sma100"] == 149.5
    assert first["indicators"]["rsi14"] == 100
    assert all(b["closed"] and b["revision"] == 1 for b in first["bars"])
    assert db.snapshot(NOW - timedelta(seconds=1))[BTC]["status"] == "pending"
    assert db.snapshot(NOW + HOUR)[BTC]["status"] == "stale"
    rows[:2] = [candle(0, 215), candle(-1, 205)]
    assert refresh(monkeypatch, db, rows, NOW + HOUR) == 2
    assert refresh(monkeypatch, db, rows, NOW + HOUR + timedelta(minutes=1)) == 0
    db.close()
    db = hourly.Hourly(path)
    try:
        assert db.snapshot(NOW)[BTC] == first
        quote = db.snapshot(NOW + HOUR)[BTC]
        last = quote["bars"][-2:]
        assert [(r["close"], r["revision"]) for r in last] == [(205, 2), (215, 1)]
        assert all(datetime.fromisoformat(r["available_at"]) == NOW + HOUR for r in last)
        assert quote["price"] == 215 and quote["previous_close"] == 205
    finally:
        db.close()


@pytest.mark.parametrize(
    "bad",
    [
        [candle(-1, confirmed="0")],
        [candle(-1, confirmed="2")],
        [candle(0)],
        [candle(-1), candle(-1)],
        [candle(-2), candle(-1)],
        [["1797940800001", *candle(-1)[1:]]],
        [[candle(-1)[0], "NaN", *candle(-1)[2:]]],
        [candle(-1, 0)],
    ],
)
def test_partial_or_malformed_does_not_overwrite_last_good(tmp_path, monkeypatch, bad):
    db = hourly.Hourly(tmp_path / "hourly.sqlite")
    try:
        assert refresh(monkeypatch, db, [candle(-1)]) == 1
        later = NOW + timedelta(minutes=1)
        assert refresh(monkeypatch, db, bad, later) == 0
        old = db.snapshot(later)[BTC]
        assert old["status"] == "stale" and old["price"] == 100
        assert old["reason"] and len(old["bars"]) == 1
        assert db.snapshot(later)[ETH]["status"] == "pending"
    finally:
        db.close()


def test_gap_and_backfill_use_only_contiguous_metrics(tmp_path, monkeypatch):
    db = hourly.Hourly(tmp_path / "hourly.sqlite")
    try:
        rows = [candle(-i) for i in range(1, 50)]
        assert refresh(monkeypatch, db, rows[:4] + rows[5:]) == 48
        before = db.snapshot(NOW)[BTC]
        assert before["indicators"]["sample_count"] == 4
        assert "缺口" in before["reason"] and before["indicators"]["sma20"] is None
        later = NOW + timedelta(minutes=1)
        assert refresh(monkeypatch, db, rows, later) == 1
        assert db.snapshot(later)[BTC]["indicators"]["sma20"] == 100
    finally:
        db.close()


def test_restricted_worker_timeout_and_daily_separation(tmp_path, monkeypatch):
    def timeout(args, **options):
        assert args[1] == "-IB" and Path(args[2]).name == "g1_hourly.py"
        assert args[3:] == [ETH] and options["timeout"] == 8
        assert "PRIVATE_TOKEN" not in options["env"]
        assert options["env"]["HOME"] == options["cwd"]
        raise subprocess.TimeoutExpired(args, 8)

    monkeypatch.setenv("PRIVATE_TOKEN", "unrelated")
    monkeypatch.setattr(subprocess, "run", timeout)
    monkeypatch.setattr(hourly, "_now", lambda: NOW)
    path = tmp_path / "hourly.sqlite"
    daily_path = tmp_path / "daily.sqlite"
    Market(daily_path).close()
    with pytest.raises(ValueError):
        hourly.Hourly(daily_path)
    db = hourly.Hourly(path)
    try:
        with pytest.raises(ValueError):
            db.refresh("NASDAQ:MU", NOW)
        with pytest.raises(ValueError):
            db.refresh("OKX:BTC-USDT-SWAP", NOW)
        assert db.refresh(ETH, NOW) == 0
        error = db.snapshot(NOW)[ETH]
        assert error["status"] == "error" and "超时" in error["reason"]
        assert not error["bars"] and error["price"] is None
    finally:
        db.close()
    with pytest.raises(ValueError):
        Market(path)
