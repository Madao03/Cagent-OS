"""Opt-in local lab. No order routing, market feeds or link fetching."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.portfolio import Portfolio, PortfolioAction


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


@router.get("")
def read(request: Request, owner: str = Depends(principal)):
    return request.app.state.portfolio.read(owner)


@router.post("")
def submit(command: PortfolioAction, request: Request, owner: str = Depends(principal)):
    return request.app.state.portfolio.submit(owner, command)
