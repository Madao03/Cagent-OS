"""B4: strategy evidence must not depend on the personal feed's display limit."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.g2_desk import Intelligence
from cagent_os.research.store import NotFound, ResearchStore

A, B = "reader-amber", "reader-blue"
MU, AMD = "NASDAQ:MU", "NASDAQ:AMD"
CLOSE = datetime(2026, 12, 17, 21, tzinfo=UTC)
HOUR = timedelta(hours=1)
RISK = "公司已批准增发额度，股票发行造成股份稀释，实际发行量为零。"
EARNINGS = "公司业绩展望，毛利率指引下调，撤回盈利预测。"
ORDERS = "订单交付客户验收推迟，合同取消。"


@pytest.fixture
def desk(tmp_path):
    with ResearchStore.create(tmp_path / "desk", "review") as store:
        yield Intelligence(store, tmp_path, None, None)


def material(
    desk, title, text, *, symbol=MU, owner=A, published=CLOSE - 3 * HOUR, revision=1
):
    folder = desk.news.root / "news" / owner
    folder.mkdir(parents=True, exist_ok=True)
    obj = {
        "kind": "call",
        "source": "本机测试",
        "title": title,
        "locator": title,
        "instruments": [symbol],
        "text": text,
        "published_at": published.isoformat() if published else None,
        "revision": revision,
    }
    (folder / f"{title}.json").write_text(json.dumps(obj), encoding="utf8")


def card(desk, owner=A, source="local", at=CLOSE, symbol=MU):
    return desk._review(
        owner,
        {
            "close_time": at.isoformat(),
            "signals": [{"instrument": symbol}],
            "candidates": [{"instrument": symbol}, {"instrument": AMD}],
        },
        source,
    )[symbol]


def citations(report):
    return {c["name"]: c["evidence"] for c in report["checks"] if c["evidence"]}


@pytest.mark.parametrize("other", [59, 60, 121])
def test_other_instruments_do_not_spend_the_review_budget(desk, other):
    material(desk, "融资原件", RISK)
    desk.news.sync(A, CLOSE - 2 * HOUR)
    before = card(desk)
    for i in range(other):
        material(desk, f"other{i}", f"Other note {i}", symbol=AMD)
    desk.news.sync(A, CLOSE - HOUR)
    assert desk.news.snapshot(A, CLOSE)["truncated"] is (other >= 60)
    after = card(desk)
    assert after == before
    assert citations(after)["结构风险"]["excerpt"] == RISK
    assert after["documents"] == after["total_documents"] == 1
    assert after["truncated"] is False


@pytest.mark.parametrize(
    "lines,positions",
    [
        (["欢迎参加业绩电话会。", RISK], {"结构风险": 2}),
        ([EARNINGS, ORDERS, RISK], {"盈利预期": 1, "催化持续性": 2, "结构风险": 3}),
        (
            ["欢迎。", EARNINGS + ORDERS + RISK],
            {"盈利预期": 2, "催化持续性": 2, "结构风险": 2},
        ),
    ],
)
def test_three_axes_use_real_paragraphs_and_origins(desk, lines, positions):
    material(desk, "会议记录", "\n".join(lines))
    desk.news.sync(A, CLOSE - HOUR)
    report = card(desk)
    hits = citations(report)
    assert {k: v["paragraph"] for k, v in hits.items()} == positions
    assert report["source"] == "rule" and report["grade"] == "WARN"
    assert report["status"] == "matched"
    assert report["paragraphs"] == len(lines)
    for item in hits.values():
        assert item["locator"] == "会议记录" and item["revision"] == 1
        original = desk.news.document(A, item["id"], CLOSE)
        assert item["excerpt"] == original["text"].splitlines()[item["paragraph"] - 1]
        with pytest.raises(NotFound):
            desk.news.document(B, item["id"], CLOSE)


def test_missing_material_and_irrelevant_material_are_distinct(desk):
    no_input = card(desk)
    material(desk, "欢迎", "欢迎参加业绩电话会。感谢各位出席。")
    desk.news.sync(A, CLOSE - HOUR)
    empty = card(desk)
    assert empty["grade"] == no_input["grade"] == "待补证"
    assert no_input["status"] == "unavailable" and empty["status"] == "no_match"
    assert not citations(no_input) and not citations(empty)


def test_scope_is_applied_before_same_text_deduplication(desk):
    material(desk, "不相关", RISK, symbol=AMD)
    material(desk, "本人笔记", RISK, published=None)
    desk.news.sync(A, CLOSE - 2 * HOUR)
    material(desk, "融资原件", RISK)
    desk.news.sync(A, CLOSE - HOUR)
    assert citations(card(desk))["结构风险"]["locator"] == "融资原件"
    assert citations(card(desk, symbol=AMD))["结构风险"]["locator"] == "不相关"


def test_cutoff_owner_revision_and_synthetic_scopes(desk):
    material(desk, "old", RISK, published=CLOSE - timedelta(days=30, microseconds=1))
    material(desk, "edge", EARNINGS, published=CLOSE - timedelta(days=30))
    material(desk, "unknown", ORDERS, published=None)
    material(desk, "new", ORDERS, published=CLOSE)
    desk.news.sync(A, CLOSE)
    first = card(desk)
    assert set(citations(first)) == {"盈利预期", "催化持续性"}
    material(desk, "their-private-risk", RISK, owner=B)
    desk.news.sync(B, CLOSE)
    assert set(citations(card(desk, B))) == {"结构风险"}
    assert first == card(desk)
    material(desk, "new", RISK, published=CLOSE, revision=2)
    desk.news.sync(A, CLOSE + HOUR)
    assert first == card(desk)
    updated = card(desk, at=CLOSE + HOUR)
    assert set(citations(updated)) == {"结构风险"}
    assert citations(updated)["结构风险"]["revision"] == 2
    sample = card(desk, source="demo")
    assert sample["synthetic"] and len(citations(sample)) == 3
    assert all(v["synthetic"] for v in citations(sample).values())
    assert not any(v["synthetic"] for v in citations(updated).values())


def test_long_paragraph_exact_offsets_and_clipping(desk):
    material(desk, "长篇", "主持人致辞。\n" + "欢迎各位。" * 130 + RISK)
    desk.news.sync(A, CLOSE - HOUR)
    report = card(desk)
    hit = citations(report)["结构风险"]
    assert hit["paragraph"] == 2 and RISK in hit["excerpt"]
    assert hit["offset"] > 0 and hit["excerpt_truncated"]
    doc = desk.news.document(A, hit["id"], CLOSE)
    line = doc["text"].splitlines()[1]
    assert line[hit["offset"] : hit["offset"] + len(hit["excerpt"])] == hit["excerpt"]
    assert not report["truncated"]


def test_scope_truncation_is_never_a_pass(desk):
    for i in range(121):
        material(desk, f"review{i}", f"会议纪要 {i}")
    desk.news.sync(A, CLOSE - HOUR)
    report = card(desk)
    assert (
        report["truncated"] is True and report["documents"] < report["total_documents"]
    )
    assert report["status"] == "truncated" and report["grade"] == "待补证"
    assert all(item["status"] == "truncated" for item in report["checks"])


def test_unrelated_revision_cannot_supersede_another_tickers_same_sentence(desk):
    material(desk, "甲公告", RISK)
    material(desk, "乙公告", RISK, symbol=AMD)
    desk.news.sync(A, CLOSE - 2 * HOUR)
    original = card(desk)
    material(desk, "乙公告", ORDERS, symbol=AMD, revision=2)
    desk.news.sync(A, CLOSE - HOUR)
    assert original == card(desk)
    assert citations(card(desk, symbol=AMD))["催化持续性"]["revision"] == 2
    assert desk.news.document(A, citations(original)["结构风险"]["id"], CLOSE)[
        "is_latest"
    ]


def test_changed_ticker_cannot_revive_prior_edition(desk):
    material(desk, "更正原件", RISK)
    desk.news.sync(A, CLOSE - HOUR)
    assert citations(card(desk))
    material(desk, "更正原件", ORDERS, symbol=AMD, revision=2)
    desk.news.sync(A, CLOSE)
    assert not citations(card(desk))
    assert citations(card(desk, symbol=AMD))["催化持续性"]["revision"] == 2
    assert citations(card(desk, at=CLOSE - HOUR))["结构风险"]["revision"] == 1


def test_retrieval_budget_and_excerpt_truncation_are_independent(desk):
    material(desk, "长篇会议", EARNINGS + "\n" + "答。\n" * 4095 + RISK)
    desk.news.sync(A, CLOSE - HOUR)
    report = card(desk)
    assert report["truncated"] and report["paragraphs"] == 4096
    assert report["documents"] == report["total_documents"] == 1
    assert report["status"] == "truncated"
    assert [x["status"] for x in report["checks"]] == [
        "matched",
        "truncated",
        "truncated",
    ]
    assert not citations(report)["盈利预期"]["excerpt_truncated"]


def test_english_and_html_keep_verifiable_paragraphs(desk):
    material(
        desk,
        "模拟重排",
        "<p>Guidance remains unchanged.</p><script>dilution</script>"
        "<p>Customer acceptance was delayed.</p><p>Shares were issued under an at-the-market offering.</p>",
    )
    desk.news.sync(A, CLOSE - HOUR)
    report = card(desk)
    assert [x["paragraph"] for x in citations(report).values()] == [1, 2, 3]
    assert "dilution" not in str(report)


def test_newer_same_ticker_does_not_leak_its_unpublished_payload(desk):
    material(desk, "个人判断", RISK, published=None)
    material(desk, "可用", ORDERS, published=CLOSE - HOUR)
    desk.news.sync(A, CLOSE)
    current = card(desk)
    assert "个人判断" not in str(current)
    assert current["documents"] == 1 and set(citations(current)) == {"催化持续性"}
