"""Explicitly mounted research API. Authentication is required even on localhost."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from pydantic import AwareDatetime

from cagent_os.interfaces.http.auth_context import require_principal_id
from cagent_os.research.desk_store import DeskStore
from cagent_os.research.service import Action, ResearchSession
from cagent_os.research.store import Conflict, NotFound, ResearchStore, StoreError
from cagent_os.research.workbench import DeskAction, Workbench


def build_research_router(
    store: ResearchStore | None = None, *, workspace: tuple[Path, str] | None = None
) -> APIRouter:
    if (store is None) == (workspace is None):
        raise ValueError("Provide exactly one store or workspace")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if workspace is None:
            app.state.desk = DeskStore(store)
            yield
            return
        with ResearchStore.open(*workspace) as opened:
            app.state.desk = DeskStore(opened)
            app.state.research_store = opened
            try:
                yield
            finally:
                del app.state.research_store

    router = APIRouter(prefix="/api/v2/research", tags=["research"], lifespan=lifespan)

    def session(request: Request, response: Response) -> ResearchSession:
        response.headers["Cache-Control"] = "private, no-store"
        return ResearchSession(
            store or request.app.state.research_store, require_principal_id(request)
        )

    current_user = Depends(session)

    @router.post("/commands")
    def execute(action: Action, user: ResearchSession = current_user):
        return user.execute(action)

    @router.get("/tasks")
    def tasks(instrument: str | None = None, user: ResearchSession = current_user):
        return user.tasks(instrument)

    @router.get("/context")
    def context(
        task_id: str | None = None,
        instrument: str | None = None,
        independent: bool = False,
        user: ResearchSession = current_user,
    ):
        return user.context(
            task_id=task_id, instrument=instrument, independent=independent
        )

    @router.get("/tasks/{task_id}")
    def resume(task_id: str, user: ResearchSession = current_user):
        return user.resume(task_id)

    @router.get("/tasks/{task_id}/assignment")
    def assignment(task_id: str, run_id: str, user: ResearchSession = current_user):
        return user.assignment(task_id, run_id)

    @router.get("/tasks/{task_id}/events")
    def events(
        task_id: str,
        after: int = Query(default=0, ge=0, lt=2**63),
        user: ResearchSession = current_user,
    ):
        return user.store.events(user.owner, task_id, after)

    @router.get("/tasks/{task_id}/replay")
    def replay(
        task_id: str,
        revision: int | None = Query(default=None, gt=0),
        version: int | None = Query(default=None, gt=0),
        as_of: AwareDatetime | None = None,
        user: ResearchSession = current_user,
    ):
        return user.replay(task_id, revision=revision, version=version, as_of=as_of)

    def workbench(request: Request, user: ResearchSession = current_user) -> Workbench:
        return Workbench(user, request.app.state.desk)

    desk = Depends(workbench)

    @router.get("/desk")
    def today(independent: bool = False, board: Workbench = desk):
        return board.read(independent=independent)

    @router.get("/desk/{task_id}")
    def detail(task_id: str, independent: bool = False, board: Workbench = desk):
        return board.read(task_id=task_id, independent=independent)

    @router.post("/desk/actions")
    def dispose(command: DeskAction, board: Workbench = desk):
        return board.execute(command)

    @router.get("/alerts")
    def alerts(board: Workbench = desk):
        return board.pending_alerts()

    return router


def mount_research(
    app: FastAPI,
    store: ResearchStore | None = None,
    *,
    workspace: tuple[Path, str] | None = None,
) -> None:
    from fastapi.responses import JSONResponse

    @app.exception_handler(StoreError)
    async def research_error(_request: Request, exc: StoreError):
        status = (
            404
            if isinstance(exc, NotFound)
            else 409
            if isinstance(exc, Conflict)
            else 503
        )
        return JSONResponse(
            status_code=status,
            headers={"Cache-Control": "no-store"},
            content={"detail": str(exc) if status != 503 else "研究工作区不可用"},
        )

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    assets = Path(__file__).with_name("static") / "workbench"

    @app.get("/workbench", include_in_schema=False)
    def workbench_home():
        headers = {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                "frame-src https://www.tradingview-widget.com/embed-widget/advanced-chart/"
            ),
        }
        if getattr(app.state, "brief_enabled", False):
            from fastapi.responses import HTMLResponse

            page = (assets / "index.html").read_text(encoding="utf-8")
            if getattr(app.state, "members", None) is not None:
                page = page.replace('<html lang="zh-CN">', '<html lang="zh-CN" data-member-desk>')
                page = page.replace(
                    "</head>",
                    '<link rel="stylesheet" href="/workbench/assets/members.css"></head>',
                ).replace(
                    '<script src="/workbench/assets/app.js"',
                    '<script src="/workbench/assets/members.js" defer></script>'
                    '<script src="/workbench/assets/app.js"',
                )
            if getattr(app.state, "g1_enabled", False):
                entry = '<script src="/workbench/assets/app.js" defer></script>'
                page = page.replace(
                    entry,
                    '<link rel="stylesheet" href="/goal-assets/desk.css">'
                    '<link rel="stylesheet" href="/goal-assets/industry.css">'
                    '<link rel="stylesheet" href="/goal-assets/study.css">'
                    '<script src="/goal-assets/industry.js" defer></script>'
                    '<script src="/goal-assets/income.js" defer></script>'
                    '<script src="/goal-assets/study.js" defer></script>'
                    '<link rel="stylesheet" href="/goal-assets/intelligence.css">'
                    '<link rel="stylesheet" href="/goal-assets/validation.css">'
                    '<script src="/goal-assets/validation.js" defer></script>'
                    '<script src="/goal-assets/intelligence.js" defer></script>'
                    '<link rel="stylesheet" href="/goal-assets/morning.css">'
                    '<link rel="stylesheet" href="/goal-assets/morning_queue.css">'
                    '<script src="/goal-assets/morning_queue.js" defer></script>'
                    '<script src="/goal-assets/morning.js" defer></script>'
                    '<link rel="stylesheet" href="/goal-assets/decisions.css">'
                    '<script src="/goal-assets/g4_scenarios.js" defer></script>'
                    '<link rel="stylesheet" href="/goal-assets/execution.css">'
                    '<script src="/goal-assets/execution_forms.js" defer></script>'
                    '<script src="/goal-assets/execution.js" defer></script>'
                    '<script src="/goal-assets/decisions.js" defer></script>'
                    '<script src="/goal-assets/desk.js" defer></script>' + entry,
                )
                if app.state.g1_offline:
                    headers["Content-Security-Policy"] = (
                        "default-src 'self'; object-src 'none'; frame-src 'none'; "
                        "base-uri 'none'; frame-ancestors 'none'"
                    )
            return HTMLResponse(
                page.replace(
                    "</head>",
                    '<link rel="stylesheet" href="/brief-assets/brief.css">'
                    '<script src="/brief-assets/brief.js" defer></script></head>',
                ),
                headers=headers,
            )
        return FileResponse(assets / "index.html", headers=headers)

    app.mount(
        "/workbench/paper",
        StaticFiles(directory=assets.parent / "paper"),
        name="research-paper",
    )
    app.mount(
        "/workbench/assets", StaticFiles(directory=assets), name="research-workbench"
    )
    app.include_router(build_research_router(store, workspace=workspace))
