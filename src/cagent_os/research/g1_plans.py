"""Private price conditions evaluated from confirmed bars. No execution authority."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import isfinite
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, StrictBool, field_validator, model_validator

from . import g1_market
from .contracts import Identifier, ManualPlan, Record, fingerprint
from .market_store import utc
from .notebook import EventID, Note, Operation
from .portfolio import Instrument, Portfolio, canonical_instrument
from .portfolio import _snapshot as portfolio_state
from .store import Conflict, NotFound, ResearchStore

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g1_plan_events (
        owner TEXT NOT NULL, version INTEGER NOT NULL, task_id TEXT NOT NULL,
        kind TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(owner,version), FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS g1_plan_checks (
        owner TEXT NOT NULL, plan_id INTEGER NOT NULL, ends_at TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(owner,plan_id,ends_at),
        FOREIGN KEY(owner,plan_id) REFERENCES g1_plan_events(owner,version)
    )""",
    """CREATE TABLE IF NOT EXISTS g1_plan_receipts (
        owner TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        version INTEGER NOT NULL, result TEXT NOT NULL, PRIMARY KEY(owner,request_id),
        FOREIGN KEY(owner,version) REFERENCES g1_plan_events(owner,version)
    )""",
)


class DecisionFields(Record):
    conviction: str = Field(default="", max_length=2000)
    margin: str = Field(default="", max_length=2000)
    reward: str = Field(default="", max_length=2000)
    timing: str = Field(default="", max_length=2000)
    exposure: str = Field(default="", max_length=2000)
    alternative: str = Field(default="", max_length=2000)


class CreatePlan(Operation):
    action: Literal["create"]
    task_id: Identifier
    create_topic: StrictBool = False
    instrument: Instrument
    lot_id: EventID | None = None
    threshold: str = Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,12})?$")
    relation: Literal["touch_above", "touch_below", "close_above", "close_below"]
    period: Literal["1d", "1w", "1mo"]
    expires_at: AwareDatetime
    thesis: Note
    invalidation: Note
    next_question: Note
    dimensions: DecisionFields = Field(default_factory=DecisionFields)

    @field_validator("threshold")
    @classmethod
    def positive(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("目标价须大于零")
        return value.rstrip("0").rstrip(".") if "." in value else value

    @field_validator("expires_at", mode="before")
    @classmethod
    def deadline(cls, value) -> datetime:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        return utc(value)

    @model_validator(mode="after")
    def touch_window(self) -> Self:
        if self.relation.startswith("touch") and self.period != "1d":
            raise ValueError("触及条件使用日线高低价")
        return self


class DecideTrigger(Operation):
    action: Literal["ack", "wait", "dismiss"]
    trigger_id: EventID
    note: str = Field(default="", max_length=2000)


class CancelPlan(Operation):
    action: Literal["cancel"]
    plan_id: EventID


PlanAction = Annotated[CreatePlan | DecideTrigger | CancelPlan, Field(discriminator="action")]


def _history(db, owner, through=2**63 - 1):
    plans, triggers = {}, {}
    version = 0
    for row in db.execute(
        "SELECT * FROM g1_plan_events WHERE owner=? AND version<=? ORDER BY version",
        (owner, through),
    ):
        version = row["version"]
        event = json.loads(row["payload"])
        if row["kind"] == "create":
            plans[version] = event
        elif row["kind"] == "cancel":
            plans[event["plan_id"]]["cancelled_at"] = event["at"]
        elif row["kind"] == "trigger":
            triggers[version] = dict(
                event, action=None, acted_at=None, note="", corrected=False, correction=None
            )
        elif row["kind"] == "correction":
            trigger = triggers[event["trigger_id"]]
            trigger.update(corrected=not event["met"], correction=event)
        else:
            triggers[event["trigger_id"]].update(event)
    return version, plans, triggers


def _append(db, owner, version, task_id, kind, payload):
    db.execute(
        "INSERT INTO g1_plan_events VALUES(?,?,?,?,?)",
        (owner, version, task_id, kind, json.dumps(payload, ensure_ascii=False)),
    )


def _lots(db, owner):
    return {p["lot_id"]: p for p in portfolio_state(db, owner)["positions"] if p["quantity"] != "0"}


def _create(db, owner, cmd, plan_id, market, now):
    if cmd.expires_at <= now:
        raise Conflict("有效期必须晚于当前时间")
    row = db.execute(
        "SELECT status,spec FROM tasks WHERE owner=? AND task_id=?", (owner, cmd.task_id)
    ).fetchone()
    if cmd.create_topic and row:
        raise Conflict("课题编号已存在，请重新选择研究事项")
    if not row and not cmd.create_topic:
        raise NotFound("未找到本人研究事项")
    if row and (
        row["status"] == "cancelled"
        or canonical_instrument(json.loads(row["spec"]).get("instrument", "")) != cmd.instrument
    ):
        raise Conflict("研究事项已停止或交易工具不一致")
    lot_id = cmd.lot_id
    # A task already bound to a specific holding cannot silently follow a
    # reopened lot, even if both the instrument and its display label match.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='brief_lots'").fetchone():
        bound = db.execute(
            """SELECT lot_id FROM brief_plans LEFT JOIN brief_lots USING(owner,task_id)
               WHERE owner=? AND task_id=? AND holding=1""",
            (owner, cmd.task_id),
        ).fetchone()
        if bound:
            if bound[0] is None or (lot_id is not None and lot_id != bound[0]):
                raise Conflict("研究事项绑定了其他持仓批次或缺少批次依据")
            lot_id = bound[0]
    quote = market.get(cmd.instrument) or {}
    currency = (
        g1_market.metadata(cmd.instrument)["currency"]
        if cmd.instrument in g1_market.SYMBOLS
        else None
    )
    if (
        currency
        and isinstance(quote, dict)
        and quote.get("instrument") == cmd.instrument
        and quote.get("currency")
        and quote["currency"] != currency
    ):
        raise Conflict("报价币种与该交易工具不一致")
    source = None
    if isinstance(quote, dict) and quote.get("instrument") == cmd.instrument:
        source = quote.get("source")
    lot = None
    if lot_id is not None:
        pos = _lots(db, owner).get(lot_id)
        if not pos or pos["instrument"] != cmd.instrument:
            raise NotFound("未找到该交易工具的有效持仓批次")
        if currency and pos["currency"] != currency:
            raise Conflict("持仓与目标价币种不一致")
        lot, currency = pos["lot"], pos["currency"]
    record = cmd.model_dump(
        mode="json", exclude={"action", "expected_version", "request_id", "create_topic"}
    )
    record.update(
        plan_id=plan_id,
        lot_id=lot_id,
        lot=lot,
        currency=currency,
        source=source,
        created_at=now.isoformat(),
        cancelled_at=None,
        expires_at=cmd.expires_at.isoformat(),
    )
    return record


def _stopped(plan, lots, cancelled_tasks, now):
    if plan["cancelled_at"] or plan["task_id"] in cancelled_tasks:
        return "cancelled", "计划或关联研究事项已停止"
    if plan["lot_id"] is not None and plan["lot_id"] not in lots:
        return "lot_closed", "原持仓批次已结束，重新建仓须另设计划"
    if now >= datetime.fromisoformat(plan["expires_at"]):
        return "expired", "计划已到期"
    return None


def _matches(plan, value):
    relation = plan["relation"]
    price, target = Decimal(str(value)), Decimal(plan["threshold"])
    if price == target:
        return relation.startswith("touch")
    return price > target if relation.endswith("above") else price < target


def _price(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("价格无效")
    return value


def _checks(plan, quote, start, now, expected):
    """Select each period's latest visible edition in scheduled order."""
    symbol, period = plan["instrument"], plan["period"]
    bars = {}
    for bar in quote["periods"][period]:
        if bar["closed"] is not True:
            continue
        end = utc(datetime.fromisoformat(bar["ends_at"]))
        if end not in expected:
            continue
        available = utc(datetime.fromisoformat(bar["available_at"]))
        if available > now:
            continue
        opened = utc(datetime.fromisoformat(bar["opened_at"]))
        revision = bar["revision"]
        if (
            bar.get("instrument", symbol) != symbol
            or bar.get("symbol", symbol) != symbol
            or bar.get("period", period) != period
            or bar.get("timeframe", period) != period
            or bar.get("source", quote["source"]) != quote["source"]
            or bar.get("currency", quote["currency"]) != quote["currency"]
            or opened != expected[end]
            or available < end
            or type(revision) is not int
            or not 0 < revision < 2**63
            or not _price(bar["low"]) <= _price(bar["close"]) <= _price(bar["high"])
            or not bar["low"] <= _price(bar["open"]) <= bar["high"]
        ):
            raise ValueError("行情口径不符")
        field = "close"
        # A high or low from a session already open at creation may have
        # happened before the plan. The later close is still attributable.
        if opened >= start and plan["relation"].startswith("touch"):
            field = "high" if plan["relation"] == "touch_above" else "low"
        check = {
            "opened_at": opened.isoformat(),
            "ends_at": end.isoformat(),
            "available_at": available.isoformat(),
            "source": quote["source"],
            "period": period,
            "currency": quote["currency"],
            "revision": revision,
            "field": field,
            "value": bar[field],
            "met": _matches(plan, bar[field]),
        }
        prev = bars.get(end)
        if prev and prev["revision"] == revision and prev != check:
            raise ValueError("修订号冲突")
        if not prev or prev["revision"] < revision:
            bars[end] = check
    return {end.isoformat(): bars.get(end) for end in expected}


def _coverage(plan, market, now):
    """Compare to the exchange schedule, including missing leading and trailing bars."""
    symbol, period = plan["instrument"], plan["period"]
    quote = market.get(symbol)
    if not isinstance(quote, dict) or quote.get("instrument") != symbol:
        return ("gap", "缺少该交易工具的同口径行情"), None, {}
    if quote.get("status") == "pending":
        return ("pending", "等待首次行情更新"), None, {}
    stale = quote.get("status") == "stale"
    issue = ("stale", "行情滞后，暂停判定") if stale else None
    if (
        quote.get("status") not in ("ok", "stale")
        or not isinstance(quote.get("source"), str)
        or not quote["source"]
    ):
        return issue or ("gap", "行情暂不可用，暂停判定"), None, {}
    if plan["currency"] and quote.get("currency") != plan["currency"]:
        return ("gap", "报价币种与计划不一致"), None, {}
    if plan.get("source") and plan["source"] != quote["source"]:
        return ("gap", "行情来源与计划不一致"), None, {}
    try:
        as_of = utc(datetime.fromisoformat(quote["as_of"]))
        if as_of > now:
            return ("stale", "行情时点与最近收盘不符"), None, {}
        if as_of != g1_market.last_closed(symbol, now):
            issue = ("stale", "行情时点与最近收盘不符")
        price = None if issue else _price(quote["price"])
        start = datetime.fromisoformat(plan["created_at"])
        deadline = datetime.fromisoformat(plan["expires_at"])
        expected = {}
        day = start.date()
        # Only the close has to fall within the observation window. Receipt
        # of a correction or the first catch-up poll can be later than expiry.
        while day <= min(as_of, deadline).date():
            if g1_market.session(symbol, day):
                opened, end = g1_market.bounds(symbol, period, day)
                if start < end <= as_of and end < deadline:
                    expected[end] = opened
            day += timedelta(days=1)
        if not expected:
            return issue, price, {}
        first, last = min(expected.values()), max(expected)
        if any(first < utc(datetime.fromisoformat(gap)) <= last for gap in quote.get("gaps", [])):
            issue = issue or ("gap", "计划有效期内缺少交易日数据")
        return issue, price, _checks(plan, quote, start, now, expected)
    except (KeyError, TypeError, ValueError, OverflowError):
        return ("gap", "行情记录不完整或交易时段不符"), None, {}


def _observations(db, owner, plan, market, now):
    issue, price, checks = _coverage(plan, market, now)
    if not checks:
        return issue, price, {}, []
    old = {
        r["ends_at"]: json.loads(r["payload"])
        for r in db.execute(
            "SELECT * FROM g1_plan_checks WHERE owner=? AND plan_id=?",
            (owner, plan["plan_id"]),
        )
    }
    if any(item["source"] != market[plan["instrument"]]["source"] for item in old.values()):
        return ("gap", "历史收盘记录与当前来源不一致"), None, {}, []
    changed = []
    for end, check in checks.items():
        previous = old.get(end)
        if check is None:
            if not previous:
                issue = issue or ("gap", "计划期间缺少已确认的收盘记录")
            checks[end] = previous
            continue
        if previous == check:
            continue
        if previous and (
            check["revision"] <= previous["revision"]
            or datetime.fromisoformat(check["available_at"])
            < datetime.fromisoformat(previous["available_at"])
        ):
            return ("gap", "行情版本冲突或来源改变"), None, {}, []
        changed.append(check)
    if issue:
        # A later hole cannot make an already revised trigger actionable.
        # Surface only replacements of known bars. Never start a new hit run
        # or mutate the worker's observations until coverage is complete.
        return issue, price, {}, [check for check in changed if check["ends_at"] in old]
    return None, price, checks, changed


def _cancelled_tasks(db, owner):
    return {
        row[0]
        for row in db.execute(
            "SELECT task_id FROM tasks WHERE owner=? AND status='cancelled'", (owner,)
        )
    }


def _result(version, plans, triggers):
    return {
        "version": version,
        "plans": list(reversed(plans.values())),
        "triggers": list(reversed(triggers.values())),
    }


def _receipt_context(result):
    # Only these fields depend on the clock, current portfolio and market.
    # Reuse immutable events instead of copying every private essay and
    # review into every subsequent command receipt.
    fields = ("price", "distance_pct", "state", "reason")
    return json.dumps(
        {
            "plans": [{key: p[key] for key in fields} for p in result["plans"]],
            "triggers": [t["still_met"] for t in result["triggers"]],
            "previews": {
                str(t["trigger_id"]): t["correction"]
                for t in result["triggers"]
                if (t["correction"] or {}).get("pending")
            },
        },
        ensure_ascii=False,
        allow_nan=False,
    )


def _replay(db, owner, receipt):
    context = json.loads(receipt["result"])
    if "version" in context:
        return context  # Older full-response receipt.
    result = _result(*_history(db, owner, receipt["version"]))
    for plan, fields in zip(result["plans"], context["plans"], strict=True):
        plan.update(fields)
    for trigger, met in zip(result["triggers"], context["triggers"], strict=True):
        trigger["still_met"] = met
        if revision := context.get("previews", {}).get(str(trigger["trigger_id"])):
            trigger.update(corrected=not revision["met"], correction=revision)
    return result


def _snapshot(db, owner, market, now):
    version, plans, triggers = _history(db, owner)
    lots, cancelled = _lots(db, owner), _cancelled_tasks(db, owner)
    for plan in plans.values():
        stopped = _stopped(plan, lots, cancelled, now)
        issue, price, _, changes = _observations(db, owner, plan, market, now)
        pending = {check["ends_at"]: check for check in changes}
        distance = None
        if price:
            distance = float((Decimal(plan["threshold"]) / Decimal(str(price)) - 1) * 100)
            if not isfinite(distance):
                distance = None
        plan.update(price=price, distance_pct=distance)
        status = ("watching", "等待新的收盘记录")
        for trigger in triggers.values():
            if trigger["plan_id"] != plan["plan_id"]:
                continue
            # A quote can be published while other symbols are still being
            # polled. Never advertise an invalidated alert as actionable in
            # that interval. Only the worker appends the durable correction.
            if revised := pending.get(trigger["ends_at"]):
                trigger.update(
                    corrected=not revised["met"],
                    correction=dict(revised, trigger_id=trigger["trigger_id"], pending=True),
                )
            trigger["still_met"] = _matches(plan, price) if price and not issue else None
            if trigger["corrected"]:
                continue
            if not trigger["action"]:
                status = ("triggered", "曾触发，等待本人复核")
            elif status[0] != "triggered":
                action = trigger["action"]
                reason = {"ack": "已确认", "wait": "继续等待", "dismiss": "已忽略本次提醒"}[action]
                status = (action, reason + "，条件解除后再次满足会重新提醒")
        if changes and status[0] != "triggered":
            status = ("pending", "已收到新行情，等待后台检查条件")
        plan["state"], plan["reason"] = stopped or issue or status
    return _result(version, plans, triggers)


def _evaluate_plan(db, owner, plan, triggers, checks, changed, now, version):
    plan_id, task = plan["plan_id"], plan["task_id"]
    delivered = {t["ends_at"]: t for t in triggers.values() if t["plan_id"] == plan_id}
    for check in changed:
        db.execute(
            """INSERT INTO g1_plan_checks VALUES(?,?,?,?)
               ON CONFLICT(owner,plan_id,ends_at) DO UPDATE SET payload=excluded.payload""",
            (owner, plan_id, check["ends_at"], json.dumps(check)),
        )
        # An amended bar can invalidate an alert without rewriting its receipt
        # or the owner's decision on the earlier version.
        trigger = delivered.get(check["ends_at"])
        if trigger:
            version += 1
            _append(
                db,
                owner,
                version,
                task,
                "correction",
                dict(check, trigger_id=trigger["trigger_id"], at=now.isoformat()),
            )

    # Rearm only after a miss. A late correction may move the start of a
    # contiguous hit earlier than its original notification.
    count = 0
    first = None
    notified = False
    for check in [*checks.values(), None]:
        if check and check["met"]:
            first = first or check
            notified |= check["ends_at"] in delivered
            continue
        if first and not notified:
            version += 1
            count += 1
            _append(
                db,
                owner,
                version,
                task,
                "trigger",
                dict(
                    first,
                    trigger_id=version,
                    plan_id=plan_id,
                    instrument=plan["instrument"],
                    task_id=task,
                    at=now.isoformat(),
                ),
            )
        first, notified = None, False
    return version, count


class Plans:
    def __init__(self, store: ResearchStore):
        self.store = store
        Portfolio(store)
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def read(self, owner: str, market: dict, *, now: datetime | None = None) -> dict:
        with self.store._access() as db:
            return _snapshot(db, owner, market, utc(now or datetime.now(UTC)))

    def submit(
        self, owner: str, command: PlanAction, market: dict, *, now: datetime | None = None
    ) -> dict:
        body = command.model_dump(mode="json")
        # False means an ordinary link, including receipts predating this option.
        if body.get("create_topic") is False:
            del body["create_topic"]
        digest = fingerprint(body)
        with self.store._access(write=True) as db:
            receipt = db.execute(
                "SELECT * FROM g1_plan_receipts WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if receipt:
                if receipt["fingerprint"] != digest:
                    raise Conflict("请求编号已用于其他操作")
                return _replay(db, owner, receipt)
            now = utc(now or datetime.now(UTC))
            version, plans, triggers = _history(db, owner)
            if command.expected_version != version:
                raise Conflict("计划或提醒已变化，请刷新后重试")
            version += 1
            if isinstance(command, CreatePlan):
                event = _create(db, owner, command, version, market, now)
                task = command.task_id
                if command.create_topic:
                    # The task uses the ordinary manual research contract. The
                    # complete hypothesis and question stay on the linked plan.
                    topic = ManualPlan(
                        kind="manual",
                        instrument=command.instrument,
                        question=command.next_question[:160],
                        judgment=command.thesis[:500],
                        lot=event["lot"],
                    )
                    self.store._insert_task(
                        db,
                        owner,
                        task,
                        topic.model_dump(mode="json", exclude_none=True),
                        command.request_id,
                    )
            elif isinstance(command, CancelPlan):
                plan = plans.get(command.plan_id)
                if not plan:
                    raise NotFound("未找到本人计划")
                if plan["cancelled_at"]:
                    raise Conflict("计划已经停止")
                event = {"plan_id": command.plan_id, "at": now.isoformat()}
                task = plan["task_id"]
            else:
                trigger = triggers.get(command.trigger_id)
                if not trigger:
                    raise NotFound("未找到本人提醒")
                if trigger["action"] or trigger["corrected"]:
                    raise Conflict("提醒已处理或因修订失效")
                plan = plans[trigger["plan_id"]]
                stopped = _stopped(plan, _lots(db, owner), _cancelled_tasks(db, owner), now)
                if stopped and stopped[0] != "expired":
                    raise Conflict(stopped[1])
                _, _, _, changes = _observations(db, owner, plan, market, now)
                if any(check["ends_at"] == trigger["ends_at"] for check in changes):
                    raise Conflict("提醒依据已修订，请等待后台核对后刷新")
                event = {
                    "trigger_id": command.trigger_id,
                    "action": command.action,
                    "note": command.note,
                    "acted_at": now.isoformat(),
                }
                task = trigger["task_id"]
            _append(db, owner, version, task, command.action, event)
            result = _snapshot(db, owner, market, now)
            db.execute(
                "INSERT INTO g1_plan_receipts VALUES(?,?,?,?,?)",
                (owner, command.request_id, digest, version, _receipt_context(result)),
            )
            return result

    def evaluate(
        self,
        market: dict,
        *,
        now: datetime | None = None,
        only_owner: str | None = None,
    ) -> int:
        """Run independently of browser sessions. Commit checks and alerts together."""
        count = 0
        with self.store._access(write=True) as db:
            now = utc(now or datetime.now(UTC))
            owners = (
                [only_owner]
                if only_owner is not None
                else [
                    r[0]
                    for r in db.execute("SELECT DISTINCT owner FROM g1_plan_events")
                ]
            )
            for owner in owners:
                version, plans, triggers = _history(db, owner)
                lots, cancelled = _lots(db, owner), _cancelled_tasks(db, owner)
                for plan in plans.values():
                    stopped = _stopped(plan, lots, cancelled, now)
                    if stopped and stopped[0] != "expired":
                        continue
                    issue, _, checks, changed = _observations(
                        db, owner, plan, market, now
                    )
                    if issue or not changed:
                        continue
                    version, new = _evaluate_plan(
                        db, owner, plan, triggers, checks, changed, now, version
                    )
                    count += new
        return count
