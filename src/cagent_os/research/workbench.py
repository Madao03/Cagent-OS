"""Owner-scoped projections for today's inbox, task detail, and evidence-first reading."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field

from .contracts import Identifier, Instant, Record
from .desk_store import DeskStore
from .service import ResearchSession

Short = Annotated[str, Field(min_length=1, max_length=64)]
Symbol = Annotated[str, Field(pattern=r"^[A-Za-z0-9][-A-Za-z0-9_./:]{0,95}$")]


class Operation(Record):
    request_id: Identifier


class Follow(Operation):
    action: Literal["watch"]
    instrument: Symbol
    label: Short
    group_name: Short = "我的自选"


class Remove(Operation):
    action: Literal["unwatch"]
    instrument: Symbol


class Read(Operation):
    action: Literal["resume"]
    task_id: Identifier


class Label(Operation):
    action: Literal["label"]
    task_id: Identifier
    lot: Short


class Checkpoint(Operation):
    action: Literal["checkpoint"]
    snapshot: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Decision(Operation):
    task_id: Identifier
    expected_version: int = Field(strict=True, ge=1)
    note: str = Field(default="", max_length=500)


class Disposition(Decision):
    action: Literal["confirm", "reopen", "request_evidence"]


class Opinion(Decision):
    action: Literal["opinion"]
    note: Annotated[str, Field(min_length=1, max_length=500)]


class Snooze(Decision):
    action: Literal["snooze"]
    until: Instant


DeskAction = Annotated[
    Follow | Remove | Read | Label | Checkpoint | Disposition | Opinion | Snooze,
    Field(discriminator="action"),
]


def _fact(event):
    """No private rule, judgment, outcome narrative, or agent proposal in independent mode."""
    if not event:
        return None
    allowed = {"value", "unit", "metric", "locator", "formula", "inputs"}
    return {
        "at": event["at"],
        "revision": event["revision"],
        "version": event["version"],
        "outcome": {k: v for k, v in event["outcome"].items() if k in allowed},
    }


def _queue(task, decision, alert, gap, now):
    if task["status"] == "cancelled":
        return "cancelled"
    if decision:
        if decision["action"] == "snooze" and datetime.fromisoformat(decision["until"]) > now:
            return "snoozed"
        if decision["action"] == "confirm":
            return "confirmed"
        if decision["action"] == "request_evidence":
            return "gap"
    if alert:
        return "review"
    if gap:
        return "gap"
    if task["status"] == "waiting":
        return "waiting"
    if task["spec"]["kind"] == "manual":
        return "review"
    if task["status"] in {"pending", "interrupted", "running"}:
        return "pending"
    return "quiet"


def _project(task, track, alert, actions, lot, since, read_marks, now, independent):
    spec = task["spec"]
    attempt, verified = track.get("latest_attempt"), track.get("last_verified")
    observed = track.get("latest_observation")
    item = {
        "task_id": task["task_id"],
        "version": task["version"],
        "instrument": spec["instrument"],
        "kind": spec["kind"],
        "lot": lot,
        "target": {
            k: v for k, v in spec.items() if k not in {"threshold", "judgment", "rule_version", "lot"}
        },
    }
    if independent:
        item.pop("lot")
        item["target"].pop("question", None)
        return {
            **item,
            "last_verified": _fact(verified),
            "latest_observation": {k: observed[k] for k in ("at", "value", "conflict")}
            if observed
            else None,
        }
    scope = DeskStore.scope(task, alert)
    latest = next((a for a in actions if a["scope"] == scope and a["action"] != "opinion"), None)
    # A fresh successful check resolves an explicit request for evidence, not a confirmation.
    if (
        latest
        and latest["action"] == "request_evidence"
        and verified
        and verified["version"] > latest["version"]
    ):
        latest = None
    gap = bool(
        (attempt and (attempt["kind"] == "stale" or attempt["outcome"]["route"] == "gap"))
        or (observed and observed["conflict"])
        or task["status"] == "interrupted"
    )
    if spec["kind"] == "manual":
        last_decision = next(
            (a for a in actions if a["scope"] == scope
             and a["action"] in {"request_evidence", "confirm", "reopen"}), None
        )
        gap = bool(last_decision and last_decision["action"] == "request_evidence")
    queue = _queue(task, latest, alert, gap, now)
    when = attempt["checked_at"] if attempt else None
    # A worker's last attempt can be a duplicate of evidence the reader
    # already saw. Its timestamp belongs to coverage, never to unread status.
    changed = track.get("last_change")
    changed_at = changed["checked_at"] if changed else None
    if read_marks is not None:
        updated = bool(changed and changed["task_version"] > read_marks.get(task["task_id"], 0))
    else:
        updated = bool(
            changed_at and (not since or datetime.fromisoformat(changed_at) > datetime.fromisoformat(since))
        )
    route = (task.get("outcome") or {}).get("route")
    if attempt and attempt["manual_input"] and attempt["kind"] != "stale":
        route = "gap"
    return {
        **item,
        "status": task["status"],
        "delivery_version": task["delivery_version"],
        "run_id": task["run_id"],
        "route": route,
        "last_trigger": track.get("last_trigger"),
        "latest_attempt": attempt,
        "last_verified": verified,
        "latest_observation": observed,
        "scope": scope,
        "disposition": latest,
        "queue": queue,
        "updated": updated,
        "changed_at": changed_at,
        "has_gap": gap or queue == "gap",
        "active_alert": bool(alert),
        "threshold": spec.get("threshold"),
        "last_check": when,
    }


def _coverage(watchlist: list[dict], items: list[dict]) -> list[dict]:
    """Coverage of registered local checks only, not a promise of fresh quotes."""
    by_symbol = defaultdict(list)
    for item in items:
        if item["kind"] != "manual" and item["status"] != "cancelled":
            by_symbol[item["instrument"]].append(item)
    rows = []
    for entry in watchlist:
        symbol = entry["instrument"]
        tasks = by_symbol[symbol]
        missing = [
            t["task_id"]
            for t in tasks
            if t["has_gap"] or t["status"] != "completed" or t["last_verified"] is None
        ]
        if not tasks:
            status, reason = "unmonitored", "未开启监控，尚无本地核验规则"
        elif missing:
            status, reason = "incomplete", f"{len(tasks)} 项本地规则中有 {len(missing)} 项未完成或缺证"
        else:
            status, reason = "checked", "已核对登记的本地规则，未检查外部新材料"
        rows.append(
            {
                "instrument": symbol,
                "status": status,
                "reason": reason,
                "task_ids": [t["task_id"] for t in tasks],
                "incomplete_ids": missing,
                "last_check": max((t["last_check"] for t in tasks if t["last_check"]), default=None),
            }
        )
    return rows


class Workbench:
    def __init__(self, user: ResearchSession, state: DeskStore):
        self.session = user
        self.store = user.store
        self.owner = user.owner
        self.state = state

    def execute(self, op: DeskAction):
        return self.state.mutate(
            self.owner, op.model_dump(mode="json", exclude_none=True), datetime.now(UTC)
        )

    def read(
        self, *, task_id: str | None = None, independent: bool = False, now: datetime | None = None
    ):
        now = now or datetime.now(UTC)
        # One owner process per SQLite workspace. Keep actions, facts and alert scope consistent.
        with self.store._lock:
            profile = self.state.state(self.owner)
            bound_lots = {} if independent else self.state.bound_lots(self.owner)
            snapshot, read_marks = self.state.read_boundary(self.owner)
            tasks = (
                self.store.list_tasks(self.owner, compact=True)
                if task_id is None
                else [self.store.get_task(self.owner, task_id, compact=True)]
            )
            timelines = self.store.desk_timelines(self.owner)
            alerts = {a["task_id"]: a for a in self.store.alerts(self.owner)}
            grouped = defaultdict(list)
            for action in profile["actions"]:
                grouped[action["task_id"]].append(action)
            items = []
            for task in tasks:
                tid = task["task_id"]
                item = _project(
                    task,
                    timelines.get(tid, {}),
                    alerts.get(tid),
                    grouped[tid],
                    profile["lots"].get(tid, task["spec"].get("lot") or "未分批"),
                    profile["checkpoint"],
                    read_marks,
                    now,
                    independent,
                )
                if tid in bound_lots:
                    item["lot_label"] = item["lot"]
                    item["lot"], item["lot_id"] = bound_lots[tid]
                if task_id is not None:
                    if not independent:
                        item.update(
                            spec=task["spec"],
                            actions=grouped[tid],
                            events=self.store.events(self.owner, tid),
                        )
                    return item
                items.append(item)

        if independent:
            return {"items": items, "cursor": profile["cursor"], "independent": True}
        priority = ["review", "gap", "pending", "waiting", "quiet", "snoozed", "confirmed", "cancelled"]
        items.sort(
            key=lambda t: (priority.index(t["queue"]), not t["has_gap"], not t["updated"], t["task_id"])
        )
        counts = Counter(t["queue"] for t in items)
        coverage = _coverage(profile["watchlist"], items)
        return {
            **profile,
            "items": items,
            "snapshot": snapshot,
            "coverage": coverage,
            "as_of": now.isoformat(),
            "independent": False,
            "counts": {
                **{k: counts[k] for k in priority},
                "changed": sum(t["updated"] for t in items),
                "unchecked": sum(r["status"] != "checked" for r in coverage),
                "gaps": sum(t["has_gap"] for t in items if t["status"] != "cancelled"),
            },
        }

    def pending_alerts(self):
        with self.store._lock:
            pending = {i["task_id"] for i in self.read()["items"] if i["queue"] in {"review", "gap"}}
            return [alert for alert in self.store.alerts(self.owner) if alert["task_id"] in pending]
