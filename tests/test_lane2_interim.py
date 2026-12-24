"""Reported six-month figures and exact net subtotals in existing offline filings."""

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cagent_os.data_layer.adapters import edgar_adapter
from cagent_os.data_layer.lane2.classifier import EarningsReleaseFinder
from cagent_os.data_layer.lane2.extractor import EarningsReleaseExtractor
from cagent_os.data_layer.lane2.materializer import EdgarReleaseStore
from cagent_os.plugins.financial.plugin import FinancialPlugin
from cagent_os.provenance.fact_registry import FactRegistry

FIXTURES = Path(__file__).resolve().parent / "fixtures/edgar"


def test_six_month_note_column_and_signed_comparatives():
    data = EarningsReleaseExtractor().extract((FIXTURES / "xpev_6k_2025q2_earnings.html").read_bytes())
    for year, revenue, operating, net in [
        (2025, 34_085_033, -1_976_096, -1_141_800),
        (2024, 14_659_503, -3_255_029, -2_652_571),
    ]:
        row = data.get_record("half_year", f"{year}-01-01", f"{year}-06-30")
        assert row["currency"] == "CNY" and row["extraction_method"] == "table"
        assert row["revenue"] == revenue * 1000
        assert row["operating_income"] == operating * 1000
        assert row["net_income"] == net * 1000
        assert data.get_record("quarter", f"{year}-04-01", f"{year}-06-30") is None


def test_net_loss_profit_uses_statement_row_not_non_gaap_highlights():
    data = EarningsReleaseExtractor().extract(
        (FIXTURES / "xpev_6k_fy2025q4_earnings.html").read_bytes()
    )
    for start, end, net in [
        ("2024-10-01", "2024-12-31", -1_329_973),
        ("2025-07-01", "2025-09-30", -380_868),
        ("2025-10-01", "2025-12-31", 383_208),
    ]:
        assert data.get_record("quarter", start, end)["net_income"] == net * 1000


def test_interim_survives_release_plugin_cache_and_fact_registry(tmp_path, monkeypatch):
    fixture = FIXTURES / "xpev_6k_2025q2_earnings.html"
    meta = json.loads(fixture.with_suffix(".meta.json").read_text(encoding="utf-8"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(edgar_adapter.EdgardAdapter, "has_sec_cik", lambda *args: True)
    monkeypatch.setattr(
        edgar_adapter, "get_issuer_accounting_standard", AsyncMock(return_value="US_GAAP")
    )
    finder = AsyncMock(return_value=dict(meta, found=True, conf=1.0))
    monkeypatch.setattr(EarningsReleaseFinder, "find", finder)
    response = SimpleNamespace(status_code=200, content=fixture.read_bytes())
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: response)
    plugin = object.__new__(FinancialPlugin)
    request = {"ticker": "XPEV", "quarter_end": "2025-06-30"}
    cache = EdgarReleaseStore()
    cache.put("XPEV", "2025-06-30", {"records": []})
    with sqlite3.connect("data/edgar_release.db") as conn:
        conn.execute("UPDATE edgar_release_cache SET schema_version=5")
    assert not cache.has("XPEV", "2025-06-30") and cache.count() == 0
    assert not cache.list_ticker("XPEV")
    for cached in (False, True):
        result = plugin._handle_edgar_release(request)
        assert result["success"] and result.get("cached", False) is cached
        facts = FactRegistry().register_tool_result("financial.edgar.release", result, request)
        (revenue,) = [f for f in facts if f.caliber == "revenue" and f.period_end == "2025-06-30"]
        assert revenue.value == 34_085_033_000
        assert revenue.period_type == "half_year" and revenue.period_start == "2025-01-01"
        assert revenue.accession == meta["accession"] and revenue.ticker == "XPEV"
    finder.assert_awaited_once()
