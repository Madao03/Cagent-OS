"""Offline evidence scope and disclosure precision checks."""

from datetime import timedelta
from decimal import localcontext

import pytest
import test_brief_archive_fix as archive

from cagent_os.research.active_brief import BriefStore, ResponseAction
from cagent_os.research.brief_rules import evaluate
from cagent_os.research.store import ResearchStore

DOC = {
    "symbol": "NASDAQ:TEST",
    "source": "fixture",
    "published_at": "2026-12-17T21:00:00Z",
}
PLAN = {
    "symbol": DOC["symbol"],
    "topic": "revenue",
    "fiscal_quarter": "FY2027Q1",
    "thesis": "复核合并营收增速",
    "confirmed_at": "2026-12-15T02:00:00Z",
    "bound_at": "2026-12-16T02:00:00Z",
    "threshold": "17.30",
}
# A short numeric example from EX-99.1 of 0000723125-26-000042.
SUMMARY = (
    "Fiscal Q1 2027 Highlights\n"
    "•Revenue of $63.61 billion versus $54.23 billion for the prior quarter"
)
TABLE = (
    "\nQuarterly Financial Results\n"
    "(in millions, except per share amounts) | GAAP (1) | Non-GAAP (2)\n"
    "FQ1-27 | FQ4-26 | FQ1-26 | FQ1-27 | FQ4-26 | FQ1-26\n"
    "Revenue | $ | 63,613 | $ | 54,229 | $ | 13,643 | $ | 63,613 | $ | 54,229 | $ | 13,643"
)


def rule(text, **kwargs):
    return evaluate(DOC | {"text": text}, PLAN | kwargs)


def test_precision_boundary_changes_the_basis_and_citation_together():
    text = SUMMARY + TABLE
    with localcontext() as ctx:
        ctx.prec = 3
        result = rule(text)
    assert result["route"] == "quiet"
    assert result["formula"] == "(63613 / 54229 - 1) × 100"
    assert result["value"] == "17.304394" and result["scale"] == "million"
    assert result["line"] == 6 and result["quote"] == text.splitlines()[5]
    assert result["statement_period_quote"] == text.splitlines()[4]
    assert rule(text, threshold="17.305")["route"] == "review"
    # Confirm an already unambiguous result without invalidating its citation.
    for limit, expected in (("12", "quiet"), ("20", "review")):
        checked = rule(text, threshold=limit)
        assert checked["route"] == expected
        assert checked["line"] == 2 and checked["statement_line"] == 6
        assert checked["statement_current"] == "63613"
        assert checked["statement_previous"] == "54229"


@pytest.mark.parametrize(
    "table",
    [
        "",
        "\nConsolidated statements (in millions)\nRevenue | $63,613 | $54,229",
        TABLE.replace("FQ4-26", "FQ4-25"),
        TABLE.replace("GAAP (1)", "Non-GAAP (1)"),
        TABLE.replace("millions", "thousands"),
        TABLE.replace("$", "€"),
        TABLE.replace("Revenue |", "Revenue - Consumer division |"),
        TABLE.replace("Quarterly Financial Results", "Cloud Segment"),
        TABLE.replace(" | $ | 54,229", ""),
    ],
)
def test_unverified_table_cannot_resolve_rounding_uncertainty(table):
    result = rule(SUMMARY + table)
    assert result["route"] == "gap" and result["code"] == "rounding_uncertain"
    assert result["value"] is result["formula"] is None


def test_conflicting_comparable_table_invalidates_even_a_distant_threshold():
    for table in (
        TABLE.replace("63,613", "63,716"),
        TABLE + TABLE.replace("63,613", "63,611"),
    ):
        result = rule(SUMMARY + table, threshold="12")
        assert result["route"] == "gap" and result["code"] == "conflicting_pairs"


def test_public_summary_cannot_silence_a_borderline_million_amount():
    text = (
        "FY2027Q1 Results\nRevenue $120 million vs $100 million in the prior quarter."
    )
    assert rule(text, threshold="20")["route"] == "gap"
    close = rule(text, threshold="20.1")
    assert close["route"] == "review" and close["code"] == "evidence_candidate"
    assert "精度不足" in close["reason"]


@pytest.mark.parametrize(
    "section",
    [
        "Cloud Business Unit",
        "Consumer Division",
        "Asia-Pacific",
        "数据中心事业部",
        "FY2027Q1 Cloud Results",
    ],
)
def test_business_line_or_unrecognized_subheading_breaks_consolidated_scope(section):
    text = SUMMARY.replace("\n", "\n" + section + "\n")
    result = rule(text, threshold="12")
    assert result["route"] == "gap" and result["value"] is None


def test_unit_heading_before_fiscal_header_cannot_be_used_for_the_group():
    result = rule("Gaming operating unit\n" + SUMMARY, threshold="12")
    assert result["route"] == "gap" and result["value"] is None


def test_explicit_comparison_periods_must_be_sequential_and_match_heading():
    assert (
        rule(SUMMARY + " (FY2027Q1 vs FY2026Q4).", threshold="12")["route"] == "quiet"
    )
    for tail in (
        " (FY2026Q1 vs FY2025Q4)",
        " (FY2027Q1 vs FY2026Q1)",
        " for a subsidiary",
    ):
        result = rule(SUMMARY + tail, threshold="12")
        assert result["route"] == "gap" and result["formula"] is None


@pytest.mark.parametrize(
    "withdrawal",
    [
        "管理层撤销此前指引",
        "The guidance is withdrawn.",
        "The outlook should no longer be relied upon.",
    ],
)
def test_withdrawal_before_or_after_the_repeated_numbers(withdrawal):
    quote = "FY2027Q1 non-GAAP gross margin guidance: 58% to 60%."
    for text in (withdrawal + "\n\n" + quote, quote + "\n" + withdrawal):
        result = rule(text, topic="guidance")
        assert result["code"] == "withdrawn" and result["route"] == "gap"
        assert result["quote"] == withdrawal and result["value"] is None
    unrelated = "FY2026Q4 " + withdrawal + "\n" + quote
    assert rule(unrelated, topic="guidance")["value"] == "59"


def test_title_warning_and_ambiguous_withdrawal_cannot_produce_a_number():
    doc = DOC | {"text": "FY2027Q1 非 GAAP 毛利率指引 58%–60%。"}
    for title, code in (
        ("撤回此前指引", "withdrawn"),
        ("撤销原公告", "withdrawal_uncertain"),
    ):
        result = evaluate(doc | {"title": title}, PLAN | {"topic": "guidance"})
        assert result["route"] == "gap" and result["code"] == code
        assert result["value"] is result["formula"] is None


def test_temporary_suspension_cannot_end_an_earlier_wait_or_repeat_a_guidance_value():
    text = "FY2027Q1 guidance suspended until further notice.\n"
    result = rule(text + "FY2027Q1 非 GAAP 毛利率指引 58%–60%。", topic="guidance")
    assert result["route"] == "gap" and result["value"] is None
    assert result["code"] == "withdrawal_uncertain"


@pytest.mark.parametrize(
    ("revision", "ends_wait"),
    [
        ("FY2025Q2\n撤回本次毛利率指引。", False),
        ("FY2025Q1\n管理层并未撤回本次毛利率指引。", False),
        ("FY2025Q1 gross margin guidance has not been withdrawn.", False),
        (
            "The FY2025Q1 gross margin guidance could be withdrawn if pessimism increases.",
            False,
        ),
        ("FY2025Q1 与 FY2025Q2\n撤回毛利率指引。", False),
        ("FY2025Q2 变更说明\n撤回毛利率指引。\n" + archive.OPEN, False),
        ("FY2025Q1\n撤回本次毛利率指引。", True),
        ("The FY2025Q1 gross margin guidance is withdrawn.", True),
        ("The previous guidance is withdrawn.\n" + archive.OPEN, True),
    ],
)
def test_only_an_unambiguous_same_quarter_withdrawal_can_end_the_wait(
    tmp_path, revision, ends_wait
):
    with ResearchStore.create(tmp_path / "synthetic", "trial") as store:
        brief = BriefStore(store)
        archive._bind(brief)
        archive._collect(brief, archive._sec(3))
        (first,) = brief.read("alpha", archive.END)["items"]
        due = archive.END + timedelta(days=1)
        brief.act(
            "alpha",
            ResponseAction(
                request_id="wait-for-q1",
                review_id=first["id"],
                version=0,
                action="snooze",
                until=due,
                note="单独核对 Q1 指引",
            ),
            archive.END,
        )
        archive._collect(brief, archive._sec(8, revision))
        newest, original = brief.read("alpha", due)["items"]
        assert newest["status"] == "gap" and newest["rule"]["value"] is None
        assert newest["rule"]["code"] == (
            "withdrawn" if ends_wait else "withdrawal_uncertain"
        )
        assert original["status"] == ("superseded" if ends_wait else "due")


@pytest.mark.parametrize(
    ("topic", "statement"),
    [
        ("financing", "发行人已完成融资。"),
        ("payment", "客户回款已到账。"),
        ("acceptance", "已通过客户验收。"),
        ("hbm", "HBM shipments started."),
        ("keyword", "新订单公布。"),
    ],
)
def test_restricted_events_respect_inline_and_section_fiscal_periods(topic, statement):
    plan = {"topic": topic, "term": "订单"}
    for prefix in ("FY2026Q4 ", "Fiscal Q4 2026 Results\n", "2026财年第四季度 "):
        result = rule(prefix + statement, **plan)
        assert result["route"] == "unrelated" and result["code"] == "wrong_scope"
    result = rule("FY2027Q1 Results\n" + statement, **plan)
    assert result["fiscal_quarter"] == "FY2027Q1" and result["route"] == "review"
    assert result["period_line"] == 1 and result["line"] == 2
    assert rule("FY2026Q4 与 FY2027Q1 " + statement, **plan)["route"] == "gap"
    undated = rule(statement, **plan)
    assert undated["fiscal_quarter"] is None and "未核实" in undated["reason"]


@pytest.mark.parametrize(
    "bound", [None, "invalid", DOC["published_at"], "2026-12-18T02:00:00Z"]
)
def test_an_older_thesis_does_not_make_a_late_or_invalid_monitor_prospective(bound):
    result = rule(SUMMARY + TABLE, bound_at=bound)
    assert result["code"] == "missing_baseline" and result["value"] is None
