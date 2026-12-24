"""Optional, independent OKX spot hour archive. Never used for daily plan checks."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from threading import Lock

import httpx

if __name__ == "__main__":
    # The isolated script needs only the sibling public client, not the app.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import g1_feed as feed
else:
    from . import g1_feed as feed
    from .g1_market import _SCHEMA, _metrics, _stamp, metadata, utc

SYMBOLS = ("OKX:BTC-USDT", "OKX:ETH-USDT")
_SOURCE = "OKX · 现货 1H"
_APP = 0x47314852
_HOUR = timedelta(hours=1)
_LIMIT = 180


def _main(symbol: str) -> int:
    if symbol not in SYMBOLS:
        return 1
    try:
        with httpx.Client(
            trust_env=False,
            proxy=feed._local_proxy(),
            follow_redirects=False,
            timeout=6,
            headers={"User-Agent": "CagentOS/1.0 (local public research client)"},
        ) as client:
            payload = feed._get(client, feed._OKX, instId=symbol[4:], bar="1H", limit=str(_LIMIT))
        if payload["code"] != "0":
            return 1
        print(json.dumps(payload["data"]))
        return 0
    except (httpx.HTTPError, feed.FeedError, ValueError, KeyError, TypeError, RecursionError):
        return 1


def _fetch(symbol):
    worker = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="g1-hour-") as folder:
        try:
            response = subprocess.run(
                [sys.executable, "-IB", str(worker), symbol],
                env={
                    "HOME": folder,
                    "TMPDIR": folder,
                    "PATH": os.defpath,
                    "PYTHON_DOTENV_DISABLED": "1",
                },
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise feed.FeedError("OKX 小时线检查超时") from None
    if response.returncode:
        raise feed.FeedError("OKX 小时线请求未成功")
    return json.loads(response.stdout)


def _now():
    return datetime.now(UTC)


def _confirmed(rows, now):
    if not isinstance(rows, list) or not 0 < len(rows) <= _LIMIT:
        raise feed.FeedError("OKX 小时线数量异常")
    bars = []
    previous = None
    for row in reversed(rows):
        stamp, opening, high, low, close, volume, _, _, confirm = row
        if not re.fullmatch("[0-9]{13}", stamp) or int(stamp) % 3600000:
            raise feed.FeedError("OKX 小时线未按 UTC 整点对齐")
        start = datetime.fromtimestamp(int(stamp) // 1000, UTC)
        end = start + _HOUR
        if (previous and start < previous) or start > now or confirm not in ("0", "1"):
            raise feed.FeedError("OKX 小时线时间或收盘状态异常")
        previous = end
        if confirm != "1" or end > now:
            continue
        o, h, low, c, v = (feed._num(i) for i in (opening, high, low, close, volume))
        if not (0 < low <= o <= h <= 2**53 and low <= c <= h and 0 <= v <= 2**53):
            raise feed.FeedError("OKX 小时线量价异常")
        bars.append((start.isoformat(), end.isoformat(), o, h, low, c, v))
    if not bars:
        raise feed.FeedError("OKX 尚无已确认收盘的小时线")
    return bars


class Hourly:
    """Append only changed hours. The SQLite identity is distinct from daily data."""

    def __init__(self, path: Path):
        path = Path(path)
        if not path.is_absolute() or path.is_symlink():
            raise ValueError("请指定独立的小时线库绝对路径")
        self._lock = Lock()
        self._refreshing = {s: Lock() for s in SYMBOLS}
        self._closed = False
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            new = True
        except FileExistsError:
            if not path.is_file():
                raise ValueError("无效的小时线库路径")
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
                raise ValueError("小时线库标识或版本不匹配")
        except BaseException:
            self._db.close()
            raise

    def close(self):
        with self._lock:
            self._closed = True
            self._db.close()

    def refresh(self, symbol: str, now: datetime) -> int:
        if symbol not in SYMBOLS:
            raise ValueError("仅支持 OKX 的 BTC 和 ETH 对 USDT 现货小时线")
        now = utc(now)
        if self._closed or not self._refreshing[symbol].acquire(blocking=False):
            return 0
        try:
            bars, error = [], None
            try:
                rows = _fetch(symbol)
                bars = _confirmed(rows, min(now, _now()))
            except feed.FeedError as exc:
                error = str(exc)
            except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                error = "OKX 小时线响应未通过核对"
            with self._lock:
                if self._closed:
                    return 0
                return self._record(symbol, _stamp(_now()), bars, error)
        finally:
            self._refreshing[symbol].release()

    def _record(self, symbol, at, bars, error):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            last = self._db.execute(
                "SELECT MAX(checked_at) FROM checks WHERE symbol=?", (symbol,)
            ).fetchone()[0]
            if last and last >= at:
                return 0
            changes = []
            if bars:
                existing = {
                    r[0]: tuple(r[1:])
                    for r in self._db.execute(
                        "SELECT ends_at,open,high,low,close,volume,revision FROM bars "
                        "WHERE symbol=? AND ends_at>=? ORDER BY ends_at,revision",
                        (symbol, bars[0][1]),
                    )
                }
                if existing.keys() - {b[1] for b in bars}:
                    error = "OKX 小时线回退或缺少既有时段"
                else:
                    for bar in bars:
                        opened, end = bar[:2]
                        prior = existing.get(end)
                        if prior and prior[:-1] == bar[2:]:
                            continue
                        revision = prior[-1] + 1 if prior else 1
                        changes.append(
                            (symbol, _SOURCE, "USDT", opened, end, at, *bar[2:], revision)
                        )
            self._db.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", changes)
            self._db.execute("INSERT INTO checks VALUES(?,?,?,1)", (symbol, at, error))
        return len(changes)

    def _quote(self, symbol, now):
        cutoff = _stamp(now)
        check = self._db.execute(
            "SELECT checked_at,error FROM checks WHERE symbol=? AND checked_at<=? "
            "ORDER BY checked_at DESC LIMIT 1",
            (symbol, cutoff),
        ).fetchone()
        checked, error = check or (None, None)
        visible = self._db.execute(
            """SELECT opened_at,ends_at,available_at,open,high,low,close,volume,revision
               FROM bars JOIN (
                  SELECT symbol,ends_at,MAX(revision) AS revision FROM bars
                  WHERE symbol=? AND available_at<=?
                  GROUP BY symbol,ends_at ORDER BY ends_at DESC LIMIT ?
               ) USING(symbol,ends_at,revision)
               ORDER BY ends_at""",
            (symbol, cutoff, _LIMIT),
        )
        bars = [dict(row, closed=True) for row in visible]
        # For a longer interruption only the last missing close is needed
        # to re-seed the same indicator functions on a contiguous suffix.
        gaps = [b["opened_at"] for a, b in pairwise(bars) if a["ends_at"] != b["opened_at"]]
        metrics = _metrics(bars, gaps)
        end = bars[-1]["ends_at"] if bars else None
        if not bars:
            status, reason = ("error", error) if error else ("pending", "等待首次小时线检查")
        elif error or datetime.fromisoformat(end) != now.replace(minute=0, second=0, microsecond=0):
            status, reason = "stale", error or "最近一小时收盘尚未确认"
        else:
            status, reason = "ok", "小时线存在缺口，指标只用连续样本" if gaps else ""
        return {
            **metadata(symbol),
            "period": "1h",
            "source": _SOURCE,
            "as_of": end,
            "checked_at": checked,
            "status": status,
            "reason": reason,
            "bars": bars,
            "indicators": metrics,
            "price": metrics["close"],
            "previous_close": bars[-2]["close"] if metrics["sample_count"] >= 2 else None,
            "change_pct": metrics["change_pct"],
        }

    def snapshot(self, now: datetime) -> dict:
        now = utc(now)
        with self._lock:
            return {s: self._quote(s, now) for s in SYMBOLS}


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1]) if len(sys.argv) == 2 else 1)
