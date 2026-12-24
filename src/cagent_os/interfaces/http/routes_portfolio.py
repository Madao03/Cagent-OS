"""Opt-in local lab. No order routing, market feeds or link fetching."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.portfolio import Portfolio, PortfolioAction

from . import research_responses as out


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.portfolio = Portfolio(app.state.research_store)
    try:
        yield
    finally:
        del app.state.portfolio


router = APIRouter(
    prefix="/api/v2/research/portfolio", tags=["portfolio"], lifespan=lifespan
)


@router.get("", response_model=out.Portfolio, response_model_exclude_unset=True)
def read(request: Request, owner: str = Depends(principal)):
    return request.app.state.portfolio.read(owner)


@router.post("", response_model=out.PortfolioReceipt, response_model_exclude_unset=True)
def submit(command: PortfolioAction, request: Request, owner: str = Depends(principal)):
    return request.app.state.portfolio.submit(owner, command)
