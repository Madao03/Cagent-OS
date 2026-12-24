"""One command boundary for CLI, HTTP and local evidence workers."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from .contracts import (
    Candidate,
    Evidence,
    Identifier,
    Instant,
    Plan,
    Record,
    evidence_schema,
    plan_schema,
)
from .store import Conflict, NotFound, ResearchStore
from .verify import snapshot, verify


class Command(Record):
    task_id: Identifier
    request_id: Identifier


class ReplayRequest(Record):
    action: Literal["replay"]
    task_id: Identifier
    revision: int | None = Field(default=None, gt=0, strict=True)
    version: int | None = Field(default=None, gt=0, strict=True)
    as_of: Instant | None = None


class Create(Command):
    action: Literal["create"]
    spec: Plan


class Change(Command):
    expected_version: int = Field(strict=True, gt=0)


class Transition(Change):
    action: Literal["start", "cancel"]


class Submit(Change):
    action: Literal["submit"]
    run_id: Identifier
    evidence: Evidence
    as_of: Instant
    candidate: Candidate | None = None


Action = Annotated[Create | Transition | Submit, Field(discriminator="action")]
command_schema = TypeAdapter(Action)


def _brief(task: dict, legacy: set[tuple[str, int]]) -> dict:
    """A fresh, bounded view, never an old transcript or the source body."""
    result = task["outcome"] or {}
    inputs = task["evidence"] or {}
    spec = task["spec"]
    status = task["status"]
    if (task["task_id"], task["delivery_version"]) in legacy:
        # Preserve immutable receipts without presenting pre-upgrade manual
        # numbers or their old threshold decisions as verified to a new agent.
        if status == "completed":
            status = "gap"
        result = {
            "as_of": result.get("as_of"),
            "route": "gap",
            "verification_status": "needs_evidence",
            "reason": "历史手填记录，未对照原件，待补证",
        }
    return {
        "task_id": task["task_id"],
        "version": task["version"],
        "delivery_version": task.get("delivery_version"),
        "status": status,
        "run_id": task["run_id"],
        "spec": spec,
        "evidence_id": inputs.get("evidence_id"),
        "revision": inputs.get("revision"),
        "as_of": result.get("as_of"),
        "route": result.get("route"),
        "verification_status": result.get("verification_status"),
        "reason": result.get("reason"),
        "next_step": {
            "pending": "补充研究记录" if spec["kind"] == "manual" else "开始核验",
            "running": "继续当前执行，不重复发起",
            "interrupted": "恢复未完成的核验",
            "gap": result.get("reason"),
            "waiting": "收盘后补正式周线",
            "cancelled": "已停止",
            "completed": "由本人复核" if result.get("route") == "review" else "保留已核验记录",
        }[status],
    }


@dataclass(frozen=True)
class WorkerReport:
    """Terminal event or SupervisorResult plus a separately extracted numeric claim."""

    terminal: object
    evidence_id: str
    value: Decimal | None


def _discard_late_result(job: asyncio.Future) -> None:
    if not job.cancelled():
        job.exception()  # Observe a delayed exception without accepting its payload.


class ResearchSession:
    """Bind once to a trusted principal. Claims and model output never set the owner."""

    def __init__(self, store: ResearchStore, principal: str):
        if not isinstance(principal, str) or not principal.strip():
            raise ValueError("需要已确认的身份")
        self.store = store
        self.owner = principal

    def execute(self, action: Action) -> dict:
        key = (self.owner, action.task_id)
        if isinstance(action, Create):
            return self.store.create_task(
                *key, action.spec.model_dump(mode="json", exclude_none=True), action.request_id
            )
        if isinstance(action, Transition):
            if (
                action.action == "start"
                and self.store.get_task(*key, compact=True)["spec"]["kind"] == "manual"
            ):
                raise Conflict("手动课题请通过个人记录、补证或延期跟踪")
            transition = self.store.start if action.action == "start" else self.store.cancel
            return transition(*key, action.request_id, action.expected_version)
        return self._submit(action)

    def _submit(self, action: Submit, *, before_commit: Callable[[], None] | None = None) -> dict:
        key = (self.owner, action.task_id)
        task = self.store.get_task(*key, compact=True)
        if task["spec"]["kind"] == "manual":
            raise Conflict("手动课题没有自动核验规则")
        if action.as_of > datetime.now(UTC):
            raise Conflict("不能提交未来时点的核验")
        if action.evidence.available_at > action.as_of:
            raise Conflict("该证据在指定时点尚不可用，请按历史版本回看")
        plan = plan_schema.validate_python(task["spec"])
        result = verify(plan, action.evidence, as_of=action.as_of, candidate=action.candidate)
        if action.candidate:
            result["candidate"] = action.candidate.model_dump(mode="json")
        # The store compares both version and run ID again inside the write transaction.
        return self.store.finish(
            *key,
            action.run_id,
            action.request_id,
            action.expected_version,
            snapshot(action.evidence),
            result,
            before_commit=before_commit,
        )

    def resume(self, task_id: str) -> dict:
        task = self.store.get_task(self.owner, task_id, compact=True)
        return _brief(task, self.store.manual_versions(self.owner))

    def tasks(self, instrument: str | None = None) -> list[dict]:
        tasks = self.store.list_tasks(self.owner, compact=True)
        legacy = self.store.manual_versions(self.owner)
        return [
            _brief(task, legacy)
            for task in tasks
            if instrument is None or task["spec"]["instrument"] == instrument
        ]

    def context(
        self, *, task_id: str | None = None, instrument: str | None = None, independent: bool = False
    ) -> dict:
        """Restore one authorized matter, without guessing when several plans match."""
        matches = (
            [self.resume(task_id)]
            if task_id is not None
            else [t for t in self.tasks(instrument) if t["status"] != "cancelled"]
        )

        def target(task):
            spec = task["spec"]
            return {
                "task_id": task["task_id"],
                "version": task["version"],
                "instrument": spec["instrument"],
                "kind": spec["kind"],
                "period": spec.get("period", spec.get("week_start")),
            }

        if not matches:
            return {"state": "empty", "options": []}
        if len(matches) > 1:
            return {"state": "choose", "options": [target(t) for t in matches]}
        task = matches[0]
        if instrument and task["spec"]["instrument"] != instrument:
            raise NotFound("事项与工具不符")
        if independent:
            # Do not leak a private rule via its reason, route, earlier opinion or alert.
            return {
                "state": "ready",
                "context": {
                    **target(task),
                    "as_of": task["as_of"],
                    "evidence_id": task["evidence_id"],
                    "revision": task["revision"],
                },
            }
        return {"state": "ready", "context": task}

    def assignment(self, task_id: str, run_id: str) -> dict:
        """An evidence collector gets no personal opinion, threshold, history or other tasks."""
        task = self.store.get_task(self.owner, task_id, compact=True)
        if task["status"] != "running" or task["run_id"] != run_id:
            raise Conflict("执行已停止或被替换")
        spec = task["spec"]
        return {
            "run_id": run_id,
            "expected_version": task["version"],
            "target": {
                k: spec[k]
                for k in ("kind", "instrument", "period", "venue", "basis_id", "week_start")
                if k in spec
            },
            "required": (
                "issuer / guidance / non-GAAP gross_margin / % / low,high"
                if spec["kind"] == "mu_guidance"
                else "spot / 1w UTC / normalized close"
            ),
            "allowed_actions": ["submit_candidate"],
        }

    async def run_worker(
        self,
        submission: Submit,
        worker: Callable[[dict], Awaitable[WorkerReport]],
        *,
        timeout: float = 60,
    ) -> dict:
        """Run one explicitly supplied, read-only worker. Never send a private plan or session."""
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("执行时限必须为非负有限秒数")
        deadline = monotonic() + timeout

        def enforce_deadline():
            # Even a coroutine that blocks the event loop or swallows cancellation
            # must meet the same clock at the transaction commit boundary.
            if monotonic() >= deadline:
                raise TimeoutError

        if submission.candidate is not None:
            raise ValueError("不能同时指定执行者与已有候选")
        request = self.assignment(submission.task_id, submission.run_id)
        if request["expected_version"] != submission.expected_version:
            raise Conflict("任务版本已变化")
        if not submission.evidence.available_at <= submission.as_of <= datetime.now(UTC):
            raise Conflict("材料或核验时点不可用")
        request["evidence"] = snapshot(submission.evidence)
        request["as_of"] = submission.as_of.isoformat()
        try:
            enforce_deadline()
            pending = asyncio.ensure_future(worker(request))
            try:
                # wait_for can wait indefinitely for cancellation cleanup.
                # No callback is allowed to publish directly.
                ready, _ = await asyncio.wait({pending}, timeout=max(0.0, deadline - monotonic()))
                if not ready:
                    raise TimeoutError
                result = pending.result()
            finally:
                if not pending.done():
                    pending.cancel()
                    pending.add_done_callback(_discard_late_result)
            enforce_deadline()
            candidate = Candidate.from_execution(
                result.terminal, evidence_id=result.evidence_id, value=result.value
            )
        except TimeoutError:
            candidate = Candidate(execution_status="timed_out", verification_status="needs_evidence")
        except asyncio.CancelledError:
            # A cancelled worker differs from the user cancelling the whole task.
            cancelled = Candidate(execution_status="cancelled", verification_status="needs_evidence")
            try:
                self.execute(submission.model_copy(update={"candidate": cancelled}))
            except Conflict:
                pass  # Already superseded or cancelled by the owner.
            raise
        except Exception:  # noqa: BLE001 - isolate a supplied worker at the service boundary
            # Worker exceptions can include source text or private provider details.
            # Keep only the failed receipt and do not leave the execution running.
            candidate = Candidate(execution_status="failed", verification_status="needs_evidence")
        # A contended writer may lose its budget *after* verification. Roll
        # back that delivery and keep a failure receipt for the same attempt.
        attempted = submission.model_copy(update={"candidate": candidate})
        if candidate.execution_status == "timed_out":
            return self.execute(attempted)
        try:
            return self._submit(attempted, before_commit=enforce_deadline)
        except TimeoutError:
            expired = Candidate(execution_status="timed_out", verification_status="needs_evidence")
            return self.execute(submission.model_copy(update={"candidate": expired}))

    def replay(
        self,
        task_id: str,
        *,
        revision: int | None = None,
        version: int | None = None,
        as_of: datetime | None = None,
    ) -> dict:
        """Re-evaluate frozen inputs, with no network, model, notification or state change."""
        if as_of is not None and (as_of.tzinfo is None or as_of.utcoffset() is None):
            raise ValueError("回放时点需要时区")
        task = self.store.get_task(self.owner, task_id, compact=True)
        entries = self.store.history(self.owner, task_id, include_stale=version is not None)
        for item in reversed(entries):
            if version is not None and item["version"] != version:
                continue
            if revision is not None and item["revision"] != revision:
                continue
            saved = item["outcome"]
            point = datetime.fromisoformat(saved["as_of"])
            if as_of is not None and (point > as_of or datetime.fromisoformat(item["at"]) > as_of):
                continue
            source = evidence_schema.validate_python(
                {k: v for k, v in item["evidence"].items() if k not in {"evidence_id", "content_id"}}
            )
            if (
                snapshot(source) != item["evidence"]
                or item["evidence_id"] != item["evidence"]["evidence_id"]
            ):
                raise Conflict("原件版本校验未通过")
            candidate = Candidate.model_validate(saved["candidate"]) if "candidate" in saved else None
            expected = verify(
                plan_schema.validate_python(task["spec"]), source, as_of=point, candidate=candidate
            )
            if candidate:
                expected["candidate"] = candidate.model_dump(mode="json")
            return {**item, "reproduced": expected == saved, "recomputed": expected}
        raise NotFound("此时点或版本没有已保存的核验")
