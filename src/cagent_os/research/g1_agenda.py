"""Private dated work. Reading an item never decides a plan or closes a research task."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator

from .contracts import Identifier, Text, fingerprint
from .notebook import EventID, Operation
from .store import Conflict, NotFound, ResearchStore


class DatedItem(Operation):
    action: Literal["add"]
    title: Text
    kind: Literal["todo", "earnings", "macro", "review", "event"]
    due: date
    task_id: Identifier | None = None
    calendar_key: Identifier | None = None

    @field_validator("due", mode="before")
    @classmethod
    def calendar_day(cls, value):
        if isinstance(value, str):
            return date.fromisoformat(value)
        if type(value) is not date:
            raise ValueError("请填写日期")
        return value


class Change(Operation):
    action: Literal["done", "reopen"]
    item_id: EventID


class Reschedule(Operation):
    action: Literal["move"]
    item_id: EventID
    due: date

    @field_validator("due", mode="before")
    @classmethod
    def _validate(cls, value):
        return DatedItem.calendar_day(value)


AgendaAction = Annotated[DatedItem | Change | Reschedule, Field(discriminator="action")]


class Agenda:
    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS g1_agenda (
                owner TEXT NOT NULL, version INTEGER NOT NULL, request_id TEXT NOT NULL,
                digest TEXT NOT NULL, item_id INTEGER NOT NULL, task_id TEXT,
                action TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,version), UNIQUE(owner,request_id),
                FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id))""")

    @staticmethod
    def _history(db, owner):
        items = {}
        version = 0
        for row in db.execute(
            "SELECT * FROM g1_agenda WHERE owner=? ORDER BY version", (owner,)
        ):
            version, key = row["version"], row["item_id"]
            data = json.loads(row["payload"])
            if row["action"] == "add":
                items[key] = dict(data, item_id=key, done=False, history=[])
            item = items[key]
            if row["action"] == "move":
                item["due"] = data["due"]
            if row["action"] in ("done", "reopen"):
                item["done"] = row["action"] == "done"
            item["history"].append(
                {"action": row["action"], "at": row["at"], "due": item["due"]}
            )
        return version, items

    def read(self, owner):
        with self.store._access() as db:
            version, items = self._history(db, owner)
        return {
            "version": version,
            "items": sorted(
                items.values(), key=lambda a: (a["done"], a["due"], a["item_id"])
            ),
        }

    def submit(self, owner, command: AgendaAction, *, now=None):
        at = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        payload = command.model_dump(mode="json")
        # Existing receipts include task_id=None, but predate calendar_key.
        if payload.get("calendar_key") is None:
            payload.pop("calendar_key", None)
        digest = fingerprint(payload)
        del payload["request_id"], payload["expected_version"]
        with self.store._access(write=True) as db:
            old = db.execute(
                "SELECT * FROM g1_agenda WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("该请求编号已用于其他操作")
                return {"version": old["version"], "item_id": old["item_id"]}
            version, items = self._history(db, owner)
            if version != command.expected_version:
                raise Conflict("待办已更新，请刷新再操作")
            if isinstance(command, DatedItem):
                if command.calendar_key and any(
                    item.get("calendar_key") == command.calendar_key for item in items.values()
                ):
                    raise Conflict("该事件已加入待办，可在原待办中改期或重开")
                key, task_id = version + 1, command.task_id
                if (
                    task_id
                    and not db.execute(
                        "SELECT 1 FROM tasks WHERE owner=? AND task_id=? AND status!='cancelled'",
                        (owner, task_id),
                    ).fetchone()
                ):
                    raise NotFound("未找到本人有效研究事项")
            else:
                key = command.item_id
                if key not in items:
                    raise NotFound("未找到本人待办")
                item = items[key]
                task_id = item.get("task_id")
                if item["done"] != (command.action == "reopen"):
                    raise Conflict("该事项已处理")
            db.execute(
                "INSERT INTO g1_agenda VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    owner,
                    version + 1,
                    command.request_id,
                    digest,
                    key,
                    task_id,
                    command.action,
                    at,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            return {"version": version + 1, "item_id": key}
