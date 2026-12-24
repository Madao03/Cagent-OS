"""These endpoints are local to the combined workbench. No publishing or orders."""

from fastapi import APIRouter, Depends, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.g3_desk import ReadingAction
from cagent_os.research.g3_memory import MemoryAction

from . import research_responses as out

router = APIRouter(prefix="/api/v2/research/g3", tags=["research-view"])


@router.post(
    "/memory", response_model=out.VersionReceipt, response_model_exclude_unset=True
)
def decision(request: Request, command: MemoryAction, owner: str = Depends(principal)):
    return request.app.state.g1.research.decide(owner, command)


@router.post(
    "/reading", response_model=out.VersionReceipt, response_model_exclude_unset=True
)
def reading(request: Request, command: ReadingAction, owner: str = Depends(principal)):
    return request.app.state.g1.research.mark(owner, command)
