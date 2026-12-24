"""Metric cross-validator — dual-source variance check for any metric.

Generalized from PE forward validation. Works with any metric supported by
the registered DataSourceAdapters (fwd_pe, ttm_pe, pb, ps, roe, etc.).

Cage has done this manually for 5 months. Automating a known workflow.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime

from cagent_os.data_layer.adapter import DataSourceAdapter, RawData

VARIANCE_THRESHOLD = 0.05
_PRICE_METRICS = frozenset({
    "price", "previous_close", "open", "day_high", "day_low",
    "52w_high", "52w_low", "50d_avg", "200d_avg",
})


_PERIOD_METRICS = frozenset({
    "revenue", "net_income", "operating_income", "gross_profit", "eps", "eps_diluted",
    "eps_basic", "gross_margin", "net_margin", "operating_cash_flow", "capex",
    "fwd_pe", "ttm_pe", "roe", "roa", "eps_ttm", "eps_forward",
})
_PERIOD_KEYS = ("fiscal_year", "fiscal_period", "period_start", "period_end")
_ALIASES = {
    "ticker": ("ticker", "symbol"),
    "fiscal_year": ("fiscal_year", "fiscalYear", "fy"),
    "fiscal_period": ("fiscal_period", "fiscalPeriod", "fp"),
    "period_start": ("period_start", "start_date", "periodStart", "start"),
    "period_end": ("period_end", "end_date", "periodEnd", "end"),
}
_COMPARABLE = ("unit", "currency", "interval", "market", "adjust", "price_as_of",
               "period_kind", "accounting_standard", "basis")


def _observation(adapter: str, raw: RawData) -> dict:
    """Read reported metadata only. Never substitute requested fields for absent data."""
    fields = {"adapter": adapter, "source": raw.source, "metric": raw.metric,
              "value": raw.value, "fetched_at": raw.fetched_at}
    for meta in (raw.raw_response, raw.row_metadata):
        if not isinstance(meta, dict):
            continue
        for key in (*_ALIASES, *_COMPARABLE, "original_source"):
            for alias in _ALIASES.get(key, (key,)):
                value = meta.get(alias)
                if value is None or value == "":
                    continue
                if key in _ALIASES:
                    value = str(value).strip().upper()
                    if key == "fiscal_year" and value.isascii() and value.isdigit() and len(value) == 4:
                        value = int(value)
                if key in fields and fields[key] != value:
                    fields.setdefault("conflicting_fields", {})[key] = [fields[key], value]
                else:
                    fields[key] = value
    return fields


def _period_complete(observation: dict) -> bool:
    year, period = observation.get("fiscal_year"), observation.get("fiscal_period")
    if not isinstance(year, int) or year < 1000 or not period:
        return False
    try:
        start = date.fromisoformat(observation["period_start"])
        end = date.fromisoformat(observation["period_end"])
    except (KeyError, ValueError, TypeError):
        return False
    days = (end - start).days + 1
    if period in {"Q1", "Q2", "Q3", "Q4"}:
        return 70 <= days <= 105
    if period in {"FY", "TTM"}:
        return 330 <= days <= 400
    return False


def _has_price_basis(observation: dict) -> bool:
    """A quote needs an actual observation time, not the retrieval clock."""
    currency, market = observation.get("currency"), observation.get("market")
    if not (isinstance(currency, str) and len(currency) == 3 and currency.isascii()
            and currency.isalpha() and isinstance(market, str) and market.strip()):
        return False
    stamp = observation.get("price_as_of")
    if not isinstance(stamp, str):
        return False
    try:
        if observation["metric"] != "price" and len(stamp) == 10:
            date.fromisoformat(stamp)  # completed daily bar, date in trading market
            return True
        return datetime.fromisoformat(stamp).utcoffset() is not None
    except ValueError:
        return False


@dataclass
class VerifiedMetric:
    value: float | None
    confidence: float
    sources: list[str] = field(default_factory=list)
    excluded_sources: list[str] = field(default_factory=list)
    verification_level: str = "single_source"
    warnings: list[str] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)


class MetricCrossValidator:

    def __init__(self, *sources: DataSourceAdapter, threshold: float = VARIANCE_THRESHOLD) -> None:
        self._sources = sources
        self._threshold = threshold

    async def verify(
        self, ticker: str, metric: str, *, fiscal_year: int | None = None,
        fiscal_period: str | None = None, period_start: str | None = None, period_end: str | None = None,
    ) -> VerifiedMetric:
        requested = dict(zip(_PERIOD_KEYS, (fiscal_year, fiscal_period, period_start, period_end)))
        requested = {k: v for k, v in requested.items() if v is not None}
        ticker = ticker.strip().upper()
        observations = []
        errors: dict[str, str] = {}
        for src in self._sources:
            try:
                raw = await src.fetch(metric, ticker=ticker, **requested)
                if raw.metric != metric or not raw.source:
                    errors[src.name] = "metric or source mismatch"
                    continue
                value = raw.value
                if type(value) not in (int, float) or not math.isfinite(value):
                    errors[src.name] = "missing or invalid numeric value"
                    continue
                observations.append(_observation(src.name, raw))
            except Exception as exc:
                errors[src.name] = str(exc)

        observations.sort(key=lambda o: (o["source"], o["adapter"]))
        results: dict[str, float] = {}
        for obs in observations:
            upstream = str(obs.get("original_source") or obs["source"])
            results.setdefault(upstream, obs["value"])
        # A fallback and a direct query may share the very same provider.
        # Do not count it twice, or silently choose between two revisions.
        inconsistent = any(
            o["value"] != results[str(o.get("original_source") or o["source"])]
            for o in observations
        )
        needs_period = bool(requested) or metric in _PERIOD_METRICS or any(
            key in obs for obs in observations for key in _PERIOD_KEYS
        )
        conflict = any(
            obs.get("conflicting_fields")
            or ("ticker" in obs and obs["ticker"] != ticker)
            or any(key in obs and str(obs[key]) != str(value).strip().upper()
                   for key, value in requested.items())
            for obs in observations
        )
        conflict |= any(len({obs[k] for obs in observations if k in obs}) > 1 for k in _PERIOD_KEYS)
        inconsistent |= any(
            len({str(o.get(k, "")) for o in observations}) > 1 for k in _COMPARABLE
        )
        if conflict:
            result = VerifiedMetric(None, 0.0, verification_level="conflict",
                                    warnings=["Reported subject or period conflicts with request or peer."])
        elif any(not obs.get("ticker") for obs in observations):
            result = VerifiedMetric(None, 0.0, verification_level="needs_evidence",
                                    warnings=["Every provider must report the actual ticker or symbol."])
        elif needs_period and not all(map(_period_complete, observations)):
            result = VerifiedMetric(None, 0.0, verification_level="needs_evidence",
                                    warnings=["Fiscal year, period and exact coverage dates required."])
        elif metric in {"revenue","gross_profit","net_income","operating_income","operating_cash_flow",
                         "capex","eps","eps_diluted","eps_basic","eps_ttm","eps_forward"} and any(
            not str(obs.get("unit", "")).strip() for obs in observations
        ):
            result = VerifiedMetric(None, 0.0, verification_level="needs_evidence",
                                    warnings=["Financial amounts require an explicit unit."])
        elif metric in _PRICE_METRICS and len(results) > 1 and not all(map(_has_price_basis, observations)):
            result = VerifiedMetric(
                None, 0.0, verification_level="needs_evidence",
                warnings=["Price comparison requires currency, market and price_as_of for every source."],
            )
        elif inconsistent:
            result = VerifiedMetric(None, 0.0, verification_level="conflict",
                                    warnings=["Inconsistent observations or bases. Review required."])
        else:
            result = self._evaluate(results, errors)
        result.observations = observations
        return result

    def _evaluate(self, results: dict[str, float], errors: dict[str, str]) -> VerifiedMetric:
        names = sorted(results)
        warnings = [f"{name}: {errors[name]}" for name in sorted(errors)]
        if not names:
            return VerifiedMetric(None, 0.0, verification_level="failed", warnings=warnings)
        if len(names) == 1:
            return VerifiedMetric(results[names[0]], 0.5, sources=names, warnings=warnings)
        values = [results[name] for name in names]
        spread = max(values) - min(values)
        if spread > self._threshold * min(abs(v) for v in values):
            warnings.append(f"Sources disagree beyond {self._threshold:.0%}. Review required.")
            return VerifiedMetric(None, 0.0, verification_level="conflict",
                                  warnings=warnings,
                                  observations=[{"source": k, "value": results[k]} for k in names])
        # Round only for display. Rounding here changes threshold decisions.
        return VerifiedMetric(math.fsum(values) / len(values), 0.85, sources=names,
                              verification_level="dual_source", warnings=warnings)
