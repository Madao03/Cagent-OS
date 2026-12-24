"""Local public daily history, completed weekly/monthly bars and point-in-time reads."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, localcontext
from functools import lru_cache
from itertools import groupby
from math import fsum, isfinite
from pathlib import Path
from threading import Lock, RLock
from typing import NamedTuple
from zoneinfo import ZoneInfo

from .g1_feed import SYMBOLS, FeedError
from .market_indicators import _indicators
from .market_store import utc

_NY = ZoneInfo("America/New_York")
_DAY = timedelta(days=1)

# US cash equities, Nasdaq / NYSE regular sessions. Dates MMDD in New York.
# https://www.nyse.com/trade/hours-calendars . Includes exceptional closures
# (Nasdaq ETA2018-98, ETA2024-87). Fail closed outside the reviewed calendar.
_HOLIDAYS = {
    2017: "0102 0116 0220 0414 0529 0704 0904 1123 1225",
    2018: "0101 0115 0219 0330 0528 0704 0903 1122 1205 1225",
    2019: "0101 0121 0218 0419 0527 0704 0902 1128 1225",
    2020: "0101 0120 0217 0410 0525 0703 0907 1126 1225",
    2021: "0101 0118 0215 0402 0531 0705 0906 1125 1224",
    2022: "0117 0221 0415 0530 0620 0704 0905 1124 1226",
    2023: "0102 0116 0220 0407 0529 0619 0704 0904 1123 1225",
    2024: "0101 0115 0219 0329 0527 0619 0704 0902 1128 1225",
    2025: "0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225",
    2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
    2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224",
    2028: "0117 0221 0414 0529 0619 0704 0904 1123 1225",
}


@lru_cache(maxsize=10000)
def _session(crypto: bool, day: date) -> tuple[datetime, datetime] | None:
    if crypto:
        start = datetime.combine(day, time.min, UTC)
        return start, start + _DAY
    if day.year not in _HOLIDAYS:
        raise ValueError("超出已核对的美股交易日历")
    md = f"{day.month:02d}{day.day:02d}"
    if day.weekday() >= 5 or md in _HOLIDAYS[day.year]:
        return None
    friday_after_thanksgiving = day.month == 11 and day.weekday() == 4 and 23 <= day.day <= 29
    early = friday_after_thanksgiving or md in {"0703", "1224"}
    return (
        datetime.combine(day, time(9, 30), _NY).astimezone(UTC),
        datetime.combine(day, time(13 if early else 16), _NY).astimezone(UTC),
    )


def session(symbol: str, day: date) -> tuple[datetime, datetime] | None:
    """UTC boundaries for the local opening date, None for non-trading days."""
    if symbol not in SYMBOLS:
        raise ValueError("不支持的行情工具")
    return _session(symbol.startswith("OKX:"), day)


def last_closed(symbol: str, now: datetime) -> datetime:
    """Last scheduled daily close, regardless of the source's publication lag."""
    now = utc(now)
    day = now.date()
    while True:
        window = session(symbol, day)
        if window and window[1] <= now:
            return window[1]
        day -= _DAY


def bounds(symbol: str, period: str, day: date) -> tuple[datetime, datetime]:
    """First scheduled open and last close for a daily, ISO week or calendar month."""
    if period == "1d":
        if window := session(symbol, day):
            return window
        raise ValueError("非交易日")
    if period == "1w":
        first = day - day.weekday() * _DAY
        last = first + 6 * _DAY
    elif period == "1mo":
        first = day.replace(day=1)
        last = (first + 31 * _DAY).replace(day=1) - _DAY
    else:
        raise ValueError("不支持的行情周期")
    while (opening := session(symbol, first)) is None:
        first += _DAY
    while (closing := session(symbol, last)) is None:
        last -= _DAY
    return opening[0], closing[1]


# Weekly and monthly editions are pure functions of the visible daily revisions.
# Storing only dailies prevents concurrent fetches from publishing mixed periods.
_APP = 0x47314D4B
_PERIODS = ("1d", "1w", "1mo")
_BENCHMARKS = ("NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:SOXX")
_SCHEMA = """
CREATE TABLE bars (
    symbol TEXT NOT NULL, source TEXT NOT NULL, currency TEXT NOT NULL,
    opened_at TEXT NOT NULL, ends_at TEXT NOT NULL, available_at TEXT NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    volume REAL NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY (symbol, ends_at, revision)
) WITHOUT ROWID;
CREATE TABLE checks (
    symbol TEXT NOT NULL, checked_at TEXT NOT NULL, error TEXT, full_scan INTEGER NOT NULL,
    PRIMARY KEY (symbol, checked_at)
) WITHOUT ROWID;
"""


def metadata(symbol: str) -> dict:
    if symbol not in SYMBOLS:
        raise ValueError("不支持的行情工具")
    crypto = symbol.startswith("OKX:")
    return {
        "instrument": symbol,
        "source": "OKX · 现货 1Dutc" if crypto else "Nasdaq · Historical",
        "currency": "USDT" if crypto else "USD",
        "timezone": "UTC" if crypto else _NY.key,
        "adjustment": "现货原价" if crypto else "Nasdaq 历史价，沿用源端拆股口径",
        "volume_unit": symbol[4:7] if crypto else "shares",
    }


def _stamp(at):
    return utc(at).isoformat(timespec="microseconds")


def _now():
    return datetime.now(UTC)


def _floor(at):
    return max(date(2017, 1, 1), date(at.year - 9, at.month, 1))


def _fetch(symbol, start):
    """Run only the standalone reader, outside the checkout and user home."""
    worker = Path(__file__).resolve().with_name("g1_feed.py")
    try:
        with tempfile.TemporaryDirectory(prefix="g1-feed-") as folder:
            response = subprocess.run(
                [sys.executable, "-IB", str(worker), symbol, start.isoformat()],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=folder,
                env={
                    "PATH": os.defpath,
                    "HOME": folder,
                    "TMPDIR": folder,
                    "PYTHON_DOTENV_DISABLED": "1",
                },
                timeout=18,
                check=False,
            )
        result = json.loads(response.stdout)
        if response.returncode:
            raise FeedError(result["error"])
        return result["rows"]
    except subprocess.TimeoutExpired:
        raise FeedError("行情请求超时") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise FeedError("行情进程未能正常返回") from None


def _validated(symbol, start, now, rows):
    """Reject malformed batches atomically. Never pass an in-progress day."""
    crypto = symbol.startswith("OKX:")
    previous = None
    bars = []
    if not isinstance(rows, list) or not 0 < len(rows) <= 3600:
        raise FeedError("行情源未返回有效日线")
    for row in rows:
        stamp, *values = row
        day = date.fromisoformat(stamp)
        if day < start or day > now.date() or (previous and day <= previous):
            raise FeedError("日线日期越界、重复或乱序")
        previous = day
        opening, end = bounds(symbol, "1d", day)
        # Nasdaq historical rows have no explicit final flag. Use completed
        # regular sessions only, with a publication buffer for delayed prices.
        if end > now or (not crypto and end + timedelta(minutes=30) > now):
            continue
        if any(type(v) not in (int, float) or not isfinite(v) or abs(v) > 2**53 for v in values):
            raise FeedError("日线数值无效")
        o, h, low, close, volume = values
        if not (0 < low <= o <= h and low <= close <= h and volume >= 0):
            raise FeedError("日线价格范围或成交量异常")
        bars.append((opening.isoformat(), end.isoformat(), *values))
    if not bars:
        raise FeedError("尚无可核对的已收盘日线")
    return bars


def _gaps(symbol, rows):
    gaps = []
    if rows:
        day = date.fromisoformat(rows[0]["opened_at"][:10])
        last = date.fromisoformat(rows[-1]["opened_at"][:10])
        actual = {row["ends_at"] for row in rows}
        while day <= last:
            window = session(symbol, day)
            if window and (end := window[1].isoformat()) not in actual:
                gaps.append(end)
            day += _DAY
    return gaps


def _aggregate(symbol, period, rows, gaps):
    def key(row):
        day = date.fromisoformat(row["opened_at"][:10])
        return day.isocalendar()[:2] if period == "1w" else (day.year, day.month)

    bars = []
    for _, group in groupby(rows, key=key):
        parts = list(group)
        first, last = parts[0], parts[-1]
        start, end = bounds(symbol, period, date.fromisoformat(first["opened_at"][:10]))
        if first["opened_at"] != start.isoformat() or last["ends_at"] != end.isoformat():
            continue
        if any(first["opened_at"] < gap <= last["ends_at"] for gap in gaps):
            continue
        bars.append(
            {
                "opened_at": first["opened_at"],
                "ends_at": last["ends_at"],
                "available_at": max(b["available_at"] for b in parts),
                "open": first["open"],
                "high": max(b["high"] for b in parts),
                "low": min(b["low"] for b in parts),
                "close": last["close"],
                "volume": fsum(b["volume"] for b in parts),
                "closed": True,
                "revision": 1 + sum(b["revision"] - 1 for b in parts),
            }
        )
    return bars


class _Observation(NamedTuple):
    close: float
    volume: float


def _metrics(rows, gaps):
    # Reuse the replay's seeded EMA, Wilder RSI and MACD on the contiguous
    # suffix only. No synthetic Bar or manufactured publication timestamp.
    sample = [b for b in rows if not gaps or b["opened_at"] >= gaps[-1]]
    if sample:
        with localcontext(Context(prec=50)):
            raw = _indicators([_Observation(b["close"], b["volume"]) for b in sample])
        values = {key: float(val) if val is not None else None for key, val in raw.items()}
    else:
        values = dict.fromkeys(
            ("close", "volume", "sma20", "ema20", "rsi14", "macd", "signal", "histogram")
        )
    count = len(sample)
    values["sample_count"] = count
    values["sma100"] = fsum(b["close"] for b in sample[-100:]) / 100 if count >= 100 else None
    baseline = fsum(b["volume"] for b in sample[-21:-1]) / 20 if count >= 21 else None
    values["volume_ratio"] = sample[-1]["volume"] / baseline if baseline else None
    values["change_pct"] = (
        100 * (sample[-1]["close"] / sample[-2]["close"] - 1) if count >= 2 else None
    )
    return values


def _history(symbol, rows):
    days = [dict(row, closed=True) for row in rows]
    gaps = _gaps(symbol, days)
    periods = {"1d": days}
    for period in ("1w", "1mo"):
        periods[period] = _aggregate(symbol, period, days, gaps)
    indicators = {key: _metrics(bars, gaps) for key, bars in periods.items()}
    return {
        **metadata(symbol),
        "gaps": gaps,
        "periods": periods,
        "indicators": indicators,
        "as_of": days[-1]["ends_at"] if days else None,
        "price": days[-1]["close"] if days else None,
        "previous_close": days[-2]["close"] if indicators["1d"]["sample_count"] >= 2 else None,
        "change_pct": indicators["1d"]["change_pct"],
    }


def _relative(quotes):
    # Percentage-point differences require exactly matched closes, periods
    # and currency. In particular, never treat USDT as USD.
    for quote in quotes.values():
        for period in _PERIODS:
            values = quote["indicators"][period]
            for symbol in _BENCHMARKS:
                name = f"relative_{symbol.split(':')[1].lower()}_pct"
                values[name] = None
                ref = quotes[symbol]
                if (
                    quote["status"] != "ok"
                    or ref["status"] != "ok"
                    or quote["currency"] != ref["currency"]
                ):
                    continue
                benchmark = ref["indicators"][period]["change_pct"]
                if benchmark is None or values["change_pct"] is None:
                    continue
                own = quote["periods"][period][-2:]
                other = ref["periods"][period][-2:]
                if [b["ends_at"] for b in own] == [b["ends_at"] for b in other]:
                    values[name] = values["change_pct"] - benchmark


class Market:
    """Shared public archive. Network waits never hold the database/read lock."""

    def __init__(self, path: Path):
        path = Path(path)
        if not path.is_absolute():
            raise ValueError("行情库须使用独立绝对路径")
        self._lock = RLock()
        self._refreshing = {symbol: Lock() for symbol in SYMBOLS}
        self._closed = False
        self._cache = {}
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            new = True
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise ValueError("无效的行情库路径")
            new = False
        self._db = sqlite3.connect(
            path.resolve().as_uri() + "?mode=rw", uri=True, check_same_thread=False
        )
        self._db.row_factory = sqlite3.Row
        try:
            if new:
                with self._db:
                    self._db.executescript("BEGIN IMMEDIATE;" + _SCHEMA)
                    self._db.execute(f"PRAGMA application_id={_APP}")
                    self._db.execute("PRAGMA user_version=1")
            elif (
                self._db.execute("PRAGMA application_id").fetchone()[0] != _APP
                or self._db.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise ValueError("行情库标识或版本不匹配")
        except BaseException:
            self._db.close()
            raise

    def close(self):
        with self._lock:
            self._closed = True
            self._db.close()

    def _window(self, symbol, now):
        # Start with nine years for MA100 monthly where available. Recheck
        # overlap on each poll, and the whole window weekly for older revisions.
        first = _floor(now)
        full = self._db.execute(
            "SELECT MAX(checked_at) FROM checks WHERE symbol=? AND full_scan AND error IS NULL",
            (symbol,),
        ).fetchone()[0]
        if not full or now - datetime.fromisoformat(full) >= 7 * _DAY:
            return first, True
        last = self._db.execute(
            "SELECT MAX(ends_at) FROM bars WHERE symbol=?", (symbol,)
        ).fetchone()[0]
        if not last:
            return first, True
        last = datetime.fromisoformat(last)
        # Re-read the whole Nasdaq series at a new close; an equity split
        # can re-base every historical price in one publication.
        if not symbol.startswith("OKX:"):
            previous_error = self._db.execute(
                "SELECT error FROM checks WHERE symbol=? ORDER BY checked_at DESC LIMIT 1",
                (symbol,),
            ).fetchone()[0]
            if previous_error or now.year not in _HOLIDAYS or last < last_closed(symbol, now):
                return first, True
        return max(first, last.date() - 45 * _DAY), False

    def refresh(self, symbol: str, now: datetime) -> int:
        """Append changed daily editions. An unsuccessful check retains prior data."""
        if symbol not in SYMBOLS:
            raise ValueError("不支持的行情工具")
        now = utc(now)
        if not self._refreshing[symbol].acquire(blocking=False):
            return 0
        try:
            with self._lock:
                if self._closed:
                    return 0
                start, full = self._window(symbol, now)
            error = None
            bars = []
            try:
                rows = _fetch(symbol, start)
                bars = _validated(symbol, start, min(now, _now()), rows)
            except FeedError as exc:
                error = str(exc)
            except (ValueError, TypeError, KeyError, OverflowError):
                error = "日线格式或交易日历异常"
            # Receipt is a local observation. Never backdate downloaded
            # history to its market close or even the beginning of the poll.
            at = _stamp(_now())
            with self._lock:
                if self._closed:
                    return 0
                return self._record(symbol, at, bars, error, full, start)
        finally:
            self._refreshing[symbol].release()

    def _record(self, symbol, at, bars, error, full, start):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            checked = self._db.execute(
                "SELECT MAX(checked_at) FROM checks WHERE symbol=?", (symbol,)
            ).fetchone()[0]
            if checked and checked >= at:
                return 0
            meta = metadata(symbol)
            changes = []
            if bars:
                previous = {
                    row[0]: tuple(row[1:])
                    for row in self._db.execute(
                        "SELECT ends_at,open,high,low,close,volume,revision FROM bars "
                        "WHERE symbol=? AND ends_at>=? AND opened_at>=? ORDER BY ends_at,revision",
                        (symbol, start.isoformat(), start.isoformat()),
                    )
                }
                if previous and max(previous) > bars[-1][1]:
                    error = "行情源最新收盘时间倒退"
                elif previous.keys() - {bar[1] for bar in bars}:
                    # A previously known close disappeared from the requested
                    # overlap. Never bridge a potential stock-split rebase with
                    # the old price, even when the new close itself is valid.
                    error = "行情源缺少既有交易日，暂停合并以免混用修订前后价格"
                elif (
                    not full
                    and not symbol.startswith("OKX:")
                    and bars[0][1] in previous
                    and previous[bars[0][1]][:4] != bars[0][2:6]
                    and self._db.execute(
                        "SELECT 1 FROM bars WHERE symbol=? AND ends_at<? LIMIT 1",
                        (symbol, bars[0][1]),
                    ).fetchone()
                ):
                    # Revisions reach the first day of an incremental fetch.
                    # Require a complete refresh before accepting a new basis.
                    error = "增量起点的历史价格已修订，下次更新将核对完整区间"
                else:
                    for opened, end, *values in bars:
                        old = previous.get(end)
                        if old and old[:-1] == tuple(values):
                            continue
                        revision = old[-1] + 1 if old else 1
                        changes.append(
                            (
                                symbol,
                                meta["source"],
                                meta["currency"],
                                opened,
                                end,
                                at,
                                *values,
                                revision,
                            )
                        )
            self._db.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", changes)
            self._db.execute("INSERT INTO checks VALUES(?,?,?,?)", (symbol, at, error, full))
        return len(changes)

    def _last_check(self, symbol, now):
        check = self._db.execute(
            "SELECT checked_at,error FROM checks WHERE symbol=? AND checked_at<=? "
            "ORDER BY checked_at DESC LIMIT 1",
            (symbol, _stamp(now)),
        ).fetchone()
        return check or (None, None)

    def _daily_rows(self, symbol, now, at, count=-1):
        # Never splice prices older than the last complete Nasdaq request
        # onto the newly adjusted series. Older point-in-time reads remain
        # reproducible from the append-only archive.
        first = date.min
        if at and not symbol.startswith("OKX:"):
            scan = self._db.execute(
                "SELECT MAX(checked_at) FROM checks "
                "WHERE symbol=? AND checked_at<=? AND full_scan AND error IS NULL",
                (symbol, at),
            ).fetchone()[0]
            if scan:
                first = _floor(datetime.fromisoformat(scan))
        return self._db.execute(
            """SELECT opened_at,ends_at,available_at,open,high,low,close,volume,revision
               FROM bars JOIN (
                   SELECT symbol,ends_at,MAX(revision) AS revision FROM bars
                   WHERE symbol=? AND available_at<=? AND opened_at>=?
                   GROUP BY symbol,ends_at ORDER BY ends_at DESC LIMIT ?
               ) USING (symbol,ends_at,revision)
               ORDER BY ends_at""",
            (symbol, _stamp(now), first.isoformat(), count),
        )

    def daily_slice(self, now: datetime, symbols, count: int) -> dict:
        """Point-in-time daily bars only, avoiding multi-period indicators in a replay."""
        now = utc(now)
        if type(count) is not int or not 1 <= count <= 3600:
            raise ValueError("日线窗口超出范围")
        result = {}
        with self._lock:
            for symbol in symbols:
                if symbol not in SYMBOLS:
                    # The host reader only ingests a fixed public catalogue.
                    # An extra pool member must not invalidate supported peers.
                    result[symbol] = {"instrument": symbol, "status": "unsupported"}
                    continue
                meta = metadata(symbol)
                at, error = self._last_check(symbol, now)
                rows = self._daily_rows(symbol, now, at, count)
                bars = [dict(row, closed=True) for row in rows]
                end = bars[-1]["ends_at"] if bars else None
                if not end:
                    status = "error" if error else "pending"
                elif error or datetime.fromisoformat(end) < last_closed(symbol, now):
                    status = "stale"
                else:
                    status = "ok"
                result[symbol] = {
                    **meta,
                    "checked_at": at,
                    "as_of": end,
                    "status": status,
                    "periods": {"1d": bars},
                }
        return result

    def _quote(self, symbol, now):
        at, error = self._last_check(symbol, now)
        if symbol not in self._cache or self._cache[symbol][0] != at:
            self._cache[symbol] = at, _history(symbol, self._daily_rows(symbol, now, at))
        data = self._cache[symbol][1]
        if not data["as_of"]:
            status = "error" if error else "pending"
            reason = error or "等待首次行情更新"
        else:
            status, reason = "ok", ""
            try:
                if error or datetime.fromisoformat(data["as_of"]) < last_closed(symbol, now):
                    status, reason = "stale", error or "最近应收盘的行情尚未确认"
            except ValueError:
                status, reason = "stale", "需核对美股交易日历"
            if data["gaps"]:
                gaps = data["gaps"]
                reason = (reason + "。" if reason else "") + (
                    f"历史缺少 {len(gaps)} 个交易日，最近为 {gaps[-1][:10]}。指标只用连续样本"
                )
        return {
            **data,
            "status": status,
            "reason": reason,
            "checked_at": at,
            "gaps": data["gaps"].copy(),
            "periods": {k: [b.copy() for b in v] for k, v in data["periods"].items()},
            "indicators": {k: v.copy() for k, v in data["indicators"].items()},
        }

    def snapshot(self, now: datetime) -> dict:
        """Latest editions actually available at the supplied aware cutoff."""
        now = utc(now)
        with self._lock:
            quotes = {symbol: self._quote(symbol, now) for symbol in SYMBOLS}
        _relative(quotes)
        return quotes
