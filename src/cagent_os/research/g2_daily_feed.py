"""Frozen excerpts for today's desk and the reader's separate, mutable state."""

from __future__ import annotations

import json
from itertools import chain
from typing import Annotated

from pydantic import Field, field_validator

from .active_brief import stamp
from .contracts import Identifier, ManualPlan, Record, Text, fingerprint
from .g2_news_sources import clean
from .notebook import EventID, RawText
from .portfolio import Instrument
from .store import Conflict, NotFound

_LIMIT = 100
_DocumentID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_FIELDS = (
    "id", "origin_id", "kind", "source", "title", "locator", "url",
    "published_at", "received_at", "available_at", "revision", "replaces_id",
    "instruments", "inferred_instruments", "topic", "paragraph", "offset",
    "excerpt", "excerpt_truncated",
)


class FeedRead(Record):
    request_id: Identifier
    edition: EventID
    document_ids: list[_DocumentID] = Field(min_length=1, max_length=_LIMIT)


class FeedResearch(Record):
    request_id: Identifier
    edition: EventID
    document_id: _DocumentID
    instrument: Instrument
    question: str = Field(default="", max_length=160)
    note: str = Field(default="", max_length=500)


class FeedSocial(Record):
    request_id: Identifier
    source: str = Field(min_length=1, max_length=100)
    locator: Text
    title: str = Field(min_length=1, max_length=300)
    text: RawText
    instrument: Instrument

    @field_validator("text")
    @classmethod
    def readable(cls, value):
        if not clean(value):
            raise ValueError("请填写可读的社媒摘录")
        return value


FeedCommand = FeedRead | FeedResearch | FeedSocial


def archive(unique, editions, project):
    """Use the same corrected originals as search, before the event display limit."""
    streams = {"news": [], "social": []}
    for original in unique:
        if original["synthetic"]:
            continue
        # A social post quoting a disclosure remains independently addressable.
        # Multiple copies within a channel count once. Never transfer a private
        # post's instrument tags to the public source or vice versa.
        groups = {}
        duplicates = (editions[c["id"]] for c in original["duplicates"])
        for doc in chain((original,), duplicates):
            channel = "social" if doc["kind"] == "social" else "news"
            groups.setdefault(channel, []).append(doc)
        for channel, copies in groups.items():
            streams[channel].append((copies[0], len(copies) - 1))

    result = {}
    for channel, items in streams.items():
        items.sort(
            key=lambda x: (x[0]["available_at"], x[0]["published_at"] or "", x[0]["id"]),
            reverse=True,
        )
        result[channel + "_truncated"] = len(items) > _LIMIT
        result[channel] = []
        for doc, duplicates in items[:_LIMIT]:
            evidence = project(doc)
            entry = {key: evidence[key] for key in _FIELDS}
            result[channel].append(dict(entry, duplicate_count=duplicates))
    result["truncated"] = result["news_truncated"] or result["social_truncated"]
    return result


def personal_feed(db, owner, brief, links):
    """Overlay mutable state only on a freshly decoded copy of the summary."""
    brief = brief or {}
    feed = brief.pop("feed", None) or {
        "news": [], "social": [], "truncated": False,
        "news_truncated": False, "social_truncated": False,
    }
    feed["edition"] = brief.get("edition")
    feed["last_read_at"] = db.execute(
        "SELECT max(at) FROM g2_feed_reads WHERE owner=?", (owner,)
    ).fetchone()[0]
    held = {r["instrument"] for r in brief.get("rows", []) if r.get("held")}
    watch = {r["instrument"] for r in brief.get("rows", []) if r.get("watch")}
    ids = [doc["id"] for doc in feed["news"]]
    read = set()
    if ids:
        slots = ",".join("?" for _ in ids)
        read = {
            row[0]
            for row in db.execute(
                f"SELECT document_id FROM g2_feed_reads WHERE owner=? AND document_id IN ({slots})",
                (owner, *ids),
            )
        }
    tasks = {}
    for link in links:
        if link.get("document_id"):
            tasks.setdefault(link["document_id"], {})[link["instrument"]] = link["task_id"]
    for doc in feed["news"] + feed["social"]:
        doc["held"] = [symbol for symbol in doc["instruments"] if symbol in held]
        doc["watch"] = [symbol for symbol in doc["instruments"] if symbol in watch]
        doc["tasks"] = tasks.get(doc["id"], {})
        if doc["kind"] != "social":
            doc["read"] = doc["id"] in read
    return feed


def _require_current(db, owner, doc, at):
    # A collector may commit a correction before the brief worker publishes
    # its next edition. Check just the selected original inside the write
    # transaction without rescanning or reparsing the entire archive.
    if doc["kind"] == "sec":
        newer = db.execute(
            """SELECT 1 FROM brief_docs d JOIN brief_docs n USING(source,symbol,event_id)
               WHERE d.id=? AND n.edition>d.edition AND n.received_at<=? AND n.published_at<=?
               LIMIT 1""",
            (doc["origin_id"], at, at),
        )
    elif doc["kind"] == "inbox":
        newer = db.execute(
            """SELECT 1 FROM portfolio_events WHERE owner=? AND kind='capture' AND version>?
               AND json_extract(payload,'$.locator')=?
               AND json_extract(payload,'$.at')<=? LIMIT 1""",
            (owner, doc["origin_id"], doc["locator"], at),
        )
    else:
        newer = db.execute(
            """SELECT 1 FROM g2_news_materials WHERE owner IN ('',?) AND source=?
               AND locator=? AND revision>? AND received_at<=? LIMIT 1""",
            (owner, doc["source"], doc["locator"], doc["revision"], at),
        )
    if newer.fetchone():
        raise Conflict("原文已有更正，请刷新日报后核对")


def mark_read(db, owner, brief, cmd: FeedRead, now):
    ids = list(dict.fromkeys(cmd.document_ids))
    visible = {doc["id"]: doc for doc in brief["feed"]["news"]}
    if not set(ids).issubset(visible):
        raise NotFound("本版资讯中未找到这些原文")
    at = stamp(now)
    for key in ids:
        _require_current(db, owner, visible[key], at)
    db.executemany(
        """INSERT INTO g2_feed_reads(owner,document_id,edition,at) VALUES (?,?,?,?)
           ON CONFLICT(owner,document_id) DO NOTHING""",
        ((owner, key, cmd.edition, at) for key in ids),
    )
    return {"edition": cmd.edition, "document_ids": ids}


def research(store, db, owner, brief, cmd: FeedResearch, now):
    feed = brief["feed"]
    doc = next((d for d in feed["news"] + feed["social"] if d["id"] == cmd.document_id), None)
    if doc is None or cmd.instrument not in doc["instruments"] or not any(
        r["instrument"] == cmd.instrument and (r["held"] or r["watch"]) for r in brief["rows"]
    ):
        raise NotFound("本版原文未关联该持仓或自选标的")
    _require_current(db, owner, doc, stamp(now))

    # An updated brief may include new prices or new personal notes. Only a
    # different archived document revision or instrument is a new lead.
    scope = fingerprint(["feed", doc["id"], cmd.instrument])
    existing = db.execute(
        """SELECT task_id,edition,note,json_extract(payload,'$.question') AS question
           FROM g2_actions WHERE owner=? AND scope=?""",
        (owner, scope),
    ).fetchone()
    if existing:
        if (cmd.note and existing["note"] != cmd.note) or (
            cmd.question and existing["question"] != cmd.question
        ):
            raise Conflict("此原文和标的已有研究课题，请继续原课题")
        return {
            "task_id": existing["task_id"], "edition": existing["edition"],
            "document_id": doc["id"], "instrument": cmd.instrument,
        }

    channel = "social" if doc["kind"] == "social" else "news"
    label = "社媒动态" if channel == "social" else "今日资讯"
    title = doc["title"]
    if len(title) > 140:
        title = title[:139] + "…"
    question = cmd.question or f"《{title}》是否会改变对该标的的判断？"
    note = cmd.note or f"待核对{label}原文及其他来源，尚未形成判断。"
    payload = {
        "document_id": doc["id"], "channel": channel, "question": question,
        "source": doc["source"], "title": doc["title"], "revision": doc["revision"],
        "paragraph": doc["paragraph"],
    }
    tid = "g2-" + scope[:26]
    plan = ManualPlan(
        kind="manual", instrument=cmd.instrument, question=question,
        lot=label, judgment=note,
    )
    store._insert_task(db, owner, tid, plan.model_dump(mode="json"), tid)
    db.execute(
        """INSERT INTO g2_actions VALUES(?,?,1,'brief',?,?,'research',?,?,?,?)""",
        (
            owner, scope, cmd.edition, cmd.instrument, tid, note,
            now.isoformat(), json.dumps(payload, ensure_ascii=False),
        ),
    )
    return {
        "task_id": tid, "edition": cmd.edition,
        "document_id": doc["id"], "instrument": cmd.instrument,
    }
