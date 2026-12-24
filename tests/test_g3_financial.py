"""Offline period, statement and exact-public-edition checks."""

from dataclasses import replace
from hashlib import sha256

import pytest

from cagent_os.research import g3_financial as financial
from cagent_os.research.public_feed import _plaintext

MU, NVDA = "NASDAQ:MU", "NASDAQ:NVDA"


def test_eight_distinct_quarters_and_sources():
    result = financial.snapshot([])
    assert set(result) == {MU, NVDA}
    assert financial.status([]) == {MU: "", NVDA: ""}
    assert [r["version"] for r in result[MU]] == [
        "mu-fy27-q1-v1",
        "mu-fy26-q4-v1",
        "mu-fy25-q2-v1",
        "mu-fy25-q1-v1",
    ]
    assert [r["version"] for r in result[NVDA]] == [
        "nvda-fy27-q3-v1",
        "nvda-fy27-q2-v1",
        "nvda-fy25-q4-v1",
        "nvda-fy25-q3-v1",
    ]
    for symbol, reports in result.items():
        ends = [r["end"] for r in reports]
        assert ends == sorted(set(ends), reverse=True)
        for r in reports:
            assert r["symbol"] == symbol and r["origin"] == "archive"
            assert r["doc_id"] is None and r["end"] < r["published"]
            assert r["basis"] == "US GAAP" and r["unit"] == "USD millions"
            assert r["source_url"] == r["sources"][0]["url"]
            assert len({s["url"] for s in r["sources"]}) == 2
            assert all(
                s["url"].startswith("https://www.sec.gov/Archives/edgar/data/")
                for s in r["sources"]
            )
            assert sum(v for _, v in r["segments"]) == r["sales"]
            assert r["sales"] - r["cost"] == r["gross"]
            assert r["gross"] - r["opex"] == r["op"]
            assert r["op"] + r["other"] == r["pre"]
            assert r["pre"] - r["tax"] + r["equity"] == r["net"]
    assert [dict(r["segments"])["其他"] for r in result[MU]] == [4, 6, 4, 4]
    assert [r["eps"] for r in result[MU]] == [41.19, 32.87, 1.41, 1.67]
    assert [r["eps"] for r in result[NVDA]] == [2.70, 2.46, 0.89, 0.78]
    assert result[MU][1]["pre"] == 44238 and result[MU][1]["equity"] == 46
    result[MU][0]["segments"].clear()
    result[NVDA][0]["sources"].clear()
    fresh = financial.snapshot([])
    assert fresh[MU][0]["segments"] and fresh[NVDA][0]["sources"]


def test_non_gaap_is_the_same_quarters_release_without_recasting_prior_periods():
    result = financial.snapshot([])
    for reports in result.values():
        for r in reports:
            adj = r["non_gaap"]
            assert adj["source_url"] == r["source_url"]
            assert adj["gross"] - adj["opex"] == adj["op"]
            assert round(100 * adj["gross"] / r["sales"], 1) == adj["gross_margin_pct"]
            assert adj["net"] != r["net"] and adj["notes"]
    mu, nvda = [result[s][0]["non_gaap"] for s in (MU, NVDA)]
    assert (mu["op"], mu["net"], mu["eps"]) == (53177, 45895, 39.93)
    assert (nvda["op"], nvda["net"], nvda["eps"]) == (77883, 64870, 2.68)
    # FY27 Q1 recast FY26 Q4 EPS as 33.34. Keep 33.42 in its own release.
    assert result[MU][1]["non_gaap"]["eps"] == 33.42
    assert "股权激励" in nvda["notes"] and "重列" in mu["notes"]


@pytest.mark.parametrize(
    "symbol,amounts",
    [
        (MU, [8053, 5090, 2963, 1190, 1773, -15, 1758, 177, 2, 1583]),
        (NVDA, [39331, 10608, 28723, 4689, 24034, 1183, 25217, 3126, 0, 22091]),
    ],
)
def test_historical_examples_keep_original_signs(symbol, amounts):
    r = financial.snapshot([])[symbol][2]
    assert [
        r[k]
        for k in ["sales", "cost", "gross", "opex", "op", "other", "pre", "tax", "equity", "net"]
    ] == amounts


@pytest.mark.parametrize(
    "corruption",
    [
        {"amounts": (1, 2, 3, 4, 5)},
        {"sales": 63000},
        {"cost": 1},
        {"expenses": (0, 0, 0)},
        {"other": (3, 4, 5)},
        {"equity": 19},
        {"pre": 0},
        {"net": 0},
        {"net": 47211.0},
    ],
)
def test_inconsistent_or_non_integer_amounts_never_render(corruption):
    with pytest.raises(ValueError, match="勾稽"):
        financial._report(replace(financial._ARCHIVE[0], **corruption))


# Synthetic HTML fixtures with the quarterly numbers from EX-99.1. Include
# annual and prior-period cells to exercise the collector's row preservation.
def _document(symbol=MU):
    if symbol == MU:
        address = "723125/000072312526000042/a2027q1ex991-pressrelease.htm"
        published = "2026-12-17"
        issuer = "MICRON TECHNOLOGY, INC."
        title = "CONSOLIDATED STATEMENTS OF OPERATIONS"
        unit = "amounts"
        body = [
            "1st Qtr.|4th Qtr.|1st Qtr.",
            "December 3,<br>2026|September 3,<br>2026|November 27,<br>2025",
            "Revenue|$|63,613|$|54,229|$|13,643",
            "Cost of goods sold|8,448|7,182|5,997",
            "Gross margin|55,165|47,047|7,646",
            "Research and development|1,855|1,913|1,171",
            "Selling, general, and administrative|544|859|337",
            "Other operating (income) expense, net|3|524|2",
            "Operating income|52,763|43,751|6,136",
            "Interest income|1,064|575|139",
            "Interest expense|—|—|(74)",
            "Other non-operating income (expense), net|1,422|(42)|(132)",
            "55,249|44,284|6,069",
            "Income tax (provision) benefit|(8,038)|(6,583)|(829)",
            "Net income|$|47,211|$|37,701|$|5,240",
            "Earnings per share",
            "Basic|$|41.64|$|33.36|$|4.66",
            "Diluted|41.19|32.87|$|4.60",
        ]
    else:
        address = "1045810/000104581026000088/q3fy27pr.htm"
        published = "2026-11-17"
        issuer = "NVIDIA CORPORATION"
        title = "CONDENSED CONSOLIDATED STATEMENTS OF INCOME"
        unit = "data"
        body = [
            "Three Months Ended|Nine Months Ended",
            "October 25,|October 26,|October 25,|October 26,",
            "2026|2025|2026|2025",
            "Revenue|$|115,844|$|57,006|$|293,681|$|147,811",
            "Cost of revenue|29,168|15,157|73,705|45,441",
            "Gross profit|86,676|41,849|219,976|102,370",
            "Operating expenses",
            "Research and development|7,454|4,705|20,829|12,985",
            "Sales, general and administrative|1,702|1,134|4,356|3,297",
            "Total operating expenses|9,156|5,839|25,185|16,282",
            "Operating income|77,520|36,010|194,791|86,088",
            "Other income, net|1,497|1,926|25,636|4,964",
            "Income before income tax|79,017|37,936|220,427|91,052",
            "Income tax expense|13,730|6,026|37,130|13,945",
            "Net income|$|65,287|$|31,910|$|183,297|$|77,107",
            "Net income per share:",
            "Basic|$|2.71|$|1.31|$|7.58|$|3.16",
            "Diluted|$|2.70|$|1.30|$|7.55|$|3.14",
        ]
    header = [issuer, title, f"(In millions, except per share {unit})", "(Unaudited)"]
    html = (
        "<table>"
        + "".join(f"<tr><td>{row.replace('|', '</td><td>')}</td></tr>" for row in header + body)
        + "</table>"
    )
    raw = ('<html><head><meta charset="utf-8"></head>' + html + "</html>").encode()
    return {
        "source": "SEC EDGAR",
        "id": 7,
        "edition": 1,
        "symbol": symbol,
        "event_id": f"sec:{address.split('/')[0]}:8-K:2.02:{published}:99.1",
        "occurred_at": published,
        "published_at": published + "T21:00:00Z",
        "url": "https://www.sec.gov/Archives/edgar/data/" + address,
        "text": _plaintext(raw),
        "raw_sha256": sha256(raw).hexdigest(),
    }


@pytest.mark.parametrize("symbol", [MU, NVDA])
def test_only_exact_latest_editions_can_be_cited(symbol):
    doc = _document(symbol)
    latest = doc | {"id": 25, "edition": 2}
    r = financial.snapshot([latest, doc])[symbol][0]
    assert r["origin"] == "sec" and r["doc_id"] == 25 and r["edition"] == 2
    assert r["revision"] == 1
    assert r["source_url"] == doc["url"]
    assert financial.status([latest, doc])[symbol] == ""
    assert r["version"] == financial.snapshot([])[symbol][0]["version"]
    for bad in [
        latest | {"text": "Withdrawn.\n" + latest["text"]},
        latest | {"text": latest["text"] * 2},
        latest | {"url": latest["url"] + "?old"},
        latest | {"raw_sha256": "bad"},
        latest | {"text": latest["text"].replace("millions", "thousands")},
        latest | {"text": latest["text"].replace("2026", "2025")},
        latest | {"text": latest["text"].replace("Revenue", "Non-GAAP revenue")},
    ]:
        assert financial.snapshot([doc, bad])[symbol][0]["doc_id"] is None
        assert financial.status([doc, bad])[symbol]
    assert financial.snapshot([doc, doc | {"id": 8}])[symbol][0]["doc_id"] is None
    assert financial.snapshot([doc | {"source": "fixture"}])[symbol][0]["doc_id"] is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("8,448 | ", ""),
        ("(8,038)", "8,038"),
        ("1st Qtr.", "4th Qtr."),
        ("41.19", "39.93"),
        ("1,422", "1,423"),
        ("$ | 63,613", "€ | 63,613"),
    ],
)
def test_missing_cells_tax_sign_period_and_non_gaap_eps(old, new):
    doc = _document()
    doc["text"] = doc["text"].replace(old, new)
    assert financial.snapshot([doc])[MU][0]["doc_id"] is None
    assert financial.status([doc])[MU]


def test_newer_unknown_event_keeps_historical_evidence_and_marks_coverage():
    doc = _document()
    newer = doc | {
        "id": 8,
        "event_id": "sec:723125:8-K:2.02:2027-03-01:99.1",
        "occurred_at": "2027-03-01",
        "published_at": "2027-03-01T21:00:00Z",
    }
    assert financial.snapshot([newer, doc]) == financial.snapshot([doc])
    assert "2026-12-17" in financial.status([doc, newer])[MU]
    assert financial.status([doc, newer])[NVDA] == ""
