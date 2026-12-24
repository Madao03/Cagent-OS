"""Local, owner-scoped editions plus the fixed public RSS archive."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from bs4 import BeautifulSoup
from lxml import etree
from pydantic import AwareDatetime, Field, field_validator

from .active_brief import stamp
from .contracts import Record, Text, fingerprint
from .g2_news_feed import FEEDS, parse
from .inbox_source import _directory, _unique_keys
from .notebook import RawText
from .portfolio import Instrument, Portfolio, canonical_body, canonical_instrument

_LOCAL = "本地授权材料"
_INBOX = "本人收件箱"
_MAX_FILE = 128 * 1024
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g2_news_materials (
        owner TEXT NOT NULL, source TEXT NOT NULL, locator TEXT NOT NULL,
        revision INTEGER NOT NULL, received_at TEXT NOT NULL,
        digest TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(owner,source,locator,revision)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS g2_news_checks (
        owner TEXT NOT NULL, source TEXT NOT NULL, checked_at TEXT NOT NULL,
        last_success_at TEXT, status TEXT NOT NULL, reason TEXT NOT NULL,
        new_count INTEGER NOT NULL, PRIMARY KEY(owner,source)
    ) WITHOUT ROWID""",
)


def check_owner(owner):
    # Empty scope is reserved for data from the fixed public reader.
    if not isinstance(owner, str) or not re.fullmatch(r"[a-zA-Z0-9][-a-zA-Z0-9_.]{0,95}", owner):
        raise ValueError("缺少有效的本人身份")


def clean(text):
    if re.search(r"<(?:a|p|br|div|script|style|span|img|html|strong|table)\b", text, re.IGNORECASE):
        html = BeautifulSoup(text, "lxml")
        for tag in html.select('script,style,head,iframe,svg,[hidden],noscript,[aria-hidden="true"]'):
            tag.decompose()
        for tag in html.find_all(style=re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)):
            tag.decompose()
        for tag in html.find_all(["br", "p", "div", "li", "tr"]):
            tag.insert_before("\n")
            tag.insert_after("\n")
        text = html.get_text()
    return "\n".join(t for line in text.splitlines() if (t := canonical_body(line)))


class _Input(Record):
    kind: Literal["news", "social", "ir", "call", "report", "synthetic"]
    source: str = Field(min_length=1, max_length=100)
    locator: Text
    title: str = Field(min_length=1, max_length=300)
    text: RawText
    instruments: list[Instrument] = Field(default_factory=list, max_length=32)
    published_at: AwareDatetime | None = None
    revision: int = Field(default=1, strict=True, gt=0, le=2**31 - 1)

    @field_validator("published_at", mode="before")
    @classmethod
    def iso_only(cls, value):
        if value is None or isinstance(value, datetime):
            return value
        if not isinstance(value, str):
            raise ValueError("需要含时区的公开时间")  # noqa: TRY004 - Pydantic field validation
        return datetime.fromisoformat(value)


def validate(raw, at, *, preview=False):
    row = _Input.model_validate(raw)
    if (row.kind == "synthetic") != preview:
        raise ValueError("演练与个人材料须分开")
    published = stamp(row.published_at) if row.published_at else None
    if published and published > at:
        raise ValueError("公开时间晚于收到时间")
    if not clean(row.text):
        raise ValueError("没有可读正文")
    return row.model_dump() | {
        "source": ("合成演练 · " if preview else "本地 · ") + row.source,
        "instruments": sorted(set(row.instruments)),
        "published_at": published,
        "url": None,  # A locator in private material is never an active link.
    }


def _file(fd, name, at):
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > _MAX_FILE:
        raise ValueError("需要独立的普通 JSON 文件")
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        raw = stream.read(_MAX_FILE + 1)
        after = os.fstat(handle)
        if (
            not os.path.samestat(before, after)
            or before.st_size != len(raw)
            or after.st_size != len(raw)
            or before.st_mtime_ns != after.st_mtime_ns
            or after.st_nlink != 1
        ):
            raise ValueError("文件正在写入")
    return validate(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys), at)


def _read_feed(key):
    # The child receives only a fixed source key. No paths, credentials or user text.
    if key not in FEEDS:
        raise ValueError("未知来源")
    response = subprocess.run(
        [sys.executable, "-IB", "-m", "cagent_os.research.g2_news_feed", key],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd="/",
        env={"LANG": "en_US.UTF-8", "PATH": os.defpath, "PYTHON_DOTENV_DISABLED": "1"},
        timeout=12,
        check=True,
    )
    items = parse(key, response.stdout)
    return items, stamp(datetime.now(UTC))


def _check(db, owner, source, at, status, reason, count=0):
    db.execute(
        """INSERT INTO g2_news_checks VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(owner,source) DO UPDATE SET
             checked_at=excluded.checked_at, status=excluded.status, reason=excluded.reason,
             new_count=excluded.new_count,
             last_success_at=COALESCE(excluded.last_success_at,g2_news_checks.last_success_at)
           WHERE excluded.checked_at>=g2_news_checks.checked_at""",
        (owner, source, at, at if status == "checked" else None, status, reason, count),
    )


def _digest(item):
    # Formatting noise must not force a correction to an otherwise identical
    # edition. Retain the first, unmodified source text for exact citations.
    return fingerprint(item | {"text": canonical_body(clean(item["text"]))})


def _append(db, owner, item, at):
    key = owner, item["source"], item["locator"]
    previous = db.execute(
        """SELECT revision,digest,payload,received_at FROM g2_news_materials
           WHERE owner=? AND source=? AND locator=? ORDER BY revision DESC""",
        key,
    ).fetchall()
    digest = _digest(item)
    if any(row["digest"] == digest for row in previous):
        return 0
    rev = item.get("revision", previous[0]["revision"] + 1 if previous else 1)
    if previous:
        latest = previous[0]
        pub = json.loads(latest["payload"])["published_at"]
        if (
            rev <= latest["revision"]
            or latest["received_at"] > at
            or (pub and item["published_at"] and item["published_at"] < pub)
        ):
            raise ValueError("版本冲突或时间倒退")
    db.execute(
        "INSERT INTO g2_news_materials VALUES(?,?,?,?,?,?,?)",
        (*key, rev, at, digest, json.dumps(item, ensure_ascii=False)),
    )
    return 1


def _inbox(db, owner, at):
    # Replay links at the cutoff too. A later manual link must not change an old digest.
    docs = {}
    for row in db.execute(
        """SELECT kind,payload FROM portfolio_events
           WHERE owner=? AND kind IN ('capture','link') ORDER BY version""",
        (owner,),
    ):
        item = json.loads(row["payload"])
        received = stamp(datetime.fromisoformat(item["at"]))
        if received > at:
            continue
        if row["kind"] == "capture":
            docs[item["id"]] = {
                **item,
                "source": _INBOX,
                "kind": "inbox",
                "received_at": received,
                "published_at": None,
                "url": None,
            }
        elif entry := docs.get(item["id"]):
            for key in ("task_ids", "instruments"):
                entry[key] = sorted(set(entry[key]) | set(item[key]))
    if any(item["task_ids"] for item in docs.values()):
        symbols = {
            row["task_id"]: canonical_instrument(json.loads(row["spec"])["instrument"])
            for row in db.execute("SELECT task_id,spec FROM tasks WHERE owner=?", (owner,))
        }
        for item in docs.values():
            linked = {symbols[tid] for tid in item["task_ids"] if tid in symbols}
            item["instruments"] = sorted(set(item["instruments"]) | linked)
    return list(docs.values())


def _sec(db, at):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='brief_docs'").fetchone():
        return [], []
    docs = []
    for row in db.execute(
        """SELECT * FROM brief_docs WHERE source='SEC EDGAR'
           AND published_at<=? AND received_at<=?""", (at, at)
    ):
        item = json.loads(row["document"])
        docs.append({
            **item,
            "id": row["id"],
            "kind": "sec",
            "instruments": [row["symbol"]],
            "published_at": row["published_at"],
            "received_at": row["received_at"],
            "revision": row["edition"],
            # Amendments can change both accession and URL.
            "thread": (row["source"], row["symbol"], row["event_id"]),
        })
    checks = []
    for row in db.execute("SELECT * FROM brief_feeds ORDER BY symbol"):
        if max(row["attempted"] or "", row["last_ok"] or "") > at:
            continue
        status = row["status"]
        checks.append({
            "source": "SEC EDGAR · " + row["symbol"],
            "status": "checked" if status in {"quiet", "updated"} else (
                "unchecked" if status == "unchecked" else "incomplete"
            ),
            "checked_at": max(row["attempted"] or "", row["last_ok"] or "") or None,
            "last_success_at": row["last_ok"],
            "reason": row["reason"],
            "new_count": row["added"],
        })
    return docs, checks


def _empty(source, reason):
    return {
        "source": source, "status": "unchecked", "reason": reason,
        "new_count": 0, "checked_at": None, "last_success_at": None,
    }


class Sources:
    def __init__(self, store, root: Path, *, public=False):
        self.store = store
        root = Path(root)
        if not root.is_absolute() or root.is_symlink() or ".." in root.parts:
            raise ValueError("需要独立工作区目录")
        # macOS maps /tmp to /private/tmp. Canonicalize the host-selected
        # parent once, then require O_NOFOLLOW on the root and all inputs.
        self.root = root.parent.resolve(strict=True) / root.name
        self.public = public
        Portfolio(store)
        with store._access(write=True) as db:
            for sql in _SCHEMA:
                db.execute(sql)

    def refresh(self, now: datetime):
        """Refetch each complete rolling window, preserving checkpoints on interruption."""
        if not self.public:
            return
        for key, (source, *_) in FEEDS.items():
            try:
                items, at = _read_feed(key)
                pubs = [item["published_at"] for item in items]
                if max(pubs) > at or not all(clean(item["text"]) for item in items):
                    raise ValueError("公告时间或正文无效")
                with self.store._access(write=True) as db:
                    last = db.execute(
                        "SELECT last_success_at FROM g2_news_checks WHERE owner='' AND source=?",
                        (source,),
                    ).fetchone()
                    gap = last and last[0] and min(pubs) > last[0]
                    count = sum(_append(db, "", item, at) for item in items)
                    status = "incomplete" if gap else "checked"
                    reason = (
                        "RSS 窗口未覆盖上次成功位置，存在断档，请核对官网历史公告"
                        if gap else f"已核对 RSS 最近 {len(items)} 条标题及摘要，新增 {count} 版"
                    )
                    _check(db, "", source, at, status, reason, count)
            except (
                OSError, subprocess.SubprocessError, ValueError, OverflowError,
                TypeError, RecursionError, etree.XMLSyntaxError,
            ):
                with self.store._access(write=True) as db:
                    _check(db, "", source, stamp(now), "incomplete", "RSS 取数或解析失败，保留上次检查点，待补查")

    def sync(self, owner, now: datetime):
        """Only read this owner's configured folder. Never delete or rewrite originals."""
        check_owner(owner)
        at = stamp(now)
        entries, conflicts = {}, set()
        failed = 0
        status = "checked"
        try:
            with _directory(self.root / "news" / owner) as fd:
                for name in sorted(os.listdir(fd)):
                    if not name.endswith(".json"):
                        continue
                    try:
                        item = _file(fd, name, at)
                    except (OSError, ValueError, RecursionError, OverflowError):
                        failed += 1
                        continue
                    key = item["source"], item["locator"], item["revision"]
                    if key in entries and _digest(entries[key]) != _digest(item):
                        conflicts.add(key)
                    else:
                        entries.setdefault(key, item)
        except FileNotFoundError:
            status = "unchecked"
        except (OSError, ValueError):
            failed += 1

        with self.store._access(write=True) as db:
            count = 0
            for key in sorted(entries.keys() - conflicts):
                try:
                    count += _append(db, owner, entries[key], at)
                except ValueError:
                    failed += 1
            failed += len(conflicts)
            if failed:
                status = "incomplete"
                reason = f"{failed} 份文件或版本无法核对，保留原件，待补查"
            elif status == "unchecked":
                reason = "未配置个人授权材料目录"
            else:
                reason = f"已核对 {len(entries)} 份本地资料，新增 {count} 版"
            _check(db, owner, _LOCAL, at, status, reason, count)
            last = db.execute(
                "SELECT last_success_at FROM g2_news_checks WHERE owner=? AND source=?",
                (owner, _INBOX),
            ).fetchone()
            docs = _inbox(db, owner, at)
            added = sum(not last or item["received_at"] > last[0] for item in docs)
            _check(db, owner, _INBOX, at, "checked", f"已检查本人收件箱，新增 {added} 版", added)

    def _materials(self, owner, at):
        check_owner(owner)
        with self.store._access() as db:
            docs, checks = _sec(db, at)
            if not checks:
                checks.append(_empty("SEC EDGAR", "尚无公告检查记录"))
            docs.extend(_inbox(db, owner, at))
            for row in db.execute(
                """SELECT payload,revision,received_at FROM g2_news_materials
                   WHERE owner IN ('',?) AND received_at<=?""", (owner, at)
            ):
                docs.append(json.loads(row["payload"]) | {
                    "revision": row["revision"], "received_at": row["received_at"]
                })
            state = {
                row["source"]: dict(row) for row in db.execute(
                    """SELECT source,checked_at,last_success_at,status,reason,new_count
                       FROM g2_news_checks WHERE owner IN ('',?) AND checked_at<=?""",
                    (owner, at),
                )
            }
        for source in (_INBOX, _LOCAL, *(entry[0] for entry in FEEDS.values())):
            row = state.get(source) or _empty(source, "尚未检查")
            if not self.public and source not in {_INBOX, _LOCAL}:
                row.update(status="unchecked", reason="公开 RSS 采集未启用，仅显示缓存", new_count=0)
            checks.append(row)
        return docs, checks
