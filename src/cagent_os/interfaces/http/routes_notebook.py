"""Local lab only. Mount after the research router so both share its transaction lock."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from cagent_os.interfaces.http.auth_context import require_principal_id
from cagent_os.research.notebook import Notebook, NotebookAction

from . import research_responses as out


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.notebook = Notebook(app.state.research_store)
    try:
        yield
    finally:
        del app.state.notebook


router = APIRouter(
    prefix="/api/v2/research/notebook", tags=["notebook"], lifespan=lifespan
)


def principal(request: Request, response: Response) -> str:
    owner = require_principal_id(request)
    if request.query_params:
        raise HTTPException(422, "此接口不接受查询参数")
    response.headers["Cache-Control"] = "private, no-store"
    return owner


@router.get("", response_model=out.DueList, response_model_exclude_unset=True)
def due(request: Request, owner: str = Depends(principal)):
    return request.app.state.notebook.due(owner)


@router.get(
    "/{task_id}", response_model=out.Notebook, response_model_exclude_unset=True
)
def read(task_id: str, request: Request, owner: str = Depends(principal)):
    return request.app.state.notebook.read(owner, task_id)


@router.post(
    "/{task_id}", response_model=out.NoteReceipt, response_model_exclude_unset=True
)
def submit(
    task_id: str,
    command: NotebookAction,
    request: Request,
    owner: str = Depends(principal),
):
    return request.app.state.notebook.submit(owner, task_id, command)
