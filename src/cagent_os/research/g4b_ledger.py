"""Append-only simulation records. Never modifies a position, decision or broker."""

from __future__ import annotations

import json
from datetime import UTC, datetime, time
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator

from .contracts import Identifier, Instant, Record, fingerprint
from .g4b_import import Batch, parse
from .g4b_outcomes import evaluate
from .g4b_reconcile import project
from .notebook import EventID, Note, Operation
from .store import Conflict, NotFound

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g4b_events (
         owner TEXT NOT NULL, account TEXT NOT NULL, venue TEXT NOT NULL,
         plan INTEGER NOT NULL, revision INTEGER NOT NULL, lot INTEGER,
         seq INTEGER NOT NULL, event_id TEXT NOT NULL, at TEXT NOT NULL, ingested TEXT NOT NULL,
         payload TEXT NOT NULL, PRIMARY KEY(owner,account,venue,event_id),
         UNIQUE(owner,account,venue,plan,revision,seq))""",
    """CREATE INDEX IF NOT EXISTS g4b_by_lot ON g4b_events(owner,account,venue,lot)""",
    """CREATE TABLE IF NOT EXISTS g4b_repeats (
         owner TEXT NOT NULL, account TEXT NOT NULL, venue TEXT NOT NULL,
         event_id TEXT NOT NULL, seen TEXT NOT NULL,
         FOREIGN KEY(owner,account,venue,event_id) REFERENCES g4b_events(owner,account,venue,event_id))""",
    """CREATE TABLE IF NOT EXISTS g4b_receipts (
         owner TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL, response TEXT NOT NULL,
         PRIMARY KEY(owner,request_id))""",
    """CREATE TABLE IF NOT EXISTS g4b_reviews (
         owner TEXT NOT NULL, account TEXT NOT NULL, venue TEXT NOT NULL, plan INTEGER NOT NULL,
         revision INTEGER NOT NULL, number INTEGER NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL,
         PRIMARY KEY(owner,account,venue,plan,revision,number))""",
)
_SCOPE = "owner=? AND account=? AND venue=? AND plan=? AND revision=?"
_CLOSED = {"skip", "reject", "study", "abandon"}


class Scope(Record):
    plan: EventID
    revision: EventID
    account: Identifier
    venue: Identifier
    at: Instant | None = None
    known_at: Instant | None = None

    @field_validator("at", "known_at", mode="wrap")
    @classmethod
    def valid_instant(cls, value, handler):
        try:
            return handler(value)
        except OverflowError as exc:
            raise ValueError("时间超出可回放的 UTC 日期范围") from exc


class Review(Operation):
    expected_basis: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    plan: EventID
    revision: EventID
    account: Identifier
    venue: Identifier
    review_version: int = Field(strict=True, ge=0, lt=2**63)
    research: Literal["supported", "refuted", "unclear"]
    planning: Literal["fit", "adjust", "unclear"]
    execution: Literal["matched", "deviated", "none", "unclear"]
    reason: Note
    follow_up: str = Field(default="", max_length=1000)


def _time(s):
    if isinstance(s, str):
        s = datetime.fromisoformat(s)
    if s.utcoffset() is None:
        raise ValueError("时点须带时区")
    return s.astimezone(UTC)


def _iso(t):
    return _time(t).isoformat(timespec="microseconds")


def _dump(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _frozen(db, scope, at, known_at):
    owner, _, _, plan, revision = scope
    rows = db.execute(
        """SELECT kind,at,payload FROM g4_events WHERE owner=? AND plan=?
            AND kind IN ('start','confirm') ORDER BY seq""",
        (owner, plan),
    )
    initial = active = next_at = None
    for row in rows:
        data = json.loads(row["payload"])
        if row["kind"] == "start":
            initial = data
        elif data["revision"] == revision:
            active = data
        elif data["revision"] == revision + 1:
            next_at = _time(row["at"])
    if not active or not initial or _time(active["at"]) > min(at, known_at):
        raise NotFound("当前时点找不到本人已确认的这版决定")
    return {
        "instrument": initial["instrument"],
        "lot": initial["lot"],
        "lot_id": initial["lot_id"],
        "words": initial["words"],
        "initial_at": initial["at"],
        "intent": initial["choice"],
        "active": active,
        "synthetic": bool((initial.get("origin") or {}).get("synthetic")),
    }, next_at


def _visible(db, scope, at, known_at):
    raw = []
    for row in db.execute(
        f"""SELECT seq,payload,ingested FROM g4b_events WHERE {_SCOPE}
              AND at<=? AND ingested<=? ORDER BY seq""",
        (*scope, _iso(at), _iso(known_at)),
    ):
        raw.append(
            dict(
                json.loads(row["payload"]), seq=row["seq"], ingested_at=row["ingested"]
            )
        )
    replaced = {e["replaces"]: e["event_id"] for e in raw if e.get("replaces")}
    for e in raw:
        if e["event_id"] in replaced:
            e["replaced_by"] = replaced[e["event_id"]]
    return raw, [e for e in raw if "replaced_by" not in e]


def _other_reports(db, scope, lot, at, known):
    rows = db.execute(
        """SELECT payload FROM g4b_events WHERE owner=? AND account=?
           AND venue=? AND lot=? AND at<=? AND ingested<=?
           AND NOT (plan=? AND revision=?)""",
        (*scope[:3], lot, _iso(at), _iso(known), *scope[3:]),
    )
    reports = [json.loads(row["payload"]) for row in rows]
    replaced = {e.get("replaces") for e in reports}
    return [e for e in reports if e["event_id"] not in replaced]


def _snapshots(db, decision, owner, at, known):
    lot = decision["active"]["frame"]["lot"]
    anchors = {_time(lot["as_of"]): Decimal(lot["quantity"])}
    rows = db.execute(
        """SELECT payload FROM portfolio_events WHERE owner=? AND kind='position'
           AND version>=? ORDER BY version""",
        (owner, decision["lot_id"]),
    )
    for row in rows:
        entry = json.loads(row["payload"])
        if (entry["instrument"], entry["lot"]) != (
            decision["instrument"],
            decision["lot"],
        ):
            continue
        when = _time(entry["as_of"])
        if _time(entry["at"]) <= known and when <= at:
            anchors[when] = Decimal(entry["quantity"])
        # Reusing a label after a zero opens a new lot.
        if not Decimal(entry["quantity"]):
            break
    return anchors


def _check_inventory(anchors, events, orders, changes):
    """Check competing reservations in effective-time order across all plans."""
    rank = {"order": 0, "fill": 1, "cancel": 2, "expire": 2, "reject": 2}
    timeline = [(t, 3, {"kind": "snapshot", "qty": q}) for t, q in anchors.items()]
    timeline.extend(
        (_time(e["at"]), rank[e["kind"]], e) for e in events if e["kind"] in rank
    )
    reserved = {}
    balance = None
    for when, _, event in sorted(timeline, key=lambda row: row[:2]):
        kind = event["kind"]
        if kind == "snapshot":
            balance = event["qty"]
        elif kind == "order":
            if balance == 0:
                raise ValueError("该批次已无余量，请先核对持仓快照")
            if event["side"] == "sell":
                frozen = sum(
                    qty
                    for key, qty in reserved.items()
                    if not orders[key].get("expires_at")
                    or _time(orders[key]["expires_at"]) > when
                )
                qty = Decimal(event["qty"])
                if balance is not None and qty + frozen > balance:
                    raise ValueError("该批次可卖量不足，其他计划的委托也会占用余量")
                reserved[event["event_id"]] = qty
        else:
            key = event["order_id"]
            if key in reserved:
                reserved[key] -= (
                    Decimal(event["qty"]) if event.get("qty") else reserved[key]
                )
                if not reserved[key]:
                    del reserved[key]
            if kind == "fill" and balance is not None:
                balance += changes[event["event_id"]]
                if balance < 0:
                    raise ValueError("同批次合计卖出量超出可用数量")


def _lot_projection(db, decision, scope, events, at, known, *, validate=False):
    """Separate the selected revision's opening from the lot's current balance."""
    lot = decision["active"]["frame"]["lot"]
    if not lot:
        return "0", None
    base = _time(lot["as_of"])
    initial = _time(decision["active"]["at"])
    anchors = _snapshots(db, decision, scope[0], at, known)
    anchor = max(anchors)
    others = _other_reports(db, scope, decision["lot_id"], at, known)
    reports = others + events
    orders = {e["event_id"]: e for e in reports if e["kind"] == "order"}
    with localcontext() as ctx:
        ctx.prec = 72
        changes = {}
        for event in reports:
            if event["kind"] == "fill":
                order = orders.get(event["order_id"])
                if not order:
                    raise ValueError("找不到本批次对应的委托")
                sign = 1 if order["side"] == "buy" else -1
                changes[event["event_id"]] = Decimal(event["qty"]) * sign

        if validate:
            _check_inventory(anchors, reports, orders, changes)

        # A later correction to a previous purchase changes the units available
        # at confirmation. Its proceeds and fees still belong to that purchase.
        opening = Decimal(lot["quantity"]) + sum(
            changes[e["event_id"]]
            for e in others
            if e["kind"] == "fill" and base < _time(e["at"]) <= initial
        )
        expected = Decimal(lot["quantity"])
        position = anchors[anchor]
        for event in reports:
            if event["kind"] != "fill":
                continue
            when = _time(event["at"])
            if when > anchor:
                position += changes[event["event_id"]]
            elif when > base:
                expected += changes[event["event_id"]]

        gap = None
        if position < 0:
            gap = "本批次快照不足以覆盖后续卖出，请核对快照和成交流水"
        elif expected != anchors[anchor]:
            gap = (
                f"本批次快照为 {anchors[anchor]:f}，同期流水推算为 {expected:f}，请核对"
            )
        return format(opening, "f"), {
            "at": _iso(anchor),
            "quantity": format(anchors[anchor], "f"),
            "position": format(position, "f") if position >= 0 else None,
            "other_activity": bool(others),
            "gap": gap,
        }


def _check_later_openings(db, scope, lot_id, first_fill, now):
    """A late fill can invalidate a later decision despite a positive lot total."""
    if lot_id is None or first_fill is None:
        return
    rows = db.execute(
        """SELECT DISTINCT plan,revision FROM g4b_events
           WHERE owner=? AND account=? AND venue=? AND lot=?
           AND at>=? AND at<=? AND ingested<=? AND NOT (plan=? AND revision=?)""",
        (*scope[:3], lot_id, _iso(first_fill), _iso(now), _iso(now), *scope[3:]),
    )
    for row in rows:
        other = (*scope[:3], row["plan"], row["revision"])
        decision, _ = _frozen(db, other, now, now)
        if _time(decision["active"]["at"]) < first_fill:
            continue
        _, events = _visible(db, other, now, now)
        opening, _ = _lot_projection(db, decision, other, events, now, now)
        project(events, opening=opening, at=now, known_at=now)


def _basis(view):
    return {
        k: view[k]
        for k in ("version", "execution", "outcome", "confirmed_at", "anchor")
    }


def _view(db, scope, at, known):
    _, account, venue, plan, revision = scope
    d, _ = _frozen(db, scope, at, known)
    active = d["active"]
    history, events = _visible(db, scope, at, known)
    opening, anchor = _lot_projection(db, d, scope, events, at, known)
    execution = project(events, opening=opening, at=at, known_at=known)
    if anchor and anchor.get("gap"):
        execution["gaps"].append(anchor["gap"])
        execution.update(state="mismatch", reconciled=False)
    # The reconciliation at expiry has its own effective cutoff. A snapshot
    # dated after expiry cannot resolve (or create) an earlier discrepancy.
    horizon = active["terms"].get("horizon")
    cutoff = (
        datetime.combine(datetime.fromisoformat(horizon).date(), time.min, UTC)
        if horizon
        else None
    )
    closing_anchor = anchor
    if anchor and cutoff and _time(active["at"]) < cutoff < at:
        _, closing_anchor = _lot_projection(
            db, d, scope, [x for x in events if _time(x["at"]) <= cutoff], cutoff, known
        )
    outcome = evaluate(
        d,
        events,
        execution,
        at=at,
        known_at=known,
        anchor_gap=(closing_anchor or {}).get("gap"),
    )
    reviews = [
        json.loads(row[0])
        for row in db.execute(
            f"""SELECT payload FROM g4b_reviews WHERE {_SCOPE}
              AND at<=? ORDER BY number DESC""",
            (*scope, _iso(min(at, known))),
        )
    ]
    repeats = db.execute(
        """SELECT r.event_id,r.seen FROM g4b_repeats r JOIN g4b_events e USING(owner,account,venue,event_id)
        WHERE e.owner=? AND e.account=? AND e.venue=? AND e.plan=? AND e.revision=?
        AND e.at<=? AND r.seen<=? ORDER BY r.seen""",
        (*scope, _iso(at), _iso(known)),
    ).fetchall()
    view = {
        "plan": plan,
        "revision": revision,
        "account": account,
        "venue": venue,
        "instrument": d["instrument"],
        "lot": d["lot"],
        "lot_id": d["lot_id"],
        "words": d["words"],
        "intent": d["intent"],
        "synthetic": d["synthetic"],
        "initial_at": d["initial_at"],
        "confirmed_at": active["at"],
        "terms": active["terms"],
        "choice": active["choice"],
        "reason": active["reason"],
        "horizon": active["terms"]["horizon"],
        "unchanged": active["frame"]["unchanged"],
        "at": _iso(at),
        "known_at": _iso(known),
        "version": max((e["seq"] for e in history), default=0),
        "history": history,
        "events": events,
        "execution": execution,
        "outcome": outcome,
        "anchor": anchor,
        "duplicates": len(repeats),
        "repeated": [dict(r) for r in repeats],
        "reviews": reviews,
    }
    view["basis_id"] = fingerprint(_basis(view))
    return view


def _save(db, owner, request_id, digest, result):
    db.execute(
        "INSERT INTO g4b_receipts VALUES(?,?,?,?)",
        (owner, request_id, digest, _dump(result)),
    )
    return result


def _prior(db, owner, cmd, digest):
    row = db.execute(
        "SELECT digest,response FROM g4b_receipts WHERE owner=? AND request_id=?",
        (owner, cmd.request_id),
    ).fetchone()
    if row:
        if row["digest"] != digest:
            raise Conflict("同一请求编号对应不同的内容")
        return json.loads(row["response"])


def _check_clock(db, scope, now):
    # A backdated receipt, even a duplicate sighting, would rewrite a replay
    # that the owner had already saved as the basis of a review.
    latest = db.execute(
        f"""SELECT MAX(instant) FROM (
            SELECT MAX(at) AS instant FROM g4b_reviews WHERE {_SCOPE}
            UNION ALL SELECT MAX(ingested) FROM g4b_events WHERE {_SCOPE}
            UNION ALL SELECT MAX(r.seen) FROM g4b_repeats r
            JOIN g4b_events e USING(owner,account,venue,event_id) WHERE {_SCOPE}
        )""",
        scope * 3,
    ).fetchone()[0]
    if latest and _time(latest) > now:
        raise Conflict("系统入库时间倒退，请检查本机时间后重试")


class Ledger:
    def __init__(self, store, clock=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC))
        with store._access(write=True) as db:
            for stmt in _SCHEMA:
                db.execute(stmt)

    def read(self, owner, plan, revision, account, venue, *, at=None, known_at=None):
        now = _time(self.clock())
        when = _time(at or now)
        known = _time(known_at or (when if at else now))
        with self.store._access() as db:
            return _view(db, (owner, account, venue, plan, revision), when, known)

    def submit(self, owner, batch: Batch, *, at=None):
        now = _time(at or self.clock())
        digest = fingerprint(batch.model_dump(mode="json"))
        scope = (owner, batch.account, batch.venue, batch.plan, batch.revision)
        with self.store._access(write=True) as db:
            if prior := _prior(db, owner, batch, digest):
                return prior
            decision, next_at = _frozen(db, scope, now, now)
            start = _time(decision["active"]["at"])
            deadline = decision["active"]["terms"].get("horizon")
            _check_clock(db, scope, now)
            version = db.execute(
                f"SELECT COALESCE(MAX(seq),0) FROM g4b_events WHERE {_SCOPE}", scope
            ).fetchone()[0]
            if batch.expected_version != version:
                raise Conflict("执行记录已变化，请重新读取")
            added = duplicates = 0
            first_fill = None
            for event in parse(batch):
                data = event.model_dump(mode="json", exclude_none=True)
                ref = event.event_id
                if not start <= event.at <= now:
                    raise ValueError("发生时点需在确认之后且不晚于入库")
                if event.kind == "outcome" and (
                    not deadline
                    or event.at
                    != datetime.combine(
                        datetime.fromisoformat(deadline).date(), time.min, UTC
                    )
                ):
                    raise ValueError("期末回报必须对应事前复盘期限的 UTC 零点")
                if event.kind == "order" and (
                    decision["active"]["choice"] in _CLOSED
                    or next_at
                    and event.at >= next_at
                ):
                    raise Conflict("不能给已放弃、跳过或已被新版替代的计划追加新委托")
                existing = db.execute(
                    """SELECT * FROM g4b_events WHERE owner=? AND account=? AND venue=? AND event_id=?""",
                    (*scope[:3], ref),
                ).fetchone()
                if existing:
                    if (existing["plan"], existing["revision"]) != scope[
                        3:
                    ] or json.loads(existing["payload"]) != data:
                        raise Conflict("回报编号已被其他内容或批次使用，请用新编号更正")
                    db.execute(
                        "INSERT INTO g4b_repeats VALUES(?,?,?,?,?)",
                        (*scope[:3], ref, _iso(now)),
                    )
                    duplicates += 1
                    continue
                if event.replaces:
                    prior = db.execute(
                        f"""SELECT * FROM g4b_events WHERE {_SCOPE} AND event_id=?""",
                        (*scope, event.replaces),
                    ).fetchone()
                    if not prior:
                        raise Conflict("更正须引用本账户、场所、计划版本内的原编号")
                    original = json.loads(prior["payload"])
                    if (
                        original["kind"] != event.kind
                        or original.get("order_id") != event.order_id
                        or _time(prior["at"]) != event.at
                    ):
                        raise Conflict("更正必须保持事件类型、原委托和发生时点")
                    if db.execute(
                        f"""SELECT 1 FROM g4b_events WHERE {_SCOPE} AND json_extract(payload,'$.replaces')=?""",
                        (*scope, event.replaces),
                    ).fetchone():
                        raise Conflict("该记录已有新版本，请引用最新编号")
                if event.kind == "fill" and (
                    first_fill is None or event.at < first_fill
                ):
                    first_fill = event.at
                added += 1
                db.execute(
                    "INSERT INTO g4b_events VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        *scope,
                        decision["lot_id"],
                        version + added,
                        ref,
                        _iso(event.at),
                        _iso(now),
                        _dump(data),
                    ),
                )
            _, effective = _visible(db, scope, now, now)
            # All validation is in the same transaction as the batch and its receipt.
            opening, _ = _lot_projection(
                db, decision, scope, effective, now, now, validate=True
            )
            project(effective, opening=opening, at=now, known_at=now)
            _check_later_openings(db, scope, decision["lot_id"], first_fill, now)
            if sum(e["kind"] == "outcome" for e in effective) > 1:
                raise Conflict("已录入期末结果，请用新编号更正原记录")
            return _save(
                db,
                owner,
                batch.request_id,
                digest,
                {"added": added, "version": version + added, "duplicates": duplicates},
            )

    def review(self, owner, cmd: Review):
        now = _time(self.clock())
        scope = (owner, cmd.account, cmd.venue, cmd.plan, cmd.revision)
        digest = fingerprint(cmd.model_dump(mode="json"))
        with self.store._access(write=True) as db:
            if prior := _prior(db, owner, cmd, digest):
                return prior
            _check_clock(db, scope, now)
            view = _view(db, scope, now, now)
            if cmd.expected_basis and cmd.expected_basis != view["basis_id"]:
                raise Conflict("复盘依据已变化，请刷新后再保存")
            if (
                view["version"] != cmd.expected_version
                or len(view["reviews"]) != cmd.review_version
            ):
                raise Conflict("回报或个人复盘已经更新，请核对后再保存")
            n = cmd.review_version + 1
            frozen = _basis(view)
            payload = {
                "number": n,
                "at": _iso(now),
                "basis": frozen,
                **cmd.model_dump(
                    mode="json",
                    include={
                        "research",
                        "planning",
                        "execution",
                        "reason",
                        "follow_up",
                    },
                ),
            }
            db.execute(
                "INSERT INTO g4b_reviews VALUES(?,?,?,?,?,?,?,?)",
                (*scope, n, _iso(now), _dump(payload)),
            )
            return _save(
                db,
                owner,
                cmd.request_id,
                digest,
                {"number": n, "version": view["version"]},
            )

    def index(self, owner):
        with self.store._access() as db:
            keys = db.execute(
                """SELECT plan,revision,account,venue FROM g4b_events WHERE owner=?
                UNION SELECT plan,revision,account,venue FROM g4b_reviews WHERE owner=?
                ORDER BY plan,revision DESC""",
                (owner, owner),
            )
            return [dict(row) for row in keys]
