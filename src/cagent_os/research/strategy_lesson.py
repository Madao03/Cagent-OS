"""Fixed historical P2b lesson. Only a deliberate adoption changes a daily rule."""

from __future__ import annotations

import json
import zlib
from datetime import UTC, datetime
from functools import lru_cache
from typing import Literal

from pydantic import Field

from . import g4c_evidence, g4c_validation
from .contracts import Identifier, Text, fingerprint
from .g2_strategy import P2bConfig, run_strategy
from .notebook import EventID, Operation
from .store import Conflict, NotFound


class TryWait(Operation):
    example: Identifier
    wait_days: int = Field(ge=1, le=30, strict=True)


class Choose(Operation):
    example: Identifier
    trial: EventID
    action: Literal["adopt", "keep"]
    reason: Text


class Feedback(Operation):
    example: Identifier
    trial: EventID
    note: Text


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS p2b_lessons(
       owner TEXT NOT NULL, example TEXT NOT NULL, number INTEGER NOT NULL,
       created TEXT NOT NULL, comparison TEXT NOT NULL,
       PRIMARY KEY(owner,example,number)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS p2b_lesson_events(
       owner TEXT NOT NULL, example TEXT NOT NULL, number INTEGER NOT NULL, seq INTEGER NOT NULL,
       at TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, result INTEGER,
       PRIMARY KEY(owner,example,number,seq),
       FOREIGN KEY(owner,example,number) REFERENCES p2b_lessons(owner,example,number)
       ) WITHOUT ROWID""")


@lru_cache(maxsize=1)
def _fixed():
    tape = []
    end = datetime(2026, 12, 18, 5, tzinfo=UTC)
    run = run_strategy(P2bConfig(), source="demo", now=end, sessions=70, capture=tape)
    g4c_validation.prepare(run, tape)
    run.update(edition="lesson", at=end.isoformat(), sessions=70)
    fixtures = g4c_evidence.fixture(
        [dict(d, version=run["version"]) for d in run["days"]]
    )
    key = fingerprint(
        {
            "archive": run["validation"]["archive"],
            "fixtures": fixtures,
            "policy": run["validation"]["policy"],
        }
    )
    # Only immutable synthetic inputs are cached across accounts.
    return key, zlib.compress(
        json.dumps(
            [run, {"data": tape, "fixtures": fixtures}], allow_nan=False
        ).encode()
    )


def _read(db, owner, example):
    records = {}
    for row in db.execute(
        """SELECT number,created,comparison FROM p2b_lessons WHERE owner=? AND example=? ORDER BY number DESC""",
        (owner, example),
    ):
        records[row["number"]] = {
            **json.loads(row["comparison"]),
            "number": row["number"],
            "at": row["created"],
            "action": None,
            "reason": None,
            "decided": None,
            "result": None,
            "feedback": [],
            "revision": 0,
        }
    for event in db.execute(
        """SELECT number,seq,at,action,reason,result FROM p2b_lesson_events
        WHERE owner=? AND example=? ORDER BY number,seq""",
        (owner, example),
    ):
        item = records[event["number"]]
        item["revision"] = event["seq"]
        if event["action"] == "feedback":
            item["feedback"].append({"at": event["at"], "note": event["reason"]})
        else:
            item.update(
                action=event["action"],
                reason=event["reason"],
                decided=event["at"],
                result=event["result"],
            )
    return list(records.values())


def report(service, owner, *, missing=False):
    example, packed = _fixed()
    run, saved = json.loads(zlib.decompress(packed))
    with service.store._access() as db:
        trials = _read(db, owner, example)
    result = g4c_validation.projection(run, saved, [], trials, [], missing=missing)
    return dict(result, example=example)


def try_wait(service, owner, cmd: TryWait):
    from .g2_desk import _json, _receipt, _save

    with service.store._access() as db:
        if prior := _receipt(db, owner, cmd):
            return prior
    example, packed = _fixed()
    if cmd.example != example:
        raise Conflict("教学样例版本已变化，请重新打开")
    run, saved = json.loads(zlib.decompress(packed))
    if cmd.wait_days == run["config"]["wait_days"]:
        raise Conflict("请选择与原版不同的等待天数")
    data = g4c_validation.compare_wait(run, saved["data"], cmd.wait_days)
    with service.store._access(write=True) as db:
        if prior := _receipt(db, owner, cmd):
            return prior
        count = db.execute(
            "SELECT COUNT(*) FROM p2b_lessons WHERE owner=? AND example=?",
            (owner, example),
        ).fetchone()[0]
        if count != cmd.expected_version:
            raise Conflict("本人试跑已变化，请刷新")
        db.execute(
            "INSERT INTO p2b_lessons VALUES(?,?,?,?,?)",
            (owner, example, count + 1, service.now().isoformat(), _json(data)),
        )
        return _save(db, owner, cmd, {"number": count + 1})


def _selected(db, owner, cmd, now):
    if cmd.example != _fixed()[0]:
        raise Conflict("原样例版本已变化")
    item = next(
        (t for t in _read(db, owner, cmd.example) if t["number"] == cmd.trial), None
    )
    if not item:
        raise NotFound("未找到本人的试跑")
    when = (
        item["feedback"][-1]["at"]
        if item["feedback"]
        else item["decided"] or item["at"]
    )
    if now < datetime.fromisoformat(when):
        raise Conflict("本机时间早于试跑记录")
    return item


def _append(db, owner, cmd, now, *, edition=None):
    trial = _selected(db, owner, cmd, now)
    if isinstance(cmd, Feedback):
        if not trial["action"] or trial["revision"] != cmd.expected_version:
            raise Conflict("请核对本人选择和反馈版本")
        action, text = "feedback", cmd.note
    else:
        if trial["action"]:
            raise Conflict("已经处理过这次试跑")
        action, text = cmd.action, cmd.reason
    db.execute(
        "INSERT INTO p2b_lesson_events VALUES(?,?,?,?,?,?,?,?)",
        (
            owner,
            cmd.example,
            cmd.trial,
            trial["revision"] + 1,
            now.isoformat(),
            action,
            text,
            edition,
        ),
    )


def feedback(service, owner, cmd: Feedback):
    from .g2_desk import _receipt, _save

    with service.store._access(write=True) as db:
        if prior := _receipt(db, owner, cmd):
            return prior
        _append(db, owner, cmd, service.now())
        return _save(db, owner, cmd, {"revision": cmd.expected_version + 1})


def decide(service, owner, cmd: Choose):
    from .g2_desk import Run, _get, _receipt, _save

    with service.locks[owner, "strategy"]:
        with service.store._access(write=True) as db:
            if prior := _receipt(db, owner, cmd):
                return prior
            now = service.now()
            if cmd.action == "keep":
                _append(db, owner, cmd, now)
                return _save(db, owner, cmd, {"kept": True})
            current = _get(db, owner, "strategy")
            if not current or current["edition"] != cmd.expected_version:
                raise Conflict("日常策略已变化，请重新核对")
            trial = _selected(db, owner, cmd, now)
            if trial["action"] or trial["change_pp"] is None:
                raise Conflict("试跑不完整或已经处理")
            days = trial["new"]["wait_days"]
            if current["config"]["wait_days"] == days:
                raise Conflict("日常等待天数已相同")
        change = Run(
            request_id=cmd.request_id,
            expected_version=current["edition"],
            sessions=current["sessions"],
            source=current["source"],
            config=P2bConfig(**{**current["config"], "wait_days": days}),
        )
        return service._strategy(owner, change, approval=cmd)


def commit_adoption(db, owner, cmd, edition, now):
    if edition != cmd.expected_version + 1:
        raise Conflict("日常策略已变化")
    _append(db, owner, cmd, now, edition=edition)
