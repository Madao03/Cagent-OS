"""Decision-only local workbench. No order, position or publication endpoints."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Request

from cagent_os.research.g4_decisions import Command, Decisions
from cagent_os.research.store import StoreError

from . import research_responses as out
from .routes_notebook import principal

log = logging.getLogger(__name__)
POLL_SECONDS = 20


@asynccontextmanager
async def lifespan(app):
    state = app.state
    engine = Decisions(state.research_store, state.g1, exercise=state.decision_demo)
    state.g4 = engine
    stop = asyncio.Event()

    async def run():
        while not stop.is_set():
            try:
                await asyncio.to_thread(engine.poll)
                engine.problem = False
            except (
                StoreError,
                ValueError,
                TypeError,
                KeyError,
                RuntimeError,
                ArithmeticError,
            ):
                engine.problem = True
                log.warning("Decision recheck failed. Keeping prior evidence.")
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass

    worker = asyncio.create_task(run()) if not state.decision_demo else None
    try:
        yield
    finally:
        stop.set()
        if worker:
            await worker
        del state.g4


router = APIRouter(prefix="/api/v2/research/g4", tags=["decision"], lifespan=lifespan)


@router.post(
    "/decisions", response_model=out.DecisionReceipt, response_model_exclude_unset=True
)
def decide(request: Request, cmd: Command, owner: str = Depends(principal)):
    return request.app.state.g4.submit(owner, cmd)
