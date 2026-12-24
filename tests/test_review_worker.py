"""No timing sleeps: force loss of budget between verifying and committing."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cagent_os.conversations.models import JournalEntry
from cagent_os.research.service import (
    Create,
    ReplayRequest,
    ResearchSession,
    Submit,
    Transition,
    WorkerReport,
)
from cagent_os.research.store import ResearchStore


def active(store):
    source = Path(__file__).resolve().parents[1] / "examples/phase1/mu.json"
    data = json.loads(source.read_text())
    session = ResearchSession(store, "review")
    session.execute(Create(action="create", task_id="test", request_id="create", spec=data["plan_b"]))
    job = session.execute(
        Transition(action="start", task_id="test", request_id="go", expected_version=1)
    )
    return session, Submit(
        action="submit",
        task_id="test",
        request_id="first",
        run_id=job["run_id"],
        expected_version=2,
        as_of=data["table"]["available_at"],
        evidence=data["table"],
    )


async def correct(request):
    event = JournalEntry(
        type="run.completed",
        data={"execution_status": "completed", "verification_status": "not_checked"},
    )
    return WorkerReport(event, request["evidence"]["evidence_id"], Decimal(59))


@pytest.mark.asyncio
async def test_expiry_at_commit_rolls_back_every_business_write(tmp_path, monkeypatch):
    with ResearchStore.create(tmp_path / "db", "lab") as store:
        session, submission = active(store)
        clock = [100]
        monkeypatch.setattr("cagent_os.research.service.monotonic", lambda: clock[0])
        record = store._record

        def stalled_write(*args, **kwargs):
            receipt = record(*args, **kwargs)
            clock[0] += 5
            return receipt

        monkeypatch.setattr(store, "_record", stalled_write)
        res = await session.run_worker(submission, correct, timeout=1)
        assert res["outcome"]["execution_status"] == "timed_out"
        assert res["outcome"]["route"] == "gap"
        assert len(store.history("review", "test")) == 1
        assert len(store.events("review", "test")) == 3
        assert not store.alerts("review")
        assert session.replay("test")["reproduced"]


@pytest.mark.asyncio
async def test_uncooperative_cleanup_cannot_hold_task_or_overwrite_receipt(tmp_path):
    cleanup = asyncio.Event()
    done = asyncio.Event()

    async def late(request):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await cleanup.wait()
            done.set()
            return await correct(request)

    with ResearchStore.create(tmp_path / "db", "lab") as store:
        session, submission = active(store)
        try:
            receipt = await asyncio.wait_for(
                session.run_worker(submission, late, timeout=0.03), timeout=2
            )
            assert receipt["outcome"]["execution_status"] == "timed_out"
        finally:
            cleanup.set()
        await asyncio.wait_for(done.wait(), timeout=1)
        assert not store.alerts("review")
        assert session.resume("test")["status"] == "gap"


def test_no_silent_cli_replay_filters():
    with pytest.raises(ValidationError):
        ReplayRequest(action="replay", task_id="mu", as_of="2025-02-03T02:00:00")
    with pytest.raises(ValidationError):
        ReplayRequest(action="replay", task_id="mu", before="2025-02-03T02:00:00Z")
