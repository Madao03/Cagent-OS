"""Independent review groups 2 and 3. Only provider I/O is simulated."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cagent_os.data_layer import DataLayer
from cagent_os.data_layer.adapter import DataSourceHealth, RawData
from cagent_os.data_layer.adapters.edgar_adapter import EdgardAdapter
from cagent_os.data_layer.adapters.fin_skill_adapter import FinSkillAdapter
from cagent_os.data_layer.adapters.yfinance_adapter import YFinanceAdapter
from cagent_os.data_layer.cross_validator import MetricCrossValidator
from cagent_os.plugins.financial.plugin import FinancialPlugin

# This fiscal quarter ends in the prior calendar year.
PERIOD = {
    "fiscal_year": 2026,
    "fiscal_period": "Q1",
    "period_start": "2025-09-01",
    "period_end": "2025-11-30",
}
ROW = dict(ticker="MU", unit="USD", **PERIOD)


def feed(name, value, meta, metric="revenue"):
    return SimpleNamespace(name=name, fetch=AsyncMock(return_value=RawData(name, metric, value, meta)))


@pytest.mark.asyncio
async def test_same_issuer_same_actual_quarter_is_comparable():
    other = {
        "symbol": "mu",
        "unit": "USD",
        "fy": "2026",
        "fp": "Q1",
        "start_date": "2025-09-01",
        "end_date": "2025-11-30",
    }
    result = await MetricCrossValidator(feed("a", 100, ROW), feed("b", 102, other)).verify(
        "MU", "revenue", **PERIOD
    )
    assert result.value == 101 and result.verification_level == "dual_source"
    for obs in result.observations:
        assert ROW.items() <= obs.items()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["ticker", *PERIOD])
async def test_missing_scope_is_not_filled_from_the_request(field):
    incomplete = {k: v for k, v in ROW.items() if k != field}
    result = await MetricCrossValidator(feed("a", 100, incomplete), feed("b", 102, incomplete)).verify(
        "MU", "revenue", **PERIOD
    )
    assert result.value is None and result.verification_level == "needs_evidence"
    assert all(field not in obs for obs in result.observations)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"ticker": "AMD"},
        {"symbol": "AMD"},
        {"fiscal_year": 2025},
        {"fiscal_period": "Q2"},
        {"period_start": "2025-09-02"},
        {"period_end": "2025-11-29"},
    ],
)
async def test_mismatched_subject_or_period_prevents_both_peer_and_request_agreement(overrides):
    wrong = dict(ROW, **overrides)
    for left in (ROW, wrong):
        result = await MetricCrossValidator(feed("a", 100, left), feed("b", 102, wrong)).verify(
            "MU", "revenue", **PERIOD
        )
        assert result.verification_level == "conflict"
        assert result.value is None and len(result.observations) == 2


@pytest.mark.asyncio
async def test_two_anonymous_quotes_cannot_confirm_each_other():
    meta = {"currency": "USD", "market": "us", "price_as_of": "2025-10-10T20:00:00Z"}
    providers = [feed(n, 20, meta, "price") for n in ("a", "b")]
    result = await MetricCrossValidator(*providers).verify("MU", "price")
    assert result.verification_level == "needs_evidence" and result.value is None


def quote_plugin(monkeypatch, yahoo, mcp):
    monkeypatch.setattr(
        "cagent_os.data_layer.adapters.yfinance_adapter.yf.Ticker",
        lambda symbol: SimpleNamespace(info=yahoo),
    )
    reply = SimpleNamespace(content=[SimpleNamespace(text=json.dumps(mcp))])
    remote = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
    plugin = object.__new__(FinancialPlugin)
    plugin._data_layer = DataLayer()
    for adapter in (YFinanceAdapter(), FinSkillAdapter(remote)):
        monkeypatch.setattr(adapter, "health_check", AsyncMock(return_value=DataSourceHealth(True)))
        plugin._data_layer.register_source(adapter)
    return plugin


def test_plugin_uses_returned_issuer_and_dates_not_requested_defaults(monkeypatch):
    yahoo = dict(symbol="MU", forwardPE=20, **PERIOD)
    mcp = {"symbol": "MU", "metrics": dict(pe_forward=20.4, **PERIOD)}
    request = dict(ticker="MU", metric="fwd_pe", **PERIOD)
    plugin = quote_plugin(monkeypatch, yahoo, mcp)
    result = plugin._handle_verified_quote(request)
    assert result["success"] and result["value"] == 20.2
    assert result["verification_level"] == "dual_source" and PERIOD.items() <= result.items()
    for bad in (dict(request, fiscal_year=2025), dict(request, period_start="2025-09-02")):
        assert plugin._handle_verified_quote(bad)["value"] is None
    for fields in ({"ticker": "AMD"}, {"period_end": "2025-11-29"}, {"period_start": None}):
        mcp["metrics"] = dict(pe_forward=20.4, **PERIOD) | fields
        result = quote_plugin(monkeypatch, yahoo, mcp)._handle_verified_quote(request)
        assert not result["success"] and result["needs_evidence"]
        assert result["value"] is None and len(result["observations"]) == 2


@pytest.mark.asyncio
async def test_financial_statement_row_carries_its_own_period():
    response = {"symbol": "MU", "financials": [dict(ROW, revenue=100)]}
    reply = SimpleNamespace(content=[SimpleNamespace(text=json.dumps(response))])
    remote = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
    validator = MetricCrossValidator(FinSkillAdapter(remote), feed("sec", 100, ROW))
    assert (await validator.verify("MU", "revenue", **PERIOD)).value == 100
    assert remote.call_tool.await_args.args[-1]["fiscal_year"] == 2026
    result = await validator.verify("MU", "revenue", fiscal_year=2025)
    assert result.value is None and result.verification_level == "conflict"


@pytest.fixture
def filings(monkeypatch):
    rows = []
    company = {
        "filings": {
            "recent": {
                "accessionNumber": ["original", "amended"],
                "reportDate": ["2025-11-30"] * 2,
            }
        }
    }
    payload = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}
    monkeypatch.setattr(EdgardAdapter, "_ticker_to_cik", lambda *args: "0000000001")
    monkeypatch.setattr(EdgardAdapter, "_throttle", lambda self: None)
    monkeypatch.setattr(EdgardAdapter, "get_submissions", AsyncMock(return_value=company))
    monkeypatch.setattr(
        "cagent_os.data_layer.adapters.edgar_adapter.requests.get",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: payload),
    )
    return rows


def filing(value, **kwargs):
    return {
        "accn": "original",
        "fy": 2026,
        "fp": "Q1",
        "start": "2025-09-01",
        "end": "2025-11-30",
        "form": "10-Q",
        "filed": "2025-12-05",
        "val": value,
    } | kwargs


def test_disagreement_preserves_source_rows_and_blocks_only_conflicting_value(filings):
    filings.extend([filing(120), filing(98)])
    plugin = object.__new__(FinancialPlugin)
    for _ in range(2):
        result = plugin._handle_edgar_facts(
            {"ticker": "MU", "fiscal_year": 2026, "fiscal_period": "Q1"}
        )
        assert not result["success"] and result["needs_evidence"]
        assert result["error"] == "conflict" and "revenue" not in result["metrics"]
        rows = result["conflicts"]["revenue"]
        assert [r["value"] for r in rows] == [98, 120]
        assert all(r["accession"] == "original" and r["unit"] == "USD" for r in rows)
        filings.reverse()


@pytest.mark.asyncio
async def test_same_value_duplicate_and_authoritative_amendment(filings):
    adapter = EdgardAdapter()
    request = {"ticker": "MU", "fiscal_year": 2026, "fiscal_period": "Q1"}
    filings.extend([filing(98), filing(98)])
    assert (await adapter.fetch("revenue", **request)).value == 98
    filings.append(filing(120))
    conflict = await adapter.fetch("revenue", **request)
    assert conflict.value is None and conflict.raw_response["error"] == "conflict"
    filings.append(filing(111, form="10-Q/A", accn="amended", filed="2025-12-09"))
    for _ in range(2):
        corrected = await adapter.fetch("revenue", **request)
        assert corrected.value == 111 and corrected.raw_response["accession"] == "amended"
        assert corrected.raw_response["form"] == "10-Q/A"
        filings.reverse()


@pytest.mark.asyncio
async def test_equal_priority_accession_order_and_stale_filing_cannot_break_tie(filings):
    filings.extend(
        [
            filing(120),
            filing(98, accn="different"),
            filing(42, accn="old", fy=2025, filed="2024-12-07", start="2024-09-01", end="2024-11-30"),
        ]
    )
    out = await EdgardAdapter().fetch("revenue", ticker="MU", fiscal_period="Q1")
    assert out.value is None
    assert {r["value"] for r in out.raw_response["conflicts"]} == {98, 120}


@pytest.mark.asyncio
async def test_explicit_q4_dates_keep_filing_anchor_without_accepting_annual_value(filings):
    annual = filing(100, start="2024-12-01", form="10-K", fp="FY", fy=2025)
    filings.extend([annual, dict(annual, start="2025-09-01", val=28)])
    a = EdgardAdapter()
    args = {
        "ticker": "MU",
        "fiscal_year": 2025,
        "fiscal_period": "Q4",
        "period_start": "2025-09-01",
        "period_end": "2025-11-30",
    }
    assert (await a.fetch("revenue", **args)).value == 28
    filings.pop()
    assert (await a.fetch("revenue", **args)).value is None


@pytest.mark.asyncio
async def test_missing_monetary_units_block_mean():
    rows = {"ticker": "MU", **PERIOD}
    result = await MetricCrossValidator(feed("A", 100, rows), feed("B", 102, rows)).verify(
        "MU", "revenue"
    )
    assert result.value is None and result.verification_level == "needs_evidence"
