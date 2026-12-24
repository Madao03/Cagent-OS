"""Personal, append-only decision records. No position mutation or trading authority."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import g4_guidance, g4_origins
from .contracts import Identifier, ManualPlan, Record, Text, fingerprint
from .g4_guidance import Rule
from .g4_origins import Origin
from .g4_scenarios import Scenario, evaluate
from .g4b_import import Amount
from .notebook import EventID, Note, Operation
from .portfolio import Instrument
from .portfolio import _snapshot as portfolio_state
from .store import Conflict, NotFound

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g4_events(
        owner TEXT NOT NULL, plan INTEGER NOT NULL, seq INTEGER NOT NULL,
        kind TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(owner,plan,seq))""",
    """CREATE TABLE IF NOT EXISTS g4_receipts(
        owner TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
        response TEXT NOT NULL, PRIMARY KEY(owner,request_id))""",
)
Choice = Literal[
    "hold",
    "wait",
    "watch",
    "add",
    "reduce",
    "replace",
    "study",
    "skip",
    "reject",
    "abandon",
]
_CLOSED = {"skip", "reject", "abandon", "study"}
_ACTION = {"wait", "hold", "watch", "add", "reduce", "replace"}


class ExecutionPlan(Record):
    """Optional assumptions fixed before observing any returns."""

    side: Literal["buy", "sell"] | None = None
    qty: Amount | None = None
    price: Amount | None = None
    capital: Amount | None = None
    expires_on: date | None = None
    benchmark_cost: Amount | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.qty == 0 or self.price == 0:
            raise ValueError("计划数量与价格需为正")
        return self


class Terms(Record):
    thesis: Note
    waiting_for: str = Field(default="", max_length=500)
    disproof: str = Field(default="", max_length=2000)
    horizon: date | None = None
    review_on: date | None = None
    benchmark: str = Field(default="", max_length=96)
    funding: str = Field(default="", max_length=300)
    unchanged: str = Field(default="", max_length=500)
    rule: Rule | None = None
    scenario: Scenario = Field(default_factory=Scenario)
    execution: ExecutionPlan | None = None

    @model_validator(mode="after")
    def valid(self):
        if (
            self.execution
            and self.execution.expires_on
            and self.horizon
            and self.execution.expires_on > self.horizon
        ):
            raise ValueError("计划等待截止不能晚于复盘期限")
        if self.review_on and self.horizon and self.review_on > self.horizon:
            raise ValueError("复核日不能晚于计划期限")
        return self


class Start(Operation):
    action: Literal["start"]
    expected_version: Literal[0]
    instrument: Instrument
    lot_id: EventID | None = None
    book_version: int = Field(strict=True, ge=0, lt=2**63)
    words: Note
    intent: Choice
    terms: Terms
    origin: Origin | None = None
    price_plan: EventID | None = None
    quick: bool = False


class OnPlan(Operation):
    plan: EventID


class Confirm(OnPlan):
    action: Literal["confirm"]
    choice: Choice
    terms: Terms
    reason: str = Field(default="", max_length=2000)
    book_version: int = Field(strict=True, ge=0, lt=2**63)
    # A pending note has no effect unless its exact version is acknowledged.
    proposal: EventID | None = None


class Ask(OnPlan):
    action: Literal["ask"]
    question: str = Field(min_length=1, max_length=160)


class Supply(OnPlan):
    action: Literal["supply"]
    task_id: Identifier
    locator: Text
    observation: Note
    proposed: Note
    published_at: date | None = None
    memory_version: EventID | None = None


class Exercise(OnPlan):
    action: Literal["exercise"]
    case: Literal["base", "gap", "hit", "clear"]


Command = Annotated[
    Start | Confirm | Ask | Supply | Exercise, Field(discriminator="action")
]


def _terms(terms):
    # Do not change pre-04B receipts when no execution assumptions were provided.
    data = terms.model_dump(mode="json")
    if data["execution"] is None:
        data.pop("execution")
    return data


def _dump(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _read(db, owner):
    plans = {}
    for r in db.execute(
        "SELECT * FROM g4_events WHERE owner=? ORDER BY plan,seq", (owner,)
    ):
        p = plans.setdefault(
            r["plan"],
            {
                "id": r["plan"],
                "version": 0,
                "revision": 0,
                "initial": None,
                "active": None,
                "fact": None,
                "request": None,
                "proposal": None,
                "history": [],
            },
        )
        data = json.loads(r["payload"])
        kind = r["kind"]
        p["version"] = r["seq"]
        p["at"] = r["at"]
        p["history"].append(
            {"kind": kind, "seq": r["seq"], "at": r["at"], "data": data}
        )
        if kind == "start":
            p.update(
                initial=data,
                instrument=data["instrument"],
                lot_id=data["lot_id"],
                lot=data["lot"],
            )
        elif kind == "confirm":
            p.update(
                active=data,
                revision=data["revision"],
                request=None,
                proposal=None,
                fact=None,
            )
        elif kind == "evidence":
            p["fact"] = data
        elif kind == "ask":
            p["request"] = data
        elif kind == "supply":
            p["proposal"] = data
    return plans


def _append(db, owner, pid, seq, kind, now, payload):
    db.execute(
        "INSERT INTO g4_events VALUES(?,?,?,?,?,?)",
        (owner, pid, seq, kind, now.isoformat(), _dump(payload)),
    )


def _receipt(db, owner, cmd, digest):
    row = db.execute(
        "SELECT digest,response FROM g4_receipts WHERE owner=? AND request_id=?",
        (owner, cmd.request_id),
    ).fetchone()
    if row:
        if row[0] != digest:
            raise Conflict("请求编号已使用，请核对原回执")
        return json.loads(row[1])


def _lot(book, instrument, lot_id):
    if lot_id is None:
        return None
    return next(
        (
            r
            for r in book["positions"]
            if r["lot_id"] == lot_id
            and r["instrument"] == instrument
            and not r["is_cash"]
        ),
        None,
    )


def _phase(p, book, now):
    if p["lot_id"] and not _lot(book, p["instrument"], p["lot_id"]):
        return "exited"
    a = p["active"]
    if not a:
        return "initial"
    if a["choice"] in _CLOSED:
        return a["choice"]
    if p["proposal"]:
        return "ready"
    if p["request"]:
        return "pending"
    if p["fact"] and p["fact"]["state"] != "quiet":
        return p["fact"]["state"]
    t = a["terms"]
    if any(t[k] and t[k] <= now.date().isoformat() for k in ("horizon", "review_on")):
        return "due"
    if t["rule"]:
        return "watching" if not p["fact"] else "quiet"
    if t["review_on"] or t["horizon"]:
        return "scheduled"
    return "record"


def _frame(instrument, lot_id, terms, market, book, now, synthetic=False):
    if synthetic:
        if terms.rule or lot_id:
            raise Conflict("演练来源不可关联持仓或公开监控")
        market, book = {}, {"positions": [], "totals": [], "version": book["version"]}
    lot = _lot(book, instrument, lot_id)
    if lot_id and not lot:
        raise Conflict("该批次已退出或与当前工具不一致")
    if lot and datetime.fromisoformat(lot["as_of"]) > now:
        raise Conflict("持仓快照晚于决策时点")
    if terms.rule and instrument not in {"NASDAQ:MU", "NASDAQ:AMD", "NASDAQ:NVDA"}:
        raise Conflict("该工具未接入可核验的毛利率指引")
    horizon = terms.horizon.isoformat() if terms.horizon else None
    evaluation = evaluate(
        terms.scenario,
        instrument=instrument,
        lot_id=lot_id,
        market=market,
        book=book,
        now=now,
        horizon=horizon,
    )
    benchmark = market.get(terms.benchmark)
    mark = None
    if benchmark and benchmark.get("status") == "ok":
        mark = {
            k: benchmark.get(k)
            for k in ("instrument", "currency", "price", "as_of", "source")
        }
        bars = benchmark["periods"]["1d"]
        if bars:
            mark["available_at"] = bars[-1].get("available_at")
        if (
            not bars
            or not mark.get("available_at")
            or datetime.fromisoformat(mark["available_at"]) > now
            or not bars[-1].get("closed")
            or mark["as_of"] != bars[-1]["ends_at"]
            or mark["price"] != bars[-1]["close"]
        ):
            mark = None
    return {
        "lot": lot,
        "evaluation": evaluation,
        "benchmark_mark": mark,
        "unchanged": terms.unchanged
        or ("保持该批次 " + str(lot["quantity"]) + " 单位" if lot else "继续空仓观察"),
    }


def _valid_dates(terms, now):
    if (
        terms.execution
        and terms.execution.expires_on
        and terms.execution.expires_on <= now.date()
    ):
        raise Conflict("计划等待截止须在确认时点之后")
    if any(d and d < now.date() for d in (terms.horizon, terms.review_on)):
        raise Conflict("请检查已过去的复核日或持有期限")


def _initial(db, owner, cmd, book, prices, market, now):
    if cmd.instrument.startswith("CASH:"):
        raise Conflict("现金只用于对照")
    if cmd.quick and cmd.intent not in {"study", "skip", "reject"}:
        raise Conflict("此次动作需要本人确认")
    origin = (
        g4_origins.freeze(db, owner, cmd.instrument, cmd.origin, now)
        if cmd.origin
        else None
    )
    if (
        origin
        and origin["lot_required"]
        and (not origin["bound_lot_id"] or origin["bound_lot_id"] != cmd.lot_id)
    ):
        raise Conflict("原研究绑定了另一批次或原批次已退出")
    if origin and origin.get("synthetic") and (cmd.lot_id or cmd.price_plan):
        raise Conflict("合成候选只可独立演练，不能绑定持仓")
    price = None
    if cmd.price_plan:
        price = next(
            (
                p
                for p in prices["plans"]
                if p["plan_id"] == cmd.price_plan
                and p["instrument"] == cmd.instrument
                and p["lot_id"] == cmd.lot_id
                and p["state"] not in ("cancelled", "lot_closed", "expired")
            ),
            None,
        )
        if not price:
            raise Conflict("价格提醒与本人、标的或持仓批次不符")
    if not cmd.quick:
        _valid_dates(cmd.terms, now)
    frame = _frame(
        cmd.instrument,
        cmd.lot_id,
        cmd.terms,
        market,
        book,
        now,
        bool(origin and origin["synthetic"]),
    )
    if origin and origin["kind"] == "strategy":
        initial = db.execute(
            """SELECT note,at FROM g2_actions WHERE owner=? AND edition=?
            AND instrument=? AND kind='strategy' AND action='initial' AND at<=? ORDER BY version LIMIT 1""",
            (owner, origin["version"], cmd.instrument, now.isoformat()),
        ).fetchone()
        origin["signal_initial"] = dict(initial) if initial else None
    review = origin.get("review") if origin else None
    if not review:
        review = {
            "source": "本机完整性检查",
            "at": now.isoformat(),
            "checks": [],
            "grade": "待本人核对",
        }
    return {
        "words": cmd.words,
        "choice": cmd.intent,
        "at": now.isoformat(),
        "origin": origin,
        "price_plan": price,
        "instrument": cmd.instrument,
        "lot_id": cmd.lot_id,
        "lot": frame["lot"]["lot"] if frame["lot"] else "空仓观察",
        "terms": _terms(cmd.terms),
        "frame": frame,
        "review": review,
    }


def _final(p, choice, terms, reason, book, market, now):
    prior = p["active"] or p["initial"]
    if p["active"] and p["active"]["choice"] in _CLOSED:
        raise Conflict("这项决定已结束，请保留历史")
    if choice in _ACTION:
        _valid_dates(terms, now)
        origin = p["initial"]["origin"] or {}
        signal = (
            origin.get("strategy", {}).get("signal")
            or origin.get("upstream", {}).get("signal")
            or {}
        )
        if signal.get("state") in {"invalidated", "pending", "expired", "paused"}:
            raise Conflict("信号失效、暂停或缺数，只能保留研究、跳过或否决")
    data = _terms(terms)
    if (
        p["active"] or prior["choice"] != choice or data != prior["terms"]
    ) and not reason:
        raise Conflict("请写下本次确认或改判的依据")
    return {
        "revision": p["revision"] + 1,
        "terms": data,
        "choice": choice,
        "reason": reason,
        "at": now.isoformat(),
        "proposal": p["proposal"],
        "evidence": p["fact"],
        "frame": _frame(
            p["instrument"],
            p["lot_id"],
            terms,
            market,
            book,
            now,
            (p["initial"]["origin"] or {}).get("synthetic", False),
        ),
    }


class Decisions:
    def __init__(self, store, desk, *, exercise=False):
        self.store = store
        self.desk = desk
        self.exercise = exercise
        self.problem = False
        self.member_problems = set()
        with store._access(write=True) as db:
            for sql in _SCHEMA:
                db.execute(sql)

    def read(self, owner, book, now):
        with self.store._access() as db:
            plans = list(_read(db, owner).values())
            for p in plans:
                p["state"] = _phase(p, book, now)
        return {
            "items": plans,
            "exercise": self.exercise,
            "problem": self.problem or owner in self.member_problems,
        }

    @staticmethod
    def _check(db, owner, p, now, case=None):
        a = p["active"]
        if not a or a["choice"] in _CLOSED or not a["terms"]["rule"]:
            return False
        spec = Rule.model_validate(a["terms"]["rule"])
        since = datetime.fromisoformat(a["at"])
        # A monitoring deadline is the first instant of the selected UTC date.
        recorded_at = now
        end = a["terms"]["horizon"]
        if end:
            cutoff = datetime.combine(date.fromisoformat(end), time.min, UTC)
            if case and now >= cutoff:
                raise Conflict("这项演练已经到期")
            now = min(now, cutoff - timedelta(microseconds=1))
        if now < since:
            return False
        if case:
            ev = g4_guidance.exercise(spec, case, now)
        else:
            ev = g4_guidance.check(db, p["instrument"], spec, since, now)
        if not ev:
            return False
        for event in p["history"]:
            if event["kind"] != "evidence":
                continue
            old = event["data"]
            if old["evidence_key"] == ev["evidence_key"]:
                return False
            if (
                case
                and old["event_id"] == ev["event_id"]
                and old["version"] > ev["version"]
            ):
                raise Conflict("不能用早期演练版本覆盖新证据")
        _append(db, owner, p["id"], p["version"] + 1, "evidence", recorded_at, ev)
        return True

    def poll(self):
        """Use the existing SEC archive. A read or a restart never issues a second alert."""
        if self.exercise:
            return
        now = self.desk.clock().astimezone(UTC)
        members = getattr(self.desk, "members", None)
        if members is None:
            with self.store._access(write=True) as db:
                owners = [
                    r[0] for r in db.execute("SELECT DISTINCT owner FROM g4_events")
                ]
                for owner in owners:
                    self._poll_owner(db, owner, now)
            return
        for owner in members.owners():
            try:
                with members.guard(owner), self.store._access(write=True) as db:
                    self._poll_owner(db, owner, now)
                self.member_problems.discard(owner)
            except Exception:  # noqa: BLE001 - one failed recheck cannot stop other owners
                self.member_problems.add(owner)

    def _poll_owner(self, db, owner, now):
        active = {
            (r["instrument"], r["lot_id"])
            for r in portfolio_state(db, owner)["positions"]
            if r["quantity"] != "0"
        }
        for p in _read(db, owner).values():
            if p["lot_id"] and (p["instrument"], p["lot_id"]) not in active:
                continue
            if datetime.fromisoformat(p["at"]) > now:
                continue
            self._check(db, owner, p, now)

    def submit(self, owner, cmd, *, at=None):
        body = cmd.model_dump(mode="json")
        if isinstance(cmd, (Start, Confirm)):
            body["terms"] = _terms(cmd.terms)
        digest = fingerprint(body)
        with self.store._lock:
            with self.store._access() as db:
                old = _receipt(db, owner, cmd, digest)
                if old:
                    return old
            now = (at or self.desk.clock()).astimezone(UTC)
            market = self.desk.quotes(now)
            book = self.desk.book.snapshot(owner, market, now=now)
            prices = self.desk.plans.read(owner, market, now=now)
            with self.store._access(write=True) as db:
                plans = _read(db, owner)
                if isinstance(cmd, Start):
                    if cmd.book_version != book["version"]:
                        raise Conflict("持仓或材料已更新，请先刷新")
                    pid = max(plans, default=0) + 1
                    initial = _initial(db, owner, cmd, book, prices, market, now)
                    _append(db, owner, pid, 1, "start", now, initial)
                    if cmd.quick:
                        p = _read(db, owner)[pid]
                        final = _final(
                            p, cmd.intent, cmd.terms, cmd.words, book, market, now
                        )
                        _append(db, owner, pid, 2, "confirm", now, final)
                else:
                    pid = cmd.plan
                    p = plans.get(pid)
                    if not p:
                        raise NotFound("没有这笔决定")
                    if cmd.expected_version != p[
                        "version"
                    ] or now < datetime.fromisoformat(p["at"]):
                        raise Conflict("决定已有新版本，请刷新后复核")
                    if _phase(p, book, now) in _CLOSED | {"exited"}:
                        raise Conflict("这笔决定已结束")
                    if isinstance(cmd, Confirm):
                        if cmd.book_version != book["version"]:
                            raise Conflict("持仓或材料已更新，请先刷新")
                        if cmd.proposal != (p["proposal"] or {}).get("seq"):
                            raise Conflict("请先核对本次补证")
                        if (
                            p["request"]
                            and not p["proposal"]
                            and cmd.choice not in _CLOSED
                        ):
                            raise Conflict("补证尚未返回，请先完成研究问题")
                        final = _final(
                            p, cmd.choice, cmd.terms, cmd.reason, book, market, now
                        )
                        _append(db, owner, pid, p["version"] + 1, "confirm", now, final)
                    elif isinstance(cmd, Exercise):
                        if (
                            not self.exercise
                            or p["instrument"] != "NASDAQ:MU"
                            or not p["active"]
                            or not p["active"]["terms"]["rule"]
                        ):
                            raise Conflict("只能在独立的 MU 指引演练中投递")
                        self._check(db, owner, p, now, cmd.case)
                    elif isinstance(cmd, Ask):
                        if not p["active"] or p["request"]:
                            raise Conflict("请针对已确认决定逐项补证")
                        seq = p["version"] + 1
                        tid = f"g4-{pid}-{seq}"
                        task = ManualPlan(
                            kind="manual",
                            instrument=p["instrument"],
                            lot=p["lot"],
                            question=cmd.question,
                            judgment=p["active"]["terms"]["thesis"][:500],
                        )
                        self.store._insert_task(
                            db,
                            owner,
                            tid,
                            task.model_dump(mode="json"),
                            "request-" + tid,
                        )
                        _append(
                            db,
                            owner,
                            pid,
                            seq,
                            "ask",
                            now,
                            {
                                "task_id": tid,
                                "question": cmd.question,
                                "revision": p["revision"],
                            },
                        )
                    elif isinstance(cmd, Supply):
                        if not p["request"] or p["request"]["task_id"] != cmd.task_id:
                            raise Conflict("补证与原课题不一致")
                        if cmd.published_at and cmd.published_at > now.date():
                            raise Conflict("证据公开日不能在未来")
                        row = db.execute(
                            "SELECT status FROM tasks WHERE owner=? AND task_id=?",
                            (owner, cmd.task_id),
                        ).fetchone()
                        if not row or row[0] == "cancelled":
                            raise Conflict("请检查原课题状态")
                        source = None
                        if cmd.memory_version:
                            source = g4_origins.freeze(
                                db,
                                owner,
                                p["instrument"],
                                Origin(kind="memory", version=cmd.memory_version),
                                now,
                            )
                            if source["task_id"] != cmd.task_id:
                                raise Conflict("研究判断没有关联这条补证课题")
                        seq = p["version"] + 1
                        _append(
                            db,
                            owner,
                            pid,
                            seq,
                            "supply",
                            now,
                            {
                                "seq": seq,
                                "task_id": cmd.task_id,
                                "locator": cmd.locator,
                                "observation": cmd.observation,
                                "proposed": cmd.proposed,
                                "memory": source,
                                "published_at": cmd.published_at.isoformat()
                                if cmd.published_at
                                else None,
                                "available_at": now.isoformat(),
                            },
                        )
                stored = _read(db, owner)[pid]
                result = {
                    "plan": pid,
                    "version": stored["version"],
                    "revision": stored["revision"],
                    "task_id": (stored["request"] or {}).get("task_id"),
                }
                db.execute(
                    "INSERT INTO g4_receipts VALUES(?,?,?,?)",
                    (owner, cmd.request_id, digest, _dump(result)),
                )
                return result
