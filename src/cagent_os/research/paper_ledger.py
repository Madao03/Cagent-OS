"""Manual synthetic MU buy rehearsals. No account, order submission or live price input."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field, field_validator

from .contracts import fingerprint
from .notebook import EventID, Operation
from .store import Conflict, NotFound, ResearchStore

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS paper_events (
        owner TEXT NOT NULL, task_id TEXT NOT NULL, version INTEGER NOT NULL,
        card_id INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('plan','fill','cancel')),
        quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 1000000),
        ref TEXT, price TEXT, at TEXT NOT NULL,
        CHECK((kind='fill')=(ref IS NOT NULL) AND (kind='fill')=(price IS NOT NULL)),
        PRIMARY KEY(owner,task_id,version), UNIQUE(owner,ref),
        FOREIGN KEY(owner,task_id,card_id) REFERENCES notebook_events(owner,task_id,version)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS paper_one_plan
       ON paper_events(owner,task_id,card_id) WHERE kind='plan'""",
    """CREATE TABLE IF NOT EXISTS paper_receipts (
        owner TEXT NOT NULL, request_id TEXT NOT NULL, task_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL, version INTEGER NOT NULL,
        duplicate INTEGER NOT NULL CHECK(duplicate IN (0,1)),
        PRIMARY KEY(owner,request_id),
        FOREIGN KEY(owner,task_id,version) REFERENCES paper_events(owner,task_id,version)
    )""",
)

Shares = Annotated[int, Field(strict=True, gt=0, le=1_000_000)]


class Plan(Operation):
    action: Literal["plan"]
    card_id: EventID
    planned: Shares


def _usd(value: Decimal) -> str:
    whole, _, fraction = format(value, "f").partition(".")
    return whole + "." + fraction.rstrip("0").ljust(2, "0")


class Fill(Operation):
    action: Literal["fill"]
    card_id: EventID
    ref: str = Field(min_length=1, max_length=96)
    price: str = Field(pattern=r"^(0|[1-9][0-9]{0,8})(\.[0-9]{1,6})?$")
    quantity: Shares

    @field_validator("price")
    @classmethod
    def positive_usd(cls, text: str) -> str:
        value = Decimal(text)
        if value <= 0:
            raise ValueError("模拟成交价须大于零")
        return _usd(value)


class Cancel(Operation):
    action: Literal["cancel"]
    card_id: EventID
    quantity: Shares


PaperAction = Annotated[Plan | Fill | Cancel, Field(discriminator="action")]


def _mu_task(db, owner, task_id):
    row = db.execute(
        "SELECT status,spec FROM tasks WHERE owner=? AND task_id=?", (owner, task_id)
    ).fetchone()
    if not row or json.loads(row["spec"])["instrument"] != "NASDAQ:MU":
        raise NotFound("未找到本人的 MU 演练事项")
    return row["status"]


def _check_card(db, owner, task_id, status, command):
    keys = (owner, task_id, command.card_id)
    row = db.execute(
        """SELECT payload FROM notebook_events WHERE owner=? AND task_id=?
           AND version=? AND kind='card'""",
        keys,
    ).fetchone()
    if not row:
        raise NotFound("找不到本事项的判断卡")
    # A rehearsal is never created from a judgment automatically. Closing
    # outstanding quantities is still allowed once the thesis is reviewed.
    if isinstance(command, Cancel):
        return
    if status == "cancelled" or json.loads(row["payload"])["decision"] == "abandon":
        raise Conflict("该研究事项已停止或判断已放弃")
    reviews = db.execute(
        """SELECT payload FROM notebook_events WHERE owner=? AND task_id=?
           AND version>? AND kind='review'""",
        keys,
    )
    if any(json.loads(r["payload"])["card_id"] == command.card_id for r in reviews):
        raise Conflict("判断已复盘，不可再建立计划或录入模拟成交")


def _snapshot(db, owner, task_id, through=2**63 - 1) -> dict:
    events = db.execute(
        """SELECT * FROM paper_events WHERE owner=? AND task_id=? AND version<=?
           ORDER BY version""",
        (owner, task_id, through),
    )
    plans = {}
    version = 0
    for event in events:
        key, qty, version = event["card_id"], event["quantity"], event["version"]
        if event["kind"] == "plan":
            plans[key] = {
                "card_id": key,
                "planned": qty,
                "filled": 0,
                "cancelled": 0,
                "remaining": qty,
                "average_price": None,
                "fills": [],
                "at": event["at"],
            }
            continue
        plan = plans[key]
        plan["remaining"] -= qty
        if event["kind"] == "cancel":
            plan["cancelled"] += qty
        else:
            plan["filled"] += qty
            plan["fills"].append({k: event[k] for k in ("ref", "quantity", "price", "at")})
    with localcontext(Context(prec=34, rounding=ROUND_HALF_UP)):
        for plan in plans.values():
            if plan["filled"]:
                total = sum(Decimal(f["price"]) * f["quantity"] for f in plan["fills"])
                plan["average_price"] = _usd((total / plan["filled"]).quantize(Decimal("0.000001")))
    return {"task_id": task_id, "version": version, "plans": list(reversed(plans.values()))}


def _same_fill(db, owner, task_id, command) -> bool:
    if not isinstance(command, Fill):
        return False
    row = db.execute(
        "SELECT task_id,card_id,price,quantity FROM paper_events WHERE owner=? AND ref=?",
        (owner, command.ref),
    ).fetchone()
    if not row:
        return False
    if tuple(row) != (task_id, command.card_id, command.price, command.quantity):
        raise Conflict("该模拟成交编号已用于不同记录")
    return True


class PaperLedger:
    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def read(self, owner: str, task_id: str) -> dict:
        with self.store._access() as db:
            _mu_task(db, owner, task_id)
            return _snapshot(db, owner, task_id)

    def submit(self, owner: str, task_id: str, command: PaperAction) -> dict:
        digest = fingerprint({"task_id": task_id, **command.model_dump(mode="json")})
        with self.store._access(write=True) as db:
            status = _mu_task(db, owner, task_id)
            receipt = db.execute(
                "SELECT * FROM paper_receipts WHERE owner=? AND request_id=?",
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
            duplicate = _same_fill(db, owner, task_id, command)
            if not duplicate:
                if command.expected_version != state["version"]:
                    raise Conflict("模拟台账已更新，请刷新后再提交")
                _check_card(db, owner, task_id, status, command)
                plan = next((p for p in state["plans"] if p["card_id"] == command.card_id), None)
                if isinstance(command, Plan):
                    if plan:
                        raise Conflict("本判断卡已有模拟计划")
                    quantity = command.planned
                else:
                    if not plan:
                        raise NotFound("请先手动建立模拟计划")
                    if command.quantity > plan["remaining"]:
                        raise Conflict("数量超过该计划剩余股数")
                    quantity = command.quantity
                fill = command if isinstance(command, Fill) else None
                db.execute(
                    "INSERT INTO paper_events VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        owner,
                        task_id,
                        state["version"] + 1,
                        command.card_id,
                        command.action,
                        quantity,
                        fill.ref if fill else None,
                        fill.price if fill else None,
                        datetime.now(UTC).isoformat(),
                    ),
                )
                state = _snapshot(db, owner, task_id)
            db.execute(
                "INSERT INTO paper_receipts VALUES(?,?,?,?,?,?)",
                (owner, command.request_id, task_id, digest, state["version"], duplicate),
            )
            return {**state, "duplicate": duplicate}
