"""Private, append-only research notes, decisions and reviews for a local lab."""

from __future__ import annotations

import json
import unicodedata
from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from .contracts import Identifier, Record, Text, fingerprint
from .store import Conflict, NotFound, ResearchStore

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS notebook_events (
        owner TEXT NOT NULL, task_id TEXT NOT NULL, version INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('source','card','review')),
        payload TEXT NOT NULL, PRIMARY KEY(owner,task_id,version),
        FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS notebook_receipts (
        owner TEXT NOT NULL, request_id TEXT NOT NULL, task_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL, version INTEGER NOT NULL,
        duplicate INTEGER NOT NULL CHECK(duplicate IN (0,1)),
        PRIMARY KEY(owner,request_id),
        FOREIGN KEY(owner,task_id,version) REFERENCES notebook_events(owner,task_id,version)
    )""",
)

Note = Annotated[str, Field(min_length=1, max_length=2000)]
EventID = Annotated[int, Field(strict=True, gt=0, lt=2**63)]


class Operation(Record):
    request_id: Identifier
    expected_version: int = Field(strict=True, ge=0, lt=2**63)


# Preserve leading blank lines and original offsets for line-by-line citations.
RawText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=False, min_length=1, max_length=20000, pattern=r"\S"
    ),
]


class Source(Operation):
    action: Literal["source"]
    title: str = Field(min_length=1, max_length=160)
    locator: Text
    text: RawText
    replaces_id: EventID | None = None
    grade: Literal["A", "B", "C"]
    impact: Literal["review", "gap", "quiet"]
    reason: Note


class Card(Operation):
    action: Literal["card"]
    decision: Literal["maintain", "revise", "wait", "abandon"]
    thesis: Note
    disproof: Note
    next_step: Note
    due: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    source_ids: list[EventID] = Field(max_length=32)
    inbox_ids: list[EventID] = Field(default_factory=list, max_length=32)

    @field_validator("due")
    @classmethod
    def calendar_day(cls, value: str) -> str:
        return date.fromisoformat(value).isoformat()

    @field_validator("source_ids", "inbox_ids")
    @classmethod
    def distinct_sources(cls, values: list[int]) -> list[int]:
        if len(set(values)) != len(values):
            raise ValueError("不能重复引用同一份材料")
        return values


class Review(Operation):
    action: Literal["review"]
    card_id: EventID
    result: Literal["supported", "rejected", "unclear"]
    note: Note


NotebookAction = Annotated[Source | Card | Review, Field(discriminator="action")]


def _canonical_text(text: str) -> str:
    # Deduplicate pasted copies even when the title, link or line wrapping
    # changes. Preserve case, signs, numbers and the first original text.
    return " ".join(unicodedata.normalize("NFC", text).split())


def _require_task(db, owner, task_id) -> None:
    if not db.execute(
        "SELECT 1 FROM tasks WHERE owner=? AND task_id=?", (owner, task_id)
    ).fetchone():
        raise NotFound("未找到研究事项")


def _snapshot(db, owner: str, task_id: str, through: int = 2**63 - 1) -> dict:
    # Immutable events keep a retry's original receipt replayable, including
    # the absence of later corrections and reviews, without copying source text.
    rows = db.execute(
        """SELECT version,kind,payload FROM notebook_events
           WHERE owner=? AND task_id=? AND version<=? ORDER BY version""",
        (owner, task_id, through),
    )
    version, sources, cards = 0, [], {}
    for row in rows:
        version = row["version"]
        payload = json.loads(row["payload"])
        if row["kind"] == "source":
            sources.append(payload)
        elif row["kind"] == "card":
            cards[version] = {**payload, "review": None}
        else:
            card_id = payload.pop("card_id")
            cards[card_id]["review"] = payload
    return {
        "task_id": task_id,
        "version": version,
        "sources": list(reversed(sources)),
        "cards": list(reversed(cards.values())),
    }


def _event(command: NotebookAction, state: dict, now: datetime) -> dict | None:
    event_id = state["version"] + 1
    data = command.model_dump(exclude={"action", "request_id", "expected_version"})
    data["at"] = now.isoformat()
    sources = state["sources"]
    if isinstance(command, Source):
        text = _canonical_text(command.text)
        prior = next(
            (item for item in sources if item["locator"] == command.locator), None
        )
        if command.replaces_id is not None:
            if not prior or prior["id"] != command.replaces_id:
                raise Conflict("更正必须指向该出处的最新版本")
            # A deliberate correction can restore older content. Plain reposts
            # must not silently resurrect a superseded version.
            if _canonical_text(prior["text"]) == text:
                return None
        elif any(_canonical_text(item["text"]) == text for item in sources):
            return None
        data.update(id=event_id, revision=prior["revision"] + 1 if prior else 1)
    elif isinstance(command, Card):
        if command.due < now.date().isoformat():
            raise Conflict("复盘日期不能早于今天（UTC）")
        if not set(command.source_ids).issubset(item["id"] for item in sources):
            raise NotFound("引用的材料不在本人的当前事项中")
        data["id"] = event_id
    else:
        card = next(
            (item for item in state["cards"] if item["id"] == command.card_id), None
        )
        if card is None:
            raise NotFound("找不到本事项的判断卡")
        if card["review"] is not None:
            raise Conflict("该判断卡已复盘，原记录不可覆盖")
    return data


class Notebook:
    """One lab workspace. The HTTP host derives the owner from authentication."""

    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def read(self, owner: str, task_id: str) -> dict:
        with self.store._access() as db:
            _require_task(db, owner, task_id)
            return _snapshot(db, owner, task_id)

    def due(self, owner: str) -> dict:
        today = datetime.now(UTC).date().isoformat()
        pending = {}
        with self.store._access() as db:
            for row in db.execute(
                """SELECT task_id,kind,payload FROM notebook_events
                   WHERE owner=? AND kind IN ('card','review') ORDER BY task_id,version""",
                (owner,),
            ):
                task_id = row["task_id"]
                data = json.loads(row["payload"])
                if row["kind"] == "review":
                    pending.pop((task_id, data["card_id"]), None)
                elif data["due"] <= today:
                    pending[task_id, data["id"]] = {
                        "task_id": task_id,
                        "card_id": data["id"],
                        "thesis": data["thesis"],
                        "due": data["due"],
                    }
        return {"due": sorted(pending.values(), key=lambda item: item["due"])}

    def submit(self, owner: str, task_id: str, command: NotebookAction) -> dict:
        payload = command.model_dump(mode="json")
        if isinstance(command, Card) and not command.inbox_ids:
            payload.pop("inbox_ids")  # receipts written before cross-task intake
        digest = fingerprint({"task_id": task_id, **payload})
        with self.store._access(write=True) as db:
            _require_task(db, owner, task_id)
            receipt = db.execute(
                "SELECT * FROM notebook_receipts WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if receipt:
                if receipt["fingerprint"] != digest:
                    raise Conflict("请求编号已用于其他操作")
                return {
                    **_snapshot(db, owner, task_id, receipt["version"]),
                    "duplicate": bool(receipt["duplicate"]),
                }
            state = _snapshot(db, owner, task_id)
            if command.expected_version != state["version"]:
                raise Conflict("研究记录已更新，请刷新后再提交")
            if isinstance(command, Card) and command.inbox_ids:
                from .portfolio import check_inbox_references

                check_inbox_references(db, owner, task_id, command.inbox_ids)
            event = _event(command, state, datetime.now(UTC))
            if event is not None:
                db.execute(
                    "INSERT INTO notebook_events VALUES(?,?,?,?,?)",
                    (
                        owner,
                        task_id,
                        state["version"] + 1,
                        command.action,
                        json.dumps(event, ensure_ascii=False),
                    ),
                )
                state = _snapshot(db, owner, task_id)
            db.execute(
                "INSERT INTO notebook_receipts VALUES(?,?,?,?,?,?)",
                (
                    owner,
                    command.request_id,
                    task_id,
                    digest,
                    state["version"],
                    event is None,
                ),
            )
            return {**state, "duplicate": event is None}
