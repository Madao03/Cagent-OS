"""Private report decisions and explicit, reciprocal comparison in the local demo."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from sqlite3 import Connection
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from .contracts import Identifier, Record, Text, fingerprint
from .notebook import EventID, Note, Operation
from .portfolio import Instrument, canonical_instrument, related_to
from .portfolio import _snapshot as portfolio_state
from .store import Conflict, NotFound, ResearchStore

_PEER = {"demo-a": "demo-b", "demo-b": "demo-a"}
Trial = Annotated[
    str,
    Field(coerce_numbers_to_str=True, pattern=r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,6})?$"),
]
ForecastValue = Annotated[
    str,
    Field(strict=True, pattern=r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?$"),
]


class Forecast(Record):
    """Owner's projected revenue (USD millions), net margin (%) and shares (millions)."""

    revenue: ForecastValue
    margin: ForecastValue
    shares: ForecastValue

    @model_validator(mode="after")
    def check_inputs(self) -> Self:
        if Decimal(self.revenue) <= 0 or Decimal(self.shares) <= 0:
            raise ValueError("预测营收和股数须为正数")
        if not 0 < Decimal(self.margin) <= 100:
            raise ValueError("预测净利率须大于 0 且不超过 100%")
        return self

    @property
    def eps(self) -> Decimal:
        # Keep the full numerator and enough digits for a single rounding at the end.
        with localcontext(prec=50):
            net = Decimal(self.revenue) * Decimal(self.margin) / 100
            return (net / Decimal(self.shares)).quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_UP
            )


class Quote(Record):
    doc_id: EventID | None = None
    inbox_id: EventID | None = None
    quote: Annotated[
        str,
        StringConstraints(strip_whitespace=False, pattern=r"\S", max_length=1000),
    ]

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if bool(self.doc_id) == bool(self.inbox_id):
            raise ValueError("每段引文只对应一份原件")
        return self


class Save(Operation):
    action: Literal["save"]
    instrument: Instrument
    report_id: Identifier
    hypothesis: Note
    disproof: Note
    next_step: Note
    due: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    eps: Trial | None = None
    pe: Trial | None = None
    forecast: Forecast | None = None
    task_id: Identifier | None = None
    doc_id: EventID | None = None
    quotes: tuple[Quote, ...] = Field(default=(), max_length=8)
    divergence: Literal["", "fact", "interpretation", "valuation", "execution"] = ""
    divergence_note: str = Field(default="", max_length=2000)

    @field_validator("due")
    @classmethod
    def calendar_day(cls, value: str) -> str:
        return date.fromisoformat(value).isoformat()

    @model_validator(mode="after")
    def check_inputs(self) -> Self:
        if (self.eps is None) != (self.pe is None) or any(
            Decimal(v) <= 0 for v in (self.eps, self.pe) if v is not None
        ):
            raise ValueError("试算需要同时填写正数 EPS 和市盈率")
        if self.forecast and (
            self.eps is None or Decimal(self.eps) != self.forecast.eps
        ):
            raise ValueError("EPS 须与预测营收、净利率和股数推算出的每股收益一致")
        if any(q.doc_id and q.doc_id != self.doc_id for q in self.quotes):
            raise ValueError("引文须来自本次选定的公告版本")
        return self


class Share(Operation):
    action: Literal["share"]
    view_version: EventID
    view: Text
    include_trial: StrictBool = False


class Revoke(Operation):
    action: Literal["revoke"]
    view_version: EventID


MemoryAction = Annotated[Save | Share | Revoke, Field(discriminator="action")]


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()


def _private_view(db, owner, cmd: Save):
    """Validate references against the same snapshot in which the save commits."""
    if cmd.task_id:
        task = db.execute(
            "SELECT spec FROM tasks WHERE owner=? AND task_id=? AND status!='cancelled'",
            (owner, cmd.task_id),
        ).fetchone()
        symbol = json.loads(task["spec"]).get("instrument") if task else None
        if (
            not isinstance(symbol, str)
            or canonical_instrument(symbol) != cmd.instrument
        ):
            raise NotFound("未找到本人在该标的下的有效研究事项")

    doc = None
    if cmd.doc_id:
        doc = (
            _has_table(db, "brief_docs")
            and db.execute(
                """SELECT edition,document FROM brief_docs
               WHERE id=? AND symbol=? AND source='SEC EDGAR'""",
                (cmd.doc_id, cmd.instrument),
            ).fetchone()
        )
        if not doc:
            raise NotFound("未找到该标的的 SEC 公告版本")
    inbox = {}
    if any(q.inbox_id for q in cmd.quotes) and _has_table(db, "portfolio_events"):
        inbox = {
            item["id"]: item
            for item in portfolio_state(db, owner)["inbox"]
            if item["is_latest"] and related_to(item, cmd.task_id, cmd.instrument)
        }
    filing_text = json.loads(doc["document"])["text"] if doc else ""
    for ref in cmd.quotes:
        if ref.inbox_id and ref.inbox_id not in inbox:
            raise Conflict("收件箱原件已更正或不属于本人当前标的与事项")
        text = inbox[ref.inbox_id]["text"] if ref.inbox_id else filing_text
        if ref.quote not in text:
            raise Conflict("引文与所选版本原文不符")
    data = cmd.model_dump(
        mode="json", exclude={"action", "request_id", "expected_version"}
    )
    return dict(data, edition=doc["edition"] if doc else None)


def _publication(db, owner, cmd: Share | Revoke):
    if owner not in _PEER:
        raise Conflict("仅本地演示双人可对照")
    saved = db.execute(
        """SELECT instrument,report_id,payload FROM g3_memory
           WHERE owner=? AND version=? AND action='save'""",
        (owner, cmd.view_version),
    ).fetchone()
    if not saved:
        raise NotFound("未找到本人的判断版本")
    context = saved["instrument"], saved["report_id"]
    latest = db.execute(
        """SELECT action,view_version FROM g3_memory
           WHERE owner=? AND instrument=? AND report_id=? ORDER BY version DESC LIMIT 1""",
        (owner, *context),
    ).fetchone()
    if latest["view_version"] != cmd.view_version:
        raise Conflict("判断已更新，请重新选择最新版本")
    if (latest["action"] == "share") != isinstance(cmd, Revoke):
        raise Conflict("该版本的分享状态已改变，请刷新")
    if isinstance(cmd, Revoke):
        return context, {}

    # A separate, manually written summary. Never copy the private view or its citations.
    trial = json.loads(saved["payload"]) if cmd.include_trial else {}
    if cmd.include_trial and not trial["eps"]:
        raise Conflict("该版本没有保存估值试算")
    return context, {"view": cmd.view, "eps": trial.get("eps"), "pe": trial.get("pe")}


def _active_shares(db, owner):
    # Each save supersedes all earlier grants for just this instrument and report.
    rows = db.execute(
        """SELECT instrument,report_id,view_version,at,payload FROM g3_memory s
           WHERE owner=? AND action='share' AND NOT EXISTS (
             SELECT 1 FROM g3_memory n WHERE n.owner=s.owner AND n.instrument=s.instrument
             AND n.report_id=s.report_id AND n.version>s.version)
           ORDER BY version DESC""",
        (owner,),
    )
    result = {}
    for row in rows:
        key = row["instrument"], row["report_id"]
        data = json.loads(row["payload"])
        result[key] = {
            "instrument": key[0],
            "report_id": key[1],
            "view_version": row["view_version"],
            "at": row["at"],
            "view": data["view"],
            "eps": data["eps"],
            "pe": data["pe"],
        }
    return result


def _version(db, owner):
    return db.execute(
        "SELECT COALESCE(MAX(version),0) FROM g3_memory WHERE owner=?", (owner,)
    ).fetchone()[0]


class Memory:
    """Each owner's commands form an append-only log, including share and revoke receipts."""

    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS g3_memory (
                owner TEXT NOT NULL, version INTEGER NOT NULL, request_id TEXT NOT NULL,
                digest TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('save','share','revoke')),
                instrument TEXT NOT NULL, report_id TEXT NOT NULL, view_version INTEGER NOT NULL,
                at TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,version), UNIQUE(owner,request_id),
                FOREIGN KEY(owner,view_version) REFERENCES g3_memory(owner,version))""")
            db.execute("""CREATE INDEX IF NOT EXISTS g3_memory_report
                         ON g3_memory(owner,instrument,report_id,version)""")

    def read(self, owner: str) -> dict:
        with self.store._access() as db:
            mine = _active_shares(db, owner)
            items = {}
            for row in db.execute(
                """SELECT version,at,payload FROM g3_memory WHERE owner=? AND action='save'
                   ORDER BY version DESC""",
                (owner,),
            ):
                data = dict(
                    json.loads(row["payload"]), version=row["version"], at=row["at"]
                )
                key = data["instrument"], data["report_id"]
                if key in items:
                    items[key]["history"].append(data)
                else:
                    items[key] = dict(data, history=[], shared=mine.get(key))
            peer = _active_shares(db, _PEER[owner]) if mine and owner in _PEER else {}
            return {
                "version": _version(db, owner),
                "items": list(items.values()),
                "shared": [summary for key, summary in peer.items() if key in mine],
            }

    def submit(
        self,
        owner: str,
        command: MemoryAction,
        *,
        now: datetime | None = None,
        validate: Callable[[Connection, str, Save], None] | None = None,
    ) -> dict:
        request = command.model_dump(mode="json")
        if isinstance(command, Save) and command.forecast is None:
            request.pop("forecast")  # Keep pre-forecast receipts replayable.
        digest = fingerprint(request)
        with self.store._access(write=True) as db:
            old = db.execute(
                "SELECT version,digest FROM g3_memory WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("请求编号已用于其他操作")
                return {"version": old["version"]}
            version = _version(db, owner)
            if version != command.expected_version:
                raise Conflict("判断已更新，请刷新后再操作")
            version += 1
            if isinstance(command, Save):
                # A retry keeps its receipt even if the report catalog has changed.
                if validate is not None:
                    validate(db, owner, command)
                context = command.instrument, command.report_id
                view_version = version
                payload = _private_view(db, owner, command)
            else:
                context, payload = _publication(db, owner, command)
                view_version = command.view_version
            at = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
            db.execute(
                "INSERT INTO g3_memory VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    owner,
                    version,
                    command.request_id,
                    digest,
                    command.action,
                    *context,
                    view_version,
                    at,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            return {"version": version}
