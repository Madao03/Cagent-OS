"""Join immutable public filing versions to owner-scoped research work."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from . import g3_financial
from .contracts import fingerprint
from .g1_market import SYMBOLS
from .g3_memory import Memory, MemoryAction, Save
from .notebook import EventID, Operation
from .portfolio import _snapshot as portfolio_state
from .store import Conflict, NotFound, ResearchStore


class ReadingAction(Operation):
    kind: Literal["sec", "inbox"]
    source_id: EventID
    action: Literal["later", "read", "remove"]


class ResearchDesk:
    def __init__(self, store: ResearchStore):
        self.store = store
        self.memory = Memory(store)
        with store._access(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS g3_reading (
              owner TEXT NOT NULL, version INTEGER NOT NULL, request_id TEXT NOT NULL,
              digest TEXT NOT NULL, kind TEXT NOT NULL, source_id INTEGER NOT NULL,
              action TEXT NOT NULL, at TEXT NOT NULL,
              PRIMARY KEY(owner,version), UNIQUE(owner,request_id))""")

    @staticmethod
    def _filings(db):
        return [
            json.loads(row["document"]) | {"id": row["id"], "edition": row["edition"]}
            for row in db.execute("""SELECT id,edition,document FROM brief_docs
                                          WHERE source='SEC EDGAR' ORDER BY published_at DESC,id DESC""")
        ]

    @staticmethod
    def _reading(db, owner):
        seen = {}
        version = 0
        for row in db.execute(
            """SELECT version,kind,source_id,action,at FROM g3_reading
                         WHERE owner=? ORDER BY version DESC""",
            (owner,),
        ):
            if not version:
                version = row["version"]
            seen.setdefault((row["kind"], row["source_id"]), dict(row))
        return {
            "version": version,
            "items": [x for x in seen.values() if x["action"] != "remove"],
        }

    def mark(self, owner, cmd: ReadingAction):
        digest = fingerprint(cmd.model_dump(mode="json"))
        with self.store._access(write=True) as db:
            prior = db.execute(
                "SELECT version,digest FROM g3_reading WHERE owner=? AND request_id=?",
                (owner, cmd.request_id),
            ).fetchone()
            if prior:
                if prior["digest"] != digest:
                    raise Conflict("该请求编号已使用")
                return {"version": prior["version"]}
            version = self._reading(db, owner)["version"]
            if cmd.expected_version != version:
                raise Conflict("阅读清单已变化，请刷新后重试")
            if cmd.kind == "sec":
                valid = db.execute(
                    "SELECT 1 FROM brief_docs WHERE id=? AND source='SEC EDGAR'",
                    (cmd.source_id,),
                ).fetchone()
            else:
                valid = any(
                    s["id"] == cmd.source_id
                    for s in portfolio_state(db, owner)["inbox"]
                )
            if not valid:
                raise NotFound("该材料版本不可用")
            db.execute(
                "INSERT INTO g3_reading VALUES(?,?,?,?,?,?,?,?)",
                (
                    owner,
                    version + 1,
                    cmd.request_id,
                    digest,
                    cmd.kind,
                    cmd.source_id,
                    cmd.action,
                    datetime.now(UTC).isoformat(),
                ),
            )
            return {"version": version + 1}

    def snapshot(self, owner):
        with self.store._lock:
            with self.store._access() as db:
                filings = self._filings(db)
                reading = self._reading(db, owner)
            private = self.memory.read(owner)
        reports, coverage = g3_financial.project(filings)
        return {
            "reports": reports,
            "coverage": coverage,
            "reading": reading,
            "memory": private,
        }

    def decide(self, owner, cmd: MemoryAction):
        return self.memory.submit(owner, cmd, validate=self._validate_report)

    def _validate_report(self, db, owner, cmd: Save):
        reports = g3_financial.snapshot(self._filings(db)).get(cmd.instrument, [])
        report = next(
            (
                r
                for r in reports
                if cmd.report_id == r["version"]
                or (r.get("non_gaap") and cmd.report_id == r["version"] + "-adjusted")
            ),
            None,
        )
        # A non-covered instrument can hold a thesis without attaching a financial period.
        if report is None and (cmd.report_id != "unfiled" or reports):
            raise Conflict("当前研究底稿与标的、报告期或版本不符")
        if (
            report is not None
            and cmd.doc_id is not None
            and cmd.doc_id != report.get("doc_id")
        ):
            raise Conflict("该原件与当前财季版本不符")
        if not report:
            if cmd.eps is not None or cmd.pe is not None:
                raise Conflict("试算必须绑定已核对的财季版本")
            self._check_unfiled(db, owner, cmd.instrument)

    @staticmethod
    def _check_unfiled(db, owner, symbol):
        if symbol in SYMBOLS:
            return
        if symbol.startswith("CASH:"):
            raise Conflict("现金不能关联公司底稿")
        if db.execute(
            """SELECT 1 FROM tasks WHERE owner=? AND upper(json_extract(spec,'$.instrument'))=upper(?)
                          UNION ALL SELECT 1 FROM desk_watchlist WHERE owner=? AND upper(instrument)=upper(?)
                          UNION ALL SELECT 1 FROM g3_memory WHERE owner=? AND instrument=?""",
            (owner, symbol, owner, symbol, owner, symbol),
        ).fetchone():
            return
        book = portfolio_state(db, owner)
        if any(row["instrument"] == symbol for row in book["positions"]) or any(
            symbol in row["instruments"] for row in book["inbox"]
        ):
            return
        raise NotFound("请先为该标的建立研究课题或添加自选")
