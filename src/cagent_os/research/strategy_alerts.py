"""Per-person trigger receipts. Research on a lock never consumes its later trigger."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Literal

from .contracts import Identifier, fingerprint
from .g4c_evidence import binding
from .notebook import Operation
from .store import Conflict, NotFound


class Acknowledge(Operation):
    event_id: Identifier
    expected_version: Literal[0] = 0


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS strategy_alerts(
        owner TEXT NOT NULL, event_id TEXT NOT NULL, edition INTEGER NOT NULL,
        source TEXT NOT NULL, rule TEXT NOT NULL, instrument TEXT NOT NULL,
        signal_date TEXT NOT NULL, triggered TEXT NOT NULL, created TEXT NOT NULL,
        snapshot TEXT NOT NULL, handled_at TEXT, PRIMARY KEY(owner,event_id)
    ) WITHOUT ROWID""")


def identity(run, row, *, day=None):
    return fingerprint(
        [
            run["source"],
            run["version"],
            (day or run["latest"])["universe"],
            row["instrument"],
            row["signal_date"],
            row["trigger_date"],
        ]
    )


def _confirmation(db, owner, item, day, row):
    """An older client may already have confirmed this exact trigger."""
    from .g2_desk import _scope

    scope = _scope("strategy", item, row)
    for prior in db.execute(
        """SELECT a.at,e.summary FROM g2_actions a JOIN g2_editions e
           ON e.owner=a.owner AND e.kind=a.kind AND e.version=a.edition
           WHERE a.owner=? AND a.scope=? AND a.action='confirm'
             AND json_extract(e.summary,'$.latest.date')=? ORDER BY a.version""",
        (owner, scope, day["date"]),
    ):
        earlier = json.loads(prior["summary"])
        if any(
            x["state"] == "triggered"
            and identity(earlier, x) == identity(item, row, day=day)
            for x in earlier["latest"]["signals"]
        ):
            return prior["at"]
    return None


def record(db, owner, run, item):
    # Backtest history before first activation is not a set of today's alerts.
    if item["source"] == "demo":
        return
    # An unresolved tail can fill in behind yesterday's latest date. Each
    # event is unique by trigger, so rescan from activation on a new edition.
    since = run["monitor"]["alert_start"]
    for day in run["days"]:
        if day["date"] < since:
            continue
        for row in day["signals"]:
            if row["state"] != "triggered":
                continue
            key = identity(item, row, day=day)
            if db.execute(
                "SELECT 1 FROM strategy_alerts WHERE owner=? AND event_id=?",
                (owner, key),
            ).fetchone():
                continue
            original = dict(day, version=item["version"])
            snap = {
                "universe": day["universe"],
                "candidate_id": binding(original, row)["candidate_id"],
                "reasons": row["reasons"],
                "close": row["close"],
                "expiry_date": row["expiry_date"],
            }
            db.execute(
                """INSERT INTO strategy_alerts
                (owner,event_id,edition,source,rule,instrument,signal_date,triggered,created,snapshot,handled_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    owner,
                    key,
                    item["edition"],
                    item["source"],
                    item["version"],
                    row["instrument"],
                    row["signal_date"],
                    day["date"],
                    item["at"],
                    json.dumps(snap, ensure_ascii=False),
                    _confirmation(db, owner, item, day, row),
                ),
            )


def _state(event, item):
    if not item or (event["rule"], event["source"], event["universe"]) != (
        item["version"],
        item["source"],
        item["latest"]["universe"],
    ):
        return "changed"
    today = item["latest"]
    for signal in today["signals"]:
        if (
            signal["state"] == "triggered"
            and identity(item, signal) == event["event_id"]
        ):
            current = binding(dict(today, version=item["version"]), signal)
            return (
                "triggered"
                if current["candidate_id"] == event["candidate_id"]
                else "revised"
            )
    for t in item.get("trades", []):
        if (t["instrument"], t["signal_date"], t["trigger_date"]) == (
            event["instrument"],
            event["signal_date"],
            event["triggered"],
        ):
            if t["exit_date"]:
                return "exited"
            pos = next(
                (
                    p
                    for p in today["positions"]
                    if p["instrument"] == event["instrument"]
                ),
                None,
            )
            if pos and pos.get("exit_next_open"):
                return "exit_due"
            return "held" if today["equity"] is not None else "pending"
    if today.get("br_change_pp") is None or today.get("equity") is None:
        return "pending"
    return "revised" if today["date"] == event["triggered"] else "ended"


def read(db, owner, item):
    result = []
    for row in db.execute(
        """SELECT * FROM strategy_alerts WHERE owner=?
        AND (handled_at IS NULL OR triggered=?) ORDER BY triggered DESC,edition DESC,event_id""",
        (owner, item["latest"]["date"] if item else ""),
    ):
        data = dict(row)
        data.pop("owner")
        data.update(json.loads(data.pop("snapshot")))
        data["state"] = _state(data, item)
        data["handled"] = bool(data["handled_at"])
        result.append(data)
    return result


def mark(db, owner, event_id, now):
    row = db.execute(
        "SELECT created,handled_at FROM strategy_alerts WHERE owner=? AND event_id=?",
        (owner, event_id),
    ).fetchone()
    if not row:
        raise NotFound("没有找到本人的触发记录")
    if now < datetime.fromisoformat(row["created"]):
        raise Conflict("记录时间早于触发")
    if not row["handled_at"]:
        db.execute(
            "UPDATE strategy_alerts SET handled_at=? WHERE owner=? AND event_id=?",
            (now.isoformat(), owner, event_id),
        )
    return {
        "handled": True,
        "event_id": event_id,
        "handled_at": row["handled_at"] or now.isoformat(),
    }


def acknowledge(service, owner, cmd):
    from .g2_desk import _receipt, _save

    with service.store._access(write=True) as db:
        if prior := _receipt(db, owner, cmd):
            return prior
        return _save(db, owner, cmd, mark(db, owner, cmd.event_id, service.now()))
