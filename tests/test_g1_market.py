"""No live providers. Exercise the same archive and closed-period views as the app."""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event

import httpx
import pytest

from cagent_os.research import g1_feed as feed
from cagent_os.research import g1_market as market

MU = "NASDAQ:MU"
SPY = "NYSE:SPY"
BTC = "OKX:BTC-USDT"
DAY = timedelta(days=1)
NOW = datetime(2026, 12, 21, 22, tzinfo=UTC)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    def never(*args):
        pytest.fail("Tests must not call a live provider")

    monkeypatch.setattr(feed, "collect", never)
    monkeypatch.setattr(market, "_fetch", never)
    db = market.Market(tmp_path / "quotes.db")
    yield db
    db.close()


def row(day, price=100):
    return [str(day), price, price + 1, price - 1, price, 200]


def refresh(monkeypatch, db, rows, now=NOW, symbol=MU):
    monkeypatch.setattr(market, "_fetch", lambda *args: rows)
    monkeypatch.setattr(market, "_now", lambda: now)
    return db.refresh(symbol, now)


def test_boundaries_dst_holiday_early_close_and_crypto():
    assert market.session(MU, date(2025, 1, 9)) is None
    assert market.session(MU, date(2026, 7, 3)) is None
    assert market.bounds(MU, "1d", date(2026, 3, 6))[1].hour == 21
    assert market.bounds(MU, "1d", date(2026, 3, 9))[1].hour == 20
    assert market.bounds(MU, "1w", date(2026, 12, 22))[1] == datetime(2026, 12, 24, 18, tzinfo=UTC)
    assert market.last_closed(MU, NOW - DAY) == datetime(2026, 12, 18, 21, tzinfo=UTC)
    assert market.last_closed(BTC, NOW) == datetime(2026, 12, 21, tzinfo=UTC)
    assert market.bounds(BTC, "1mo", date(2024, 2, 29))[1] == datetime(2024, 3, 1, tzinfo=UTC)
    assert market.metadata(BTC)["currency"] == "USDT"
    with pytest.raises(ValueError):
        market.last_closed(MU, NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        market.metadata("OKX:BTC-USD")


@pytest.mark.parametrize(
    "bad",
    [
        row("2026-12-21", 0),
        row("2026-12-21", float("inf")),
        row("2026-12-21", float("nan")),
        ["2026-12-21", True, 101, 99, 100, 10],
        ["2026-12-21", 100, 101, 99, 102, 10],
        ["2026-12-21", 100, 101, 99, 100, -1],
        row("2026-12-20"),
        row("2026-12-22"),
        row("2026-12-18"),
        row("2026-12-17"),
    ],
)
def test_bad_batch_is_atomic(archive, monkeypatch, bad):
    assert refresh(monkeypatch, archive, [row("2026-12-18"), bad]) == 0
    quote = archive.snapshot(NOW)[MU]
    assert quote["status"] == "error" and quote["price"] is None
    assert not quote["periods"]["1d"] and quote["indicators"]["1d"]["sma20"] is None


def test_new_york_delayed_eod_and_stale_last_good(archive, monkeypatch):
    early = NOW - timedelta(minutes=45)
    rows = [row("2026-12-18"), row("2026-12-21", 120)]
    assert refresh(monkeypatch, archive, rows, early) == 1
    quote = archive.snapshot(early)[MU]
    assert quote["status"] == "stale" and quote["price"] == 100
    assert refresh(monkeypatch, archive, rows) == 1
    quote = archive.snapshot(NOW)[MU]
    assert quote["status"] == "ok" and quote["price"] == 120
    assert quote["previous_close"] == 100 and quote["change_pct"] == pytest.approx(20)
    assert not quote["periods"]["1w"] and not quote["periods"]["1mo"]
    assert archive.snapshot(NOW + DAY)[MU]["status"] == "stale"
    assert refresh(monkeypatch, archive, rows[:1], NOW + timedelta(minutes=1)) == 0
    after = archive.snapshot(NOW + timedelta(minutes=1))[MU]
    assert after["status"] == "stale" and after["price"] == 120
    assert "倒退" in after["reason"]


def test_backfill_revisions_are_point_in_time_and_persistent(tmp_path, monkeypatch):
    path = tmp_path / "public.db"
    db = market.Market(path)
    days = [date(2026, 12, 14) + i * DAY for i in range(7)]
    rows = [row(d, 100 + i) for i, d in enumerate(days)]
    gap = rows[:2] + rows[3:]
    assert refresh(monkeypatch, db, gap, NOW, BTC) == 6
    assert db.snapshot(NOW - timedelta(seconds=1))[BTC]["status"] == "pending"
    original = db.snapshot(NOW)[BTC]
    assert len(original["gaps"]) == 1 and not original["periods"]["1w"]
    assert original["indicators"]["1d"]["sample_count"] == 4
    filled = NOW + timedelta(minutes=1)
    assert refresh(monkeypatch, db, rows, filled, BTC) == 1
    before = db.snapshot(filled)[BTC]["periods"]["1w"][0]
    assert before["open"] == 100 and before["close"] == 106
    assert before["low"] == 99 and before["high"] == 107
    assert before["volume"] == 1400 and before["revision"] == 1 and before["closed"]
    assert datetime.fromisoformat(before["available_at"]) == filled
    edited = NOW + timedelta(minutes=2)
    rows[-1] = row(days[-1], 125)
    assert refresh(monkeypatch, db, rows, edited, BTC) == 1
    assert refresh(monkeypatch, db, rows, edited + timedelta(minutes=1), BTC) == 0
    db.close()
    db = market.Market(path)
    try:
        assert db.snapshot(NOW)[BTC] == original
        assert db.snapshot(filled)[BTC]["periods"]["1w"][0] == before
        result = db.snapshot(edited)[BTC]
        assert result["price"] == 125 and not result["gaps"]
        for period in ("1d", "1w"):
            last = result["periods"][period][-1]
            assert last["revision"] == 2 and last["close"] == 125
            assert datetime.fromisoformat(last["available_at"]) == edited
        result["periods"]["1d"][-1]["close"] = 0
        assert db.snapshot(edited)[BTC]["periods"]["1d"][-1]["close"] == 125
    finally:
        db.close()


def test_months_seeded_indicators_and_relative_changes(archive, monkeypatch):
    start = date(2026, 6, 1)
    dates = [start + i * DAY for i in range((NOW.date() - start).days + 1)]
    rows = [row(d, i + 1 + 100) for i, d in enumerate(d for d in dates if market.session(MU, d))]
    assert refresh(monkeypatch, archive, rows) == len(rows)
    assert refresh(monkeypatch, archive, [row(r[0]) for r in rows], NOW, SPY) == len(rows)
    quote = archive.snapshot(NOW)[MU]
    months = quote["periods"]["1mo"]
    assert len(months) == 6 and months[-1]["ends_at"].startswith("2026-11-30")
    assert quote["indicators"]["1mo"]["sma20"] is None
    last = rows[-1][4]
    metrics = quote["indicators"]["1d"]
    assert metrics["sma20"] == metrics["ema20"] == last - 9.5
    assert metrics["sma100"] == last - 49.5 and metrics["rsi14"] == 100
    assert metrics["macd"] == metrics["signal"] == 7 and metrics["histogram"] == 0
    assert metrics["volume_ratio"] == 1
    assert metrics["relative_spy_pct"] == pytest.approx(100 / (last - 1))
    assert metrics["relative_qqq_pct"] is None
    assert archive.snapshot(NOW)[SPY]["indicators"]["1d"]["rsi14"] is None


def test_fetch_never_blocks_reads_or_duplicates_poll(archive, monkeypatch):
    started, release = Event(), Event()

    def blocked(*args):
        started.set()
        assert release.wait(3)
        raise feed.FeedError("行情请求超时")

    assert refresh(monkeypatch, archive, [row(NOW.date())]) == 1
    after = NOW + timedelta(minutes=1)
    monkeypatch.setattr(market, "_now", lambda: after)
    monkeypatch.setattr(market, "_fetch", blocked)
    with ThreadPoolExecutor() as pool:
        job = pool.submit(archive.refresh, MU, after)
        assert started.wait(3)
        try:
            assert archive.snapshot(after)[MU]["price"] == 100
            assert archive.refresh(MU, after) == 0
        finally:
            release.set()
        assert job.result() == 0
    quote = archive.snapshot(after)[MU]
    assert quote["price"] == 100 and quote["status"] == "stale"
    assert "超时" in quote["reason"] and quote["checked_at"] != quote["as_of"]


def test_worker_isolation_and_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIVATE_KEY", "never-pass")
    monkeypatch.setenv("HTTPS_PROXY", "http://never:pass@example.invalid")

    def failed(args, **options):
        assert args[1] == "-IB" and args[-2] == MU
        assert Path(args[2]).name == "g1_feed.py"
        env = options["env"]
        assert "PRIVATE_KEY" not in env and "HTTPS_PROXY" not in env
        assert env["PYTHON_DOTENV_DISABLED"] == "1"
        assert env["HOME"] == options["cwd"] != str(Path.cwd())
        assert not list(Path(options["cwd"]).iterdir())
        assert options["stdin"] == subprocess.DEVNULL and options["timeout"] == 18
        raise subprocess.TimeoutExpired(args, 18)

    monkeypatch.setattr(subprocess, "run", failed)
    db = market.Market(tmp_path / "public.db")
    try:
        with pytest.raises(ValueError):
            db.refresh("NASDAQ:MU/../../bad", NOW)
        assert db.refresh(MU, NOW) == 0
        assert db.snapshot(datetime.now(UTC))[MU]["status"] == "error"
    finally:
        db.close()


def test_exchange_provider_filters_unconfirmed_and_requires_utc(monkeypatch):
    today = ["1797897600000", "10", "12", "9", "11", "2", "21", "21", "0"]
    yesterday = ["1797811200000", *today[1:-1], "1"]

    def response(client, url, **params):
        assert url == "https://openapi.okx.com/api/v5/market/history-candles"
        assert params == {"instId": "BTC-USDT", "bar": "1Dutc", "limit": "300"}
        return {"code": "0", "data": [today, yesterday]}

    monkeypatch.setattr(feed, "_get", response)
    assert feed._okx(None, BTC, date(2026, 12, 1)) == [["2026-12-21", 10, 12, 9, 11, 2]]
    yesterday[0] = "1797811200001"
    with pytest.raises(feed.FeedError):
        feed._okx(None, BTC, date(2026, 12, 1))


def test_nasdaq_identity_and_placeholder(monkeypatch):
    data = {
        "symbol": "MU",
        "totalRecords": 2,
        "tradesTable": {
            "rows": [
                {"date": "12/21/2026", "volume": "N/A"},
                {
                    "date": "12/18/2026",
                    "open": "$10",
                    "high": "$12",
                    "low": "$9",
                    "close": "$11.50",
                    "volume": "1,000",
                },
            ]
        },
    }

    def response(client, url, **params):
        assert url == "https://api.nasdaq.com/api/quote/MU/historical"
        assert params["assetclass"] == "stocks"
        return {"status": {"rCode": 200}, "data": data}

    monkeypatch.setattr(feed, "_get", response)
    assert feed._nasdaq(None, MU, date(2026, 12, 1)) == [["2026-12-18", 10, 12, 9, 11.5, 1000]]
    data["symbol"] = "AMD"
    with pytest.raises(feed.FeedError):
        feed._nasdaq(None, MU, date(2026, 12, 1))


def test_fixed_endpoints_reject_redirects_and_ignore_cookies():
    def redirect(request):
        assert "cookie" not in request.headers
        return httpx.Response(302, headers={"Location": "https://other.invalid/"})

    with httpx.Client(transport=httpx.MockTransport(redirect)) as client:
        client.cookies.set("user", "private")
        with pytest.raises(feed.FeedError, match="302"):
            feed._nasdaq(client, MU, NOW.date())
    with pytest.raises(feed.FeedError):
        feed.collect("NYSE:UNKNOWN", NOW.date())


def test_do_not_mutate_unrelated_store(tmp_path):
    existing = tmp_path / "private.db"
    existing.write_bytes(b"unrelated database")
    with pytest.raises((market.sqlite3.DatabaseError, ValueError)):
        market.Market(existing)
    assert existing.read_bytes() == b"unrelated database"
    alias = tmp_path / "alias.db"
    alias.symlink_to(existing)
    with pytest.raises(ValueError):
        market.Market(alias)


@pytest.mark.parametrize("omitted", ["2026-12-17", "2026-12-18"])
def test_partial_rebase_does_not_mix_old_and_new_prices(archive, monkeypatch, omitted):
    days = ["2026-12-17", "2026-12-18"]
    friday = NOW - 3 * DAY
    assert refresh(monkeypatch, archive, [row(d, 200) for d in days], friday) == 2
    partial = [row(d, 100) for d in days if d != omitted] + [row(NOW.date(), 110)]
    assert refresh(monkeypatch, archive, partial) == 0
    prior = archive.snapshot(NOW)[MU]
    assert prior["status"] == "stale" and "暂停合并" in prior["reason"]
    assert prior["price"] == prior["previous_close"] == 200
    assert all(b["revision"] == 1 for b in prior["periods"]["1d"])
    complete = [row(d, 100) for d in days] + [row(NOW.date(), 110)]
    fixed = NOW + timedelta(minutes=5)
    assert refresh(monkeypatch, archive, complete, fixed) == 3
    quote = archive.snapshot(fixed)[MU]
    assert quote["status"] == "ok" and quote["change_pct"] == pytest.approx(10)
    assert quote["previous_close"] == 100


def test_adjustment_at_overlap_boundary_requires_a_complete_recheck(archive, monkeypatch):
    day = date(2026, 9, 1)
    dates = []
    while day <= NOW.date():
        if market.session(MU, day):
            dates.append(day)
        day += DAY
    assert refresh(monkeypatch, archive, [row(d, 200) for d in dates]) == len(dates)
    start = NOW.date() - 45 * DAY
    incremental = [row(d, 100) for d in dates if d >= start]
    rebase = NOW + timedelta(minutes=15)
    assert refresh(monkeypatch, archive, incremental, rebase) == 0
    stale = archive.snapshot(rebase)[MU]
    assert stale["status"] == "stale" and stale["price"] == 200
    assert "核对完整区间" in stale["reason"]
    after = rebase + timedelta(minutes=30)
    assert refresh(monkeypatch, archive, [row(d, 100) for d in dates], after) == len(dates)
    current = archive.snapshot(after)[MU]
    assert current["status"] == "ok" and current["price"] == 100
    assert all(bar["revision"] == 2 for bar in current["periods"]["1d"])
    assert archive.snapshot(NOW)[MU]["price"] == 200


def test_new_scan_does_not_splice_out_of_window_prices(archive, monkeypatch):
    end = datetime(2026, 11, 30, 22, tzinfo=UTC)
    old = [row("2017-11-30", 200), row("2017-12-01", 200), row("2026-11-30", 200)]
    assert refresh(monkeypatch, archive, old, end) == 3
    new = [row("2017-12-01"), row("2026-11-30"), row("2026-12-01")]
    assert refresh(monkeypatch, archive, new, end + DAY) == 3
    latest = archive.snapshot(end + DAY)[MU]
    assert len(latest["periods"]["1d"]) == 3
    assert all(bar["close"] == 100 for bar in latest["periods"]["1d"])
    assert archive.snapshot(end)[MU]["periods"]["1d"][0]["opened_at"].startswith("2017-11-30")
