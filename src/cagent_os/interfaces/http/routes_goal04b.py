"""Owner-scoped recording and replay. This router cannot send orders."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Request

from cagent_os.research.g4b_import import Batch
from cagent_os.research.g4b_ledger import Ledger, Review, Scope

from . import research_responses as out
from .routes_notebook import principal


@asynccontextmanager
async def lifespan(app):
    state = app.state
    state.ledger = Ledger(state.research_store, state.g1.clock)
    try:
        yield
    finally:
        del state.ledger


router = APIRouter(
    prefix="/api/v2/research/g4b", tags=["execution-review"], lifespan=lifespan
)


@router.post(
    "/reports", response_model=out.LedgerUpdate, response_model_exclude_unset=True
)
def reports(request: Request, batch: Batch, owner: str = Depends(principal)):
    try:
        return request.app.state.ledger.submit(owner, batch)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:225]) from exc


@router.post(
    "/replay", response_model=out.LedgerReplay, response_model_exclude_unset=True
)
def replay(request: Request, scope: Scope, owner: str = Depends(principal)):
    ledger = request.app.state.ledger
    now = ledger.clock()
    if any(instant and instant > now for instant in (scope.at, scope.known_at)):
        raise HTTPException(422, "不能回放未来时点")
    try:
        return ledger.read(owner, **scope.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:225]) from exc


@router.post(
    "/reviews", response_model=out.LedgerReview, response_model_exclude_unset=True
)
def review(request: Request, command: Review, owner: str = Depends(principal)):
    try:
        return request.app.state.ledger.review(owner, command)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:225]) from exc
