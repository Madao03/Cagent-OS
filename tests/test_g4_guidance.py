"""Isolated, synthetic filings through the same append-only archive as the brief."""

from datetime import UTC, datetime, timedelta
from decimal import localcontext
from hashlib import sha256

import pytest
from pydantic import ValidationError

from cagent_os.research.active_brief import BriefStore
from cagent_os.research.g4_guidance import Rule, check, exercise
from cagent_os.research.store import ResearchStore

MU = "NASDAQ:MU"
RULE = Rule(quarter="FY2027Q2", threshold="58")
START = datetime(2026, 12, 20, 21, tzinfo=UTC)
MIN = timedelta(minutes=1)
END = START + 60 * MIN
BASE = "FY2027Q2 non-GAAP gross margin guidance: 59% to 61%."
HIT = "FY2027Q2 非 GAAP 毛利率指引为 56%–58%。"
GAP = "FY2027Q2 GAAP 毛利率指引为 56%。"


def filing(minute, text, report="2026-12-20", **extra):
    accession = f"0000723125-26-{minute:06}"
    folder = accession.replace("-", "")
    return {
        "source": "SEC EDGAR",
        "symbol": MU,
        "event_id": f"sec:723125:8-K:2.02:{report}:99.1",
        "title": "离线测试 · 业绩公告",
        "text": text,
        "locator": f"SEC {accession} · Item 2.02 · EX-99.1",
        "url": f"https://www.sec.gov/Archives/edgar/data/723125/{folder}/release.htm",
        "raw_sha256": sha256(text.encode()).hexdigest(),
        "occurred_at": report,
        "published_at": (START + minute * MIN).isoformat(),
        "received_at": (START + (minute + 1) * MIN).isoformat(),
        **extra,
    }


def commit(brief, *docs):
    brief.register(MU)
    return brief.commit(
        MU, {"events": list(docs), "cursor": "ok", "has_more": False}, END
    )


def test_exercise_checks_the_rule_and_keeps_fiction_out_of_the_archive(tmp_path):
    with ResearchStore.create(tmp_path / "isolated", "trial") as store:
        with store._access() as db:
            assert check(db, MU, RULE, START, END) is None
        BriefStore(store)
        with store._access() as db:
            base, gap, hit, clear = [
                exercise(RULE, case, END) for case in ("base", "gap", "hit", "clear")
            ]
            assert check(db, MU, RULE, START, END) is None
            assert not db.execute("SELECT 1 FROM brief_docs").fetchone()
    assert [x["state"] for x in (base, gap, hit, clear)] == [
        "quiet",
        "gap",
        "review",
        "quiet",
    ]
    assert base["value"] == hit["previous_value"] == "60"
    assert (hit["low"], hit["high"], hit["value"], hit["delta_pp"]) == (
        "56",
        "58",
        "57",
        "-3",
    )
    assert "下降 3 个百分点" in hit["reason"]
    assert gap["value"] is gap["low"] is gap["formula"] is gap["delta_pp"] is None
    assert "GAAP" in gap["quote"] and "56%" in gap["quote"]
    assert len({x["evidence_key"] for x in (base, gap, hit, clear)}) == 4
    for item in base, gap, hit, clear:
        assert item["simulated"] and "模拟" in item["quote"] and "模拟" in item["title"]
        assert not item["url"] and not item["doc_id"]
    assert exercise(RULE, "hit", END + MIN)["evidence_key"] == hit["evidence_key"]
    other = exercise(Rule(quarter=RULE.quarter, threshold="59.50"), "clear", END)
    assert other["evidence_key"] == clear["evidence_key"]
    assert other["state"] == "review" and other["threshold"] == "59.5"
    assert (
        exercise(Rule(quarter=RULE.quarter, threshold="57"), "hit", END)["state"]
        == "quiet"
    )
    with pytest.raises(ValueError):
        exercise(RULE, "unknown", END)


@pytest.mark.parametrize(
    "change",
    [
        {"threshold": "NaN"},
        {"threshold": 58},
        {"threshold": "100.01"},
        {"threshold": "58%"},
        {"quarter": "Q2"},
        {"quarter": "FY2027Q5"},
        {"basis": "GAAP"},
        {"operator": "<="},
    ],
)
def test_rule_requires_an_explicit_fiscal_quarter_and_percentage(change):
    with pytest.raises(ValidationError):
        Rule.model_validate(RULE.model_dump() | change)


def test_public_receipt_and_availability_boundaries_and_replay(tmp_path):
    folder = tmp_path / "trial"
    original = filing(3, BASE)
    updated = filing(8, "公告\n" + HIT, available_at=(START + 15 * MIN).isoformat())
    with ResearchStore.create(folder, "trial") as store:
        brief = BriefStore(store)
        assert commit(brief, original, updated) == 2
        assert commit(brief, updated) == 0
        with store._access() as db:
            writes = db.total_changes
            assert check(db, MU, RULE, START, START + 3 * MIN) is None
            old = check(db, MU, RULE, START, START + 4 * MIN)
            assert old["state"] == "quiet" and old["value"] == "60"
            for minute in (7, 8, 9, 14):
                assert check(db, MU, RULE, START, START + minute * MIN) == old
            new = check(db, MU, RULE, START, START + 15 * MIN)
            assert new["state"] == "review" and new["value"] == "57"
            assert new["delta_pp"] == "-3" and not new["simulated"]
            assert new["version"] == 2 and new["evidence_key"] != old["evidence_key"]
            assert new["line"] == 2 and new["quote"] == HIT
            assert new["doc_id"] != old["doc_id"] and new["url"] == updated["url"]
            assert datetime.fromisoformat(new["available_at"]) == START + 15 * MIN
            assert check(db, MU, RULE, START + 8 * MIN, END) is None
            assert check(db, "NYSE:MU", RULE, START, END) is None
            assert check(db, "MU", RULE, START, END) is None
            assert writes == db.total_changes
    with ResearchStore.open(folder, "trial") as store, store._access() as db:
        assert check(db, MU, RULE, START, END) == new
        assert check(db, MU, RULE, START, START + 7 * MIN) == old


def test_personal_threshold_is_strict_and_does_not_change_the_evidence(tmp_path):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        commit(
            brief,
            filing(
                2, "FY2027Q2 非 GAAP 毛利率指引 57.999999999998% 至 58.000000000002%。"
            ),
        )
        with store._access() as db, localcontext(prec=3):
            first = check(db, MU, RULE, START, END)
            second = check(
                db,
                MU,
                Rule(quarter=RULE.quarter, threshold="58.000000000001"),
                START,
                END,
            )
            assert first["value"] == "58" and first["state"] == "quiet"
            assert second["state"] == "review"
            assert first["evidence_key"] == second["evidence_key"]
            assert first["previous_value"] is first["delta_pp"] is None


def test_fixtures_wrong_quarters_and_unrelated_reports_do_not_replace_a_wait(tmp_path):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        commit(
            brief,
            filing(1, HIT, source="fixture"),
            filing(2, HIT, event_id="unverified"),
            filing(3, HIT, report="2026-12-15", synthetic=True),
            filing(4, HIT.replace("Q2", "Q3"), report="2026-12-16"),
            filing(5, "FY2027Q2 订单已交付。", report="2026-12-17"),
        )
        with store._access() as db:
            assert check(db, MU, RULE, START, END) is None
        commit(
            brief,
            filing(6, HIT),
            filing(9, BASE.replace("Q2", "Q3"), report="2026-12-18"),
            filing(
                10,
                BASE.replace("Q2", "Q4"),
                report="2026-12-14",
                title="撤回此前指引",
            ),
        )
        with store._access() as db:
            assert check(db, MU, RULE, START, END)["quote"] == HIT
        # An older date arriving after the current release cannot alter its delta.
        commit(brief, filing(2, BASE, report="2026-12-19", received_at=END.isoformat()))
        with store._access() as db:
            assert check(db, MU, RULE, START, END)["previous_value"] is None


@pytest.mark.parametrize(
    "correction,code",
    [
        ("FY2027Q1 毛利率实绩 62%。\n" + GAP, "wrong_scope"),
        (HIT + "\n" + BASE, "conflicting_ranges"),
        ("撤回此前毛利率指引。\n" + HIT, "withdrawn"),
        ("撤回原公告。", "withdrawn"),
        ("本次仅更新营收。", "missing_prior_claim"),
        ("FY2027Q2 业绩展望\n非 GAAP 毛利率指引为 56%–58%。", "wrong_scope"),
        ("FY2027Q2 事业部非 GAAP 毛利率指引为 56%–58%。", "wrong_scope"),
        (HIT.replace("Q2", "Q3"), "missing_prior_claim"),
    ],
)
def test_corrected_evidence_never_reuses_the_superseded_figure(
    tmp_path, correction, code
):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        commit(
            brief,
            filing(2, HIT),
            filing(5, correction, available_at=(START + 9 * MIN).isoformat()),
        )
        with store._access() as db:
            before = check(db, MU, RULE, START, START + 7 * MIN)
            after = check(db, MU, RULE, START, END)
            assert before["state"] == "review"
            assert (
                after["version"] == 2
                and after["state"] == "gap"
                and after["code"] == code
            )
            assert after["value"] is after["formula"] is None
            if GAP in correction:
                assert after["quote"] == GAP
        assert commit(brief, filing(4, BASE)) == 0
        with store._access() as db:
            assert check(db, MU, RULE, START, END) == after
