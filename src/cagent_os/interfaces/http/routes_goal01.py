"""Dedicated local desk. Only a fixed public list is ever handed to the market reader."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from cagent_os.interfaces.http.routes_goal03 import router as study_router
from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.g1_agenda import Agenda, AgendaAction
from cagent_os.research.g1_calendar import Calendar
from cagent_os.research.g1_hourly import SYMBOLS as HOURLY_SYMBOLS
from cagent_os.research.g1_hourly import Hourly
from cagent_os.research.g1_market import SYMBOLS, Market
from cagent_os.research.g1_plans import CreatePlan, PlanAction, Plans
from cagent_os.research.g1_portfolio import G1Portfolio, PortfolioUpdate
from cagent_os.research.g1_reference import snapshot as reference_snapshot
from cagent_os.research.g1_universe import Universe
from cagent_os.research.g3_desk import ResearchDesk

from . import research_responses as out

log = logging.getLogger(__name__)
DOCS = Path(__file__).resolve().parents[4] / "docs"


class GoalDesk:
    def __init__(
        self, store, root, market, offline, clock, *, public_sources=False, members=None
    ):
        self.members = members
        self.member_issues = set()
        self.market = market
        self.clock = clock
        self.offline = offline
        self.book = G1Portfolio(store)
        self.plans = Plans(store)
        self.agenda = Agenda(store)
        self.research = ResearchDesk(store)
        self.universe = Universe(root / "sample_membership.json")
        self.calendar = Calendar(
            root / "calendar.json", public=public_sources and not offline
        )
        self.updating = False
        self.last_cycle = None
        self.problem = None
        self.failed = frozenset()
        self.hourly = None

    def quotes(self, at):
        market = self.market.snapshot(at)
        for sym in self.failed:
            if sym in market:
                market[sym] = dict(
                    market[sym], status="error", reason="本次后台检查中断，暂停条件计算"
                )
        return market

    def evaluate(self):
        at = self.clock()
        market = self.quotes(at)
        if self.members is None:
            self.plans.evaluate(market, now=at)
            self.book.refresh_all(market, now=at)
        else:
            for owner in self.members.owners():
                try:
                    with self.members.guard(owner):
                        self.plans.evaluate(market, now=at, only_owner=owner)
                        self.book.snapshot(owner, market, now=at)
                    self.member_issues.discard(owner)
                except Exception as exc:  # noqa: BLE001 - users have independent checkpoints
                    self.member_issues.add(owner)
                    log.warning(
                        "Member close check interrupted (%s)", type(exc).__name__
                    )
        self.last_cycle = at.isoformat()

    def snapshot(self, owner):
        at = self.clock()
        market = self.quotes(at)
        # Retain the full series in SQLite. The UI only draws the last 36 closed bars.
        quotes = {}
        for sym, row in market.items():
            periods = row["periods"]
            quotes[sym] = {
                **row,
                "periods": {k: v[-36:] for k, v in periods.items()},
                "counts": {k: len(v) for k, v in periods.items()},
            }
        if self.hourly:
            for sym, hour in self.hourly.snapshot(at).items():
                if sym in quotes:
                    quotes[sym]["hourly"] = {
                        **hour,
                        "bars": hour["bars"][-36:],
                        "count": len(hour["bars"]),
                    }
        return {
            "quotes": quotes,
            "plan": self.plans.read(owner, market, now=at),
            "book": self.book.snapshot(owner, market, now=at),
            "agenda": self.agenda.read(owner),
            "calendar": self.calendar.snapshot(at),
            "universe": self.universe.snapshot(market, at),
            "reference": reference_snapshot(at),
            "offline": self.offline,
            "updating": self.updating,
            "last_cycle": self.last_cycle,
            "issue": "本轮个人收盘检查未完成，等待补查"
            if owner in self.member_issues
            else self.problem,
        }


def enable_goal(
    app: FastAPI,
    root: Path,
    market_factory,
    interval,
    offline,
    clock,
    *,
    public_sources,
):
    clock = clock or (lambda: datetime.now(UTC))
    app.state.g1_enabled = True
    app.state.g1_offline = offline
    app.mount(
        "/goal-assets",
        StaticFiles(directory=Path(__file__).with_name("static") / "goal01"),
        name="g1",
    )

    @asynccontextmanager
    async def lifespan(active):
        stop, wake = asyncio.Event(), asyncio.Event()
        market = (market_factory or Market)(root / "public-bars.sqlite")
        hourly = None
        try:
            desk = GoalDesk(
                active.state.research_store,
                root,
                market,
                offline,
                clock,
                public_sources=public_sources,
                members=getattr(active.state, "members", None),
            )
            if public_sources:
                hourly = Hourly(root / "hourly.sqlite")
                desk.hourly = hourly
            active.state.g1 = desk
            active.state.g1_wake = wake

            async def cycle():
                while not stop.is_set():
                    wake.clear()
                    desk.updating = not offline
                    errors = []

                    async def sync(symbol, errors):
                        try:
                            await asyncio.to_thread(market.refresh, symbol, clock())
                        except Exception as exc:
                            if desk.members is None:
                                log.exception("Public market update failed: %s", symbol)
                            else:
                                log.warning(
                                    "Market update failed (%s)", type(exc).__name__
                                )
                            errors.append(symbol)

                    try:
                        symbols = () if offline else SYMBOLS
                        for i in range(0, len(symbols), 2):
                            if stop.is_set():
                                break
                            await asyncio.gather(
                                *(sync(sym, errors) for sym in symbols[i : i + 2])
                            )
                        desk.failed = frozenset(errors)
                        await asyncio.to_thread(desk.evaluate)
                        if hourly and not offline and not stop.is_set():
                            extra = await asyncio.gather(
                                asyncio.to_thread(desk.calendar.refresh, clock()),
                                *(
                                    asyncio.to_thread(hourly.refresh, s, clock())
                                    for s in HOURLY_SYMBOLS
                                ),
                                return_exceptions=True,
                            )
                            errors.extend(
                                name
                                for name, result in zip(
                                    ("财报日历", *HOURLY_SYMBOLS), extra, strict=True
                                )
                                if isinstance(result, Exception)
                            )
                        desk.problem = (
                            "未完成更新：" + "、".join(errors) if errors else None
                        )
                    except Exception as exc:
                        if desk.members is None:
                            log.exception("Goal 01 local evaluation failed")
                        else:
                            log.warning(
                                "Close evaluation failed (%s)", type(exc).__name__
                            )
                        desk.problem = "本轮条件检查未完成，保留已保存的提醒。请重试。"
                    finally:
                        desk.updating = False
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=interval)
                    except TimeoutError:
                        pass

            # Offline dual workspaces still evaluate the host's local archive.
            # Nothing in that branch is allowed to refresh external providers.
            worker = (
                None
                if offline and desk.members is None
                else asyncio.create_task(cycle())
            )
            try:
                yield
            finally:
                stop.set()
                wake.set()
                if worker:
                    await worker
                del active.state.g1_wake
                del active.state.g1
        finally:
            if hourly:
                hourly.close()
            market.close()

    router = APIRouter(prefix="/api/v2/research/g1", lifespan=lifespan)

    @router.post(
        "/check", response_model=out.MarketCheck, response_model_exclude_unset=True
    )
    async def check(owner: str = Depends(principal)):
        if offline:
            raise HTTPException(409, "离线模式不发起网络检查")
        wake = app.state.g1_wake
        if app.state.g1.updating or wake.is_set():
            return {"accepted": False, "reason": "正在检查，稍后刷新"}
        wake.set()
        return {"accepted": True}

    @router.post(
        "/agenda", response_model=out.AgendaReceipt, response_model_exclude_unset=True
    )
    def agenda(command: AgendaAction, owner: str = Depends(principal)):
        return app.state.g1.agenda.submit(owner, command, now=clock())

    @router.post(
        "/plan", response_model=out.PricePlan, response_model_exclude_unset=True
    )
    def plan(command: PlanAction, owner: str = Depends(principal)):
        if isinstance(command, CreatePlan) and command.instrument not in SYMBOLS:
            raise HTTPException(422, "该标的尚未接入行情，不能创建条件提醒")
        g1 = app.state.g1
        now = clock()
        return g1.plans.submit(owner, command, g1.quotes(now), now=now)

    @router.post(
        "/portfolio",
        response_model=out.PortfolioUpdateReceipt,
        response_model_exclude_unset=True,
    )
    def portfolio(command: PortfolioUpdate, owner: str = Depends(principal)):
        try:
            return app.state.g1.book.submit(owner, command)
        except ValueError as exc:
            raise HTTPException(422, str(exc)[:160]) from exc

    @router.get(
        "/bars/{symbol}/{period}",
        response_model=out.Bars,
        response_model_exclude_unset=True,
    )
    def history(
        symbol: str,
        period: Literal["1d", "1w", "1mo", "1h"],
        owner: str = Depends(principal),
    ):
        if symbol not in SYMBOLS:
            raise HTTPException(404, "未配置该行情")
        if period == "1h":
            hourly = app.state.g1.hourly
            if symbol not in HOURLY_SYMBOLS or hourly is None:
                raise HTTPException(422, "该交易工具未覆盖小时线")
            return hourly.snapshot(clock())[symbol]
        row = app.state.g1.quotes(clock())[symbol]
        periods = row.pop("periods")
        indicators = row.pop("indicators")
        return {
            **row,
            "period": period,
            "bars": periods[period],
            "indicators": indicators[period],
        }

    app.include_router(router)
    app.include_router(study_router)
    from .routes_goal02 import enable_intelligence

    enable_intelligence(app, root, interval, public_sources and not offline)
    from .routes_goal04 import router as decisions_router
    from .routes_goal04b import router as executions_router
    from .routes_strategy_lesson import router as lesson_router

    app.include_router(lesson_router)
    app.include_router(decisions_router)
    app.include_router(executions_router)

    if getattr(app.state, "dual_root", None) is not None:
        return

    @app.get("/goal01/research", include_in_schema=False)
    def historical_research():
        markup = (DOCS / "CAGENTOS_2_RESEARCH_VIEWS.html").read_text(encoding="utf-8")
        prefix = "../src/cagent_os/interfaces/http/static/"
        markup = (
            markup.replace(prefix + "paper/", "/workbench/paper/")
            .replace(prefix + "workbench/", "/workbench/assets/")
            .replace("CAGENT_RESEARCH_PRD.md", "/goal01/prd")
            .replace("CAGENTOS_2_V03_FEASIBILITY.html", "/goal01/map")
        )
        return HTMLResponse(
            markup,
            headers={
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-src "
                + ("'none'" if offline else "https://www.tradingview-widget.com")
                + "; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            },
        )

    @app.get("/goal01/prd", include_in_schema=False)
    def prd():
        return PlainTextResponse(
            (DOCS / "CAGENT_RESEARCH_PRD.md").read_text(encoding="utf-8")
        )

    @app.get("/goal01/map", include_in_schema=False)
    def roadmap():
        return PlainTextResponse(
            (DOCS / "CAGENTOS_2_PRODUCT_MAP.md").read_text(encoding="utf-8")
        )
