"""Two independent local jobs. Every review refers to a frozen owner-scoped edition."""

from __future__ import annotations

import json
import logging
import threading
import zlib
from collections import defaultdict
from contextlib import nullcontext
from datetime import UTC, timedelta
from typing import Literal

from pydantic import Field

from . import (
    g2_daily_feed,
    g2_local_model,
    g4_origins,
    g4c_validation,
    strategy_alerts,
    strategy_lesson,
)
from .contracts import ManualPlan, Record, Text, fingerprint
from .g2_analysis import build_report, demo_inputs, instant, strategy_evidence
from .g2_news import News
from .g2_strategy import P2bConfig, run_strategy, version_fields
from .notebook import EventID, Operation
from .portfolio import Instrument
from .store import Conflict, NotFound

log = logging.getLogger(__name__)
Kind = Literal["brief", "strategy"]
Source = Literal["local", "sample", "demo"]
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g2_annotations (
       owner TEXT, binding TEXT, outcome TEXT, next_check TEXT, attempts INTEGER,
       PRIMARY KEY(owner,binding))""",
    """CREATE TABLE IF NOT EXISTS g2_editions (
       owner TEXT, kind TEXT, version INTEGER, at TEXT NOT NULL, digest TEXT NOT NULL,
       summary TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(owner,kind,version))""",
    """CREATE TABLE IF NOT EXISTS g2_workers (
       owner TEXT, kind TEXT, checked_at TEXT, last_success TEXT, failures INTEGER,
       retry_at TEXT, PRIMARY KEY(owner,kind))""",
    """CREATE TABLE IF NOT EXISTS g2_receipts (
       owner TEXT, request_id TEXT, digest TEXT NOT NULL, response TEXT NOT NULL,
       PRIMARY KEY(owner,request_id))""",
    """CREATE TABLE IF NOT EXISTS g2_feed_reads (
       owner TEXT NOT NULL, document_id TEXT NOT NULL, edition INTEGER NOT NULL,
       at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'brief' CHECK(kind='brief'),
       PRIMARY KEY(owner,document_id),
       FOREIGN KEY(owner,kind,edition) REFERENCES g2_editions(owner,kind,version)
       ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS g2_feed_read_times ON g2_feed_reads(owner,at)",
    """CREATE TABLE IF NOT EXISTS g2_actions (
       owner TEXT, scope TEXT, version INTEGER, kind TEXT, edition INTEGER,
       instrument TEXT, action TEXT, task_id TEXT, note TEXT, at TEXT, payload TEXT,
       PRIMARY KEY(owner,scope,version),
       FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id),
       FOREIGN KEY(owner,kind,edition) REFERENCES g2_editions(owner,kind,version))""",
)


class Run(Operation):
    source: Source
    config: P2bConfig
    sessions: int = Field(default=40, ge=10, le=120, strict=True)


class Response(Operation):
    kind: Kind
    edition: EventID
    instrument: Instrument
    action: Literal["initial", "confirm", "research"]
    note: Text
    choice: Literal["include", "skip", "veto"] | None = None
    question: str = Field(default="", max_length=160)


class Search(Record):
    query: Text
    instrument: Instrument | None = None


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _digest(request):
    item = request.model_dump(mode="json")
    if isinstance(request, Response) and request.choice is None:
        item.pop("choice")
    return fingerprint(item)


def _receipt(db, owner, request):
    row = db.execute(
        "SELECT digest,response FROM g2_receipts WHERE owner=? AND request_id=?",
        (owner, request.request_id),
    ).fetchone()
    if row:
        if row[0] != _digest(request):
            raise Conflict("请求编号已用于不同操作")
        return json.loads(row[1])


def _save(db, owner, request, data):
    db.execute(
        "INSERT INTO g2_receipts VALUES(?,?,?,?)",
        (
            owner,
            request.request_id,
            _digest(request),
            _json(data),
        ),
    )
    return data


def _get(db, owner, kind, version=None):
    if version is None:
        row = db.execute(
            "SELECT summary FROM g2_editions WHERE owner=? AND kind=? ORDER BY version DESC LIMIT 1",
            (owner, kind),
        ).fetchone()
        return _with_versions(kind, json.loads(row[0])) if row else None
    row = db.execute(
        "SELECT payload FROM g2_editions WHERE owner=? AND kind=? AND version=?",
        (owner, kind, version),
    ).fetchone()
    if not row:
        raise NotFound("未找到本人可查看的版本")
    return _with_versions(kind, json.loads(zlib.decompress(row[0])))


def _with_versions(kind, data):
    if kind == "strategy":
        for key, value in version_fields(data["version"]).items():
            data.setdefault(key, value)
    return data


def _save_version(db, owner, kind, data, at):
    # Poll timestamps alone never mint new editions. Preserve changes of status or coverage.
    inputs = dict(data)
    if kind == "brief":
        inputs["day"] = at.date().isoformat()
        inputs["sources"] = [(x["source"], x["status"]) for x in data["sources"]]
    else:
        # The combined version already commits both parts. Adding projections
        # must not produce a new edition for an unchanged RC1 snapshot.
        inputs.pop("algorithm_version", None)
        inputs.pop("parameter_version", None)
        inputs["days"] = [
            {k: v for k, v in d.items() if k != "as_of"} for d in data["days"]
        ]
    digest = fingerprint(inputs)
    last = db.execute(
        "SELECT version, digest, at FROM g2_editions WHERE owner=? AND kind=? ORDER BY version DESC LIMIT 1",
        (owner, kind),
    ).fetchone()
    if last and instant(last["at"]) > at:
        raise Conflict("已有较新的结果，不能回填旧时点")
    if last and last["digest"] == digest:
        live = _get(db, owner, kind)
        if kind == "brief":
            # Update volatile diagnostics without rewriting the frozen report.
            live["sources"] = data["sources"]
            db.execute(
                "UPDATE g2_editions SET summary=? WHERE owner=? AND kind=? AND version=?",
                (_json(live), owner, kind, last["version"]),
            )
        return live
    version = 1 if not last else last["version"] + 1
    item = dict(data, edition=version, at=at.isoformat())
    short = dict(item)
    if kind == "strategy":
        short.pop("days")
        short["latest"] = item["days"][-1]
        short["timeline"] = [
            {
                k: d[k]
                for k in ("date", "equity", "benchmark", "drawdown_pct", "br100_pct")
            }
            for d in item["days"][-item.get("sessions", len(item["days"])) :]
        ]
    else:
        short["events"] = data["events"][:6]
    db.execute(
        "INSERT INTO g2_editions VALUES (?,?,?,?,?,?,?)",
        (
            owner,
            kind,
            version,
            at.isoformat(),
            digest,
            _json(short),
            zlib.compress(_json(item).encode()),
        ),
    )
    return short


def _instrument(data, symbol):
    return next((row for row in data if row["instrument"] == symbol), None)


def _scope(kind, data, row):
    if kind == "strategy":
        # Repeated daily observations of one locked candidate are a single research lead.
        return fingerprint(
            [
                kind,
                data["source"],
                data["version"],
                row["instrument"],
                row.get("signal_date") or data["latest"]["date"],
            ]
        )
    # Creating a new research question changes memory, not the identity of the event.
    return fingerprint(
        [
            kind,
            row["instrument"],
            data["at"][:10],
            row["revisions"],
            sorted(x["id"] for x in row["evidence"]),
            sorted(p["lot_id"] for p in row["lots"]),
        ]
    )


def _opened(db, owner, edition, *, through=None):
    """An independent initial opinion may come from the signal or the linked portfolio."""

    def visible(records):
        return {r[0] for r in records if through is None or instant(r[1]) <= through}

    opened = visible(
        db.execute(
            "SELECT instrument,at FROM g2_actions WHERE owner=? AND kind='strategy' AND action='initial' AND edition=?",
            (owner, edition),
        )
    )
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='g4_events'").fetchone():
        opened.update(
            visible(
                db.execute(
                    """SELECT json_extract(payload,'$.instrument'),at FROM g4_events WHERE owner=? AND kind='start'
               AND ((json_extract(payload,'$.origin.kind')='strategy' AND json_extract(payload,'$.origin.version')=?)
                OR (json_extract(payload,'$.origin.upstream.kind')='strategy' AND json_extract(payload,'$.origin.upstream.version')=?))""",
                    (owner, edition, edition),
                )
            )
        )
    return opened


def _gate_review(db, owner, run):
    """Release only the instrument and edition for which this person recorded an initial opinion."""
    if not run:
        return
    opened = _opened(db, owner, run["edition"])
    for symbol in run.get("reviews", {}):
        if symbol not in opened:
            run["reviews"][symbol] = {"locked": True, "checks": []}


class Intelligence:
    def __init__(self, store, root, desk, read_board, *, public=False, apple_ai=False):
        self.apple_ai = apple_ai
        self.store = store
        self.desk = desk
        self.read_board = read_board
        self.news = News(store, root, public=public)
        self.members = getattr(desk, "members", None)
        # A newly invited owner can run immediately without recycling the service.
        # Existing G4C operations share this same per-owner strategy lock.
        self.locks = defaultdict(threading.Lock)
        with store._access(write=True) as db:
            for sql in _SCHEMA:
                db.execute(sql)
            g4_origins.ensure_schema(db)
            g4c_validation.ensure(db)
            strategy_alerts.ensure(db)
            strategy_lesson.ensure(db)

    def now(self):
        return self.desk.clock().astimezone(UTC)

    def owners(self):
        return (
            self.members.owners() if self.members is not None else ("demo-a", "demo-b")
        )

    def _guard(self, owner):
        return self.members.guard(owner) if self.members is not None else nullcontext()

    def ensure_member(self, owner):
        """Prime both jobs once on first login, even after the worker has started."""
        # A returning reader can use the latest committed result while the next
        # run works. Do not wait for its job lock just to check last_success.
        with self._guard(owner), self.store._access() as db:
            ready = {
                row["kind"]
                for row in db.execute(
                    "SELECT kind FROM g2_workers WHERE owner=? AND last_success IS NOT NULL",
                    (owner,),
                )
            }
        for kind in ("brief", "strategy"):
            if kind in ready:
                continue
            try:
                self.job(owner, kind, bootstrap=True)
            except Conflict:
                # Keep a recoverable source failure local to this one job. A
                # disabled or superseded login itself must still be rejected.
                if self.members is not None and not self.members.active(owner):
                    raise

    def read(self, owner, since=None):
        with self.store._access() as db:
            result = {
                "defaults": P2bConfig().model_dump(),
                "apple_ai": self.apple_ai,
                "lessons": True,
            }
            for k in ("strategy", "brief"):
                item = _get(db, owner, k)
                if item:
                    rows = (
                        item["rows"]
                        if k == "brief"
                        else item["latest"]["signals"] + item["latest"]["candidates"]
                    )
                    for row in rows:
                        if self.apple_ai and k == "brief":
                            evidence, binding = self._input(row)
                            if evidence:
                                previous = db.execute(
                                    "SELECT outcome FROM g2_annotations WHERE owner=? AND binding=?",
                                    (owner, binding),
                                ).fetchone()
                                if previous:
                                    row["assistant"] = json.loads(previous[0])
                        scope = _scope(k, item, row)
                        trail = list(
                            db.execute(
                                """SELECT action,version,at,note,task_id,payload,edition FROM g2_actions
                            WHERE owner=? AND scope=? ORDER BY version""",
                                (owner, scope),
                            )
                        )
                        row["responses"] = [
                            dict(r) | {"payload": json.loads(r["payload"])}
                            for r in trail
                        ]
                # The brief history needs timestamps only. Avoid decoding every
                # historical feed just to display the latest edition numbers.
                history = db.execute(
                    """SELECT version,at,
                         CASE WHEN kind='strategy' THEN json_extract(summary,'$.summary.return_pct') END AS performance,
                         CASE WHEN kind='strategy' THEN json_extract(summary,'$.label') END AS label,
                         CASE WHEN kind='strategy' THEN json_extract(summary,'$.version') END AS rule
                       FROM g2_editions WHERE owner=? AND kind=? ORDER BY version DESC LIMIT 16""",
                    (owner, k),
                )
                result[k] = item
                result[k + "_history"] = [
                    dict(r) | (version_fields(r["rule"]) if k == "strategy" else {})
                    for r in history
                ]
            end = self.now()
            start = instant(since) if since else end - timedelta(hours=48)
            recent = [
                a
                for a in (result["brief"] or {}).get("activity", [])
                if start < instant(a["available_at"]) <= end
            ]
            tracked = {r["instrument"] for r in (result["brief"] or {}).get("rows", [])}
            result["arrival"] = {
                "since": start.isoformat(),
                "count": len(recent),
                "related": sum(bool(set(a["symbols"]) & tracked) for a in recent),
                "checkpoint": bool(since),
            }
            result["jobs"] = {
                r["kind"]: dict(r)
                for r in db.execute(
                    "SELECT kind,checked_at,last_success,failures,retry_at FROM g2_workers WHERE owner=?",
                    (owner,),
                )
            }
            result["links"] = []
            for row in db.execute(
                """SELECT a.kind,a.edition,a.instrument,a.task_id,a.note,a.at,a.payload,
                          CASE WHEN a.kind='strategy'
                            THEN json_extract(e.summary,'$.source') END AS source
                   FROM g2_actions a JOIN g2_editions e USING(owner,kind)
                   WHERE a.owner=? AND a.task_id IS NOT NULL AND e.version=a.edition
                   ORDER BY a.at DESC""",
                (owner,),
            ):
                link = dict(row)
                payload = json.loads(link.pop("payload"))
                if "document_id" in payload:
                    link.update(payload)
                result["links"].append(link)
            result["strategy_alerts"] = strategy_alerts.read(
                db, owner, result["strategy"]
            )
            _gate_review(db, owner, result["strategy"])
            result["feed"] = g2_daily_feed.personal_feed(
                db, owner, result["brief"], result["links"]
            )
        return result

    def edition(self, owner, kind, version):
        with self.store._access() as db:
            value = _get(db, owner, kind, version)
            if kind == "strategy":
                _gate_review(db, owner, value)
            return value

    @staticmethod
    def _input(row):
        # Only a preselected public SEC excerpt crosses the process boundary.
        doc = next(
            (x for x in row["evidence"] if x["kind"] == "sec" and x["is_latest"]), None
        )
        if doc is None:
            return None, None
        return doc, fingerprint(
            [g2_local_model.MODEL, doc["id"], doc["excerpt"], doc["paragraph"]]
        )

    def annotate_next(self, owner):
        if not self.apple_ai:
            return
        with self._guard(owner):
            return self._annotate_next(owner)

    def _annotate_next(self, owner):
        now = self.now()
        with self.store._access() as db:
            current = _get(db, owner, "brief")
            if not current:
                return
            for row in current["rows"]:
                evidence, key = self._input(row)
                if not evidence:
                    continue
                old = db.execute(
                    "SELECT * FROM g2_annotations WHERE owner=? AND binding=?",
                    (owner, key),
                ).fetchone()
                if not old or (old["next_check"] and instant(old["next_check"]) <= now):
                    break
            else:
                return
        # Never hold a research transaction while waiting for inference.
        result = g2_local_model.analyze(
            {
                k: evidence.get(k)
                for k in ("kind", "source", "url", "synthetic", "is_latest", "excerpt")
            }
        )
        attempts = (old["attempts"] if old else 0) + 1
        retry = None
        if result["status"] != "draft":
            delay = (
                1800
                if result["status"] == "unavailable"
                else min(1800, 30 * 2 ** min(attempts - 1, 6))
            )
            retry = (now + timedelta(seconds=delay)).isoformat()
        result.update(
            document=evidence["id"],
            paragraph=evidence["paragraph"],
            checked_at=now.isoformat(),
            retry_at=retry,
        )
        with self.store._access(write=True) as db:
            latest = _get(db, owner, "brief")
            if not any(self._input(r)[1] == key for r in latest["rows"]):
                return
            db.execute(
                "INSERT OR REPLACE INTO g2_annotations VALUES(?,?,?,?,?)",
                (owner, key, _json(result), retry, attempts),
            )

    def _review(self, owner, day, source):
        close = instant(day["close_time"])
        symbols = dict.fromkeys(
            item["instrument"] for item in day["signals"] + day["candidates"]
        )
        docs = self.news.review_documents(
            owner, symbols, close, demo=demo_inputs(close) if source == "demo" else None
        )
        return {
            symbol: {
                **strategy_evidence(items),
                "cutoff": close.isoformat(),
                "synthetic": source == "demo",
            }
            for symbol, items in docs.items()
        }

    def _strategy(self, owner, cmd=None, *, approval=None):
        with self.store._access() as db:
            if cmd and (prior := _receipt(db, owner, approval or cmd)):
                return prior
            previous = _get(db, owner, "strategy")
        version = previous["edition"] if previous else 0
        if cmd is None:
            if (
                previous
                and previous.get("validation")
                and previous["source"] == "demo"
                and previous["version"] == P2bConfig(**previous["config"]).version
            ):
                return previous
            source = (
                previous["source"]
                if previous
                else ("demo" if self.desk.offline else "sample")
            )
            cfg = P2bConfig(**previous["config"]) if previous else P2bConfig()
            sessions = (
                previous["sessions"]
                if previous
                else getattr(self, "default_sessions", 40)
            )
        else:
            if cmd.expected_version != version:
                raise Conflict("策略已更新，请刷新再试")
            source, cfg, sessions = cmd.source, cmd.config, cmd.sessions
        now = self.now()
        capture = []
        continuity = {}
        resume = None
        if previous and source != "demo" and previous["version"] == cfg.version:
            with self.store._access() as db:
                if source == previous["source"]:
                    resume = version if previous.get("validation") else None
                elif cmd:
                    # Switching the display feed back must not create a new
                    # cash-start position. Do not notify for the inactive gap.
                    prior_run = db.execute(
                        """SELECT version FROM g2_editions WHERE owner=? AND kind='strategy'
                           AND json_extract(summary,'$.source')=?
                           AND json_extract(summary,'$.version')=?
                           AND json_extract(summary,'$.validation.archive') IS NOT NULL
                           ORDER BY version DESC LIMIT 1""",
                        (owner, source, cfg.version),
                    ).fetchone()
                    resume = prior_run[0] if prior_run else None
                if resume is not None:
                    _, saved = g4c_validation._frozen(db, owner, resume)
                    continuity["previous_capture"] = saved["data"]
        run = run_strategy(
            cfg,
            **continuity,
            capture=capture,
            source=source,
            now=now,
            market=self.desk.market,
            universe=self.desk.universe,
            sessions=sessions,
        )
        if source != "demo":
            run["monitor"]["alert_start"] = (
                previous.get("monitor", {}).get(
                    "alert_start", previous["latest"]["date"]
                )
                if resume == version
                else run["days"][-1]["date"]
            )
        g4c_validation.prepare(run, capture)
        run["sessions"] = sessions
        run["reviews"] = self._review(owner, run["days"][-1], source)
        with self.store._access(write=True) as db:
            item = _save_version(db, owner, "strategy", run, now)
            if item["edition"] > version:
                strategy_alerts.record(db, owner, run, item)
                g4_origins.record_day(db, owner, item, now)
                g4c_validation.archive(
                    db, owner, dict(run, edition=item["edition"]), capture
                )
            if approval:
                validation = (
                    strategy_lesson
                    if isinstance(approval, strategy_lesson.Choose)
                    else g4c_validation
                )
                validation.commit_adoption(db, owner, approval, item["edition"], now)
            return (
                _save(db, owner, approval or cmd, {"edition": item["edition"]})
                if cmd
                else item
            )

    def _brief(self, owner):
        self.news.sync(owner, self.now())
        now = self.now()
        with self.store._lock:
            board = self.read_board(owner)
            with self.store._access() as db:
                board["strategy_origins"] = dict(
                    db.execute(
                        """SELECT a.task_id,json_extract(e.summary,'$.source')
                       FROM g2_actions a JOIN g2_editions e USING(owner,kind)
                       WHERE a.owner=? AND a.kind='strategy' AND a.task_id IS NOT NULL
                         AND a.edition=e.version""",
                        (owner,),
                    )
                )
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='g4_events'"
                ).fetchone():
                    # Preserve the provenance of a second-generation research question.
                    board["strategy_origins"].update(
                        db.execute(
                            """SELECT json_extract(q.payload,'$.task_id'),
                             CASE WHEN json_extract(s.payload,'$.origin.synthetic') THEN 'demo'
                                  ELSE COALESCE(json_extract(s.payload,'$.origin.strategy.source'),
                                                json_extract(s.payload,'$.origin.upstream.source')) END
                           FROM g4_events q JOIN g4_events s USING(owner,plan)
                           WHERE q.owner=? AND q.kind='ask' AND s.kind='start'""",
                            (owner,),
                        )
                    )
            snapshot = self.news.snapshot(owner, now, include_feed=True)

        def recall(sym, query):
            return self.news.search(owner, query, now, instrument=sym, limit=8)["hits"]

        report = build_report(board, snapshot, now, recall)
        report["feed"] = snapshot["feed"]
        with self.store._access(write=True) as db:
            return _save_version(db, owner, "brief", report, now)

    def due(self):
        active = set(self.owners())
        with self.store._access() as db:
            return [
                (r["owner"], r["kind"])
                for r in db.execute(
                    "SELECT owner,kind,retry_at FROM g2_workers WHERE retry_at IS NOT NULL"
                )
                if r["owner"] in active and instant(r["retry_at"]) <= self.now()
            ]

    def job(self, owner, kind, *, manual=None, force=False, bootstrap=False):
        with self._guard(owner), self.locks[owner, kind]:
            with self.store._access() as db:
                # Replaying a committed response is not a new worker success.
                # A later failed check may still need its scheduled retry.
                if kind == "strategy" and manual is not None:
                    prior = _receipt(db, owner, manual)
                    if prior is not None:
                        return prior
                job = db.execute(
                    "SELECT * FROM g2_workers WHERE owner=? AND kind=?", (owner, kind)
                ).fetchone()
                if bootstrap and job and job["last_success"]:
                    return
                now = self.now()
                if (
                    not manual
                    and not force
                    and job
                    and job["retry_at"]
                    and instant(job["retry_at"]) > now
                ):
                    return
            failure = None
            try:
                result = (
                    self._brief(owner)
                    if kind == "brief"
                    else self._strategy(owner, manual)
                )
            except (Conflict, NotFound):
                raise
            except Exception as exc:  # noqa: BLE001 - persist failure without a private exception body
                log.warning("Local %s job failed (%s)", kind, type(exc).__name__)
                failure = exc
            attempts = ((job["failures"] if job else 0) + 1) if failure else 0
            retry = (
                now + timedelta(seconds=min(1800, 30 * 2 ** min(attempts - 1, 6)))
                if failure
                else None
            )
            with self.store._access(write=True) as db:
                db.execute(
                    """INSERT OR REPLACE INTO g2_workers VALUES(?,?,?,?,?,?)""",
                    (
                        owner,
                        kind,
                        now.isoformat(),
                        now.isoformat()
                        if not failure
                        else (job["last_success"] if job else None),
                        attempts,
                        retry.isoformat() if retry else None,
                    ),
                )
            if failure:
                raise Conflict("本轮未完成，已保留上一版并安排补查") from failure
            return result

    def feed_action(self, owner, cmd: g2_daily_feed.FeedCommand):
        with self.store._access(write=True) as db:
            if prior := _receipt(db, owner, cmd):
                return prior
            now = self.now()
            if isinstance(cmd, g2_daily_feed.FeedSocial):
                result = self.news.capture_social(db, owner, cmd, now)
                return _save(db, owner, cmd, result)
            current = _get(db, owner, "brief")
            if (
                not current
                or "feed" not in current
                or current["edition"] != cmd.edition
                or instant(current["at"]) > now
            ):
                raise Conflict("日报已更新，请先核对本版资讯")
            if isinstance(cmd, g2_daily_feed.FeedRead):
                result = g2_daily_feed.mark_read(db, owner, current, cmd, now)
            else:
                result = g2_daily_feed.research(
                    self.store, db, owner, current, cmd, now
                )
            return _save(db, owner, cmd, result)

    def act(self, owner, cmd: Response):
        with self.store._access(write=True) as db:
            if prior := _receipt(db, owner, cmd):
                return prior
            current = _get(db, owner, cmd.kind)
            if not current or current["edition"] != cmd.edition:
                raise Conflict("版本已变化，请先核对新内容")
            is_signal = cmd.kind == "strategy"
            rows = (
                (current["latest"]["signals"] + current["latest"]["candidates"])
                if is_signal
                else current["rows"]
            )
            row = _instrument(rows, cmd.instrument)
            if not row:
                raise NotFound("当前版本没有该标的")
            scope = _scope(cmd.kind, current, row)
            history = list(
                db.execute(
                    "SELECT * FROM g2_actions WHERE owner=? AND scope=? ORDER BY version",
                    (owner, scope),
                )
            )
            if len(history) != cmd.expected_version:
                raise Conflict("本人处理状态已变化，请刷新")
            recorded = self.now()
            if recorded < instant(current["at"]) or any(
                recorded < instant(v["at"]) for v in history
            ):
                raise Conflict("本机时间早于原版本或已保存的判断")
            if cmd.action == "initial" and any(
                not is_signal
                or (v["action"] == "initial" and v["edition"] == cmd.edition)
                for v in history
            ):
                raise Conflict("本次已有初判")
            payload = {"question": cmd.question}
            if (
                is_signal
                and cmd.action == "confirm"
                and row["state"] == "triggered"
                and current["source"] != "demo"
            ):
                event_id = strategy_alerts.identity(current, row)
                if db.execute(
                    "SELECT 1 FROM strategy_alerts WHERE owner=? AND event_id=?",
                    (owner, event_id),
                ).fetchone():
                    strategy_alerts.mark(db, owner, event_id, recorded)
                    payload["trigger_id"] = event_id
            if cmd.choice:
                if not is_signal or cmd.action not in ("initial", "confirm"):
                    raise Conflict("模拟选择仅用于本人初判和终判")
                if cmd.action == "confirm" and cmd.instrument not in _opened(
                    db, owner, cmd.edition, through=recorded
                ):
                    raise Conflict("请先在本版记录独立初判")
                payload["choice"] = cmd.choice
            tid = None
            if cmd.action == "research":
                if any(r["task_id"] for r in history):
                    raise Conflict("已有研究课题")
                if not cmd.question:
                    raise Conflict("请写下研究问题")
                if is_signal and row["state"] in (
                    "pending",
                    "invalidated",
                    "expired",
                    "paused",
                ):
                    raise Conflict("失效、暂停或缺数的信号不能作为新候选")
                label = (
                    {
                        "demo": "模拟 P2b",
                        "sample": "事后回放 P2b",
                        "local": "时点样本 P2b",
                    }[current["source"]]
                    if is_signal
                    else "持仓日报"
                )
                tid = "g2-" + scope[:26]
                spec = ManualPlan(
                    kind="manual",
                    instrument=cmd.instrument,
                    question=cmd.question,
                    lot=label,
                    judgment=cmd.note,
                ).model_dump(mode="json")
                self.store._insert_task(db, owner, tid, spec, tid)
            db.execute(
                "INSERT INTO g2_actions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    owner,
                    scope,
                    len(history) + 1,
                    cmd.kind,
                    cmd.edition,
                    cmd.instrument,
                    cmd.action,
                    tid,
                    cmd.note,
                    recorded.isoformat(),
                    _json(payload),
                ),
            )
            return _save(db, owner, cmd, {"task_id": tid, "version": len(history) + 1})
