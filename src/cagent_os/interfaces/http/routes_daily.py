"""Read the lab's personal morning view atomically, even as a source poll finishes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.daily import project_day
from cagent_os.research.dual_health import personal_status
from cagent_os.research.inbox_source import poll_folder
from cagent_os.research.service import ResearchSession
from cagent_os.research.workbench import Workbench

from . import research_responses as out


def check_local(app: FastAPI) -> None:
    members = getattr(app.state, "members", None)
    if members is not None:
        root = app.state.dual_root
        folders = {owner: owner for owner in members.owners()}
        for owner in set(app.state.source_status) - folders.keys():
            app.state.source_status.pop(owner, None)
    else:
        root = app.state.research_store.root.parent
        folders = {"demo-a": "a", "demo-b": "b"}
    for owner, name in folders.items():
        folder = Path(root) / "inputs" / name
        try:
            with members.guard(owner) if members is not None else nullcontext():
                status = poll_folder(app.state.portfolio, owner, folder)
        except Exception:  # noqa: BLE001 - one unreadable folder cannot stop the next
            # No raw file contents or private paths in another user's page.
            status = {
                "status": "incomplete",
                "at": None,
                "files": 0,
                "failed": 1,
                "reason": "本地来源检查失败，将稍后重试",
            }
        if members is None or members.active(owner):
            app.state.source_status[owner] = status
        else:
            app.state.source_status.pop(owner, None)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.source_status = {}
    stop = asyncio.Event()

    async def run():
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=30)
            except TimeoutError:
                await asyncio.to_thread(check_local, app)

    await asyncio.to_thread(check_local, app)
    worker = asyncio.create_task(run())
    try:
        yield
    finally:
        stop.set()
        await worker


router = APIRouter(prefix="/api/v2/research", tags=["daily"], lifespan=lifespan)


@router.get("/daily", response_model=out.DailyBoard, response_model_exclude_unset=True)
def daily(request: Request, owner: str = Depends(principal)):
    state = request.app.state
    # Just the first read of a newly provisioned member gets a short grace.
    # Never hold the research lock here or wait for an existing owner's jobs.
    if event := getattr(state, "g2_warming", {}).get(owner):
        event.wait(0.25)
        state.g2_warming.pop(owner, None)
    with state.research_store._lock:
        board = read_board(state, owner)
        if hasattr(state, "g2"):
            board["g2"] = state.g2.read(owner, board.get("checkpoint"))
            if hasattr(state, "g2_pending"):
                board["g2"]["runtime"] = personal_status(state, owner, board["g2"])
        if hasattr(state, "g4"):
            board["g4"] = state.g4.read(owner, board["g1"]["book"], state.g1.clock())
        if hasattr(state, "ledger"):
            board["g4b"] = {
                "exercise": state.execution_demo,
                "streams": state.ledger.index(owner),
            }
    return board


def read_board(state, owner: str):
    """Base projection shared with the headless worker. Never reads derived reports."""
    with state.research_store._lock:
        session = ResearchSession(state.research_store, owner)
        # Simulated sessions can be ahead of wall time. Quote cutoffs, plan
        # checks and the displayed board must use the same application clock.
        clock = getattr(getattr(state, "g1", None), "clock", None) or getattr(
            state, "dual_clock", None
        )
        board = Workbench(session, state.desk).read(now=clock() if clock else None)
        # Only the non-independent, authenticated daily view receives personal context.
        plans = {
            t["task_id"]: t["spec"]
            for t in session.store.list_tasks(owner, compact=True)
        }
        portfolio = state.portfolio.read(owner)
        notes = {
            t["task_id"]: state.notebook.read(owner, t["task_id"])
            for t in board["items"]
        }
        feed = state.source_status.get(
            owner,
            {
                "status": "unchecked",
                "at": None,
                "files": 0,
                "failed": 0,
                "reason": "尚未配置本地来源",
            },
        )
        due = state.notebook.due(owner)["due"]
        goal = state.g1.snapshot(owner) if hasattr(state, "g1") else None
        study = state.g1.research.snapshot(owner) if goal is not None else None
        report = (
            state.brief.read(owner, datetime.fromisoformat(board["as_of"]))
            if hasattr(state, "brief")
            else None
        )
    # Triage immutable copies outside the write lock.
    day = project_day(board, portfolio, notes, feed, due, plans)
    if goal is not None:
        for tid, context in day["contexts"].items():
            context["notebook_version"] = notes[tid]["version"]
    if report is not None:
        from .routes_brief import project_brief

        project_brief(board, day, report, state.brief_symbols)
    if goal is not None:
        board["g1"] = goal
        board["g3"] = study
    return {**board, "portfolio": portfolio, "day": day}
