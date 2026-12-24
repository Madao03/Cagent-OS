"""Local, single-writer research workspace. No dependency on the chat database."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Self
from uuid import uuid4

# Private workers and authenticated requests may outlive a session or an
# account grant. A changed grant must abort the transaction before commit.
access_check: ContextVar[Callable[[], None] | None] = ContextVar("research_access_check", default=None)


class StoreError(Exception):
    """The workspace or the supplied record is invalid or unavailable."""


class NotFound(StoreError):
    """No task in the caller's scope."""


class Conflict(StoreError):
    """A request conflicts with a committed version, execution or workspace."""


_SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE workspace (workspace_id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE tasks (
    owner TEXT NOT NULL, task_id TEXT NOT NULL, spec TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('pending','running','interrupted','waiting','gap','completed','cancelled')),
    version INTEGER NOT NULL, run_id TEXT, delivery_version INTEGER,
    PRIMARY KEY(owner,task_id),
    CHECK ((status='running') = (run_id IS NOT NULL)),
    FOREIGN KEY(owner,task_id,delivery_version) REFERENCES deliveries(owner,task_id,version)
);
CREATE TABLE runs (
    owner TEXT NOT NULL, task_id TEXT NOT NULL, run_id TEXT NOT NULL,
    started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL,
    PRIMARY KEY(owner,task_id,run_id),
    FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id)
);
CREATE TABLE deliveries (
    owner TEXT NOT NULL, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
    evidence_id TEXT NOT NULL, evidence TEXT NOT NULL, outcome TEXT NOT NULL,
    version INTEGER NOT NULL, run_id TEXT NOT NULL, at TEXT NOT NULL,
    verified INTEGER NOT NULL CHECK(verified IN (0, 1)),
    PRIMARY KEY(owner,task_id,version),
    FOREIGN KEY(owner,task_id,run_id) REFERENCES runs(owner,task_id,run_id)
);
CREATE TABLE alerts (
    owner TEXT NOT NULL, task_id TEXT NOT NULL, delivery_version INTEGER NOT NULL,
    origin_version INTEGER NOT NULL, superseded_by INTEGER,
    PRIMARY KEY(owner,task_id,origin_version),
    FOREIGN KEY(owner,task_id,origin_version) REFERENCES deliveries(owner,task_id,version),
    FOREIGN KEY(owner,task_id,delivery_version) REFERENCES deliveries(owner,task_id,version),
    FOREIGN KEY(owner,task_id,superseded_by) REFERENCES deliveries(owner,task_id,version)
);
CREATE UNIQUE INDEX one_active_alert ON alerts(owner,task_id) WHERE superseded_by IS NULL;
-- A receipt points to immutable input/result versions. Replaying an old request
-- returns its own response, even if the task has since advanced.
CREATE TABLE task_events (
    owner TEXT NOT NULL, task_id TEXT NOT NULL, seq INTEGER NOT NULL,
    kind TEXT NOT NULL, at TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL,
    run_id TEXT, delivery_version INTEGER, request_id TEXT, fingerprint TEXT, reason TEXT,
    PRIMARY KEY(owner,task_id,seq), UNIQUE(owner,task_id,request_id),
    FOREIGN KEY(owner,task_id) REFERENCES tasks(owner,task_id),
    FOREIGN KEY(owner,task_id,delivery_version) REFERENCES deliveries(owner,task_id,version)
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(value, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise StoreError(f"{field} must be a non-empty string")


def _positive(value, field: str) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise StoreError(f"{field} must be a positive integer")


def _json(value) -> str:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise StoreError("Invalid JSON record") from exc


def _instant(record: dict, key: str) -> datetime:
    try:
        instant = datetime.fromisoformat(record.get(key))
    except (TypeError, ValueError) as exc:
        raise StoreError(f"Invalid {key}") from exc
    if instant.tzinfo is None:
        raise StoreError(f"{key} must include a time zone")
    return instant


def _delivery_status(outcome: dict) -> str:
    execution = outcome.get("execution_status")
    if execution not in ("completed", "timed_out", "partial", "failed", "cancelled"):
        raise StoreError("Missing or invalid execution status")
    verification = outcome.get("verification_status")
    route = outcome.get("route")
    if route == "gap" and verification == "needs_evidence":
        return "gap"
    if execution == "completed":
        if route == "quiet" and verification == "not_due":
            return "waiting"
        if route in ("review", "quiet") and verification == "verified":
            return "completed"
    raise StoreError("Execution, verification and route do not agree")


def _edition(evidence: dict) -> dict:
    """Local receipt time can differ between two copies of one source edition."""
    return {k: v for k, v in evidence.items() if k not in ("received_at", "available_at")}


def _unpack(row: sqlite3.Row) -> dict:
    return dict(row, evidence=json.loads(row["evidence"]), outcome=json.loads(row["outcome"]))


# Pre-separation demo databases may contain hand-entered fields persisted as
# verified deliveries. Keep those receipts intact but never promote one as
# the last independently checked fact, current observation or active alert.
_MANUAL_SQL = """(COALESCE(json_extract(d.evidence, '$.source_type'), '')='manual'
    OR COALESCE(json_extract(d.evidence, '$.source_id'), '') LIKE 'manual-%')"""


def _display_attempt(record: dict) -> dict:
    """Old manual records remain replayable without asserting source verification."""
    manual = bool(record["manual_input"])
    record["manual_input"] = manual
    if manual and record["outcome"].get("verification_status") == "verified":
        outcome = record["outcome"]
        record["verified"] = 0
        record["outcome"] = {
            **{k: outcome[k] for k in ("value", "unit", "formula", "locator", "as_of") if k in outcome},
            "manual_input": True,
            "source_checked": False,
            "verification_status": "needs_evidence",
            "route": "gap",
            "code": "manual_unverified",
            "reason": "历史手填记录，未对照原件，待补证",
        }
    return record


def _observations(rows, *, changes: set[tuple[str, int]] | None = None) -> dict[str, dict]:
    """Project the latest observed instant per task without editing any saved outcome."""
    times: dict[str, datetime] = {}
    values: dict[str, dict[Decimal, dict]] = {}
    for row in rows:
        current = json.loads(row["outcome"]).get("current")
        if not current:
            continue
        task_id = row["task_id"]
        instant = _instant(current, "at")
        if task_id not in times or instant > times[task_id]:
            times[task_id] = instant
            values[task_id] = {}
        if instant == times[task_id]:
            # 97 and 97.00 agree. Different prices at the same instant need review.
            price = Decimal(current["value"])
            if changes is not None and price not in values[task_id]:
                changes.add((task_id, row["version"]))
            values[task_id][price] = {
                **current,
                "version": row["version"],
                "revision": row["revision"],
                "evidence_id": row["evidence_id"],
            }
    output = {}
    for task_id, choices in values.items():
        if len(choices) == 1:
            output[task_id] = {**next(iter(choices.values())), "conflict": False}
        else:
            output[task_id] = {
                "at": times[task_id].astimezone(UTC).isoformat(),
                "conflict": True,
                "value": None,
                "still_above": None,
                "candidates": [choices[k] for k in sorted(choices)],
            }
    return output


def _desk_change(event: dict) -> tuple:
    """Compare business outcomes, not the worker ID or time of a request."""
    if event["kind"] in {"stale", "interrupted"}:
        return (event["kind"], event["reason"])
    outcome = event["outcome"]
    if event["verified"]:
        # signal_id excludes locator and observation changes. A new or
        # conflicting observation is identified separately by _observations.
        return ("fact", outcome.get("signal_id") or event["evidence_id"])
    # Seeing another unusable row or unfinished bar does not itself
    # change what the person has to resolve.
    return (outcome["route"], outcome.get("code"), outcome.get("execution_status"), outcome.get("value"))


def _supersession(previous, evidence: dict, outcome: dict) -> tuple[str | None, bool]:
    """A rejected or incomplete candidate cannot block a later valid correction."""
    if not previous:
        return None, False
    old = json.loads(previous["evidence"])
    decision = json.loads(previous["outcome"])
    if _instant(outcome, "as_of") < _instant(decision, "as_of"):
        return "Evidence cutoff cannot move backwards", False
    if _instant(evidence, "published_at") < _instant(old, "published_at"):
        return "Publication time cannot move backwards", False
    same_issue = old["evidence_id"] == evidence["evidence_id"]
    if same_issue and _edition(old) != _edition(evidence):
        return "Evidence ID does not match the previous edition", False
    if not same_issue and evidence["revision"] <= old["revision"]:
        return "Evidence revision must increase", False
    same_content = (old["source_id"], old["content_id"]) == (
        evidence["source_id"],
        evidence["content_id"],
    )
    if outcome.get("signal_id") and decision.get("signal_id") == outcome["signal_id"]:
        same_content = True
    if same_content and decision["route"] != outcome["route"]:
        return "Identical facts yielded conflicting decisions", False
    return None, same_content


def _directory(root: Path, *, create: bool, resources: ExitStack) -> Path:
    """Hold a directory lock separately from SQLite's own file locks."""
    import fcntl  # This local workspace targets macOS and Linux.

    root = Path(root)
    if not root.is_absolute() or root.is_symlink():
        raise StoreError("An absolute workspace directory is required")
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    resources.callback(os.close, fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise Conflict("Workspace is already open") from exc
    return root.resolve(strict=True)


def _validate(db: sqlite3.Connection, workspace_id: str) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
        raise Conflict("Unsupported research database version")
    if [r[0] for r in db.execute("SELECT workspace_id FROM workspace")] != [workspace_id]:
        raise Conflict("Workspace identity mismatch")
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise StoreError("Research database integrity check failed")


class ResearchStore:
    """One service owns a workspace. Each command commits its receipt atomically."""

    @classmethod
    def create(cls, root: Path, workspace_id: str) -> ResearchStore:
        return cls(root, workspace_id, create=True)

    @classmethod
    def open(cls, root: Path, workspace_id: str) -> ResearchStore:
        return cls(root, workspace_id, create=False)

    def __init__(self, root: Path, workspace_id: str, *, create: bool):
        _text(workspace_id, "workspace_id")
        self.workspace_id = workspace_id
        self._lock = threading.RLock()
        self._closed = False
        try:
            with ExitStack() as resources:
                self.root = _directory(root, create=create, resources=resources)
                path = self.root / "research.db"
                if create:
                    # Never adopt an existing file, even if SQLite would see it as empty.
                    try:
                        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                    except FileExistsError as exc:
                        raise Conflict("Workspace already exists") from exc
                if path.is_symlink() or not path.is_file():
                    raise StoreError("Missing or invalid research.db")
                self._path, self._identity = path, path.stat()
                db = sqlite3.connect(
                    path.as_uri() + "?mode=rw", uri=True, isolation_level=None, check_same_thread=False
                )
                resources.callback(db.close)
                self._db = db
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                if create:
                    with db:
                        db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
                        db.execute("INSERT INTO workspace VALUES (?)", (workspace_id,))
                        db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                _validate(db, workspace_id)
                # Only the exclusive owner can conclude that a prior service stopped.
                with self._access(write=True):
                    for row in db.execute("SELECT * FROM tasks WHERE status='running'").fetchall():
                        self._advance(row, "interrupted", row["run_id"], row["delivery_version"])
                        self._record((row["owner"], row["task_id"]), "interrupted", row["run_id"])
                self._resources = resources.pop_all()
        except (OSError, sqlite3.Error) as exc:
            raise StoreError(f"Cannot open research workspace: {exc}") from exc

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._resources.close()

    @contextmanager
    def _access(self, *, write=False):
        with self._lock:
            check = access_check.get()
            if check is not None:
                check()
            if self._closed:
                raise StoreError("Workspace is closed")
            try:
                if not os.path.samestat(self._identity, self._path.lstat()):
                    raise Conflict("Workspace file changed. Reopen it explicitly")
                with self._db:
                    if write:
                        self._db.execute("BEGIN IMMEDIATE")
                    yield self._db
                    if check is not None:
                        check()
            except TimeoutError:
                # A missed worker deadline must roll back and propagate to the service.
                raise
            except (OSError, sqlite3.Error) as exc:
                raise StoreError(f"Research workspace unavailable: {exc}") from exc

    def backup(self, destination: Path) -> Path:
        """Write an independently reopenable snapshot to a new or empty directory."""
        with self._access() as db, ExitStack() as resources:
            target = _directory(destination, create=True, resources=resources)
            if any(target.iterdir()):
                raise Conflict("Backup destination must be empty")
            path = target / "research.db"
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            try:
                copy = sqlite3.connect(path)
                try:
                    db.backup(copy)
                    _validate(copy, self.workspace_id)
                finally:
                    copy.close()
            except BaseException:
                path.unlink(missing_ok=True)
                raise
            return target

    def _row(self, key):
        row = self._db.execute("SELECT * FROM tasks WHERE owner=? AND task_id=?", key).fetchone()
        if row is None:
            raise NotFound("Task not found")
        return row

    def _result(self, row):
        if row["delivery_version"] is None:
            return None
        return self._db.execute(
            "SELECT * FROM deliveries WHERE owner=? AND task_id=? AND version=?",
            (row["owner"], row["task_id"], row["delivery_version"]),
        ).fetchone()

    @staticmethod
    def _view(row, state, result, *, compact=False) -> dict:
        outcome = evidence = None
        if result:
            outcome = json.loads(result["outcome"])
            if compact:
                evidence = {"evidence_id": result["evidence_id"], "revision": result["revision"]}
                allowed = ("route", "verification_status", "as_of", "reason", "code")
                outcome = {key: outcome[key] for key in allowed if key in outcome}
            else:
                evidence = json.loads(result["evidence"])
        return {
            "task_id": row["task_id"],
            "spec": json.loads(row["spec"]),
            "status": state["status"],
            "version": state["version"],
            "delivery_version": state["delivery_version"],
            "run_id": state["run_id"] if state["status"] == "running" else None,
            "evidence": evidence,
            "outcome": outcome,
        }

    def _snapshot(self, row, receipt=None) -> dict:
        state = receipt or row
        return self._view(row, state, self._result(state))

    def _tasks(self, owner, task_id, compact):
        # The list and the detail view share a single indexed join. Compact
        # reads never fetch the source JSON, including its tables or bars.
        _text(owner, "owner")
        columns = "t.*, d.revision, d.evidence_id, d.outcome"
        if not compact:
            columns += ", d.evidence"
        sql = f"""SELECT {columns} FROM tasks t LEFT JOIN deliveries d
                  ON d.owner=t.owner AND d.task_id=t.task_id AND d.version=t.delivery_version
                  WHERE t.owner=?"""
        params = [owner]
        if task_id is not None:
            sql += " AND t.task_id=?"
            params.append(task_id)
        with self._access() as db:
            rows = db.execute(sql + " ORDER BY t.task_id", params)
            return [
                self._view(r, r, r if r["delivery_version"] is not None else None, compact=compact)
                for r in rows
            ]

    def get_task(self, owner, task_id, *, compact=False) -> dict:
        _text(task_id, "task_id")
        tasks = self._tasks(owner, task_id, compact)
        if not tasks:
            raise NotFound("Task not found")
        return tasks[0]

    def list_tasks(self, owner, *, compact=False) -> list[dict]:
        return self._tasks(owner, None, compact)

    def manual_versions(self, owner: str) -> set[tuple[str, int]]:
        """Locate pre-separation manual receipts for this user's read projections."""
        _text(owner, "owner")
        with self._access() as db:
            rows = db.execute(
                f"""SELECT d.task_id, d.version FROM deliveries d
                    WHERE d.owner=? AND d.verified=1 AND {_MANUAL_SQL}""",
                (owner,),
            )
            return {(row["task_id"], row["version"]) for row in rows}

    def events(self, owner, task_id, after=0) -> list[dict]:
        with self._access() as db:
            self._row((owner, task_id))
            rows = db.execute(
                """SELECT e.seq, e.task_id, e.kind, e.version, e.delivery_version, e.status, e.run_id, d.revision,
                          e.request_id, e.at, e.reason
                   FROM task_events e LEFT JOIN deliveries d
                     ON e.owner=d.owner AND e.task_id=d.task_id
                    AND d.version=CASE WHEN e.kind='stale' THEN e.version ELSE e.delivery_version END
                   WHERE e.owner=? AND e.task_id=? AND e.seq>? ORDER BY e.seq""",
                (owner, task_id, after),
            )
            return [dict(row) for row in rows]

    def history(self, owner, task_id, *, include_stale: bool = False) -> list[dict]:
        """List accepted checks. An explicitly requested audit can also inspect stale attempts."""
        with self._access() as db:
            self._row((owner, task_id))
            rows = db.execute(
                """SELECT d.task_id, d.version, d.run_id, d.revision, d.evidence_id,
                          d.evidence, d.outcome, d.at, e.kind, e.delivery_version
                   FROM task_events e JOIN deliveries d
                     ON e.owner=d.owner AND e.task_id=d.task_id AND e.version=d.version
                   WHERE e.owner=? AND e.task_id=? AND (e.kind='finished' OR (? AND e.kind='stale'))
                   ORDER BY e.seq""",
                (owner, task_id, include_stale),
            )
            return [_unpack(r) for r in rows]

    def timeline(self, owner, task_id) -> dict:
        """Separate the latest check from the last verified fact and the freshest quote."""
        with self._access() as db:
            key = (owner, task_id)
            self._row(key)
            attempt = db.execute(
                f"""SELECT d.task_id,d.version,e.run_id,d.revision,d.evidence_id,
                          d.evidence,d.outcome,d.at,e.kind,e.reason,e.at AS checked_at,
                          e.version AS task_version,e.delivery_version,{_MANUAL_SQL} AS manual_input
                   FROM task_events e JOIN deliveries d
                     ON e.owner=d.owner AND e.task_id=d.task_id
                    AND d.version=CASE WHEN e.kind='stale' THEN e.version ELSE e.delivery_version END
                   WHERE e.owner=? AND e.task_id=? AND e.kind IN ('finished','stale','duplicate')
                   ORDER BY e.seq DESC LIMIT 1""",
                key,
            ).fetchone()
            verified = db.execute(
                f"""SELECT task_id, version, run_id, revision, evidence_id, evidence, outcome, at
                   FROM deliveries d WHERE owner=? AND task_id=? AND verified=1 AND NOT {_MANUAL_SQL}
                   ORDER BY version DESC LIMIT 1""",
                key,
            ).fetchone()
            observations = _observations(
                db.execute(
                    f"""SELECT task_id,version,revision,evidence_id,outcome FROM deliveries d
                   WHERE owner=? AND task_id=? AND verified=1 AND NOT {_MANUAL_SQL} ORDER BY version""",
                    key,
                )
            )
            return {
                "latest_attempt": _display_attempt(_unpack(attempt)) if attempt else None,
                "last_verified": _unpack(verified) if verified else None,
                "latest_observation": observations.get(task_id),
            }

    def desk_timelines(self, owner: str) -> dict[str, dict]:
        """Separate checking activity, material change and verified evidence."""
        with self._access() as db:
            rows = db.execute(
                f"""SELECT e.task_id,d.version,d.revision,d.evidence_id,d.at,d.outcome,d.verified,a.origin_version,
                          e.kind,e.reason,e.at AS checked_at,e.version AS task_version,e.delivery_version,
                          {_MANUAL_SQL} AS manual_input
                   FROM task_events e LEFT JOIN deliveries d
                     ON d.owner=e.owner AND d.task_id=e.task_id
                    AND d.version=CASE WHEN e.kind='stale' THEN e.version ELSE e.delivery_version END
                   LEFT JOIN alerts a ON a.owner=d.owner AND a.task_id=d.task_id
                    AND a.origin_version=d.version
                   WHERE e.owner=? AND e.kind IN ('finished','stale','duplicate','interrupted')
                   ORDER BY e.task_id,e.seq""",
                (owner,),
            ).fetchall()
        timelines = {}
        quotes: set[tuple[str, int]] = set()
        newest = _observations(
            (r for r in rows if r["verified"] and not r["manual_input"] and r["kind"] == "finished"),
            changes=quotes,
        )
        for row in rows:
            track = timelines.setdefault(
                row["task_id"],
                {
                    "latest_attempt": None,
                    "last_verified": None,
                    "last_trigger": None,
                    "last_change": None,
                },
            )
            if row["kind"] == "interrupted":
                track["last_change"] = dict(row)
                continue
            event = _display_attempt(dict(row, outcome=json.loads(row["outcome"])))
            track["latest_attempt"] = event
            last = track["last_change"]
            if (
                last is None
                or _desk_change(event) != _desk_change(last)
                or (row["task_id"], row["task_version"]) in quotes
            ):
                track["last_change"] = event
            if event["verified"] and row["kind"] == "finished":
                track["last_verified"] = event
                if event["origin_version"] is not None:
                    track["last_trigger"] = event
        for task_id, track in timelines.items():
            track["latest_observation"] = newest.get(task_id)
        return timelines

    def alerts(self, owner) -> list[dict]:
        with self._access() as db:
            rows = db.execute(
                f"""SELECT d.task_id, d.version, d.run_id, d.revision, d.evidence_id, d.outcome,
                          a.origin_version, original.at, t.status AS current_status,
                          current.revision AS current_revision
                   FROM alerts a JOIN tasks t USING(owner,task_id)
                   JOIN deliveries d ON a.owner=d.owner AND a.task_id=d.task_id
                       AND d.version=a.delivery_version
                   JOIN deliveries original ON a.owner=original.owner AND a.task_id=original.task_id
                       AND original.version=a.origin_version
                   JOIN deliveries current ON a.owner=current.owner AND a.task_id=current.task_id
                       AND current.version=t.delivery_version
                   WHERE a.owner=? AND a.superseded_by IS NULL AND t.status!='cancelled'
                     AND NOT {_MANUAL_SQL}
                   ORDER BY original.at, d.task_id""",
                (owner,),
            )
            observations = _observations(
                db.execute(
                    f"""SELECT d.task_id,d.version,d.revision,d.evidence_id,d.outcome
                   FROM deliveries d JOIN alerts a USING(owner,task_id)
                   WHERE d.owner=? AND a.superseded_by IS NULL AND d.verified=1
                     AND NOT {_MANUAL_SQL}
                   ORDER BY d.task_id,d.version""",
                    (owner,),
                )
            )
            results = []
            for row in rows:
                outcome = json.loads(row["outcome"])
                if row["task_id"] in observations:
                    outcome["current"] = observations[row["task_id"]]
                results.append(dict(row, outcome=outcome))
            return results

    def _record(self, key, kind, run_id, request_id=None, fingerprint=None, reason=None):
        row = self._row(key)
        self._db.execute(
            """INSERT INTO task_events
               (owner,task_id,seq,kind,at,status,version,run_id,delivery_version,request_id,fingerprint,reason)
               VALUES (?,?,(SELECT COALESCE(MAX(seq),0)+1 FROM task_events WHERE owner=? AND task_id=?),
                       ?,?,?,?,?,?,?,?,?)""",
            (
                *key,
                *key,
                kind,
                _now(),
                row["status"],
                row["version"],
                run_id,
                row["delivery_version"],
                request_id,
                fingerprint,
                reason,
            ),
        )
        return self._snapshot(row)

    def _advance(self, row, status, run_id, delivery_version, execution_status=None):
        key = (row["owner"], row["task_id"])
        if status == "running":
            self._db.execute(
                "INSERT INTO runs(owner,task_id,run_id,started_at,status) VALUES(?,?,?,?,?)",
                (*key, run_id, _now(), status),
            )
        elif row["run_id"]:
            self._db.execute(
                "UPDATE runs SET ended_at=?,status=? WHERE owner=? AND task_id=? AND run_id=?",
                (_now(), execution_status or status, *key, row["run_id"]),
            )
        self._db.execute(
            """UPDATE tasks SET status=?, version=version+1, run_id=?, delivery_version=?
               WHERE owner=? AND task_id=?""",
            (status, run_id if status == "running" else None, delivery_version, *key),
        )

    def _deliver(self, row, evidence, outcome, same_content):
        key = (row["owner"], row["task_id"])
        version = row["version"] + 1
        verified = outcome["verification_status"] == "verified"
        self._db.execute(
            """INSERT INTO deliveries
               (owner,task_id,revision,evidence_id,evidence,outcome,version,run_id,at,verified)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                *key,
                evidence["revision"],
                evidence["evidence_id"],
                _json(evidence),
                _json(outcome),
                version,
                row["run_id"],
                _now(),
                verified,
            ),
        )
        # A failed or premature recheck is not evidence that an alert cleared.
        if not verified:
            return
        if same_content and outcome["route"] == "review":
            # Retain a genuine earlier notification. A legacy manual signal
            # cannot be reattributed to a later authoritative delivery.
            kept = self._db.execute(
                f"""UPDATE alerts SET delivery_version=?
                    WHERE owner=? AND task_id=? AND superseded_by IS NULL
                      AND EXISTS (SELECT 1 FROM deliveries d
                                  WHERE d.owner=alerts.owner AND d.task_id=alerts.task_id
                                    AND d.version=alerts.delivery_version AND NOT {_MANUAL_SQL})""",
                (version, *key),
            )
            if kept.rowcount:
                return
        self._db.execute(
            "UPDATE alerts SET superseded_by=? WHERE owner=? AND task_id=? AND superseded_by IS NULL",
            (version, *key),
        )
        if outcome["route"] == "review":
            self._db.execute(
                "INSERT INTO alerts(owner,task_id,delivery_version,origin_version) VALUES(?,?,?,?)",
                (*key, version, version),
            )

    def create_task(self, owner, task_id, spec: dict, request_id) -> dict:
        if not isinstance(spec, dict):
            raise StoreError("spec must be a JSON object")
        _text(spec.get("kind"), "kind")
        return self._apply(owner, task_id, request_id, "created", spec=spec)

    def _insert_task(self, db, owner, task_id, spec: dict, request_id) -> dict:
        """Insert a new task and its event inside an already checked command transaction."""
        if db is not self._db or not db.in_transaction:
            raise StoreError("Task creation requires the workspace write transaction")
        for name, value in (("owner", owner), ("task_id", task_id), ("request_id", request_id)):
            _text(value, name)
        if not isinstance(spec, dict):
            raise StoreError("spec must be a JSON object")
        _text(spec.get("kind"), "kind")
        key = (owner, task_id)
        if db.execute("SELECT 1 FROM tasks WHERE owner=? AND task_id=?", key).fetchone():
            raise Conflict("Task already exists")
        body = _json(["created", {"spec": spec}])
        digest = hashlib.sha256(body.encode()).hexdigest()
        db.execute(
            "INSERT INTO tasks(owner,task_id,spec,status,version) VALUES(?,?,?,'pending',1)",
            (*key, _json(spec)),
        )
        return self._record(key, "created", None, request_id, digest)

    def start(self, owner, task_id, request_id, expected_version: int) -> dict:
        return self._apply(owner, task_id, request_id, "started", expected_version=expected_version)

    def cancel(self, owner, task_id, request_id, expected_version: int) -> dict:
        return self._apply(owner, task_id, request_id, "cancelled", expected_version=expected_version)

    def finish(
        self,
        owner,
        task_id,
        run_id,
        request_id,
        expected_version: int,
        evidence: dict,
        outcome: dict,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> dict:
        _text(run_id, "run_id")
        if not isinstance(evidence, dict) or not isinstance(outcome, dict):
            raise StoreError("evidence and outcome must be JSON objects")
        for field in ("source_id", "content_id", "evidence_id"):
            _text(evidence.get(field), field)
        _positive(evidence.get("revision"), "revision")
        if outcome.get("evidence_id") != evidence["evidence_id"]:
            raise StoreError("Outcome and evidence IDs do not match")
        _delivery_status(outcome)
        if _instant(evidence, "published_at") > _instant(outcome, "as_of"):
            raise StoreError("Evidence not yet published at the requested cutoff")
        _text(outcome.get("reason"), "reason")
        return self._apply(
            owner,
            task_id,
            request_id,
            "finished",
            expected_version=expected_version,
            run_id=run_id,
            evidence=evidence,
            outcome=outcome,
            before_commit=before_commit,
        )

    def _apply(self, owner, task_id, request_id, action, *, before_commit=None, **payload) -> dict:
        for field, value in (("owner", owner), ("task_id", task_id), ("request_id", request_id)):
            _text(value, field)
        if action != "created":
            _positive(payload["expected_version"], "expected_version")
        key = (owner, task_id)
        body = _json([action, payload])
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        # Detach mutable caller inputs before entering the transaction.
        _, payload = json.loads(body)
        with self._access(write=True) as db:
            receipt = db.execute(
                "SELECT * FROM task_events WHERE owner=? AND task_id=? AND request_id=?",
                (*key, request_id),
            ).fetchone()
            if receipt:
                if receipt["fingerprint"] != fingerprint:
                    raise Conflict("Request ID already used with different input")
                if receipt["kind"] in ("rejected", "stale"):
                    raise Conflict(receipt["reason"])
                return self._snapshot(self._row(key), receipt)
            if action == "created":
                return self._insert_task(db, owner, task_id, payload["spec"], request_id)

            row = self._row(key)
            run_id = payload.get("run_id", row["run_id"])
            delivery_version = row["delivery_version"]
            if action != "finished":
                if row["version"] != payload["expected_version"] or row["status"] == "cancelled":
                    raise Conflict("Task changed or cancelled")
                if action == "started":
                    if row["status"] == "running":
                        raise Conflict("Task already running")
                    run_id = uuid4().hex
                self._advance(
                    row, "running" if action == "started" else "cancelled", run_id, delivery_version
                )
                return self._record(key, action, run_id, request_id, fingerprint)

            evidence, outcome = payload["evidence"], payload["outcome"]
            current = self._result(row)
            identical = (
                current
                and _edition(json.loads(current["evidence"])) == _edition(evidence)
                and {**json.loads(current["outcome"]), "as_of": None} == {**outcome, "as_of": None}
            )
            if (
                identical
                and run_id == current["run_id"]
                and row["version"] == current["version"]
                and payload["expected_version"] == row["version"] - 1
            ):
                result = self._record(key, "duplicate", run_id, request_id, fingerprint)
                if before_commit is not None:
                    before_commit()
                return result

            reason, same_content = None, False
            status = _delivery_status(outcome)
            previous = db.execute(
                f"""SELECT evidence, outcome FROM deliveries d
                   WHERE owner=? AND task_id=? AND verified=1 AND NOT {_MANUAL_SQL} ORDER BY version DESC LIMIT 1""",
                key,
            ).fetchone()
            if row["version"] != payload["expected_version"] or row["run_id"] != run_id:
                reason = "Execution is no longer active or version has changed"
            elif (
                status != "completed"
                and previous
                and _instant(outcome, "as_of") < _instant(json.loads(previous["outcome"]), "as_of")
            ):
                # The active worker finished with an obsolete attempt. Archive its
                # inputs and release the worker, retaining the last accepted pointer.
                reason = "Check predates the accepted cutoff"
                self._deliver(row, evidence, outcome, False)
                prior_status = _delivery_status(json.loads(current["outcome"]))
                self._advance(row, prior_status, run_id, delivery_version, "stale")
                action = "stale"
            elif status == "completed":
                reason, same_content = _supersession(previous, evidence, outcome)

            if not reason:
                if identical and status == "completed":
                    action = "duplicate"
                else:
                    self._deliver(row, evidence, outcome, same_content)
                    delivery_version = row["version"] + 1
                self._advance(row, status, run_id, delivery_version, outcome["execution_status"])
                result = self._record(key, action, run_id, request_id, fingerprint)
                if before_commit is not None:
                    before_commit()
                return result
            # An already replaced worker has no right to alter its successor.
            kind = "stale" if action == "stale" else "rejected"
            self._record(key, kind, run_id, request_id, fingerprint, reason)
        raise Conflict(reason)
