"""Private workbench records in the existing single-writer research database."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from .store import _MANUAL_SQL, Conflict, NotFound, ResearchStore

# Execute each additive DDL statement in the caller's transaction. executescript()
# would commit it prematurely. No phase-one table or version is rewritten.
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS desk_watchlist (
        owner TEXT NOT NULL, instrument TEXT NOT NULL, label TEXT NOT NULL, group_name TEXT NOT NULL,
        PRIMARY KEY(owner, instrument)
    )""",
    """CREATE TABLE IF NOT EXISTS desk_readers (
        owner TEXT PRIMARY KEY NOT NULL, cursor TEXT, checkpoint TEXT,
        FOREIGN KEY(owner, cursor) REFERENCES tasks(owner, task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS desk_read_marks (
        owner TEXT PRIMARY KEY NOT NULL REFERENCES desk_readers(owner),
        versions TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS desk_lots (
        owner TEXT NOT NULL, task_id TEXT NOT NULL, lot TEXT NOT NULL,
        PRIMARY KEY(owner, task_id),
        FOREIGN KEY(owner, task_id) REFERENCES tasks(owner, task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS desk_changes (
        seq INTEGER PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
        action TEXT NOT NULL, task_id TEXT, at TEXT NOT NULL,
        fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
        UNIQUE(owner, request_id),
        FOREIGN KEY(owner, task_id) REFERENCES tasks(owner, task_id)
    )""",
    "CREATE INDEX IF NOT EXISTS desk_owner_seq ON desk_changes(owner, seq DESC)",
)

_ACTIONS = ("confirm", "snooze", "request_evidence", "reopen", "opinion")
_FIELDS = {
    "watch": ("instrument", "label", "group_name"),
    "unwatch": ("instrument",),
    "checkpoint": ("snapshot",),
    "resume": ("task_id",),
    "label": ("task_id", "lot"),
    **{action: ("task_id", "expected_version", "note", "until") for action in _ACTIONS},
}


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 不能为空")
    return value


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("工作台时间须带时区")
    return value.astimezone(UTC)


def _normalize(command: dict) -> dict:
    action = _text(command.get("action"), "action")
    if action not in _FIELDS or set(command) - {"request_id", "action", *_FIELDS[action]}:
        raise ValueError("工作台动作或字段不受支持")
    clean = {"request_id": _text(command.get("request_id"), "request_id"), "action": action}
    for field in _FIELDS[action]:
        value = command.get(field)
        if field == "expected_version":
            if type(value) is not int or value <= 0:
                raise ValueError("需要任务版本")
        elif field == "note":
            value = "" if value is None else value
            if not isinstance(value, str) or (action == "opinion" and not value.strip()):
                raise ValueError("请填写个人判断")
        elif field == "until":
            if action == "snooze":
                value = _utc(value).isoformat()
            elif value is not None:
                raise ValueError("只有延期需要到期时间")
        elif field == "snapshot" and value is None:
            # Retain the request fingerprint of checkpoints from older clients.
            continue
        else:
            _text(value, field)
        clean[field] = value
    return clean


class DeskStore:
    """Reading position, review decisions and personal views have separate lifetimes."""

    def __init__(self, store: ResearchStore):
        self.store = store
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    @staticmethod
    def scope(task, alert_or_none) -> str:
        """A newer spot observation need not reissue the same weekly signal."""
        if alert_or_none is not None:
            return f"alert:{alert_or_none['origin_version']}"
        return f"delivery:{task['delivery_version'] or 0}"

    def watched_instruments(self, owner: str) -> set[str]:
        """Check current permissions without reading private judgments or watch labels."""
        _text(owner, "owner")
        with self.store._access() as db:
            return {
                row["instrument"]
                for row in db.execute(
                    "SELECT instrument FROM desk_watchlist WHERE owner=?", (owner,)
                )
            }

    def _head(self, db, owner: str) -> tuple[str, dict[str, int]]:
        """Optimistic token for this owner's immutable streams, not a read receipt.

        A cursor change only navigates within the already rendered list. Other
        owners and unmounted lab modules must not affect this user's snapshot.
        """
        versions = dict(db.execute("SELECT task_id, version FROM tasks WHERE owner=?", (owner,)))
        desk_seq = db.execute(
            "SELECT MAX(seq) FROM desk_changes WHERE owner=? AND action!='resume'", (owner,)
        ).fetchone()[0]
        streams = {}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "portfolio_events" in tables:
            streams["portfolio"] = db.execute(
                "SELECT MAX(version) FROM portfolio_events WHERE owner=?", (owner,)
            ).fetchone()[0]
        if "brief_reviews" in tables:
            streams["brief"] = db.execute(
                "SELECT MAX(id) FROM brief_reviews WHERE owner=?", (owner,)
            ).fetchone()[0]
            streams["analysis"] = db.execute(
                "SELECT COUNT(*) FROM brief_reviews WHERE owner=? AND json_extract(draft,'$.status')='draft'",(owner,)
            ).fetchone()[0]
            streams["archive"] = db.execute("SELECT MAX(id) FROM brief_docs").fetchone()[0]
            streams["monitors"] = db.execute(
                "SELECT COUNT(*) FROM brief_plans WHERE owner=?", (owner,)
            ).fetchone()[0]
        if "brief_rechecks" in tables:
            count = db.execute(
                """SELECT COUNT(*) FROM brief_rechecks c JOIN brief_reviews r ON r.id=c.review_id
                   WHERE r.owner=?""", (owner,)
            ).fetchone()[0]
            if count:
                streams["rechecks"] = count
        for table in ("g1_plan_events", "g1_agenda", "g3_memory", "g3_reading"):
            if table in tables:
                streams[table] = db.execute(
                    f"SELECT MAX(version) FROM {table} WHERE owner=?", (owner,)
                ).fetchone()[0]
        for table in ("notebook_events", "paper_events"):
            if table in tables:
                streams[table] = dict(
                    db.execute(
                        f"SELECT task_id,MAX(version) FROM {table} WHERE owner=? GROUP BY task_id", (owner,)
                    )
                )
        payload = json.dumps([self.store.workspace_id, owner, versions, desk_seq, streams], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest(), versions

    def read_boundary(self, owner: str) -> tuple[str, dict[str, int] | None]:
        """A legacy checkpoint has only a timestamp until the next explicit ack."""
        _text(owner, "owner")
        with self.store._access() as db:
            token, _ = self._head(db, owner)
            row = db.execute("SELECT versions FROM desk_read_marks WHERE owner=?", (owner,)).fetchone()
            return token, json.loads(row[0]) if row else None

    def bound_lots(self, owner: str) -> dict:
        """Private frozen lot bindings, if the optional daily brief is installed."""
        _text(owner, "owner")
        with self.store._access() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='brief_lots'"
            ).fetchone():
                return {}
            rows = db.execute(
                """SELECT p.task_id,p.lot,l.lot_id FROM brief_plans p
                   LEFT JOIN brief_lots l USING(owner,task_id)
                   WHERE p.owner=? AND p.holding=1""", (owner,)
            )
            return {r["task_id"]: (r["lot"], r["lot_id"]) for r in rows}

    def state(self, owner: str) -> dict:
        _text(owner, "owner")
        with self.store._access() as db:
            prefs = db.execute(
                "SELECT cursor, checkpoint FROM desk_readers WHERE owner=?", (owner,)
            ).fetchone()
            watched = db.execute(
                """SELECT instrument, label, group_name FROM desk_watchlist
                   WHERE owner=? ORDER BY group_name, instrument""",
                (owner,),
            )
            lots = db.execute("SELECT task_id, lot FROM desk_lots WHERE owner=?", (owner,))
            decisions = db.execute(
                """SELECT receipt FROM desk_changes
                   WHERE owner=? AND action IN (?,?,?,?,?) ORDER BY seq DESC""",
                (owner, *_ACTIONS),
            )
            return {
                "watchlist": [dict(row) for row in watched],
                "cursor": prefs["cursor"] if prefs else None,
                "checkpoint": prefs["checkpoint"] if prefs else None,
                "actions": [json.loads(row["receipt"]) for row in decisions],
                "lots": {row["task_id"]: row["lot"] for row in lots},
            }

    def mutate(self, owner: str, command: dict, now: datetime) -> dict:
        """Save one owner-scoped receipt together with any corresponding view updates."""
        _text(owner, "owner")
        data = _normalize(command)
        now = _utc(now)
        canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
        request = data["request_id"]
        task_id = data.get("task_id")
        action = data["action"]
        with self.store._access(write=True) as db:
            old = db.execute(
                "SELECT fingerprint, receipt FROM desk_changes WHERE owner=? AND request_id=?",
                (owner, request),
            ).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    raise Conflict("同一请求编号不能用于其他操作")
                return json.loads(old["receipt"])

            # Do not invoke a public ResearchStore method inside this transaction.
            # Reading the task and its active alert here keeps both on one version.
            version, scope = None, None
            if task_id is not None:
                task = db.execute(
                    f"""SELECT t.version,t.status,t.delivery_version,a.origin_version
                       FROM tasks t LEFT JOIN alerts a
                         ON t.owner=a.owner AND t.task_id=a.task_id AND a.superseded_by IS NULL
                         AND t.status!='cancelled'
                         AND EXISTS (SELECT 1 FROM deliveries d
                                     WHERE d.owner=a.owner AND d.task_id=a.task_id
                                       AND d.version=a.delivery_version AND NOT {_MANUAL_SQL})
                       WHERE t.owner=? AND t.task_id=?""",
                    (owner, task_id),
                ).fetchone()
                if not task:
                    raise NotFound("未找到事项")
                version = task["version"]
                if action in _ACTIONS:
                    if data["expected_version"] != version:
                        raise Conflict("事项已更新，请查看最新版本后再操作")
                    scope = self.scope(task, task if task["origin_version"] is not None else None)

            at = now.isoformat()
            receipt = {
                "request_id": request,
                "task_id": task_id,
                "action": action,
                "note": data.get("note", ""),
                "until": data.get("until"),
                "version": version,
                "scope": scope,
                "at": at,
            }

            if action == "snooze" and _utc(data["until"]) <= now:
                raise Conflict("延期时间必须晚于当前时间")
            if action == "watch":
                db.execute(
                    """INSERT INTO desk_watchlist(owner,instrument,label,group_name) VALUES(?,?,?,?)
                       ON CONFLICT(owner,instrument)
                       DO UPDATE SET label=excluded.label, group_name=excluded.group_name""",
                    (owner, data["instrument"], data["label"], data["group_name"]),
                )
                receipt.update(data)
            elif action == "unwatch":
                db.execute(
                    "DELETE FROM desk_watchlist WHERE owner=? AND instrument=?",
                    (owner, data["instrument"]),
                )
                receipt.update(data)
            elif action == "label":
                db.execute(
                    """INSERT INTO desk_lots(owner,task_id,lot) VALUES(?,?,?)
                       ON CONFLICT(owner,task_id) DO UPDATE SET lot=excluded.lot""",
                    (owner, task_id, data["lot"]),
                )
                receipt["lot"] = data["lot"]
            elif action == "resume":
                db.execute(
                    """INSERT INTO desk_readers(owner,cursor) VALUES(?,?)
                       ON CONFLICT(owner) DO UPDATE SET cursor=excluded.cursor""",
                    (owner, task_id),
                )
                receipt["cursor"] = task_id
            elif action == "checkpoint":
                token, versions = self._head(db, owner)
                if data.get("snapshot", token) != token:
                    raise Conflict("工作台已有新变化，请刷新后再确认已阅")
                last = db.execute(
                    "SELECT checkpoint FROM desk_readers WHERE owner=?", (owner,)
                ).fetchone()
                if last and last["checkpoint"] and _utc(last["checkpoint"]) > now:
                    raise Conflict("确认时间不能倒退")
                db.execute(
                    """INSERT INTO desk_readers(owner,checkpoint) VALUES(?,?)
                       ON CONFLICT(owner) DO UPDATE SET checkpoint=excluded.checkpoint""",
                    (owner, at),
                )
                # Version marks handle a same-timestamp late delivery, restart
                # or clock rollback without losing a previously unseen fact.
                db.execute(
                    """INSERT INTO desk_read_marks(owner,versions) VALUES(?,?)
                       ON CONFLICT(owner) DO UPDATE SET versions=excluded.versions""",
                    (owner, json.dumps(versions)),
                )
                receipt["checkpoint"] = at

            db.execute(
                """INSERT INTO desk_changes(owner,request_id,action,task_id,at,fingerprint,receipt)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    owner,
                    request,
                    action,
                    task_id,
                    at,
                    fingerprint,
                    json.dumps(receipt, ensure_ascii=False),
                ),
            )
            return receipt
