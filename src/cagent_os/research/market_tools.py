"""Bounded read-only agent capability. The host supplies the owner, DB and coverage."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import AwareDatetime, ValidationError, field_validator

from cagent_os.plugins.contracts import ToolRequest, ToolResult, ToolTrustLevel
from cagent_os.plugins.executor import ToolDispatcher
from cagent_os.plugins.manifests import ToolSpec
from cagent_os.plugins.policy import ToolGuard
from cagent_os.plugins.registry import ToolRegistry

from .contracts import Record
from .market_demo import DEMO_AS_OF, DEMO_BEFORE, DEMO_GAP, expected_ends
from .market_indicators import compute_snapshot
from .market_store import MarketStore, utc

CAPABILITY = "research_market_snapshot"
WINDOWS = {"latest": DEMO_AS_OF, "before": DEMO_BEFORE, "short": DEMO_GAP}
# Explicit demo mappings. The synthetic weekly series never substitutes for
# an individual's plan, a live quote, a perpetual or another exchange.
COVERAGE = {
    "NASDAQ:MU": ("NASDAQ:MU", "1d"),
    "BTC/USD:spot": ("COINBASE:BTCUSD", "1w"),
}


class SnapshotQuery(Record):
    symbol: Literal["NASDAQ:MU", "COINBASE:BTCUSD"]
    timeframe: Literal["1d", "1w"]
    as_of: AwareDatetime

    @field_validator("as_of", mode="before")
    @classmethod
    def iso_time(cls, value):
        if not isinstance(value, datetime) and not (
            isinstance(value, str)
            and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})",
                value,
            )
        ):
            raise ValueError("请提供带时区的 ISO 日期时间")
        return value

    @field_validator("as_of")
    @classmethod
    def within_sample(cls, value):
        value = utc(value)
        if value > DEMO_AS_OF:
            raise ValueError("超过固定样本截止时间")
        return value


@dataclass(frozen=True)
class MarketReader:
    store: MarketStore
    owner: str
    watched: Callable[[], set[str]]

    def dispatcher(self) -> ToolDispatcher:
        """One registry per trusted session. Never register demo data on the global agent."""
        registry = ToolRegistry()
        registry.register(
            capability_id=CAPABILITY,
            handler=self.read,
            manifest=ToolSpec(
                capability_id=CAPABILITY,
                trust_level=ToolTrustLevel.FILESYSTEM,
                description=(
                    "只读模拟行情。查询本人自选内 NASDAQ:MU 日线 (1d) 或 COINBASE:BTCUSD 周线 (1w)。"
                    "返回有版本的已收盘价格、量、SMA20、EMA20、RSI14、MACD 和筛选状态。"
                    "as_of 须带时区，最晚 "
                    + DEMO_AS_OF.isoformat()
                    + "。缺口不可推断，不得当作实盘或交易建议。"
                ),
                parameters=SnapshotQuery.model_json_schema(),
            ),
        )
        return ToolDispatcher(registry=registry, policy=ToolGuard({CAPABILITY}))

    def read(self, request: ToolRequest) -> ToolResult:
        if not self.owner or request.context.get("user_id") != self.owner:
            return ToolResult("error", error_code="market_scope")
        try:
            query = SnapshotQuery.model_validate(request.arguments)
        except (ValidationError, OverflowError):
            return ToolResult("error", error_code="market_query")
        ticker, tf, cutoff = query.symbol, query.timeframe, query.as_of
        if (ticker, tf) not in {COVERAGE.get(i) for i in self.watched()}:
            return ToolResult("error", error_code="market_scope")
        try:
            bars = self.store.history(ticker, tf, cutoff)
            result = compute_snapshot(
                ticker, tf, cutoff, bars, expected_ends(ticker, tf, cutoff)
            )
        except (ValueError, sqlite3.Error, OverflowError):
            return ToolResult("error", error_code="market_unavailable")
        result["synthetic"] = True
        result["tool"] = CAPABILITY
        # Bounded explanation of the comparison. Never attach provisional or
        # incomplete windows to an invalid result as if these were valid prices.
        closed = [bar for bar in bars if bar.closed and bar.ends_at <= cutoff]
        result["window"] = (
            [
                {
                    "end": bar.ends_at.astimezone(UTC).isoformat(),
                    "close": bar.close,
                    "revision": bar.revision,
                    "available_at": bar.available_at.astimezone(UTC).isoformat(),
                }
                for bar in closed[-20:]
            ]
            if result["status"] != "gap"
            else []
        )
        return ToolResult("ok", result)
