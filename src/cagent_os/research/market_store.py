"""Small append-only OHLCV archive for the isolated synthetic workbench.

Each stream has one provider, session, unit and adjustment basis. Neither the
TradingView widget nor the personal research store supplies data to this file.
"""

from __future__ import annotations

import math
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Self
from zoneinfo import ZoneInfo

TIMEFRAMES = MappingProxyType({"NASDAQ:MU": "1d", "COINBASE:BTCUSD": "1w"})
_NY = ZoneInfo("America/New_York")
# Closures in the bounded sample calendar. No production exchange calendar.
_CLOSED = {date(2024, 2, 19), date(2024, 3, 29)}
_TIMES = ("opened_at", "ends_at", "published_at", "received_at", "available_at")
_APPLICATION = 0x434D4B54  # CMKT
_VERSION = 1
_SCHEMA = """
CREATE TABLE bars (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    opened_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    published_at TEXT NOT NULL, received_at TEXT NOT NULL, available_at TEXT NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
    closed INTEGER NOT NULL CHECK (closed IN (0,1)), revision INTEGER NOT NULL CHECK (revision > 0),
    source TEXT NOT NULL, adjustment TEXT NOT NULL,
    PRIMARY KEY(symbol, timeframe, ends_at, revision)
) WITHOUT ROWID
"""


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    timeframe: str
    opened_at: datetime
    ends_at: datetime
    published_at: datetime
    received_at: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    closed: bool
    revision: int
    source: str = "synthetic-v1"
    adjustment: str = "raw"

    @property
    def currency(self) -> str:
        return "USD"

    @property
    def volume_unit(self) -> str:
        return "shares" if self.symbol == "NASDAQ:MU" else "BTC"

    @property
    def timezone(self) -> str:
        return _NY.key if self.symbol == "NASDAQ:MU" else "UTC"


def utc(instant: datetime) -> datetime:
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("行情时点必须带时区")
    try:
        return instant.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("行情时点超出范围") from exc


def session_window(symbol: str, end_date: date) -> tuple[datetime, datetime] | None:
    """UTC half-open regular session, indexed by the date of the close."""
    if symbol == "NASDAQ:MU":
        if end_date.weekday() >= 5 or end_date in _CLOSED:
            return None
        return (
            datetime.combine(end_date, time(9, 30), _NY).astimezone(UTC),
            datetime.combine(end_date, time(16), _NY).astimezone(UTC),
        )
    if symbol == "COINBASE:BTCUSD" and end_date.weekday() == 0:
        end = datetime.combine(end_date, time.min, UTC)
        return end - timedelta(weeks=1), end
    return None


def validate_bar(bar: Bar) -> None:
    if (
        not isinstance(bar, Bar)
        or bar.symbol not in TIMEFRAMES
        or TIMEFRAMES[bar.symbol] != bar.timeframe
    ):
        raise ValueError("标的、交易场所或周期不匹配")
    if bar.source != "synthetic-v1" or bar.adjustment != "raw":
        raise ValueError("仅支持独立模拟源和未复权价格")
    if (
        type(bar.closed) is not bool
        or type(bar.revision) is not int
        or not 0 < bar.revision < 2**63
    ):
        raise ValueError("收盘状态或修订号无效")
    start, end, published, received, available = (utc(getattr(bar, key)) for key in _TIMES)
    if (start, end) != session_window(bar.symbol, end.date()):
        raise ValueError("行情周期与交易时段不符")
    if not start <= published <= received <= available or bar.closed != (published >= end):
        raise ValueError("行情发布、接收、可用时点或收盘状态无效")
    for value in (bar.open, bar.high, bar.low, bar.close, bar.volume):
        if type(value) is int and abs(value) <= 2**53:
            continue
        if type(value) is not float or not math.isfinite(value):
            raise ValueError("行情值必须是可表示的有限数")
    if not (
        0 < bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high and bar.volume >= 0
    ):
        raise ValueError("行情价格范围或成交量无效")


def _stamp(value: datetime) -> str:
    # Normalize offset and width before lexicographic SQLite comparisons.
    return utc(value).isoformat(timespec="microseconds")


def _read(row: sqlite3.Row) -> Bar:
    fields = dict(row)
    for name in _TIMES:
        fields[name] = datetime.fromisoformat(fields[name])
    fields["closed"] = bool(fields["closed"])
    bar = Bar(**fields)
    validate_bar(bar)
    return bar


class MarketStore:
    """Share only synthetic bars between requests. No account or personal data."""

    def __init__(self, path: Path):
        path = Path(path)
        self._lock = RLock()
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
                    self._db.execute("BEGIN IMMEDIATE")
                    self._db.execute(_SCHEMA)
                    self._db.execute(f"PRAGMA application_id={_APPLICATION}")
                    self._db.execute(f"PRAGMA user_version={_VERSION}")
            elif (
                self._db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION
                or self._db.execute("PRAGMA user_version").fetchone()[0] != _VERSION
            ):
                raise ValueError("行情库标识或版本不匹配")
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def ingest(self, bars: list[Bar]) -> int:
        """Commit the whole ordered batch or none of it. Exact retries are safe."""
        inserted = 0
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            for bar in bars:
                validate_bar(bar)
                times = tuple(_stamp(getattr(bar, key)) for key in _TIMES)
                key = (bar.symbol, bar.timeframe, times[1])
                previous = self._db.execute(
                    "SELECT * FROM bars WHERE symbol=? AND timeframe=? AND ends_at=? "
                    "ORDER BY revision DESC LIMIT 1",
                    key,
                ).fetchone()
                if previous and bar.revision <= previous["revision"]:
                    old = self._db.execute(
                        "SELECT * FROM bars WHERE symbol=? AND timeframe=? AND ends_at=? AND revision=?",
                        (*key, bar.revision),
                    ).fetchone()
                    if old and _read(old) == bar:
                        continue
                    raise ValueError("重复修订内容冲突或修订号倒退")
                if previous and (
                    times[2] < previous["published_at"]
                    or times[3] < previous["received_at"]
                    or times[4] <= previous["available_at"]
                    or (previous["closed"] and not bar.closed)
                ):
                    raise ValueError("行情修订时间或收盘状态倒退")
                self._db.execute(
                    "INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        bar.symbol,
                        bar.timeframe,
                        *times,
                        bar.open,
                        bar.high,
                        bar.low,
                        bar.close,
                        bar.volume,
                        bar.closed,
                        bar.revision,
                        bar.source,
                        bar.adjustment,
                    ),
                )
                inserted += 1
        return inserted

    def history(self, symbol: str, timeframe: str, as_of: datetime) -> list[Bar]:
        """Newest visible edition per period, including marked provisional bars."""
        if symbol not in TIMEFRAMES or TIMEFRAMES[symbol] != timeframe:
            raise ValueError("标的、交易场所或周期不匹配")
        # Enforced publication <= receipt <= availability. Apply cutoff BEFORE
        # selecting revisions so a correction cannot obscure an older snapshot.
        with self._lock:
            rows = self._db.execute(
                """
                SELECT b.* FROM bars b JOIN (
                    SELECT symbol, timeframe, ends_at, MAX(revision) AS revision
                    FROM bars WHERE symbol=? AND timeframe=? AND available_at<=?
                    GROUP BY symbol, timeframe, ends_at
                ) AS visible USING (symbol, timeframe, ends_at, revision)
                ORDER BY b.ends_at
                """,
                (symbol, timeframe, _stamp(as_of)),
            )
            return [_read(row) for row in rows]
