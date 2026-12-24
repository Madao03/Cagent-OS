"""Local combined desk only. No remote messages, accounts, model credentials or orders."""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Path, Request

from cagent_os.research import g4c_validation
from cagent_os.research.g2_daily_feed import FeedRead, FeedResearch, FeedSocial
from cagent_os.research.g2_desk import Intelligence, Kind, Response, Run, Search

from . import research_responses as out
from .routes_daily import read_board
from .routes_notebook import principal

log = logging.getLogger(__name__)
POLL_SECONDS = 5
_STARTUP_GRACE = 0.40


def enable_intelligence(app, root, interval, public):
    @asynccontextmanager
    async def lifespan(active):
        stop, wake = asyncio.Event(), asyncio.Event()
        state = active.state
        service = Intelligence(
            state.research_store,
            root,
            state.g1,
            lambda owner: read_board(state, owner),
            public=public,
            apple_ai=getattr(state, "g2_apple_ai", False),
        )
        if getattr(state, "validation_demo", False):
            service.default_sessions = 70
        state.g2 = service

        async def collect():
            while not stop.is_set():
                try:
                    await asyncio.to_thread(service.news.refresh, service.now())
                except Exception as exc:  # noqa: BLE001 - isolate workers, omit private details
                    log.warning("RSS poll interrupted (%s)", type(exc).__name__)
                wake.set()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=max(60, interval))
                except TimeoutError:
                    pass

        pending = {}
        warming = {}
        initialized = set()

        async def run_one(owner, kind, bootstrap):
            try:
                if (
                    kind == "brief"
                    and service.members is not None
                    and hasattr(state, "brief")
                ):
                    await asyncio.to_thread(state.brief.catch_up, owner, service.now())
                await asyncio.to_thread(service.job, owner, kind, bootstrap=bootstrap)
            except Exception as exc:  # noqa: BLE001 - isolate workers, omit private details
                log.warning("%s check interrupted (%s)", kind, type(exc).__name__)
            finally:
                pending.pop((owner, kind), None)
                if all((owner, k) not in pending for k in ("strategy", "brief")) and (
                    event := warming.pop(owner, None)
                ):
                    event.set()

        def dispatch(kind, owners, *, bootstrap=False):
            # At most one outstanding background job per owner and kind. A slow
            # input for one person must not serialize everyone else's retries.
            for owner in owners:
                key = owner, kind
                if not stop.is_set() and key not in pending:
                    pending[key] = asyncio.create_task(run_one(owner, kind, bootstrap))

        def prime_member(owner):
            # Called on the event loop. Authentication is complete and never
            # waits on a digest, strategy replay, or another login's work.
            if owner not in initialized:
                initialized.add(owner)
                warming[owner] = threading.Event()
                for kind in ("strategy", "brief"):
                    dispatch(kind, (owner,), bootstrap=True)

        async def infer():
            while not stop.is_set():
                for owner in service.owners():
                    if stop.is_set():
                        return
                    try:
                        await asyncio.to_thread(service.annotate_next, owner)
                    except Exception as exc:  # noqa: BLE001 - isolate workers, omit private details
                        log.warning(
                            "On-device analysis interrupted (%s)", type(exc).__name__
                        )
                try:
                    await asyncio.wait_for(stop.wait(), timeout=30)
                except TimeoutError:
                    pass

        async def background(known):
            loop = asyncio.get_running_loop()
            last_market = state.g1.last_cycle
            next_daily = loop.time() + 30
            next_strategy = loop.time() + max(interval, 60)
            while not stop.is_set():
                try:
                    await asyncio.wait_for(wake.wait(), timeout=POLL_SECONDS)
                except TimeoutError:
                    pass
                if stop.is_set():
                    return
                try:
                    owners = await asyncio.to_thread(service.owners)
                    retries = await asyncio.to_thread(service.due)
                except Exception as exc:  # noqa: BLE001 - keep the next scheduler tick alive
                    wake.clear()
                    log.warning(
                        "Personal work queue unavailable (%s)", type(exc).__name__
                    )
                    continue
                added = set(owners) - known
                known = set(owners)
                changed = last_market != state.g1.last_cycle
                last_market = state.g1.last_cycle
                if changed or wake.is_set() or loop.time() >= next_daily:
                    wake.clear()
                    dispatch("brief", owners)
                    next_daily = loop.time() + 30
                else:
                    dispatch("brief", added | {o for o, k in retries if k == "brief"})
                if changed or loop.time() >= next_strategy:
                    dispatch("strategy", owners)
                    next_strategy = loop.time() + max(interval, 60)
                else:
                    dispatch(
                        "strategy", added | {o for o, k in retries if k == "strategy"}
                    )

        owners = service.owners()
        if service.members is not None:
            state.g2_pending = pending
            state.g2_warming = warming
            state.prime_member = prime_member
            initialized.update(owners)
            for kind in ("strategy", "brief"):
                dispatch(kind, owners)
            # Retain immediate, cheap offline initialization. Never let a slow
            # source or the number of accounts extend the startup budget.
            if pending:
                await asyncio.wait(tuple(pending.values()), timeout=_STARTUP_GRACE)
        else:
            for kind in ("brief", "strategy"):
                dispatch(kind, owners)
                await asyncio.gather(*pending.values())
        tasks = [asyncio.create_task(background(set(owners)))]
        if service.apple_ai:
            tasks.append(asyncio.create_task(infer()))
        if public:
            tasks.append(asyncio.create_task(collect()))
        try:
            yield
        finally:
            stop.set()
            wake.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*pending.values(), return_exceptions=True)
            if service.members is not None:
                del state.prime_member, state.g2_pending, state.g2_warming
            del state.g2

    router = APIRouter(prefix="/api/v2/research/g2", lifespan=lifespan)

    @router.post("/run", response_model=out.Edition, response_model_exclude_unset=True)
    def simulate(request: Request, cmd: Run, owner: str = Depends(principal)):
        return request.app.state.g2.job(owner, "strategy", manual=cmd)

    @router.post(
        "/check", response_model=out.Edition, response_model_exclude_unset=True
    )
    def check(request: Request, owner: str = Depends(principal)):
        result = request.app.state.g2.job(owner, "brief", force=True)
        return {"edition": result["edition"]}

    @router.post(
        "/act", response_model=out.StrategyAction, response_model_exclude_unset=True
    )
    def act(request: Request, cmd: Response, owner: str = Depends(principal)):
        return request.app.state.g2.act(owner, cmd)

    @router.post(
        "/feed/read", response_model=out.MarkRead, response_model_exclude_unset=True
    )
    def mark_read(request: Request, cmd: FeedRead, owner: str = Depends(principal)):
        return request.app.state.g2.feed_action(owner, cmd)

    @router.post(
        "/feed/research",
        response_model=out.ResearchLink,
        response_model_exclude_unset=True,
    )
    def research(request: Request, cmd: FeedResearch, owner: str = Depends(principal)):
        return request.app.state.g2.feed_action(owner, cmd)

    @router.post(
        "/feed/social",
        response_model=out.DocumentReceipt,
        response_model_exclude_unset=True,
    )
    def capture_social(
        request: Request, cmd: FeedSocial, owner: str = Depends(principal)
    ):
        return request.app.state.g2.feed_action(owner, cmd)

    @router.post(
        "/search", response_model=out.NewsSearch, response_model_exclude_unset=True
    )
    def search(request: Request, cmd: Search, owner: str = Depends(principal)):
        service = request.app.state.g2
        return service.news.search(
            owner, cmd.query, service.now(), instrument=cmd.instrument
        )

    @router.get(
        "/document/{doc_id}",
        response_model=out.NewsDocument,
        response_model_exclude_unset=True,
    )
    def document(request: Request, doc_id: str, owner: str = Depends(principal)):
        service = request.app.state.g2
        return service.news.document(owner, doc_id, service.now())

    @router.get(
        "/{kind}/versions/{edition}",
        response_model=out.StrategyArchive | out.Brief,
        response_model_exclude_unset=True,
    )
    def edition(
        request: Request,
        kind: Kind,
        edition: int = Path(gt=0, lt=2**63),
        owner: str = Depends(principal),
    ):
        return request.app.state.g2.edition(owner, kind, edition)

    @router.get(
        "/validation/{edition}",
        response_model=out.StrategyComparison,
        response_model_exclude_unset=True,
    )
    def validate_strategy(
        request: Request,
        edition: int = Path(gt=0, lt=2**63),
        owner: str = Depends(principal),
    ):
        return g4c_validation.report(request.app.state.g2, owner, edition)

    @router.get(
        "/validation/{edition}/missing",
        response_model=out.StrategyComparison,
        response_model_exclude_unset=True,
    )
    def missing_evidence(
        request: Request,
        edition: int = Path(gt=0, lt=2**63),
        owner: str = Depends(principal),
    ):
        return g4c_validation.report(request.app.state.g2, owner, edition, missing=True)

    @router.post(
        "/validation/trial",
        response_model=out.ValidationTrial,
        response_model_exclude_unset=True,
    )
    def trial(
        request: Request, cmd: g4c_validation.Trial, owner: str = Depends(principal)
    ):
        return g4c_validation.trial(request.app.state.g2, owner, cmd)

    @router.post(
        "/validation/decision",
        response_model=out.Edition,
        response_model_exclude_unset=True,
    )
    def adopt(
        request: Request, cmd: g4c_validation.Decision, owner: str = Depends(principal)
    ):
        return g4c_validation.decide(request.app.state.g2, owner, cmd)

    app.include_router(router)
