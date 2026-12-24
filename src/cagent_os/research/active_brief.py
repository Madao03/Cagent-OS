"""Scheduled issuer digest. Shared immutable public editions, private plan-level reviews."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from . import brief_archive
from .brief_model import analyze, prepare
from .brief_rules import evaluate
from .contracts import Identifier, Instant, Record, fingerprint
from .desk_store import DeskStore
from .notebook import Notebook
from .notebook import _snapshot as notebook_state
from .portfolio import Portfolio, canonical_instrument
from .portfolio import _snapshot as portfolio_state
from .public_feed import FeedError
from .store import Conflict, NotFound, ResearchStore

# A deliberately synthetic pre-disclosure benchmark, never inferred from a real account.
PILOT = {
    "symbol": "NASDAQ:MU",
    "topic": "revenue",
    "term": "",
    "thesis": "AI 存储需求若已转为交付，本季总营收环比应至少增长 20%。",
    "confirmed_at": "2026-12-16T12:00:00+00:00",
    "fiscal_quarter": "FY2027Q1",
    "threshold": "20",
}
PILOT_TASK = "brief-mu-demand"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS brief_feeds (
        symbol TEXT PRIMARY KEY, cursor TEXT, status TEXT NOT NULL, attempted TEXT,
        last_ok TEXT, start_at TEXT, reason TEXT NOT NULL, added INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS brief_docs (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, symbol TEXT NOT NULL,
        event_id TEXT NOT NULL, edition INTEGER NOT NULL, body_key TEXT NOT NULL,
        published_at TEXT NOT NULL, received_at TEXT NOT NULL, document TEXT NOT NULL,
        UNIQUE(source,symbol,event_id,edition)
    )""",
    """CREATE TABLE IF NOT EXISTS brief_plans (
        owner TEXT NOT NULL, task_id TEXT NOT NULL, symbol TEXT NOT NULL,
        instrument TEXT NOT NULL, lot TEXT NOT NULL, holding INTEGER NOT NULL,
        params TEXT NOT NULL, PRIMARY KEY(owner,task_id),
        FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS brief_reviews (
        id INTEGER PRIMARY KEY, owner TEXT NOT NULL, task_id TEXT NOT NULL,
        doc_id INTEGER NOT NULL REFERENCES brief_docs(id), at TEXT NOT NULL,
        baseline TEXT NOT NULL, result TEXT NOT NULL, draft TEXT NOT NULL,
        UNIQUE(owner,task_id,doc_id), FOREIGN KEY(owner,task_id) REFERENCES brief_plans(owner,task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS brief_decisions (
        seq INTEGER PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
        review_id INTEGER NOT NULL REFERENCES brief_reviews(id), at TEXT NOT NULL,
        action TEXT NOT NULL, note TEXT NOT NULL, until TEXT, UNIQUE(owner,request_id)
    )""",
    """CREATE TABLE IF NOT EXISTS brief_lots (
        owner TEXT NOT NULL, task_id TEXT NOT NULL, lot_id INTEGER NOT NULL,
        PRIMARY KEY(owner,task_id),
        FOREIGN KEY(owner,task_id) REFERENCES brief_plans(owner,task_id),
        FOREIGN KEY(owner,lot_id) REFERENCES portfolio_events(owner,version)
    )""",
    """CREATE TABLE IF NOT EXISTS brief_wait_marks (
        decision_seq INTEGER PRIMARY KEY REFERENCES brief_decisions(seq),
        through_review INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS brief_decisions_item ON brief_decisions(owner,review_id,seq)",
)


def stamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _encode(v):
    return json.dumps(v, ensure_ascii=False, allow_nan=False)


class Monitor(Record):
    task_id: Identifier
    symbol: str = Field(pattern=r"^(NASDAQ|NYSE|AMEX):[A-Z][A-Z0-9.-]{0,11}$")
    topic: Literal[
        "guidance", "revenue", "financing", "acceptance", "payment", "hbm", "keyword"
    ]
    term: str = Field(default="", max_length=64)
    fiscal_quarter: str | None = Field(None, pattern=r"^FY[0-9]{4}Q[1-4]$")
    threshold: str | None = Field(None, pattern=r"^-?[0-9]{1,4}(?:\.[0-9]{1,6})?$")
    holding: bool = False

    @model_validator(mode="after")
    def validate_scope(self):
        if self.topic == "keyword" and not self.term:
            raise ValueError("请填写观察词")
        if self.topic == "guidance" and not self.fiscal_quarter:
            raise ValueError("需明确指引财季")
        return self


class ResponseAction(Record):
    request_id: Identifier
    review_id: int = Field(gt=0, strict=True)
    version: int = Field(ge=0, strict=True)
    action: Literal["confirm", "snooze", "request_evidence", "revise"]
    note: str = Field(default="", max_length=500)
    until: Instant | None = None

    @model_validator(mode="after")
    def validate_response(self):
        if (self.action == "snooze") != bool(self.until):
            raise ValueError("仅等待需要复查时间")
        if self.action in {"revise", "request_evidence"} and not self.note:
            raise ValueError("需写明判断或缺失的依据")
        return self


def _lot_id(portfolio, instrument, lot):
    return next(
        (
            p["lot_id"]
            for p in portfolio["positions"]
            if p["instrument"] == instrument
            and p["lot"] == lot
            and p["quantity"] != "0"
        ),
        None,
    )


def _restore_lot_ids(db):
    """Resolve old plans at their *original* snapshot, never against a reopened lot."""
    for row in db.execute(
        """SELECT p.* FROM brief_plans p LEFT JOIN brief_lots l USING(owner, task_id)
           WHERE p.holding=1 AND l.lot_id IS NULL"""
    ).fetchall():
        params = json.loads(row["params"])
        through = params.get("start_version")
        if through is None and params == PILOT and row["task_id"] == PILOT_TASK:
            # v0.1's fixed pilot seeded this position as its first portfolio event.
            through = 1
        if through is None:
            continue
        portfolio = portfolio_state(db, row["owner"], through)
        lot_id = _lot_id(portfolio, row["instrument"], row["lot"])
        if lot_id is not None:
            db.execute(
                "INSERT INTO brief_lots VALUES(?,?,?)",
                (row["owner"], row["task_id"], lot_id),
            )


def _with_card(params, card):
    return params | {
        "thesis": card["thesis"],
        "confirmed_at": card["at"],
        "card_id": card["id"],
        "disproof": card["disproof"],
        "next_step": card["next_step"],
        "decision": card["decision"],
    }


def _at_binding(params, cards):
    # A card may predate subscription, but its threshold cannot be backdated.
    bound = datetime.fromisoformat(params["bound_at"])
    card = next((v for v in cards if datetime.fromisoformat(v["at"]) <= bound), None)
    return _with_card(params, card) if card else params


def _active(db, owner, portfolio):
    for row in db.execute(
        """SELECT p.*,t.status,l.lot_id FROM brief_plans p JOIN tasks t USING(owner,task_id)
           LEFT JOIN brief_lots l USING(owner,task_id)
           WHERE p.owner=? ORDER BY p.task_id""",
        (owner,),
    ):
        plan = dict(row)
        current = _lot_id(portfolio, plan["instrument"], plan["lot"])
        plan["held"] = current is not None and plan["lot_id"] == current
        plan["active"] = plan["status"] != "cancelled" and (
            not plan["holding"] or plan["held"]
        )
        cards = notebook_state(db, owner, plan["task_id"])["cards"]
        params = json.loads(plan["params"])
        if "bound_at" not in params and params != PILOT:
            params = _at_binding(params | {"bound_at": params["confirmed_at"]}, cards)
        plan["params"] = params
        if params.get("decision") == "abandon" or any(
            card["decision"] == "abandon"
            and datetime.fromisoformat(card["at"])
            >= datetime.fromisoformat(params.get("bound_at", params["confirmed_at"]))
            for card in cards
        ):
            plan["active"] = False
        yield plan


def _baseline(db, p, when):
    # Confirmed cards and explicit revisions are effective strictly before publication.
    # A spontaneous desk opinion has no authority to replace a signed decision.
    original = p["params"].copy()
    owner, tid = p["owner"], p["task_id"]
    bound = datetime.fromisoformat(original.get("bound_at", original["confirmed_at"]))
    if bound >= when:
        # Even a valid earlier card cannot supply a later monitoring rule.
        # In particular never present a post-disclosure card as the prior thesis.
        if datetime.fromisoformat(original["confirmed_at"]) >= when:
            for k in ("card_id", "disproof", "next_step", "decision"):
                original.pop(k, None)
            original["thesis"] = ""
        return original
    card = next(
        (
            v
            for v in notebook_state(db, owner, tid)["cards"]
            if bound <= datetime.fromisoformat(v["at"]) < when
        ),
        None,
    )
    if card:
        original = _with_card(original, card)
    revision = db.execute(
        """SELECT d.at,d.note,d.seq FROM brief_decisions d JOIN brief_reviews r ON d.review_id=r.id
           WHERE d.owner=? AND r.owner=? AND r.task_id=? AND d.action='revise'
           AND d.at<? ORDER BY d.at DESC,d.seq DESC LIMIT 1""",
        (owner, owner, tid, stamp(when)),
    ).fetchone()
    if revision and datetime.fromisoformat(revision["at"]) > datetime.fromisoformat(
        original["confirmed_at"]
    ):
        for k in ("card_id", "disproof", "next_step", "decision"):
            original.pop(k, None)
        original.update(
            thesis=revision["note"],
            confirmed_at=revision["at"],
            revision_id=revision["seq"],
        )
    return original


def _is_approved(p, doc, base):
    return (
        p["owner"] == "demo-a"
        and p["task_id"] == PILOT_TASK
        and base == PILOT
        and doc["source"] == "SEC EDGAR"
        and doc["symbol"] == PILOT["symbol"]
    )


def _decode(row):
    return json.loads(row["document"]) | {"id": row["id"], "edition": row["edition"]}


def _public_document(doc, symbol, now):
    for key in (
        "symbol",
        "event_id",
        "source",
        "title",
        "text",
        "url",
        "locator",
        "published_at",
        "received_at",
    ):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ValueError("缺少公告字段")
    if doc["symbol"] != symbol or len(doc["text"]) > 180000:
        raise ValueError("来源标的或正文不符")
    if doc["source"] not in {"SEC EDGAR", "fixture"}:
        raise ValueError("未登记的来源")
    if doc["source"] == "SEC EDGAR":
        url = urlsplit(doc["url"])
        if (
            url.scheme != "https"
            or url.netloc != "www.sec.gov"
            or not url.path.startswith("/Archives/edgar/data/")
            or not re.fullmatch("[0-9a-f]{64}", doc.get("raw_sha256", ""))
        ):
            raise ValueError("SEC 原件标识无效")
    pub, received = (
        stamp(datetime.fromisoformat(doc[k])) for k in ("published_at", "received_at")
    )
    event_date = doc.get("occurred_at")
    if event_date:
        if len(event_date) == 10:
            if date.fromisoformat(event_date) > datetime.fromisoformat(pub).date():
                raise ValueError("事件发生日晚于公告")
        elif stamp(datetime.fromisoformat(event_date)) > pub:
            raise ValueError("事件发生时点晚于公告")
    if not pub <= received <= stamp(now):
        raise ValueError("公告时序不一致")
    return pub, received


def _recheck_legacy(db):
    """On first upgrade, recheck existing verdicts without changing source or decision history."""
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='brief_rechecks'"
    ).fetchone():
        return
    # Created inside the same transaction as its complete initial population.
    db.execute("""CREATE TABLE brief_rechecks (
        review_id INTEGER PRIMARY KEY REFERENCES brief_reviews(id),
        through_decision INTEGER NOT NULL, baseline TEXT NOT NULL,
        result TEXT NOT NULL, draft TEXT NOT NULL
    )""")
    owners = db.execute("SELECT DISTINCT owner FROM brief_reviews").fetchall()
    for (owner,) in owners:
        plans = {
            p["task_id"]: p for p in _active(db, owner, portfolio_state(db, owner))
        }
        rows = db.execute(
            """SELECT d.*,r.id AS review_id,r.task_id,r.baseline,r.result,
               COALESCE((SELECT MAX(seq) FROM brief_decisions WHERE review_id=r.id),0) AS prior
               FROM brief_reviews r JOIN brief_docs d ON r.doc_id=d.id WHERE r.owner=?""",
            (owner,),
        ).fetchall()
        for row in rows:
            plan = plans[row["task_id"]]
            old_base, old = json.loads(row["baseline"]), json.loads(row["result"])
            base = _baseline(db, plan, datetime.fromisoformat(row["published_at"]))
            rule = brief_archive.evaluate_edition(db, row, base, evaluate)
            if all(
                old.get(k) == rule.get(k)
                for k in (
                    "route",
                    "code",
                    "line",
                    "quote",
                    "value",
                    "formula",
                    "fiscal_quarter",
                )
            ) and all(
                old_base.get(k) == base.get(k)
                for k in (
                    "thesis",
                    "confirmed_at",
                    "card_id",
                    "disproof",
                    "next_step",
                    "decision",
                )
            ):
                continue
            # Never dismiss an old action automatically on changed semantics.
            if rule["route"] == "unrelated":
                rule.update(route="gap", reason="原件与跟踪范围不一致，请重新核对。")
            elif rule["route"] == "quiet":
                rule.update(route="review")
            rule["reason"] = "历史结果已重算，请重新核对。" + rule["reason"]
            draft = analyze(_decode(row), base, rule)
            db.execute(
                "INSERT INTO brief_rechecks VALUES(?,?,?,?,?)",
                (
                    row["review_id"],
                    row["prior"],
                    _encode(base),
                    _encode(rule),
                    _encode(draft),
                ),
            )


class BriefStore:
    """All public I/O occurs outside the writer. A page and its cursor commit together."""

    def __init__(self, store: ResearchStore, receipts=(), *, members=None):
        self.store = store
        self.members = members
        self.desk = DeskStore(store)
        self.portfolio = Portfolio(store)
        self.notebook = Notebook(store)
        self.receipts = {r["binding"]: r for r in receipts}
        with store._access(write=True) as db:
            for statement in SCHEMA:
                db.execute(statement)
            brief_archive.initialize_archive(db)
            _restore_lot_ids(db)
            _recheck_legacy(db)
            if self.members is not None:
                # Public deliveries and each person's evaluation cursor commit
                # independently. Never lose a failed private projection on restart.
                db.execute("""CREATE TABLE IF NOT EXISTS brief_deliveries (
                        seq INTEGER PRIMARY KEY, symbol TEXT NOT NULL,
                        doc_id INTEGER NOT NULL REFERENCES brief_docs(id),
                        UNIQUE(symbol,doc_id))""")
                db.execute("""CREATE TABLE IF NOT EXISTS brief_progress (
                        owner TEXT PRIMARY KEY, through_seq INTEGER NOT NULL)""")

    def bind(self, owner, config: Monitor, now: datetime, *, demo=False):
        with self.store._access(write=True) as db:
            tid = config.task_id
            task = self.store._row((owner, tid))
            spec = json.loads(task["spec"])
            if task["status"] == "cancelled":
                raise Conflict("事项已停止")
            label = db.execute(
                "SELECT lot FROM desk_lots WHERE owner=? AND task_id=?", (owner, tid)
            ).fetchone()
            lot = label[0] if label else spec.get("lot", "未分批")
            instrument = canonical_instrument(spec["instrument"])
            portfolio = portfolio_state(db, owner)
            lot_id = _lot_id(portfolio, instrument, lot)
            if config.holding and lot_id is None:
                raise Conflict("未找到该交易工具与批次的有效快照")
            params = config.model_dump(exclude={"task_id", "holding"}) | {
                "thesis": spec.get("judgment", ""),
                "confirmed_at": stamp(now),
                "bound_at": stamp(now),
            }
            params = _at_binding(params, notebook_state(db, owner, tid)["cards"])
            if config.holding:
                params["start_version"] = portfolio["version"]
            if demo:
                if (
                    owner != "demo-a"
                    or tid != PILOT_TASK
                    or params["symbol"] != PILOT["symbol"]
                ):
                    raise ValueError("合成基线仅用于演练")
                params = PILOT.copy()
            old = db.execute(
                "SELECT * FROM brief_plans WHERE owner=? AND task_id=?", (owner, tid)
            ).fetchone()
            if old:
                keys = ("symbol", "term", "topic", "threshold", "fiscal_quarter")
                if (
                    all(json.loads(old["params"]).get(k) == params.get(k) for k in keys)
                    and bool(old["holding"]) == config.holding
                    and old["instrument"] == instrument
                    and old["lot"] == lot
                    and (
                        not config.holding
                        or db.execute(
                            "SELECT 1 FROM brief_lots WHERE owner=? AND task_id=? AND lot_id=?",
                            (owner, tid, lot_id),
                        ).fetchone()
                    )
                ):
                    return
                raise Conflict("该事项已有跟踪条件，不能覆盖事前记录")
            db.execute(
                "INSERT INTO brief_plans VALUES(?,?,?,?,?,?,?)",
                (
                    owner,
                    tid,
                    config.symbol,
                    instrument,
                    lot,
                    int(config.holding),
                    _encode(params),
                ),
            )
            if config.holding:
                db.execute("INSERT INTO brief_lots VALUES(?,?,?)", (owner, tid, lot_id))

    def register(self, symbol):
        with self.store._access(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO brief_feeds(symbol,status,reason) VALUES(?,'unchecked','尚未检查')",
                (symbol,),
            )

    def start(self, symbol, now):
        self.register(symbol)
        with self.store._access(write=True) as db:
            old = db.execute(
                "SELECT * FROM brief_feeds WHERE symbol=?", (symbol,)
            ).fetchone()
            db.execute(
                """UPDATE brief_feeds SET status='checking',attempted=?,reason='正在补查',
                       start_at=last_ok,added=0 WHERE symbol=?""",
                (stamp(now), symbol),
            )
            return old["cursor"]

    def fail(self, symbol, reason):
        with self.store._access(write=True) as db:
            db.execute(
                "UPDATE brief_feeds SET status='failed',reason=? WHERE symbol=?",
                (reason[:220], symbol),
            )

    def _index(self, db, row, now, *, only=None):
        doc = _decode(row)
        symbols = brief_archive.symbols_for(db, doc["id"])
        owners = (
            {only[0]}
            if only
            else {
                r[0]
                for symbol in symbols
                for r in db.execute(
                    "SELECT DISTINCT owner FROM brief_plans WHERE symbol=?", (symbol,)
                )
            }
        )
        for owner in sorted(owners):
            portfolio = portfolio_state(db, owner)
            for plan in _active(db, owner, portfolio):
                if plan["symbol"] not in symbols or not plan["active"]:
                    continue
                if only and only[1] is not None and plan["task_id"] != only[1]:
                    continue
                tid = plan["task_id"]
                if db.execute(
                    "SELECT 1 FROM brief_reviews WHERE owner=? AND task_id=? AND doc_id=?",
                    (owner, tid, doc["id"]),
                ).fetchone():
                    continue
                base = _baseline(db, plan, datetime.fromisoformat(doc["published_at"]))
                if base.get("decision") == "abandon":
                    continue
                rule = brief_archive.evaluate_edition(db, row, base, evaluate)
                if rule["route"] == "unrelated":
                    continue
                approved = self.members is None and _is_approved(plan, doc, base)
                envelope = prepare(doc, base, rule, approved=True) if approved else None
                receipt = self.receipts.get(envelope["binding"]) if envelope else None
                draft = analyze(doc, base, rule, approved=approved, receipt=receipt)
                db.execute(
                    """INSERT INTO brief_reviews(owner,task_id,doc_id,at,baseline,result,draft)
                              VALUES(?,?,?,?,?,?,?)""",
                    (
                        owner,
                        tid,
                        doc["id"],
                        stamp(now),
                        _encode(base),
                        _encode(rule),
                        _encode(draft),
                    ),
                )

    def commit(self, symbol, page, now):
        """Distinct content is append-only. Late older editions cannot replace the current edition."""
        with self.store._access(write=True) as db:
            n = 0
            if (
                db.execute(
                    "SELECT 1 FROM brief_feeds WHERE symbol=?", (symbol,)
                ).fetchone()
                is None
            ):
                raise ValueError("来源未登记")
            if (
                not isinstance(page["events"], list)
                or type(page["has_more"]) is not bool
            ):
                raise ValueError("错误的来源响应")
            for doc in page["events"]:
                if not isinstance(doc, dict):
                    raise TypeError("错误的公告格式")
                pub, received = _public_document(doc, symbol, now)
                content = doc["text"]
                if doc["source"] == "SEC EDGAR" and content.startswith("EX-99.1"):
                    # Strip a variable SGML filename header only for matching, never for citation.
                    content = re.sub(
                        r"^EX-99\.1\n\d+\n[^\n]+\.html?\n",
                        "",
                        content,
                        flags=re.IGNORECASE,
                    )
                key = fingerprint({"text": " ".join(content.split())})
                current, added = brief_archive.archive(
                    db, doc, key, pub, received, _encode(doc)
                )
                n += int(added)
                if self.members is None:
                    self._index(db, current, now)
                else:
                    db.execute(
                        "INSERT OR IGNORE INTO brief_deliveries(symbol,doc_id) VALUES(?,?)",
                        (symbol, current["id"]),
                    )
            if not isinstance(page["cursor"], str) or not page["cursor"]:
                raise ValueError("来源没有返回有效进度")
            db.execute(
                "UPDATE brief_feeds SET cursor=?,added=added+? WHERE symbol=?",
                (page["cursor"], n, symbol),
            )
            if not page["has_more"]:
                db.execute(
                    """UPDATE brief_feeds SET last_ok=?, status=CASE WHEN added>0 THEN 'updated' ELSE 'quiet' END,
                            reason=CASE WHEN added>0 THEN '已归档新原件' ELSE '已查完，未见新版本' END WHERE symbol=?""",
                    (stamp(now), symbol),
                )
        if self.members is not None:
            for owner in self.members.owners():
                self.catch_up(owner, now)
        return n

    def catch_up(self, owner, now):
        """Project only committed public deliveries to one active owner."""
        if self.members is None:
            return
        try:
            with self.members.guard(owner), self.store._access(write=True) as db:
                through = db.execute(
                    "SELECT COALESCE((SELECT through_seq FROM brief_progress WHERE owner=?),0)",
                    (owner,),
                ).fetchone()[0]
                rows = db.execute(
                    """SELECT b.seq,d.* FROM brief_deliveries b
                    JOIN brief_docs d ON d.id=b.doc_id WHERE b.seq>? ORDER BY b.seq""",
                    (through,),
                ).fetchall()
                if rows:
                    if db.execute(
                        "SELECT 1 FROM brief_plans WHERE owner=? LIMIT 1", (owner,)
                    ).fetchone():
                        for row in rows:
                            self._index(db, row, now, only=(owner, None))
                    db.execute(
                        "INSERT OR REPLACE INTO brief_progress(owner,through_seq) VALUES(?,?)",
                        (owner, rows[-1]["seq"]),
                    )
        except Exception as exc:  # noqa: BLE001 - retry only this member on the next digest cycle
            logging.getLogger(__name__).warning(
                "Personal filing review pending (%s)", type(exc).__name__
            )

    def check(self, symbol, collector, clock=lambda: datetime.now(UTC)):
        cursor = self.start(symbol, clock())
        try:
            for _ in range(20):
                page = collector(symbol, cursor)
                if page["has_more"] and cursor == page["cursor"]:
                    raise ValueError("来源没有推进")
                self.commit(symbol, page, clock())
                if not page["has_more"]:
                    return
                cursor = page["cursor"]
            self.fail(symbol, "待补查的公告较多，下一轮从已归档位置继续")
        except (ConnectionError, FeedError) as exc:
            msg = str(exc)
            self.fail(
                symbol,
                msg
                if msg.startswith(("SEC ", "补查", "近期索引", "未能唯一"))
                else "来源连接失败，请检查网络或 SEC 公告范围",
            )
        except TimeoutError:
            self.fail(symbol, "来源超时，将从最后成功位置继续")
        except (ValueError, KeyError, TypeError, ArithmeticError):
            self.fail(symbol, "来源或提取结果校验失败，未推进本页进度")

    def reindex(self, owner, task_id, now):
        """Locally check the latest stored editions after binding a new condition."""
        with self.store._access(write=True) as db:
            plan = db.execute(
                "SELECT symbol FROM brief_plans WHERE owner=? AND task_id=?",
                (owner, task_id),
            ).fetchone()
            if not plan:
                raise NotFound("未找到跟踪计划")
            for row in brief_archive.latest_for(db, plan["symbol"]):
                self._index(db, row, now, only=(owner, task_id))

    def document(self, doc_id):
        with self.store._access() as db:
            row = db.execute(
                "SELECT * FROM brief_docs WHERE id=?", (doc_id,)
            ).fetchone()
            if row is None:
                raise NotFound("没有该公开版本")
            return _decode(row)

    def _read(self, db, owner, now):
        plans = {
            p["task_id"]: p for p in _active(db, owner, portfolio_state(db, owner))
        }
        rows = db.execute(
            """SELECT r.id,r.task_id,r.doc_id,r.at,d.event_id,d.source,d.edition,d.published_at,d.received_at,
                             COALESCE(c.baseline,r.baseline) AS baseline,
                             COALESCE(c.result,r.result) AS result,
                             COALESCE(c.draft,r.draft) AS draft,c.through_decision,
                             json_extract(d.document,'$.title') AS title,
                             json_extract(d.document,'$.locator') AS locator,
                             json_extract(d.document,'$.url') AS url,
                             json_extract(d.document,'$.occurred_at') AS occurred_at
                      FROM brief_reviews r JOIN brief_docs d ON d.id=r.doc_id
                      LEFT JOIN brief_rechecks c ON c.review_id=r.id
                      WHERE r.owner=? ORDER BY d.published_at DESC,d.edition DESC,r.id DESC""",
            (owner,),
        ).fetchall()
        marks = dict(
            db.execute(
                """SELECT decision_seq,through_review FROM brief_wait_marks m
               JOIN brief_decisions d ON d.seq=m.decision_seq WHERE d.owner=?""",
                (owner,),
            )
        )
        decisions = {}
        for d in db.execute(
            """SELECT seq,review_id,at,action,note,until FROM brief_decisions
                             WHERE owner=? ORDER BY seq DESC""",
            (owner,),
        ):
            decisions.setdefault(d["review_id"], []).append(dict(d))
        items = []
        events = set()
        replaced = set()
        # Only a genuinely new matching delivery can wake an unqualified
        # "until next match" wait. A dated personal instruction is per event.
        matches = {}
        for row in rows:
            p = plans[row["task_id"]]
            result = json.loads(row["result"])
            history = decisions.get(row["id"], [])
            action = history[0] if history else None
            key = (row["task_id"], row["source"], row["event_id"])
            rechecked = row["through_decision"] is not None
            status = result["route"]
            if not p["active"]:
                status = "closed"
            elif key in events and (
                key in replaced
                or not action
                or action["action"] not in {"snooze", "request_evidence"}
            ):
                status = "superseded"
            elif action and (
                not rechecked
                or action["seq"] > row["through_decision"]
                or action["action"] in {"snooze", "request_evidence"}
            ):
                status = {
                    "confirm": "confirmed",
                    "revise": "revised",
                    "request_evidence": "gap",
                    "snooze": "waiting",
                }[action["action"]]
                if status == "waiting":
                    marker = marks.get(action["seq"])
                    # Legacy bare API requests on undated event topics meant
                    # "until next match". The UI always saves the user's task.
                    next_match = (
                        not action["note"]
                        and marker is not None
                        and not p["params"].get("fiscal_quarter")
                        and p["params"]["topic"]
                        in {"financing", "acceptance", "payment", "hbm"}
                    )
                    if next_match and matches.get(row["task_id"], 0) > marker:
                        status = "superseded"
                    elif action["until"] <= stamp(now):
                        status = "due"
            if (
                key not in events
                and result["route"] == "review"
                and result["code"] == "evidence_candidate"
            ):
                matches[row["task_id"]] = max(matches.get(row["task_id"], 0), row["id"])
            target = p["params"].get("fiscal_quarter")
            in_scope = not target or target == result.get("fiscal_quarter")
            if (in_scope and result["route"] in {"review", "quiet"}) or result[
                "code"
            ] == "withdrawn":
                replaced.add(key)
            events.add(key)
            base = json.loads(row["baseline"])
            items.append(
                {
                    "id": row["id"],
                    "task_id": row["task_id"],
                    "doc_id": row["doc_id"],
                    "instrument": p["instrument"],
                    "lot": p["lot"],
                    "lot_id": p["lot_id"],
                    "held": p["held"],
                    "title": row["title"],
                    "symbol": p["symbol"],
                    "source": row["source"],
                    "edition": row["edition"],
                    "event_id": row["event_id"],
                    "url": row["url"],
                    "locator": row["locator"],
                    "occurred_at": row["occurred_at"],
                    "published_at": row["published_at"],
                    "received_at": row["received_at"],
                    "at": row["at"],
                    "baseline": base,
                    "rule": result,
                    "ai": json.loads(row["draft"]),
                    "rechecked": rechecked,
                    "status": status,
                    "actions": history,
                    # A recheck is a version change even before the next user
                    # decision. Old clients may not acknowledge a changed verdict.
                    "version": (action["seq"] if action else 0) + int(rechecked),
                }
            )
        feeds = [
            dict(r)
            for r in db.execute("""SELECT symbol,status,attempted,last_ok,start_at,reason,added
                                           FROM brief_feeds ORDER BY symbol""")
        ]
        pending = set()
        if self.members is not None:
            pending = {
                r[0]
                for r in db.execute(
                    """SELECT DISTINCT symbol FROM brief_deliveries
                    WHERE seq>COALESCE((SELECT through_seq FROM brief_progress WHERE owner=?),0)""",
                    (owner,),
                )
            }
        for feed in feeds:
            if feed["symbol"] in pending and feed["status"] in {"quiet", "updated"}:
                feed.update(status="checking", reason="已收录原件，个人条件尚待核对")
            info = brief_archive.quarantine_summary(db, feed["symbol"])
            if info["count"]:
                feed["quarantine"] = info
                feed["reason"] += (
                    f"。已隔离 {info['count']} 份迟到版本，{info['last_reason']}"
                )
        public = [
            dict(r)
            for r in db.execute("""SELECT id,event_id,edition,source,symbol,published_at,
                        received_at,json_extract(document,'$.title') AS title
                        FROM brief_docs ORDER BY received_at DESC,id DESC""")
        ]
        return {
            "items": items,
            "plans": list(plans.values()),
            "feeds": feeds,
            "documents": public,
        }

    def read(self, owner, now):
        with self.store._access() as db:
            return self._read(db, owner, now)

    def act(self, owner, choice: ResponseAction, now):
        digest = fingerprint(choice.model_dump(mode="json"))
        at = stamp(now)
        with self.store._access(write=True) as db:
            old = db.execute(
                "SELECT * FROM brief_decisions WHERE owner=? AND request_id=?",
                (owner, choice.request_id),
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("请求号已用于其他操作")
                extra = db.execute(
                    "SELECT 1 FROM brief_rechecks WHERE review_id=? AND through_decision<?",
                    (old["review_id"], old["seq"]),
                ).fetchone()
                return {"version": old["seq"] + int(bool(extra)), "at": old["at"]}
            review = next(
                (
                    r
                    for r in self._read(db, owner, now)["items"]
                    if r["id"] == choice.review_id
                ),
                None,
            )
            if not review:
                raise NotFound("未找到本人的复核项")
            if at < review["at"] or (
                review["actions"] and at < review["actions"][0]["at"]
            ):
                raise Conflict("决定时间不能早于原始记录")
            if review["version"] != choice.version or review["status"] in {
                "closed",
                "superseded",
            }:
                raise Conflict("该事项已变化，请刷新后再确认")
            until = stamp(choice.until) if choice.until else None
            if until and until <= at:
                raise Conflict("请选择将来的复查时间")
            seq = db.execute(
                """INSERT INTO brief_decisions(owner,request_id,digest,review_id,at,action,note,until)
                               VALUES(?,?,?,?,?,?,?,?)""",
                (
                    owner,
                    choice.request_id,
                    digest,
                    review["id"],
                    at,
                    choice.action,
                    choice.note,
                    until,
                ),
            ).lastrowid
            if choice.action == "snooze":
                db.execute(
                    """INSERT INTO brief_wait_marks(decision_seq,through_review)
                       SELECT ?,MAX(id) FROM brief_reviews WHERE owner=? AND task_id=?""",
                    (seq, owner, review["task_id"]),
                )
            # Publish an edition-scoped receipt into the existing personal timeline.
            # A later revision cannot inherit a disposition for an old source.
            task = self.store._row((owner, review["task_id"]))
            receipt = {
                "action": "opinion" if choice.action == "revise" else choice.action,
                "task_id": review["task_id"],
                "request_id": "brief-" + choice.request_id,
                "scope": "brief:" + str(review["id"]),
                "version": task["version"],
                "at": at,
                "until": until,
                "note": choice.note
                or ("等待约定日期复查" if until else "已核对公告，维持判断"),
            }
            db.execute(
                """INSERT INTO desk_changes(owner,request_id,action,task_id,at,fingerprint,receipt)
                          VALUES(?,?,?,?,?,?,?)""",
                (
                    owner,
                    receipt["request_id"],
                    receipt["action"],
                    receipt["task_id"],
                    at,
                    digest,
                    _encode(receipt),
                ),
            )
            return {"version": seq + int(review["rechecked"]), "at": at}

    def pending_jobs(self):
        """Never export user input. Only the immutable pilot can leave the DB."""
        with self.store._access() as db:
            rows = db.execute(
                """SELECT r.id AS review_id, r.baseline, r.result, d.* FROM brief_reviews r
                              JOIN brief_docs d ON r.doc_id=d.id WHERE r.owner='demo-a' AND r.task_id=?
                              AND json_extract(r.draft,'$.status')='pending'
                              AND NOT EXISTS (SELECT 1 FROM brief_rechecks c WHERE c.review_id=r.id)""",
                (PILOT_TASK,),
            ).fetchall()
            if not rows:
                return []
            pending = {
                i["id"]
                for i in self._read(db, "demo-a", datetime.now(UTC))["items"]
                if i["status"] in {"review", "quiet"}
            }
            jobs = []
            for row in rows:
                plan = json.loads(row["baseline"])
                if row["review_id"] not in pending or plan != PILOT:
                    continue
                envelope = prepare(
                    _decode(row), plan, json.loads(row["result"]), approved=True
                )
                if envelope:
                    jobs.append(envelope)
            return jobs

    def apply_receipts(self):
        """Attach a reviewed answer to its exact original. An edition change invalidates it."""
        with self.store._access(write=True) as db:
            rows = db.execute(
                """SELECT r.id AS review_id, r.baseline, r.result, d.* FROM brief_reviews r
                              JOIN brief_docs d ON r.doc_id=d.id WHERE r.owner='demo-a' AND r.task_id=?
                              AND json_extract(r.draft,'$.status')='pending'
                              AND NOT EXISTS (SELECT 1 FROM brief_rechecks c WHERE c.review_id=r.id)""",
                (PILOT_TASK,),
            ).fetchall()
            for r in rows:
                doc = _decode(r)
                plan = json.loads(r["baseline"])
                rule = json.loads(r["result"])
                if plan != PILOT or doc["source"] != "SEC EDGAR":
                    continue
                envelope = prepare(doc, plan, rule, approved=True)
                if not envelope or envelope["binding"] not in self.receipts:
                    continue
                answer = analyze(
                    doc,
                    plan,
                    rule,
                    approved=True,
                    receipt=self.receipts[envelope["binding"]],
                )
                if answer["status"] == "draft":
                    answer["attached_at"] = stamp(datetime.now(UTC))
                    db.execute(
                        "UPDATE brief_reviews SET draft=? WHERE id=?",
                        (_encode(answer), r["review_id"]),
                    )
