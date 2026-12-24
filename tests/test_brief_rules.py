"""Citations, timing and numeric checks for the local active brief."""

from copy import deepcopy
from decimal import localcontext

import pytest

from cagent_os.research.brief_rules import evaluate

DOC = {
    "symbol": "NASDAQ:MU",
    "published_at": "2025-03-20T20:00:00Z",
    "text": "模拟公告\n\n  FY2025Q3 非 GAAP 毛利率指引 58%–60%。  \n勿引用转述。",
}
PLAN = {
    "symbol": "NASDAQ:MU",
    "topic": "guidance",
    "thesis": "毛利率下限影响盈利预测",
    "confirmed_at": "2025-03-20T19:00:00+00:00",
    "fiscal_quarter": "FY2025Q3",
    "threshold": "58",
}


def test_two_readers_same_original_and_repeat():
    source, plan = deepcopy(DOC), deepcopy(PLAN)
    with localcontext() as context:
        context.prec = 2
        yes = evaluate(source, plan | {"threshold": "59.5"})
    no = evaluate(source, plan)
    assert source == DOC and plan == PLAN
    assert no["route"] == "quiet"
    assert yes["route"] == "review"
    for r in [no, yes]:
        assert r["line"] == 3 and r["quote"] == DOC["text"].splitlines()[2]
        assert r["value"] == "59" and r["low"] == "58" and r["high"] == "60"
        assert r["formula"] and r["fiscal_quarter"] == "FY2025Q3"
        assert "thesis" not in r
    assert no == evaluate(source, plan)
    assert "59.5" not in str(no)
    assert evaluate(source, plan | {"threshold": "59"})["route"] == "quiet"


@pytest.mark.parametrize(
    "line",
    [
        "FY2025Q3 GAAP 实际毛利率 58%–60%。",
        "FY2025Q3 GAAP 毛利率指引 58%–60%。",
        "FY2025Q3 非 GAAP 毛利率实绩 58%–60%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–60%，另一列 GAAP 为 56%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–60%，GAAP 实绩接近下限。",
        "FY2025Q3 非 GAAP 毛利率指引，收入增长 58%–60%。",
        "FY2025Q3 Non-GAAP gross margin guidance is 58% to 60%, adjusted EPS growth 5%.",
        "FY2025Q3 毛利率指引 58%–60%。",
        "FY2025Q2 非 GAAP 毛利率指引 58%–60%。",
        "FY2025Q2 非 GAAP 毛利率指引 58%–60%，FY2025Q3 未披露。",
        "FY2025Q3、Q4 非 GAAP 毛利率指引 58%–60%。",
        "非 GAAP 毛利率指引 58%–60%。",
        "FY2025Q3 非 GAAP 毛利率指引 60%–58%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–108%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–60 元。",
        "FY2025Q3 非 GAAP 毛利率指引 58%。",
        "FY2025Q3\n非 GAAP 毛利率指引 58%–60%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–60%。\nFY2025Q3 非 GAAP 毛利率指引 45%–48%。",
        "FY2025Q3 非 GAAP 毛利率指引 58%–60% 已撤回。",
    ],
)
def test_bad_scope_cannot_be_filled_from_plan(line):
    r = evaluate(DOC | {"text": line}, PLAN)
    assert r["route"] == "gap"
    assert r["value"] is None and r["formula"] is None


def test_direct_ranges_and_normalization_do_not_change_original_text():
    line = "Q3 FY2025 Non-GAAP gross margin guidance 57.15% to 58.8%."
    s = evaluate(DOC | {"text": line}, PLAN)
    assert s["route"] == "review" and s["value"] == "57.975"
    assert s["quote"] == line
    text = "FY2025 Q3 非ＧＡＡＰ毛利率指引 ５８％至６０％。"
    assert evaluate(DOC | {"text": text}, PLAN)["quote"] == text
    assert evaluate(DOC | {"text": text}, PLAN)["value"] == "59"


@pytest.mark.parametrize(
    "overrides",
    [
        {"confirmed_at": "2025-03-21T04:00:00+08:00"},
        {"confirmed_at": "2025-03-20T20:00:05Z"},
        {"confirmed_at": "2025-03-19T20:00:00"},
        {"confirmed_at": None},
        {"thesis": " "},
        {"threshold": None},
        {"threshold": "NaN"},
        {"fiscal_quarter": None},
    ],
)
def test_cannot_retrofit_a_baseline(overrides):
    r = evaluate(DOC, PLAN | overrides)
    assert r["route"] == "gap" and r["value"] is None
    assert r["code"] == "missing_baseline"


def test_time_and_ticker_scope():
    assert evaluate(DOC | {"symbol": "OTHER:MU"}, PLAN)["route"] == "unrelated"
    assert (
        evaluate(DOC | {"received_at": "2025-03-20T18:00:00Z"}, PLAN)["route"] == "gap"
    )
    assert evaluate(DOC | {"published_at": None}, PLAN)["route"] == "gap"
    delayed = DOC | {
        "received_at": "2025-03-22T20:00:00Z",
        "as_of": "2025-03-21T20:00:00Z",
    }
    result = evaluate(delayed, PLAN)
    assert result["route"] == "gap" and not result["quote"]


@pytest.mark.parametrize("symbol", ["NASDAQ:CRWV", "NYSE:TRIAL"])
def test_closed_financing_is_not_payment_or_acceptance(symbol):
    doc = DOC | {"symbol": symbol, "text": "项目材料\n发行人已完成一轮 22 亿美元融资。"}
    plan = PLAN | {"symbol": symbol}
    r = evaluate(doc, plan | {"topic": "financing"})
    assert r["route"] == "review" and r["line"] == 2 and r["quote"] in doc["text"]
    for other in ("acceptance", "payment"):
        assert evaluate(doc, plan | {"topic": other})["route"] == "unrelated"


@pytest.mark.parametrize(
    ("topic", "line", "route"),
    [
        ("financing", "Financing expected to close in September.", "gap"),
        ("financing", "The Company completed its financing.", "review"),
        ("financing", "拟完成融资。", "gap"),
        ("acceptance", "融资完成，客户验收尚未完成。", "gap"),
        ("acceptance", "项目已通过客户验收。", "review"),
        ("payment", "融资已完成，客户尚未付款。", "gap"),
        ("payment", "客户回款已到账。", "review"),
        (
            "hbm",
            "Micron HBM revenue crosses $1 billion milestone in fiscal Q2",
            "review",
        ),
        ("keyword", "Document contains [A.*] literally.", "review"),
        ("keyword", "Document contains AX only.", "unrelated"),
    ],
)
def test_event_scope(topic, line, route):
    result = evaluate(DOC | {"text": line}, PLAN | {"topic": topic, "term": "[A.*]"})
    assert result["route"] == route
    if route == "review":
        assert result["quote"] in line and result["line"] == 1
    assert result["value"] is None


def test_long_filing_quote_is_unmodified_and_bounded():
    fact = "Micron HBM revenue crosses $1 billion milestone in fiscal Q2."
    doc = DOC | {"text": "Header\n" + ("Other sales. " * 165) + fact + " No graph."}
    r = evaluate(doc, PLAN | {"topic": "hbm"})
    assert r["line"] == 2 and r["quote"] == fact
    assert doc["text"].splitlines()[r["line"] - 1].find(r["quote"]) > 0
    r = evaluate(DOC | {"text": "T" * 2400 + " HBM revenue"}, PLAN | {"topic": "hbm"})
    assert r["route"] == "gap" and r["quote"] == ""


def test_numbers_must_belong_to_one_statement():
    bad = "FY2025Q3 非 GAAP 毛利率指引。项目达到率 58%–60%。"
    assert evaluate(DOC | {"text": bad}, PLAN)["route"] == "gap"


HIGHLIGHT = "•Revenue of $12.5 billion versus $10.0 billion for the prior quarter and $4 billion for the same period last year"
ISSUER = DOC | {
    "symbol": "NASDAQ:TEST",
    "text": "SECOND QUARTER OF FISCAL 2024\n\nFiscal Q2 2024 Highlights\n" + HIGHLIGHT,
}
GROWTH = PLAN | {
    "symbol": "NASDAQ:TEST",
    "topic": "revenue",
    "threshold": "25",
    "fiscal_quarter": "FY2024Q2",
}


def test_revenue_cites_both_sequential_comparison_and_period():
    result = evaluate(ISSUER, GROWTH)
    assert result["quote"] == HIGHLIGHT and result["line"] == 4
    assert (
        result["period_line"] == 3
        and result["period_quote"] == ISSUER["text"].splitlines()[2]
    )
    assert result["fiscal_quarter"] == "FY2024Q2"
    assert result["value"] == "25.00" and result["route"] == "quiet"
    assert result["current"] == "12.5" and result["previous"] == "10.0"
    assert result["scale"] == "billion" and result["unit"] == "%"
    assert result["formula"] == "(12.5 / 10.0 - 1) × 100"
    assert evaluate(ISSUER, GROWTH | {"threshold": "25.1"})["route"] == "review"
    assert (
        evaluate(ISSUER, GROWTH | {"threshold": None})["code"] == "evidence_candidate"
    )
    assert evaluate(ISSUER, GROWTH | {"fiscal_quarter": "FY2025Q1"})["route"] == "gap"


def test_revenue_recomputes_decrease_from_another_issuer():
    doc = ISSUER | {
        "symbol": "NYSE:FOO",
        "text": "FOURTH QUARTER OF FISCAL YEAR 2023\nRevenue was USD 1,050 million, compared with USD 1,200 million in the previous quarter.",
    }
    r = evaluate(
        doc, GROWTH | {"symbol": "NYSE:FOO", "threshold": "-10", "fiscal_quarter": None}
    )
    assert r["value"] == "-12.50" and r["current"] == "1050" and r["scale"] == "million"
    assert (
        r["route"] == "review"
        and r["period_line"] == 1
        and r["fiscal_quarter"] == "FY2023Q4"
    )


@pytest.mark.parametrize(
    "original",
    [
        HIGHLIGHT,
        "Fiscal Q2 2024 Outlook\n" + HIGHLIGHT,
        HIGHLIGHT + "\nFY2024Q2 Highlights",
        "FY2024Q2 Highlights\n"
        + HIGHLIGHT.replace("prior quarter", "same quarter last year"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT.replace("$10.0 billion", "$10.0 million"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT.replace("$10.0 billion", "$0 billion"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT.replace("$10.0 billion", "$10.0"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT.replace("$12.5 billion", "12.5 billion"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT.replace("$10.0 billion", "€10.0 billion"),
        "FY2024Q2 Highlights\n" + HIGHLIGHT + "\n" + HIGHLIGHT.replace("12.5", "12.7"),
        "FY2024Q2 Highlights\nFY2025Q3 Results\n" + HIGHLIGHT,
        "FY2024Q2 Results\nRevenue | $ | 10.0 | $ | 12.5",
    ],
)
def test_revenue_rejects_mismatched_or_incomplete_quarter_pair(original):
    r = evaluate(ISSUER | {"text": original}, GROWTH)
    assert r["route"] == "gap" and r["value"] is None


@pytest.mark.parametrize(
    ("topic", "line"),
    [
        ("acceptance", "公司已完成融资且客户验收尚在进行。"),
        (
            "acceptance",
            "Company completed financing while customer acceptance remains outstanding.",
        ),
        ("acceptance", "客户验收已经完成？"),
        ("payment", "融资完成后仍在等待客户回款。"),
        ("payment", "The company received funding ahead of a customer payment."),
        ("guidance", "FY2025Q3 非 GAAP 毛利率指引未知，其他费用占比为 58%–60%。"),
        ("guidance", "FY2025Q3 非 GAAP 毛利率指引，其他费用占比为 58%–60%。"),
    ],
)
def test_no_borrowed_completion_or_range(topic, line):
    r = evaluate(DOC | {"text": line}, PLAN | {"topic": topic})
    assert r["route"] == "gap" and r["value"] is None
