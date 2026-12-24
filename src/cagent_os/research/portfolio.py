"""Private declared positions and source inbox. No live positions, orders or URL fetching."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    field_validator,
    model_validator,
)

from .contracts import Identifier, Text, fingerprint
from .notebook import EventID, Operation, RawText
from .store import Conflict, NotFound, ResearchStore

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS portfolio_events (
        owner TEXT NOT NULL, version INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('position','capture','link')),
        payload TEXT NOT NULL, PRIMARY KEY(owner,version)
    )""",
    """CREATE TABLE IF NOT EXISTS portfolio_receipts (
        owner TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        version INTEGER NOT NULL, duplicate INTEGER NOT NULL CHECK(duplicate IN (0,1)),
        PRIMARY KEY(owner,request_id),
        FOREIGN KEY(owner,version) REFERENCES portfolio_events(owner,version)
    )""",
)


def canonical_instrument(value: str) -> str:
    # Keep the venue and contract suffix. A company label is not an instrument.
    normalized = value.upper()
    return (
        normalized.removesuffix(":SPOT") + ":spot"
        if normalized.endswith(":SPOT")
        else normalized
    )


Instrument = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9][-A-Za-z0-9_./:]{0,95}$"),
    AfterValidator(canonical_instrument),
]


class Position(Operation):
    action: Literal["position"]
    instrument: Instrument
    label: str = Field(min_length=1, max_length=100)
    lot: str = Field(min_length=1, max_length=64)
    quantity: str = Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,12})?$")
    currency: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9]{2,11}$")
    as_of: AwareDatetime

    @field_validator("quantity")
    @classmethod
    def normalize_shares(cls, value: str) -> str:
        return value.rstrip("0").rstrip(".") if "." in value else value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()

    @field_validator("as_of", mode="before")
    @classmethod
    def iso_time(cls, value):
        if not isinstance(value, datetime) and not (
            isinstance(value, str)
            and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})",
                value,
            )
        ):
            raise ValueError("持仓时点须带时区")
        return value

    @field_validator("as_of")
    @classmethod
    def normalized_time(cls, value: datetime) -> datetime:
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("持仓时点超出范围") from exc


class References(Operation):
    instruments: list[Instrument] = Field(default_factory=list, max_length=32)
    task_ids: list[Identifier] = Field(default_factory=list, max_length=32)

    @field_validator("instruments", "task_ids")
    @classmethod
    def unique_refs(cls, values: list[str]) -> list[str]:
        return sorted(set(values))


class Capture(References):
    action: Literal["capture"]
    title: str = Field(min_length=1, max_length=160)
    locator: Text
    text: RawText
    replaces_id: EventID | None = None


class Link(References):
    action: Literal["link"]
    id: EventID

    @model_validator(mode="after")
    def require_reference(self) -> Self:
        if not self.instruments and not self.task_ids:
            raise ValueError("请至少选择一个交易工具或研究事项")
        return self


PortfolioAction = Annotated[Position | Capture | Link, Field(discriminator="action")]


def _snapshot(db, owner: str, through: int = 2**63 - 1) -> dict:
    """Rebuild as of the receipt's version, including only links known at that point."""
    rows = db.execute(
        """SELECT version,kind,payload FROM portfolio_events
           WHERE owner=? AND version<=? ORDER BY version""",
        (owner, through),
    )
    version = 0
    positions, inbox, last = {}, {}, {}
    for row in rows:
        version = row["version"]
        record = json.loads(row["payload"])
        if row["kind"] == "position":
            key = record["instrument"], record["lot"]
            previous = positions.get(key)
            # The opening event is unique within an owner. A sale to zero
            # closes this identity even if the same label is used again.
            record["lot_id"] = (
                previous["lot_id"]
                if previous and previous["quantity"] != "0"
                else version
            )
            positions[key] = record
        elif row["kind"] == "capture":
            last[record["locator"]] = version
            inbox[version] = record
        else:
            entry = inbox[record["id"]]
            for field in ("instruments", "task_ids"):
                entry[field] = sorted(set(entry[field]).union(record[field]))
            entry["linked_at"] = record["at"]
    for item in inbox.values():
        item["is_latest"] = item["id"] == last[item["locator"]]
    return {
        "version": version,
        "positions": [positions[key] for key in sorted(positions)],
        "inbox": list(reversed(inbox.values())),
    }


def canonical_body(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _event(
    db, owner: str, state: dict, cmd: PortfolioAction, now: datetime
) -> dict | None:
    record = cmd.model_dump(
        mode="json", exclude={"action", "request_id", "expected_version"}
    )
    record["at"] = now.isoformat()
    if isinstance(cmd, Position):
        if cmd.as_of > now:
            raise Conflict("持仓时点不能晚于当前时间")
        record["as_of"] = cmd.as_of.isoformat()
        for pos in state["positions"]:
            if (pos["instrument"], pos["lot"]) != (cmd.instrument, cmd.lot):
                continue
            if pos["currency"] != cmd.currency:
                raise Conflict("同一交易工具与批次的币种不一致")
            previous = datetime.fromisoformat(pos["as_of"])
            if cmd.as_of == previous and pos == record | {
                "at": pos["at"],
                "lot_id": pos["lot_id"],
            }:
                return None
            if cmd.as_of <= previous:
                raise Conflict("已有相同或更晚时点的持仓记录，请核对后再录入")
        return record

    for task_id in cmd.task_ids:
        if not db.execute(
            "SELECT 1 FROM tasks WHERE owner=? AND task_id=?", (owner, task_id)
        ).fetchone():
            raise NotFound("未找到本人可用的研究事项")
    sources = state["inbox"]
    if isinstance(cmd, Link):
        item = next((s for s in sources if s["id"] == cmd.id), None)
        if item is None:
            raise NotFound("未找到本人收件箱资料")
        if set(cmd.task_ids) <= set(item["task_ids"]) and set(cmd.instruments) <= set(
            item["instruments"]
        ):
            return None
        return record

    prior = next((s for s in sources if s["locator"] == cmd.locator), None)
    text = canonical_body(cmd.text)
    if cmd.replaces_id is not None:
        if not prior or prior["id"] != cmd.replaces_id:
            raise Conflict("更正须引用该出处的最新版本")
        if canonical_body(prior["text"]) == text:
            return None
    elif any(canonical_body(s["text"]) == text for s in sources):
        return None
    record.update(
        id=state["version"] + 1, revision=prior["revision"] + 1 if prior else 1
    )
    return record


def related_to(item: dict, task_id: str, instrument: str) -> bool:
    """An explicit batch link narrows scope. Never guess using a company name."""
    if item["task_ids"]:
        return task_id in item["task_ids"]
    return canonical_instrument(instrument) in item["instruments"]


def check_inbox_references(db, owner: str, task_id: str, ids: list[int]) -> None:
    row = db.execute(
        "SELECT spec FROM tasks WHERE owner=? AND task_id=?", (owner, task_id)
    ).fetchone()
    symbol = json.loads(row["spec"])["instrument"]
    inbox = _snapshot(db, owner)["inbox"]
    visible = {
        s["id"] for s in inbox if s["is_latest"] and related_to(s, task_id, symbol)
    }
    if not set(ids) <= visible:
        raise Conflict("资料已更正或不属于当前批次，请刷新后重新选择")


class Portfolio:
    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def read(self, owner: str) -> dict:
        with self.store._access() as db:
            return _snapshot(db, owner)

    def submit(self, owner: str, command: PortfolioAction) -> dict:
        digest = fingerprint(command.model_dump(mode="json"))
        with self.store._access(write=True) as db:
            receipt = db.execute(
                "SELECT * FROM portfolio_receipts WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if receipt:
                if receipt["fingerprint"] != digest:
                    raise Conflict("请求编号已用于其他操作")
                return {
                    **_snapshot(db, owner, receipt["version"]),
                    "duplicate": bool(receipt["duplicate"]),
                }
            state = _snapshot(db, owner)
            if state["version"] != command.expected_version:
                raise Conflict("持仓或收件箱已更新，请刷新后再提交")
            event = _event(db, owner, state, command, datetime.now(UTC))
            if event is not None:
                db.execute(
                    "INSERT INTO portfolio_events VALUES(?,?,?,?)",
                    (
                        owner,
                        state["version"] + 1,
                        command.action,
                        json.dumps(event, ensure_ascii=False),
                    ),
                )
                state = _snapshot(db, owner)
            db.execute(
                "INSERT INTO portfolio_receipts VALUES(?,?,?,?,?)",
                (owner, command.request_id, digest, state["version"], event is None),
            )
            return {**state, "duplicate": event is None}
