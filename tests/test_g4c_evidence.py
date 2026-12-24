"""Reproduce the v3 example from isolated G2 frames with no external data."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research import g2_analysis, g2_local_model
from cagent_os.research.g2_strategy import P2bConfig, run_strategy
from cagent_os.research.g2_strategy_data import AMD, MU, NVDA
from cagent_os.research.g4c_evidence import binding, fixture, validate

NOW = datetime(2026, 12, 23, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture(scope="module")
def days():
    run = run_strategy(P2bConfig(), source="demo", sessions=70, now=NOW)
    return [dict(day, version=run["version"]) for day in run["days"]]


def _inspect(days, changes, *, synthetic=True):
    record = fixture(days)[0] | changes
    _, rows = validate(days, [record], synthetic=synthetic)
    return rows[0]


def _signal(day):
    return next(s for s in day["signals"] if s["state"] == "triggered")


def test_known_schedule_is_frozen_without_fills_or_later_prices(days):
    cases = fixture(days)
    assert [(x["date"], x["instrument"]) for x in cases] == [
        ("2026-10-29", AMD),
        ("2026-11-02", NVDA),
        ("2026-12-17", MU),
    ]
    altered = deepcopy(days)
    for d in altered:
        d.update(equity=1, drawdown_pct=-99.9, positions=[], cash=2)
        for signal in d["signals"]:
            signal["responses"] = [{"note": "未来意见"}]
    assert fixture(altered) == cases
    pivot = next(i for i, d in enumerate(altered) if d["date"] == cases[0]["date"])
    assert fixture(altered[: pivot + 1]) == cases[:1]
    opinions, rows = validate(days, cases, synthetic=True)
    assert [(r["ai"], r["human"], r["eligible"]) for r in rows] == [
        ("PASS", "skip", True),
        ("WARN", "veto", True),
        (None, None, False),
    ]
    assert opinions[("2026-11-02", NVDA)] == {
        "ai": "WARN",
        "human": "veto",
        "source": "fixture",
    }
    assert rows[0]["initial"] == "include" and rows[1]["initial"] == "include"
    assert "稀释" in rows[1]["reason"]
    assert rows[0]["next_open"] == "2026-10-30T13:30:00+00:00"
    assert rows[1]["next_open"] == "2026-11-03T14:30:00+00:00"
    assert rows[2]["quote"] is None and rows[2]["initial"] == "include"
    assert any("收盘" in reason for reason in rows[2]["gaps"])
    assert any("开盘" in reason for reason in rows[2]["gaps"])
    assert cases[2]["quote"] not in str(rows)


def test_wrong_day_rule_lock_or_price_revision_can_never_reuse_a_review(days):
    original = fixture(days)[0]
    for key in ("date", "instrument", "version", "signal_date", "candidate_id"):
        r = _inspect(days, {key: "another"})
        assert r["source"] == "missing" and r["ai"] is None and r["gaps"]
    day = deepcopy(next(d for d in days if d["date"] == original["date"]))
    signal = _signal(day)
    assert binding(day, signal)["candidate_id"] == original["candidate_id"]
    for update in (
        {"version": "v2"},
        {"br100_pct": 2},
        {"members": [AMD]},
        {"revision": 99},
    ):
        assert binding(day | update, signal)["candidate_id"] != original["candidate_id"]
    signal["price_revision"] += 1
    _, rows = validate([day], [original], synthetic=True)
    assert rows[0]["ai"] is None and rows[0]["quote"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", ""),
        ("doc_id", None),
        ("locator", "  "),
        ("quote", ""),
        ("quote", "替换原文"),
        ("revision", 2),
        ("revision", True),
        ("published_at", "2026-09-29T19:59:59Z"),
        ("published_at", "2026-10-26T20:03:00Z"),
        ("received_at", "2026-10-26T20:04:00Z"),
        ("received_at", "2026-10-30T10:00:00Z"),
        ("available_at", "2026-10-29T20:00:00.000001Z"),
        ("received_at", "2026-10-26T20:02:00"),
        ("available_at", "invalid"),
        ("available_at", "0001-01-01T00:00:00+08:00"),
        ("published_at", "9999-12-31T23:59:59-08:00"),
    ],
)
def test_document_must_be_complete_and_visible_at_close(days, field, value):
    row = _inspect(days, {field: value})
    assert row["initial"] == "include"
    assert row["quote"] is row["ai"] is row["human"] is None
    assert row["gaps"]


def test_aware_equivalent_clocks_include_close_but_exclude_next_open(days):
    stamp = "2026-10-30T04:00:00+08:00"
    row = _inspect(
        days,
        {
            "published_at": stamp,
            "received_at": stamp,
            "available_at": stamp,
            "human_at": "2026-10-30T13:29:59.999999Z",
        },
    )
    assert row["ai"] == "PASS" and row["human"] == "skip"
    prior = _inspect(days, {"published_at": "2026-09-29T20:00:00Z"})
    assert prior["ai"] == "PASS"
    for field in ("initial_at", "human_at"):
        row = _inspect(days, {field: "2026-10-30T13:30:00Z"})
        assert row["ai"] == "PASS" and row["human"] is None and row["gaps"]


@pytest.mark.parametrize(
    "change",
    [
        {"ai_at": "2026-10-29T20:30:59Z"},
        {"ai_at": "2026-10-30T13:30:00Z"},
        {"ai_at": None},
        {"ai": "MAYBE"},
        {"ai_reason": " "},
        {"model": ""},
        {"source": "model"},
        {"source": "browser"},
    ],
)
def test_missing_review_is_not_a_veto(days, change):
    row = _inspect(days, change)
    assert row["ai"] is row["human"] is None and row["gaps"]


@pytest.mark.parametrize(
    "change",
    [
        {"initial": "other"},
        {"initial_at": "2026-10-30T15:00:00Z"},
        {"human_at": "2026-10-29T20:44:59Z"},
        {"human_at": "2026-10-29T20:45:01"},
        {"human": "pending"},
        {"reason": "  "},
    ],
)
def test_missing_personal_review_keeps_valid_ai(days, change):
    row = _inspect(days, change)
    assert row["ai"] == "PASS"
    assert row["human"] is row["reason"] is None and row["gaps"]


def test_rules_or_passage_selection_cannot_supply_model_verdict(days):
    row = _inspect(
        days,
        {"source": "rule", "rule_grade": "WARN", "model": g2_analysis.MODEL},
        synthetic=False,
    )
    assert row["rule_grade"] == "WARN" and row["ai"] is row["human"] is None
    assert _inspect(days, {}, synthetic=False)["ai"] is None
    for model in (
        "rule-v1",
        "合成审查",
        "本机分类",
        g2_analysis.MODEL,
        g2_local_model.MODEL,
    ):
        row = _inspect(
            days,
            {"source": "model", "model": model, "doc_id": "archived-doc-1"},
            synthetic=False,
        )
        assert row["ai"] is row["human"] is None
    assert (
        _inspect(days, {"source": "model", "model": "test-v1"}, synthetic=False)["ai"]
        is None
    )


def test_late_addendum_cannot_overwrite_previous_conclusions(days):
    original = fixture(days)[0]
    early = validate(days, [original], synthetic=True)
    for field in ("published_at", "received_at", "available_at", "ai_at", "human_at"):
        later = original | {
            field: "2026-10-30T13:31:00Z",
            "ai": "VETO",
            "human": "veto",
        }
        assert validate(days, [later, original], synthetic=True) == early
    assert validate(days, [original, original], synthetic=True) == early
    _, conflict = validate(days, [original, original | {"ai": "VETO"}], synthetic=True)
    assert conflict[0]["ai"] is None and conflict[0]["gaps"]


def test_model_and_personal_votes_have_distinct_effects_without_rewriting_one_another(
    days,
):
    # Only exercise the internal record contract. No model or provider is invoked.
    card = {
        "source": "model",
        "model": "test-v1",
        "doc_id": "archived-doc-1",
        "ai": "VETO",
        "human": "include",
        "reason": "已核实，按原计划保留。",
    }
    row = _inspect(days, card, synthetic=False)
    assert row["ai"] == "VETO" and row["human"] == "include"


def test_market_availability_and_expiry_constrain_the_whole_selection(days):
    for field in ("pool", "instrument", "member", "expiry", "trigger"):
        day = deepcopy(next(d for d in days if d["date"] == "2026-10-29"))
        sig = _signal(day)
        late = "2026-10-29T20:55:00Z"
        if field == "pool":
            day["available_at"] = late
        elif field == "instrument":
            sig["observed_at"] = late
        elif field == "member":
            day["member_details"][0]["observed_at"] = late
        elif field == "expiry":
            sig["expiry_date"] = "2026-10-28"
        else:
            sig["trigger_date"] = "2026-10-28"
        row = _inspect([day], {})
        assert row["initial"] is row["ai"] is row["human"] is None
