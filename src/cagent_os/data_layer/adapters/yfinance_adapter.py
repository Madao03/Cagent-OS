"""Yahoo Finance adapter — tier 1 free data source.

Uses the `yfinance` library (sync, wrapped in asyncio.to_thread).
Includes a circuit breaker: after 3 consecutive failures, yfinance
is marked unhealthy for 5 minutes, during which fetch() returns
immediately with an error (no network call) to avoid burning time
on a rate-limited source.

Explicit US daily requests can use akshare instead of live ticker.info.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date
from typing import Any

import yfinance as yf

from cagent_os.data_layer.adapter import DataSourceAdapter, DataSourceHealth, RawData

logger = logging.getLogger(__name__)

# -- Metric → Ticker.info key mapping ---------------------------------

_INFO_KEY_MAP: dict[str, str] = {
    "fwd_pe": "forwardPE",
    "ttm_pe": "trailingPE",
    "price": "currentPrice",
    "previous_close": "previousClose",
    "open": "open",
    "day_high": "dayHigh",
    "day_low": "dayLow",
    "market_cap": "marketCap",
    "beta": "beta",
    "pb": "priceToBook",
    "ps": "priceToSalesTrailing12Months",
    "eps_ttm": "trailingEps",
    "eps_forward": "forwardEps",
    "dividend_yield": "dividendYield",
    "roe": "returnOnEquity",
    "roa": "returnOnAssets",
    "peg": "pegRatio",
    "short_ratio": "shortRatio",
    "52w_high": "fiftyTwoWeekHigh",
    "52w_low": "fiftyTwoWeekLow",
    "50d_avg": "fiftyDayAverage",
    "200d_avg": "twoHundredDayAverage",
    "volume": "volume",
    "avg_volume": "averageVolume",
    "sector": "sector",
    "industry": "industry",
    "description": "longBusinessSummary",
    "employees": "fullTimeEmployees",
    "country": "country",
    "website": "website",
    "currency": "currency",
}

# A daily close is not a live quote. Only substitute like-for-like fields.
_DAILY_FIELDS = {"previous_close": "close", "open": "open", "day_high": "high", "day_low": "low"}


class YFinanceAdapter(DataSourceAdapter):
    name = "yfinance"
    tier = 1

    def __init__(self) -> None:
        # Circuit breaker state
        self._consecutive_failures: int = 0
        self._breaker_open_until: float = 0.0  # monotonic timestamp
        self._CB_THRESHOLD = 3        # failures to trip
        self._CB_COOLDOWN_SEC = 300   # 5 minutes

    def _is_breaker_open(self) -> bool:
        """Check if circuit breaker is currently tripped."""
        if self._breaker_open_until == 0:
            return False
        if time.monotonic() >= self._breaker_open_until:
            # Cooldown expired — allow a probe request
            self._breaker_open_until = 0
            self._consecutive_failures = 0
            logger.info("yfinance circuit breaker: cooldown expired, probing")
            return False
        return True

    def _record_success(self) -> None:
        self._consecutive_failures = 0
        self._breaker_open_until = 0

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._CB_THRESHOLD:
            self._breaker_open_until = time.monotonic() + self._CB_COOLDOWN_SEC
            logger.warning(
                "yfinance circuit breaker TRIPPED: %d consecutive failures, "
                "cooling down for %ds",
                self._consecutive_failures, self._CB_COOLDOWN_SEC,
            )

    async def fetch(self, metric: str, **params: Any) -> RawData:
        ticker = params.get("ticker", "")
        if not ticker:
            return RawData(
                source=self.name, metric=metric, value=None,
                raw_response={"error": "missing ticker parameter"},
            )

        # ticker.info is a live snapshot. A request for an exact trading
        # session must not depend on whether that snapshot is reachable.
        if metric in _DAILY_FIELDS or metric == "price":
            if any(k in params for k in ("session_date", "previous_session_date", "adjust", "interval")):
                bar = await self._try_akshare_fallback(ticker, metric, params)
                return bar or RawData(
                    source=self.name, metric=metric, value=None,
                    raw_response={"error": "no_matching_bar", "needs_evidence": True},
                )

        if self._is_breaker_open():
            return RawData(
                source=self.name, metric=metric, value=None,
                raw_response={"error": "circuit_breaker_open", "needs_evidence": True},
            )

        try:
            data = await asyncio.to_thread(self._fetch_sync, ticker, metric)
            if data.value is None:
                self._record_failure()
            else:
                self._record_success()
            return data
        except Exception as exc:
            logger.warning("yfinance fetch failed: %s/%s — %s", ticker, metric, exc)
            self._record_failure()
            return RawData(
                source=self.name, metric=metric, value=None,
                raw_response={"error": str(exc)},
            )

    async def _try_akshare_fallback(
        self, ticker: str, metric: str, request: dict[str, Any] | None = None,
    ) -> RawData | None:
        """An explicit trading session and price basis are required to substitute a bar."""
        request = request or {}
        field = _DAILY_FIELDS.get(metric)
        if (not field or str(request.get("market", "")).lower() != "us"
                or request.get("interval") not in {"1d", "daily"}
                or request.get("adjust") not in {"", "raw", "none"}):
            return None
        try:
            session = date.fromisoformat(str(request.get("session_date", "")))
            if metric == "previous_close":
                # Calendar supplied by the caller. Do not assume the previous
                # row was the previous trading day when the feed has gaps.
                previous = date.fromisoformat(str(request.get("previous_session_date", "")))
                if previous >= session:
                    return None
                session = previous
        except ValueError:
            return None

        try:
            import akshare as ak
            df = await asyncio.to_thread(ak.stock_us_daily, symbol=ticker, adjust="")
            if df is None or len(df) == 0:
                return None
            rows = df[df["date"].astype(str).str[:10] == session.isoformat()]
            if len(rows) != 1:
                return None
            value = float(rows.iloc[0][field])
            if not math.isfinite(value) or value <= 0:
                return None
            return RawData(
                source="akshare-us", metric=metric, value=value,
                raw_response={
                    "original_source": "akshare_stock_us_daily", "field": field,
                    "interval": "1d", "market": "us", "adjust": "raw",
                    "price_as_of": session.isoformat(), "degraded_from": self.name,
                },
            )
        except Exception as exc:
            logger.debug("akshare US fallback also failed: %s", exc)
            return None

    def _fetch_sync(self, ticker: str, metric: str) -> RawData:
        stock = yf.Ticker(ticker)
        info = stock.info or {}

        if metric in _INFO_KEY_MAP:
            key = _INFO_KEY_MAP[metric]
            value = info.get(key)
            return RawData(
                source=self.name, metric=metric, value=value,
                raw_response={k: info[k] for k in (
                    key, "symbol", "ticker", "shortName", "exchange", "market", "currency",
                    "interval", "adjust", "price_as_of", "unit", "fiscal_year", "fiscalYear",
                    "fiscal_period", "fiscalPeriod", "period_start", "period_end",
                    "start_date", "end_date", "periodStart", "periodEnd", "basis",
                    "accounting_standard", "period_kind", "original_source",
                ) if k in info},
            )

        if metric == "full_quote":
            # Return everything — used for debugging / full analysis
            return RawData(
                source=self.name, metric=metric, value=info,
                raw_response=info,
            )

        # Generic: try info dict directly
        value = info.get(metric)
        return RawData(
            source=self.name, metric=metric, value=value,
            raw_response={"lookup_key": metric, "found": value is not None},
        )

    async def health_check(self) -> DataSourceHealth:
        # If circuit breaker is open, report unhealthy
        if self._is_breaker_open():
            return DataSourceHealth(
                available=False,
                error_message=f"circuit_breaker_open ({self._consecutive_failures} failures)",
            )
        try:
            await asyncio.to_thread(yf.Ticker, "AAPL")
            return DataSourceHealth(available=True)
        except Exception as exc:
            return DataSourceHealth(available=False, error_message=str(exc))
