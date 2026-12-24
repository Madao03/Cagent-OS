"""Freeze owner-scoped decision inputs and contemporaneous P2b reviews."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from sqlite3 import Connection
from typing import Literal, Self

from pydantic import Field, model_validator

from . import g2_analysis
from .contracts import Identifier, Record
from .daily import _baseline
from .g3_memory import _has_table
from .notebook import EventID
from .notebook import _snapshot as notebook_state
from .portfolio import _snapshot as portfolio_state
from .portfolio import canonical_instrument, related_to
from .store import Conflict, NotFound


def ensure_schema(db: Connection) -> None:
    """Start the daily log empty. A backtest day is not a live review receipt."""
    db.execute("""CREATE TABLE IF NOT EXISTS g4_strategy_days (
        owner TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'strategy' CHECK(kind='strategy'),
        edition INTEGER NOT NULL, session_date TEXT NOT NULL, at TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(owner,edition),
        FOREIGN KEY(owner,kind,edition) REFERENCES g2_editions(owner,kind,version)
    ) WITHOUT ROWID""")


def record_day(db: Connection, owner: str, strategy: dict, at: datetime) -> None:
    """Keep the final session actually reviewed by this newly committed G2 edition."""
    if not strategy.get("reviews") or strategy["at"] != at.isoformat():
        return
    # Copy the stored edition, never a mutable response decorated with user notes.
    db.execute(
        """INSERT INTO g4_strategy_days(owner,edition,session_date,at,payload)
           SELECT owner,version,json_extract(summary,'$.latest.date'),at,
                  json_remove(summary,'$.timeline','$.summary','$.trades')
             FROM g2_editions
            WHERE owner=? AND kind='strategy' AND version=? AND at=?
              AND EXISTS (SELECT 1 FROM json_each(summary,'$.reviews'))
           ON CONFLICT(owner,edition) DO NOTHING""",
        (owner, strategy["edition"], strategy["at"]),
    )


class Origin(Record):
    kind: Literal["memory", "task", "strategy"]
    version: EventID
    task_id: Identifier | None = None
    notebook_version: int | None = Field(default=None, ge=0, lt=2**63, strict=True)

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if self.kind == "task":
            if not self.task_id:
                raise ValueError("请选择原课题")
        elif self.task_id is not None or self.notebook_version is not None:
            raise ValueError("仅独立课题可指定课题和笔记版本")
        return self


def _known(stamp, through):
    at = g2_analysis.instant(stamp)
    if not at or at > through:
        raise Conflict("缺少有效的可用时点，或原件晚于所选版本")
    return at


def _task_row(db, owner, instrument, tid):
    row = db.execute(
        """SELECT t.version,t.spec,e.at FROM tasks t JOIN task_events e USING(owner,task_id)
           WHERE t.owner=? AND t.task_id=? AND t.status!='cancelled' AND e.kind='created'""",
        (owner, tid),
    ).fetchone()
    if (
        not row
        or canonical_instrument(json.loads(row["spec"]).get("instrument", ""))
        != instrument
    ):
        raise NotFound("未找到本人在该工具下的有效课题")
    return row


def _inbox(db, owner, instrument, tid, ids, through):
    if not ids:
        return {}
    # Capture IDs are immutable. Rebuild only their links, as known when the
    # author cited them, without letting subsequent reclassification leak back.
    latest = db.execute(
        """SELECT version,json_extract(payload,'$.at') AS at FROM portfolio_events
           WHERE owner=? AND kind IN ('capture','link') ORDER BY version DESC""",
        (owner,),
    )
    version = next(
        (r["version"] for r in latest if g2_analysis.instant(r["at"]) <= through), 0
    )
    docs = {
        d["id"]: d
        for d in portfolio_state(db, owner, version)["inbox"]
        if d["id"] in ids and related_to(d, tid, instrument)
    }
    if docs.keys() != set(ids):
        raise Conflict("引用的原件不属于本人当前课题与工具")
    return docs


def _reference(kind, doc, through, quote=None):
    at = doc["at"]
    _known(at, through)
    if quote is not None and quote not in doc["text"]:
        raise Conflict("所选版本与原件引文不符")
    # Cards cite whole documents, whereas memory saves exact, verbatim quotes.
    excerpt = doc["text"][:1000] if quote is None else quote
    return {
        "kind": kind,
        "id": doc["id"],
        "revision": doc["revision"],
        "title": doc["title"],
        "locator": doc["locator"],
        "available_at": at,
        "quote": excerpt,
        "truncated": quote is None and len(doc["text"]) > len(excerpt),
        **{
            key: doc[key]
            for key in ("grade", "impact", "reason", "replaces_id")
            if key in doc
        },
    }


def _filing(db, instrument, data, through):
    row = db.execute(
        """SELECT * FROM brief_docs WHERE id=? AND edition=? AND symbol=? AND source='SEC EDGAR'""",
        (data["doc_id"], data["edition"], instrument),
    ).fetchone()
    if not row:
        raise Conflict("无法核对引用的公告版本")
    _known(row["published_at"], _known(row["received_at"], through))
    doc = json.loads(row["document"])
    quotes = [q["quote"] for q in data["quotes"] if q["doc_id"] == row["id"]]
    doc.update(id=row["id"], at=row["received_at"], revision=row["edition"])
    return [
        dict(
            _reference("sec", doc, through, quote),
            source=row["source"],
            event_id=row["event_id"],
            published_at=row["published_at"],
            received_at=row["received_at"],
            url=doc["url"],
            raw_sha256=doc["raw_sha256"],
        )
        for quote in quotes or [""]
    ]


def _memory(db, owner, instrument, origin, now):
    row = db.execute(
        """SELECT * FROM g3_memory WHERE owner=? AND version=? AND instrument=?
           AND action='save'""",
        (owner, origin.version, instrument),
    ).fetchone()
    if not row:
        raise NotFound("未找到本人在该工具下的判断版本")
    if db.execute(
        """SELECT 1 FROM g3_memory WHERE owner=? AND instrument=? AND report_id=?
           AND action='save' AND version>?""",
        (owner, instrument, row["report_id"], origin.version),
    ).fetchone():
        raise Conflict("本期判断已更新，请先核对新版本")
    at = _known(row["at"], now)
    data = json.loads(row["payload"])
    tid = data["task_id"]
    if tid:
        _known(_task_row(db, owner, instrument, tid)["at"], at)
    quotes = [q for q in data["quotes"] if q["inbox_id"]]
    inbox = _inbox(db, owner, instrument, tid, [q["inbox_id"] for q in quotes], at)
    refs = [_reference("inbox", inbox[q["inbox_id"]], at, q["quote"]) for q in quotes]
    if data["doc_id"]:
        refs.extend(_filing(db, instrument, data, at))
    return {
        "title": "研究判断 · " + data["report_id"],
        "task_id": tid,
        "report_id": data["report_id"],
        "available_at": row["at"],
        "thesis": data["hypothesis"],
        "counter": data["disproof"],
        "next_step": data["next_step"],
        "due": data["due"],
        "references": refs,
        "eps": data["eps"],
        "pe": data["pe"],
        "forecast": data.get("forecast"),
    }


def _task(db, owner, instrument, origin, now):
    tid = origin.task_id
    row = _task_row(db, owner, instrument, tid)
    spec = json.loads(row["spec"])
    if spec["kind"] != "manual":
        raise Conflict("请选择独立研究课题")
    if row["version"] != origin.version:
        raise Conflict("课题已更新，请先核对新版本")
    at = _known(row["at"], now)
    book = (
        notebook_state(db, owner, tid)
        if _has_table(db, "notebook_events")
        else {"version": 0, "cards": [], "sources": []}
    )
    if (
        origin.notebook_version is not None
        and origin.notebook_version != book["version"]
    ):
        raise Conflict("课题笔记已更新，请先核对新版本")
    opinions = []
    if _has_table(db, "desk_changes"):
        opinions = [
            json.loads(r[0])
            for r in db.execute(
                """SELECT receipt FROM desk_changes WHERE owner=? AND task_id=?
               AND action='opinion' ORDER BY seq DESC""",
                (owner, tid),
            )
        ]
    view = _baseline({"task_id": tid}, book, opinions, spec)
    refs = []
    if book["cards"]:
        card = book["cards"][0]
        at = _known(card["at"], now)
        sources = {s["id"]: s for s in book["sources"]}
        refs = [_reference("notebook", sources[i], at) for i in card["source_ids"]]
        ids = card.get("inbox_ids", [])
        inbox = _inbox(db, owner, instrument, tid, ids, at)
        refs.extend(_reference("inbox", inbox[i], at) for i in ids)
        if card["review"]:
            at = _known(card["review"]["at"], now)
    else:
        # No card yet. Retain each latest task-local source without treating
        # unrelated company-wide inbox items as the author's evidence.
        seen = set()
        for doc in book["sources"]:
            if doc["locator"] not in seen:
                seen.add(doc["locator"])
                refs.append(_reference("notebook", doc, now))
                at = max(at, _known(doc["at"], now))
        if _has_table(db, "portfolio_events"):
            for doc in portfolio_state(db, owner)["inbox"]:
                if doc["is_latest"] and tid in doc["task_ids"]:
                    refs.append(_reference("inbox", doc, now))
                    at = max(at, _known(doc.get("linked_at", doc["at"]), now))
    # Plain notes do not replace a confirmed card. Apply the same ordering
    # as today's baseline, including explicit revisions from a brief.
    revisions = [o for o in opinions if (o.get("scope") or "").startswith("brief:")]
    if revisions:
        at = max(at, *(_known(o["at"], now) for o in revisions))
    elif not book["cards"] and opinions:
        at = max(at, _known(opinions[0]["at"], now))
    return {
        "title": spec["question"],
        "task_id": tid,
        "available_at": at.isoformat(),
        "original": spec["judgment"],
        "thesis": view["judgment"],
        "counter": view["disproof"],
        "next_step": view["waiting_for"],
        "due": view["due"],
        "references": refs,
        "card_id": view["card_id"],
        "notebook_version": book["version"],
    }


def _strategy(run, instrument, now):
    # Only the final session was screened for news by this run. Never
    # manufacture historical reviews from today's archive or replay days.
    recorded = _known(run["at"], now)
    day = run["latest"]
    row = next(
        (
            r
            for r in day["signals"] + day["candidates"]
            if r["instrument"] == instrument
        ),
        None,
    )
    if not row:
        raise NotFound("该工具不在本版信号或候选中")
    as_of = _known(day["as_of"], recorded)
    close = _known(day["close_time"], as_of)
    for stamp in (day.get("available_at"), row.get("observed_at")):
        if stamp:
            _known(stamp, as_of)
    synthetic = run["source"] == "demo"
    review = {"source": None, "at": None, "cutoff": None, "grade": None, "checks": []}
    refs = []
    saved = run.get("reviews", {}).get(instrument)
    if saved:
        cutoff = _known(saved["cutoff"], close)
        if saved["synthetic"] != synthetic:
            raise Conflict("审查来源与本次策略不符")
        review = dict(saved, source=saved["model"], at=run["at"])
        for check in saved["checks"]:
            doc = check["evidence"]
            if not doc:
                continue
            if instrument not in doc["instruments"] or doc["synthetic"] != synthetic:
                raise Conflict("策略引文与所选工具或来源不符")
            _known(doc["published_at"], cutoff)
            _known(doc["received_at"], _known(doc["available_at"], cutoff))
            refs.append(dict(doc, quote=doc["excerpt"]))
    reasons = row.get("selection_reasons") or row["reasons"]
    return {
        "title": f"P2b · {day['date']} · {run['label']}",
        "task_id": None,
        "thesis": "。".join(reasons),
        "counter": None,
        "next_step": None,
        "due": row.get("expiry_date"),
        "available_at": run["at"],
        "references": refs,
        "review": review,
        "synthetic": synthetic,
        "strategy": {
            "source": run["source"],
            "rule": run["version"],
            "config": run["config"],
            "warnings": run["warnings"],
            "signal": row,
            "daily": day,
        },
    }


def _lead(db, owner, instrument, data, now):
    """Follow a task's explicit G2 link, even if its label or the current run changed."""
    if not data["task_id"] or not _has_table(db, "g2_actions"):
        return
    link = db.execute(
        """SELECT a.kind,a.edition,a.at,a.payload,e.summary
           FROM g2_actions a JOIN g2_editions e USING(owner,kind)
           WHERE a.owner=? AND a.instrument=? AND a.task_id=? AND e.version=a.edition""",
        (owner, instrument, data["task_id"]),
    ).fetchone()
    if not link:
        return
    at = _known(link["at"], now)
    run = json.loads(link["summary"])
    cutoff = _known(run["at"], at)
    lead = {"kind": link["kind"], "version": link["edition"], "at": link["at"]}
    data["upstream"] = lead
    if link["kind"] == "strategy":
        source = _strategy(run, instrument, at)
        data["synthetic"] = source["synthetic"]
        lead.update(
            source=run["source"],
            rule=run["version"],
            signal=source["strategy"]["signal"],
            review=source["review"],
        )
        refs = source["references"]
    else:
        payload = json.loads(link["payload"])
        if "document_id" in payload:
            docs = [
                doc
                for doc in run["feed"][payload["channel"]]
                if doc["id"] == payload["document_id"]
                and doc["revision"] == payload["revision"]
            ]
        else:
            docs = next(
                (r["evidence"] for r in run["rows"] if r["instrument"] == instrument),
                [],
            )
        refs = []
        for doc in docs:
            if instrument in doc["instruments"]:
                _known(doc["available_at"], cutoff)
                refs.append(dict(doc, quote=doc["excerpt"]))
    # A later card or financial judgment owns its citations. Do not silently
    # add the original lead's documents to the author's explicit selection.
    if "card_id" in data and data["card_id"] is None:
        data["references"].extend(refs)
        data["available_at"] = max(at, _known(data["available_at"], now)).isoformat()


def _review(refs, now):
    items = [
        dict(ref, topic_id=g2_analysis.classify(ref["quote"]))
        for ref in refs
        if ref["quote"]
    ]
    result = g2_analysis.review(items)
    return dict(
        result, source=result["model"], at=now.isoformat(), cutoff=now.isoformat()
    )


def _binding(db, owner, instrument, data, now):
    tid = data["task_id"]
    if not tid:
        return None
    bound = None
    if _has_table(db, "brief_lots"):
        bound = db.execute(
            """SELECT lot_id FROM brief_plans LEFT JOIN brief_lots USING(owner,task_id)
               WHERE owner=? AND task_id=? AND holding=1""",
            (owner, tid),
        ).fetchone()
    if _has_table(db, "g4_events"):
        # Follow the actual request, never a task name or a mutable lot label.
        parent = db.execute(
            """SELECT a.plan,a.at,json_extract(a.payload,'$.revision') AS revision,
                      json_extract(s.payload,'$.lot_id') AS lot_id,
                      json_extract(s.payload,'$.origin.synthetic') AS synthetic
               FROM g4_events a JOIN g4_events s USING(owner,plan)
               WHERE a.owner=? AND a.kind='ask' AND s.kind='start'
                 AND json_extract(a.payload,'$.task_id')=?
                 AND json_extract(s.payload,'$.instrument')=?""",
            (owner, tid, instrument),
        ).fetchone()
        if parent:
            _known(parent["at"], now)
            data.update(parent_plan=parent["plan"], parent_revision=parent["revision"])
            data["synthetic"] = data["synthetic"] or bool(parent["synthetic"])
            if parent["lot_id"]:
                if bound and bound["lot_id"] != parent["lot_id"]:
                    raise Conflict("原计划与关联研究的持仓批次不符")
                return parent
    return bound


def freeze(
    db: Connection, owner: str, instrument: str, origin: Origin, now: datetime
) -> dict:
    """Resolve the server's source version once, before persisting the initial view."""
    if now.utcoffset() is None:
        raise Conflict("决策时间须带时区")
    now = now.astimezone(UTC)
    if origin.kind == "strategy":
        from .g2_desk import _get

        run = _get(db, owner, "strategy") if _has_table(db, "g2_editions") else None
        if not run:
            raise NotFound("未找到本人策略运行记录")
        if run["edition"] != origin.version:
            raise Conflict("策略已更新，请先核对新版本")
        data = _strategy(run, instrument, now)
    else:
        if origin.kind == "memory" and not _has_table(db, "g3_memory"):
            raise NotFound("未找到本人研究判断")
        resolve = _memory if origin.kind == "memory" else _task
        data = resolve(db, owner, instrument, origin, now)
        data["synthetic"] = False
        _lead(db, owner, instrument, data, now)
        data["review"] = _review(data["references"], now)
    bound = _binding(db, owner, instrument, data, now)
    return dict(
        data,
        owner=owner,
        instrument=instrument,
        kind=origin.kind,
        version=origin.version,
        lot_required=bound is not None,
        bound_lot_id=bound["lot_id"] if bound else None,
    )
