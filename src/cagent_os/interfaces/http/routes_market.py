"""Opt-in local replay only. No HTTP endpoint accepts bars, owners or filesystem paths."""

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from cagent_os.interfaces.http.auth_context import require_principal_id
from cagent_os.plugins.contracts import ToolRequest
from cagent_os.research.market_replay import replay_signals
from cagent_os.research.market_tools import (
    CAPABILITY,
    COVERAGE,
    WINDOWS,
    MarketReader,
    SnapshotQuery,
)

router = APIRouter(prefix="/api/v2/research/market", tags=["market"])


def scoped_reader(request: Request, response: Response) -> MarketReader:
    response.headers["Cache-Control"] = "private, no-store"
    owner = require_principal_id(request)
    state = request.app.state
    return MarketReader(
        state.market, owner, lambda: state.desk.watched_instruments(owner)
    )


def snapshot(reader: MarketReader, query: SnapshotQuery) -> dict:
    result = reader.dispatcher().execute(
        ToolRequest(
            CAPABILITY, query.model_dump(mode="json"), {"user_id": reader.owner}
        )
    )
    if result.status == "ok":
        return result.content
    if result.error_code == "market_scope":
        raise HTTPException(404, "自选范围内没有该标的与周期的行情样本")
    raise HTTPException(503, "行情样本暂不可用，请重试")


class ScreenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window: Literal["latest", "before", "short"] = "latest"


@router.get("/snapshot")
def read_snapshot(
    query: Annotated[SnapshotQuery, Query()],
    reader: Annotated[MarketReader, Depends(scoped_reader)],
):
    return snapshot(reader, query)


@router.get("/screen")
def screen(
    query: Annotated[ScreenQuery, Query()],
    reader: Annotated[MarketReader, Depends(scoped_reader)],
):
    """The sample cutoff applies to the bars, not historical watchlist membership."""
    watched = reader.watched()
    cutoff = WINDOWS[query.window]
    rows = []
    for instrument, (symbol, timeframe) in COVERAGE.items():
        if instrument in watched:
            args = SnapshotQuery(symbol=symbol, timeframe=timeframe, as_of=cutoff)
            rows.append({"instrument": instrument, "snapshot": snapshot(reader, args)})
    return {
        "synthetic": True,
        "window": query.window,
        "as_of": cutoff.isoformat(),
        "rows": rows,
        "uncovered": sorted(watched - COVERAGE.keys()),
    }


@router.get("/replay")
def read_replay(
    query: Annotated[SnapshotQuery, Query()],
    reader: Annotated[MarketReader, Depends(scoped_reader)],
):
    # The same scope and sample boundary apply to point reads and history.
    snapshot(reader, query)
    try:
        return replay_signals(reader.store, query.symbol, query.timeframe, query.as_of)
    except (sqlite3.Error, ValueError, OverflowError):
        raise HTTPException(503, "行情回放暂不可用") from None
