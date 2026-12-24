"""Explicit local-lab paper records only. No order routing."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.paper_ledger import PaperAction, PaperLedger


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.paper = PaperLedger(app.state.research_store)
    try:
        yield
    finally:
        del app.state.paper


router = APIRouter(prefix="/api/v2/research/paper", tags=["paper"], lifespan=lifespan)


@router.get("/{task_id}")
def read(task_id: str, request: Request, owner: str = Depends(principal)):
    return request.app.state.paper.read(owner, task_id)


@router.post("/{task_id}")
def submit(
    task_id: str,
    command: PaperAction,
    request: Request,
    owner: str = Depends(principal),
):
    return request.app.state.paper.submit(owner, task_id, command)
