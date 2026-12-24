"""These endpoints are local to the combined workbench. No publishing or orders."""

from fastapi import APIRouter, Depends, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.g3_desk import ReadingAction
from cagent_os.research.g3_memory import MemoryAction

router = APIRouter(prefix="/api/v2/research/g3", tags=["research-view"])


@router.post("/memory")
def decision(request: Request, command: MemoryAction, owner: str = Depends(principal)):
    return request.app.state.g1.research.decide(owner, command)


@router.post("/reading")
def reading(request: Request, command: ReadingAction, owner: str = Depends(principal)):
    return request.app.state.g1.research.mark(owner, command)
