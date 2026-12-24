"""Offline contract regressions. All issuers, sessions, quotes and filings are synthetic."""

import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pandas as pd
import pytest

from cagent_os.data_layer.adapter import RawData
from cagent_os.data_layer.adapters.edgar_adapter import EdgardAdapter
from cagent_os.data_layer.adapters.yfinance_adapter import YFinanceAdapter
from cagent_os.data_layer.cross_validator import MetricCrossValidator
from cagent_os.plugins.financial.plugin import FinancialPlugin
from cagent_os.provenance.derived_chain import (
    extract_derivations_block,
    register_derived_facts,
    verify_derivations,
)
from cagent_os.provenance.fact_registry import FactRegistry


@pytest.fixture
def edgar(monkeypatch):
    # Issuer FY2026 Q3 ends in calendar 2025. Only one of the three
    # durations sharing this filing belongs to the requested single quarter.
    points = [
        ("fy", 2025, "FY", "2024-02-01", "2025-01-31", 100),
        ("q", 2026, "Q3", "2025-02-01", "2025-10-31", 90),
        ("q", 2026, "Q3", "2024-08-01", "2024-10-31", 19),
        ("q", 2026, "Q3", "2025-08-01", "2025-10-31", 32),
    ]
    rows = [
        {
            "accn": accn,
            "fy": fy,
            "fp": fp,
            "start": start,
            "end": end,
            "val": value,
            "form": "10-K" if fp == "FY" else "10-Q",
        }
        for accn, fy, fp, start, end, value in points
    ]
    payload = {
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": rows}},
                "GrossProfit": {"units": {"USD": [rows[0], rows[1]]}},
                "Assets": {"units": {"USD": [dict(rows[-1], start="", val=500)]}},
            }
        }
    }
    fake = SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(
        "cagent_os.data_layer.adapters.edgar_adapter.requests.get", lambda *args, **kwargs: fake
    )
    monkeypatch.setattr(EdgardAdapter, "_ticker_to_cik", lambda *args: "0000000001")
    monkeypatch.setattr(EdgardAdapter, "get_submissions", AsyncMock(return_value={}))
    monkeypatch.setattr(EdgardAdapter, "_throttle", lambda self: None)
    return EdgardAdapter()


@pytest.mark.asyncio
async def test_edgar_preserves_issuer_calendar_and_selects_exact_coverage(edgar):
    summary = await edgar.get_earnings_summary("TEST", 2026, "Q3")
    metrics = summary["metrics"]
    assert metrics["revenue"]["value"] == 32
    assert metrics["revenue"]["start_date"] == "2025-08-01"
    assert metrics["revenue"]["period_kind"] == "quarter"
    assert metrics["total_assets"]["period_kind"] == "instant"
    assert "gross_profit" in summary["missing_metrics"]
    assert not summary["audited"]
    point = await edgar.fetch("revenue", ticker="TEST", fiscal_year=2026, fiscal_period="Q3")
    assert point.value == 32
    annual = await edgar.get_earnings_summary("TEST")
    assert annual["metrics"]["revenue"]["value"] == 100
    assert not annual["metrics"].get("total_assets")


@pytest.mark.parametrize("fy,fp", [(2025, "Q3"), (2025, "Q4"), (2024, "FY"), (2026, "FY")])
@pytest.mark.asyncio
async def test_edgar_missing_period_does_not_substitute_latest(edgar, fy, fp):
    summary = await edgar.get_earnings_summary("TEST", fy, fp)
    assert summary["metrics"] == {}
    assert summary["needs_evidence"] and summary["error"] == "period_unavailable"
    point = await edgar.fetch("revenue", ticker="TEST", fiscal_year=fy, fiscal_period=fp)
    assert point.value is None and point.raw_response["needs_evidence"]


@pytest.mark.asyncio
async def test_reported_q4_requires_disclosed_three_month_amount(edgar):
    facts = await edgar.get_company_facts("TEST")
    annual = facts.facts["revenue"][0]
    q4 = replace(annual, start_date="2024-11-01", value=29)
    assert not edgar._apply_robustness([annual], 2025, "Q4")
    (selected,) = edgar._apply_robustness([annual, q4], 2025, "Q4")
    assert (selected.value, selected.fiscal_period, selected.period_kind) == (29, "Q4", "quarter")


def test_filing_units_do_not_relabel_convenience_translation(edgar):
    data = {"us-gaap": {"Revenues": {"units": {"USD": [{"val": 100}]}}}}
    assert not edgar._extract_metric(data, "us-gaap", "revenue", currency="CNY")


def test_plugin_preserves_missing_quarter(edgar):
    plugin = object.__new__(FinancialPlugin)
    plugin._toolkit = Mock()
    result = plugin._handle_edgar_facts({"ticker": "TEST", "fiscal_year": 2025, "fiscal_period": "Q4"})
    assert not result["success"] and result["needs_evidence"]
    plugin._toolkit.query_earnings.assert_not_called()


@pytest.mark.asyncio
async def test_backup_must_match_field_and_session(monkeypatch):
    adapter = YFinanceAdapter()
    monkeypatch.setattr(adapter, "_is_breaker_open", lambda: True)
    rows = pd.DataFrame(
        [
            {"date": "2025-01-03", "open": 99, "high": 102, "low": 88, "close": 100},
            {"date": "2025-01-06", "open": 97, "high": 113, "low": 89, "close": 103},
        ]
    )
    feed = Mock(return_value=rows)
    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_us_daily=feed))
    request = {
        "ticker": "TEST",
        "market": "us",
        "interval": "1d",
        "adjust": "raw",
        "session_date": "2025-01-06",
        "previous_session_date": "2025-01-03",
    }
    for field, value in [("open", 97), ("day_high", 113), ("day_low", 89), ("previous_close", 100)]:
        observed = await adapter.fetch(field, **request)
        assert observed.value == value and observed.source == "akshare-us"
        assert observed.raw_response["adjust"] == "raw"
    feed.assert_called_with(symbol="TEST", adjust="")
    assert (await adapter.fetch("price", **request)).value is None
    assert (await adapter.fetch("previous_close", ticker="TEST")).value is None
    for override in (
        {"market": "hk"},
        {"interval": "1w"},
        {"adjust": "qfq"},
        {"session_date": "2025-01-04"},
    ):
        assert (await adapter.fetch("open", **{**request, **override})).value is None


def _provider(name, value, source=None, metric="roe", **meta):
    meta.setdefault("ticker", "TEST")
    if metric == "roe":
        meta = {
            "fiscal_year": 2025, "fiscal_period": "Q1",
            "period_start": "2025-01-01", "period_end": "2025-03-31", **meta,
        }
    return SimpleNamespace(
        name=name,
        fetch=AsyncMock(return_value=RawData(source or name, metric, value, meta)),
    )


@pytest.mark.asyncio
async def test_conflict_is_order_invariant_and_keeps_observations():
    sources = [_provider("A", 10), _provider("B", 20)]
    a = await MetricCrossValidator(*sources).verify("TEST", "roe")
    b = await MetricCrossValidator(*reversed(sources)).verify("TEST", "roe")
    assert a == b and a.value is None and a.verification_level == "conflict"
    assert not set(a.sources) & set(a.excluded_sources)
    assert [(o["source"], o["value"]) for o in a.observations] == [("A", 10), ("B", 20)]


@pytest.mark.asyncio
async def test_actual_provider_dedup_and_unrounded_calculation():
    first = _provider("A", 0.5897, "feed")
    same = _provider("B", 0.5897, "feed")
    one = await MetricCrossValidator(first, same).verify("TEST", "roe")
    assert one.sources == ["feed"] and one.verification_level == "single_source"
    same_feed = await MetricCrossValidator(
        first, _provider("B", 0.5897, original_source="feed")
    ).verify("TEST", "roe")
    assert same_feed.sources == ["feed"]
    conflict = await MetricCrossValidator(first, _provider("B", 0.5898, "feed")).verify("TEST", "roe")
    assert conflict.value is None
    two = await MetricCrossValidator(first, _provider("B", 0.5899)).verify("TEST", "roe")
    assert two.value == pytest.approx(0.5898) and two.value < 0.59
    unit_conflict = await MetricCrossValidator(first, _provider("B", 0.5899, unit="%")).verify(
        "TEST", "roe"
    )
    assert unit_conflict.value is None


@pytest.mark.asyncio
async def test_price_comparison_requires_actual_currency_market_and_quote_time():
    basis = {"currency": "USD", "market": "us", "price_as_of": "2025-01-06T21:00:00Z"}

    async def compare(*observations):
        providers = [
            _provider(name, 97, metric="price", **meta) for name, meta in zip(("A", "B"), observations)
        ]
        return await MetricCrossValidator(*providers).verify("TEST", "price")

    single = await compare({})
    assert single.verification_level == "single_source" and single.observations[0]["value"] == 97
    for missing in (
        {},
        {**basis, "currency": None},
        {**basis, "market": ""},
        {**basis, "price_as_of": None},
        {**basis, "price_as_of": "2025-01-06"},
    ):
        incomplete = await compare(missing, missing)
        assert incomplete.value is None and incomplete.verification_level == "needs_evidence"
        assert len(incomplete.observations) == 2
    assert (await compare(basis, {})).value is None
    assert (await compare(basis, dict(basis, currency="EUR"))).verification_level == "conflict"
    assert (await compare(basis, basis)).verification_level == "dual_source"


def _derive(registry, expression):
    _, parsed = extract_derivations_block("[derivations]\n" + expression + "\n[/derivations]")
    return verify_derivations(parsed, registry)


@pytest.mark.asyncio
async def test_fiscal_labels_and_ordered_durable_lineage(edgar):
    summary = await edgar.get_earnings_summary("TEST", 2026, "Q3")
    annual = await edgar.get_earnings_summary("TEST", 2025, "FY")
    runs = []
    for turn, sources in enumerate(((annual, summary), (summary, annual))):
        reg = FactRegistry(turn=turn)
        for report in sources:
            reg.register_tool_result("financial.edgar.facts", report)
        result = _derive(reg, "revenue@2026Q3 / revenue@FY2025 = 0.32")
        assert result.verified_count == 1
        derived, percent = register_derived_facts(result, reg)
        assert derived.formula == "p0 / p1" and derived.ticker == "TEST"
        assert percent.unit == "%" and percent.formula == "(p0 / p1) * 100"
        assert len(derived.parent_ids) == 2
        assert [p.value for p in result.verified[0].parent_facts] == [32, 100]
        runs.append((derived.stable_id, derived.parent_ids))
    assert runs[0] == runs[1]


@pytest.mark.parametrize("tickers", [("AAA", "BBB"), ("BBB", "AAA")])
def test_same_period_multi_issuer_reference_is_ambiguous(tickers):
    reg = FactRegistry()
    for ticker in tickers:
        report = {"ticker": ticker, "period_end": "2025-03-31", "period_type": "quarter", "revenue": 25}
        reg.register_tool_result("financial.edgar.facts", report)
    assert {f.ticker for f in reg.facts} == {"AAA", "BBB"}
    assert len({f.stable_id for f in reg.facts}) == 2
    assert reg.find_by_value(25) is None
    assert "Ambiguous" in _derive(reg, "revenue@2025Q1 * 2 = 50").errors[0]
    assert _derive(reg, "f:0:1 * 2 = 50").verified_count == 1


def test_batch_quote_does_not_attribute_all_facts_to_all_symbols():
    reg = FactRegistry()
    reg.note_tool_target("M")
    reg.note_tool_target("MU")
    reg.register_tool_result(
        "financial.quote.query", {"records": [{"symbol": "MU", "price": 101}]}, {"symbols": ["M", "MU"]}
    )
    assert reg.facts[0].ticker == "MU"
    assert set(reg.all_tools_failed) == {"M"}
