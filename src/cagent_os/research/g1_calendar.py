"""Reviewed public dates plus optional, isolated checks of Nasdaq estimates."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

from .contracts import fingerprint
from .g1_calendar_feed import TICKERS

_CHECKED = "2026-12-22T13:33:55+00:00"
_FED = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm"
_ASML = "https://investor.asml.com/events/event-details/"

# Also checked against https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
# Use the second day of each two-day meeting. The revised calendar explicitly
# excludes the October strategy meeting from policy decisions.
_FOMC = (
    ("2027-01-27", "政策决议"),
    ("2027-03-17", "政策决议"),
    ("2027-04-28", "政策决议"),
    ("2027-06-09", "政策决议"),
    ("2027-07-28", "政策决议"),
    ("2027-09-15", "政策决议"),
    ("2027-10-27", "货币政策策略会议（无利率决议）"),
    ("2027-11-17", "政策决议"),
    ("2028-01-26", "政策决议"),
)
_EARNINGS = (
    ("2027-01-27", "2026 年第四季度及全年业绩", "q4-and-full-year-2026-financial-results"),
    ("2027-04-28", "2027 年第一季度业绩", "q1-2027-financial-results"),
    ("2027-07-21", "2027 年第二季度业绩", "q2-2027"),
)


_NY = ZoneInfo("America/New_York")
_LIMIT = 2 * 1024 * 1024
_COVERAGE = {"error": "检查失败", "unknown": "未提供日期", "tba": "待公布", "past": "无后续日期"}


def _fetch():
    with tempfile.TemporaryDirectory(prefix="g1-calendar-") as folder:
        result = subprocess.run(
            [sys.executable, "-IB", str(Path(__file__).with_name("g1_calendar_feed.py").resolve())],
            cwd=folder,
            env={
                "HOME": folder,
                "TMPDIR": folder,
                "PATH": os.defpath,
                "PYTHON_DOTENV_DISABLED": "1",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=True,
        )
    return json.loads(result.stdout)


def _validate(rows):
    if not isinstance(rows, dict) or set(rows) != set(TICKERS):
        raise ValueError("财报日期检查范围异常")
    for value in rows.values():
        if value not in _COVERAGE and date.fromisoformat(value).isoformat() != value:
            raise ValueError("财报日期无效")


def _load(path):
    if path.is_symlink():
        raise ValueError
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > _LIMIT:
        raise ValueError
    record = json.loads(path.read_bytes())
    if record["schema"] != "g1-calendar/1" or not record["history"]:
        raise ValueError
    previous = None
    for entry in record["history"]:
        instant = datetime.fromisoformat(entry["at"])
        if instant.utcoffset() is None or previous and instant <= previous:
            raise ValueError
        _validate(entry["rows"])
        previous = instant
    if datetime.fromisoformat(record["checked_at"]) < previous:
        raise ValueError
    return record


def _save(path, record):
    raw = json.dumps(record, allow_nan=False).encode()
    if len(raw) > _LIMIT or path.is_symlink():
        raise ValueError
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        draft = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
            os.replace(draft, path)
        finally:
            draft.unlink(missing_ok=True)


def _official(now):
    events = []
    amsterdam = ZoneInfo("Europe/Amsterdam")
    if now >= datetime.fromisoformat(_CHECKED):
        for end, purpose in _FOMC:
            day = date.fromisoformat(end)
            if day >= now.astimezone(_NY).date():
                events.append(
                    {
                        "title": f"FOMC {purpose} · {day.month} 月 {day.day - 1}–{day.day} 日",
                        "date": end,
                        "instrument": None,
                        "kind": "macro",
                        "source": "美联储修订日程",
                        "url": _FED,
                        "status": "官方暂定",
                        "timezone": _NY.key,
                    }
                )
        for day, title, slug in _EARNINGS:
            if date.fromisoformat(day) >= now.astimezone(amsterdam).date():
                events.append(
                    {
                        "title": f"ASML {title}",
                        "date": day,
                        "instrument": "NASDAQ:ASML",
                        "kind": "earnings",
                        "source": "ASML 投资者关系",
                        "url": _ASML + slug,
                        "status": "公司已公布日期",
                        "timezone": amsterdam.key,
                    }
                )
    return events


class Calendar:
    def __init__(self, path: Path, *, public=False):
        self.path = Path(path)
        self.public = public
        self._busy = Lock()
        self._issue = ""
        try:
            self._record = _load(self.path)
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            self._record = None
            self._issue = "财报日期缓存异常，已暂停写入。"
            self.public = False

    def snapshot(self, now: datetime) -> dict:
        if now.utcoffset() is None:
            raise ValueError("日历时点须带时区")
        events = _official(now)
        status = "该时点尚无已核对日历。"
        checked = None
        if now >= datetime.fromisoformat(_CHECKED):
            checked = _CHECKED
            status = "2026-12-22 核对的美联储和 ASML 官方快照。"
            status += "FOMC 按会议末日列示。" if events else "已收录的日期均已过，待补新日程。"
        record = self._record
        changes = [
            item
            for item in (record["history"] if record else [])
            if datetime.fromisoformat(item["at"]) <= now
        ]
        if not changes:
            status += "未核实 MU、NVDA、AMD 后续日期。"
        else:
            current = changes[-1]
            checked = (
                record["checked_at"]
                if datetime.fromisoformat(record["checked_at"]) <= now
                else current["at"]
            )
            coverage = []
            today = now.astimezone(_NY).date()
            for ticker, value in current["rows"].items():
                reason = _COVERAGE.get(value)
                if not reason and date.fromisoformat(value) <= today:
                    reason = "无后续日期"
                coverage.append(f"{ticker} {reason or '预估'}")
                if not reason:
                    events.append(
                        {
                            "title": f"{ticker} 财报（预估）",
                            "date": value,
                            "instrument": f"NASDAQ:{ticker}",
                            "kind": "earnings",
                            "source": "Nasdaq",
                            "status": "预估，待公司确认",
                            "timezone": _NY.key,
                            "url": f"https://www.nasdaq.com/market-activity/stocks/{ticker.lower()}/earnings",
                        }
                    )
            status += (
                f"Nasdaq {checked[:16].replace('T', ' ')} UTC 核对，" + "、".join(coverage) + "。"
            )
        # A reminder can be renamed or moved without changing its source event.
        identity = ("source", "instrument", "kind", "title", "date", "timezone")
        for event in events:
            event["calendar_key"] = fingerprint({key: event[key] for key in identity})
        return {
            "events": sorted(events, key=lambda e: e["date"]),
            "status": status + self._issue,
            "checked_at": checked,
            "history": [{"at": c["at"], "rows": c["rows"].copy()} for c in changes],
        }

    def refresh(self, now: datetime) -> dict:
        if not self.public or not self._busy.acquire(blocking=False):
            return self.snapshot(now)
        try:
            if now.utcoffset() is None:
                raise ValueError("日历时点须带时区")
            previous = self._record
            if previous and now <= datetime.fromisoformat(previous["checked_at"]):
                self._issue = "检查时间未前进，保留上次结果。"
                return self.snapshot(now)
            try:
                rows = _fetch()
                _validate(rows)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
                rows = dict.fromkeys(TICKERS, "error")
            at = now.astimezone(UTC).isoformat()
            history = list(previous["history"]) if previous else []
            if not history or history[-1]["rows"] != rows:
                history.append({"at": at, "rows": rows.copy()})
            record = {"schema": "g1-calendar/1", "checked_at": at, "history": history}
            try:
                _save(self.path, record)
            except (ValueError, OSError):
                self._issue = "财报日期保存失败，保留上次结果。"
            else:
                self._record = record
                self._issue = ""
            return self.snapshot(now)
        finally:
            self._busy.release()
