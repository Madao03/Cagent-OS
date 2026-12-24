"""Check the five comparable portfolios independently of storage and UI."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from decimal import localcontext

import pytest

from cagent_os.research.g2_strategy import P2bConfig, run_strategy
from cagent_os.research.g2_strategy_data import AMD, MU, NVDA, SPY
from cagent_os.research.g4c_compare import compare
from cagent_os.research.g4c_frames import replay


def _signal(symbol=AMD, weight=50):
    return {"instrument": symbol, "state": "triggered", "weight_pct": weight}


def _window():
    days = []
    # End-of-day 1 triggers AMD, day 2 buys it at 50, day 3 sells at 60.
    # A forecast cannot buy at 10 on day 1 or sell at 100 on day 3.
    series = {
        SPY: [(99, 100), (100, 108), (110, 112), (130, 120)],
        AMD: [(10, 15), (50, 80), (60, 100), (200, 400)],
        NVDA: [(100, 101), (150, 125), (200, 150), (100, 200)],
    }
    for i, dt in enumerate(("2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10")):
        quotes = {
            symbol: {
                "open": rows[i][0],
                "close": rows[i][1],
                "volume": 10000,
                "previous_close": rows[i - 1][1] if i else None,
            }
            for symbol, rows in series.items()
        }
        days.append(
            {
                "date": dt,
                "quotes": quotes,
                "signals": [],
                "exits": {},
                "br100_pct": 65,
                "br_change_pp": 0,
                "pause_left": 0,
            }
        )
    days[0]["signals"] = [_signal()]
    days[1]["exits"] = {AMD: "按既有退出条件退出"}
    return days


def _opinions(ai="PASS", human="include", source="model"):
    return {("2026-11-05", AMD): {"ai": ai, "human": human, "source": source}}


def _groups(days, opinions=None, fee=0, synthetic=False):
    return compare(
        days,
        _opinions() if opinions is None else opinions,
        cost_bps=fee,
        synthetic=synthetic,
    )["groups"]


def test_g2_frozen_demo_path_cost_deviation_and_counterfactuals():
    cfg, saved = P2bConfig(), []
    run = run_strategy(
        cfg,
        source="demo",
        sessions=40,
        now=datetime(2026, 12, 23, tzinfo=UTC),
        capture=saved,
    )
    days = replay(json.loads(json.dumps(saved)), cfg)
    opinions = {
        ("2026-10-29", AMD): {"source": "fixture", "ai": "PASS", "human": "skip"},
        ("2026-11-02", NVDA): {"source": "fixture", "ai": "WARN", "human": "veto"},
    }
    snapshot = deepcopy(days), deepcopy(opinions)
    result = compare(days, opinions, cost_bps=cfg.cost_bps, synthetic=True)
    assert (days, opinions) == snapshot
    assert [g["key"] for g in result["groups"]] == list("ABCDE")
    a, b, c, d, e = result["groups"]
    assert a["return_pct"] == b["return_pct"] == pytest.approx(2.594679730343327)
    assert a["fills"][0]["date"] == "2026-10-23"
    assert a["return_pct"] != run["summary"]["benchmark_pct"]
    assert [g["entries"] for g in result["groups"]] == [1, 1, 2, 1, 0]
    assert [g["trades"] for g in result["groups"]] == [1, 1, 4, 2, 0]
    for key in ("return_pct", "max_drawdown_pct"):
        assert c[key] == pytest.approx(run["summary"][key], abs=1e-10)
    assert c["fees"] == pytest.approx(run["summary"]["cost"])
    assert [r["values"]["C"] for r in result["steps"]] == pytest.approx(
        [row["equity"] for row in run["days"]]
    )
    assert d["total"] == e["total"] == 2
    assert d["return_pct"] == pytest.approx(0.0374097409354)
    assert e["return_pct"] == 0
    assert a["delta_pp"] is None
    assert b["delta_pp"] == 0
    assert c["delta_pp"] < 0 < d["delta_pp"]
    assert e["delta_pp"] < 0
    assert all(g["coverage_pct"] == 100 for g in result["groups"])
    assert sum(g["delta_pp"] for g in result["groups"][1:]) == pytest.approx(
        result["difference_pp"]
    )
    assert result["difference_pp"] == e["return_pct"] - a["return_pct"]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_same_start_cost_and_next_open_in_all_five_groups():
    days = _window()
    r = compare(days, _opinions(), cost_bps=100)
    a, b, *stocks = r["groups"]
    assert r["initial_cash"] == 100_000 and r["cost_bps"] == 100
    assert r["steps"][0]["values"] == dict.fromkeys("ABCDE", 100_000)
    for benchmark in (a, b):
        assert benchmark["return_pct"] == pytest.approx((1.2 / 1.01 - 1) * 100)
        assert benchmark["fees"] == pytest.approx(100_000 / 1.01 * 0.01)
        assert benchmark["trades"] == 1
    for group in stocks:
        purchase, sale = group["fills"]
        assert [purchase["side"], sale["side"]] == ["buy", "sell"]
        assert [purchase["price"], sale["price"]] == [50, 60]
        assert purchase["qty"] == sale["qty"] == pytest.approx(50000 / 1.01 / 50)
        assert (
            purchase["signal_date"] == "2026-11-05"
            and sale["signal_date"] == "2026-11-06"
        )
        assert sale["date"] == "2026-11-09"
        assert sale["reason"] == "按既有退出条件退出"
        gross = 50000 / 1.01 * 1.2
        assert group["fees"] == pytest.approx(0.01 * (50000 / 1.01 + gross))
        assert group["return_pct"] == pytest.approx(
            100 * ((50000 + gross * 0.99) / 100000 - 1)
        )
        assert group["max_drawdown_pct"] == pytest.approx(
            100 * ((50000 + gross * 0.99) / (50000 + 50000 / 1.01 * 1.6) - 1)
        )


@pytest.mark.parametrize(
    ("ai", "human", "expected"),
    [
        ("PASS", "skip", (10, 0)),
        ("PASS", "veto", (10, 0)),
        ("VETO", "include", (0, 10)),
        ("WARN", "include", (0, 10)),
        ("WARN", "skip", (0, 0)),
        ("VETO", "veto", (0, 0)),
    ],
)
def test_manual_override_is_explicit_and_symmetric(ai, human, expected):
    *_, d, e = _groups(_window(), _opinions(ai, human))
    assert (d["return_pct"], e["return_pct"]) == expected
    assert d["coverage_pct"] == e["coverage_pct"] == 100
    assert e["delta_pp"] == expected[1] - expected[0]


@pytest.mark.parametrize(
    ("source", "synthetic", "allowed"),
    [
        ("model", False, True),
        ("fixture", False, False),
        ("fixture", True, True),
        ("rule", True, False),
        ("rule", False, False),
        ("missing", True, False),
    ],
)
def test_provenance_controls_ai_and_joint_decision(source, synthetic, allowed):
    *_, d, e = _groups(_window(), _opinions(source=source), synthetic=synthetic)
    for group in d, e:
        assert group["complete"] is allowed
        assert group["return_pct"] == (10 if allowed else None)
        assert group["covered"] == int(allowed)


@pytest.mark.parametrize(
    ("ai", "human", "d_valid"),
    [
        ("PASS", None, True),
        ("PASS", "unknown", True),
        (None, "include", False),
        ("tbd", "skip", False),
    ],
)
def test_missing_decision_is_not_a_zero(ai, human, d_valid):
    r = compare(_window(), _opinions(ai, human), cost_bps=0)
    *_, c, d, e = r["groups"]
    assert c["return_pct"] == 10 and d["complete"] is d_valid
    assert e["coverage_pct"] == 0 and e["total"] == 1
    assert (
        e["gaps"] and e["return_pct"] is e["max_drawdown_pct"] is e["delta_pp"] is None
    )
    assert r["difference_pp"] is None
    assert all(row["values"]["E"] is None for row in r["steps"][1:])


def test_opinions_match_the_date_and_instrument_and_include_nontrades():
    days = _window()
    days[1]["signals"] = [_signal(NVDA)]
    days[3]["signals"] = [_signal(MU)]
    opinions = _opinions("VETO", "skip")
    for key in [(days[0]["date"], NVDA), (days[1]["date"], AMD)]:
        opinions[key] = {"source": "model", "ai": "PASS", "human": "include"}
    *_, d, e = _groups(days, opinions)
    assert d["coverage_pct"] == e["coverage_pct"] == 50
    assert d["covered"] == 1 and e["total"] == 2
    assert d["return_pct"] is e["return_pct"] is None


def test_observation_without_an_execution_day_is_never_counted_as_traded():
    days = _window()
    days[0]["signals"][0]["state"] = "locked"
    days[-1]["signals"] = [_signal()]
    *_, c, d, e = _groups(days)
    assert c["trades"] == 0 and c["return_pct"] == 0
    for group in d, e:
        assert (
            group["total"] == 0 and group["coverage_pct"] is group["return_pct"] is None
        )


def test_timing_is_fixed_before_the_open_and_only_rebalanced_on_tier_changes():
    days = _window()
    for row in days:
        row["signals"] = []
        row["timing"] = {
            "br_low_pct": 40,
            "br_high_pct": 70,
            "medium_slots": 1,
            "high_slots": 2,
        }
    days[0]["br100_pct"] = 40
    days[1]["br100_pct"] = 70
    days[2]["br100_pct"] = 39
    _, b, *_ = _groups(days)
    assert [f["side"] for f in b["fills"]] == ["buy", "buy", "sell"]
    assert [f["qty"] for f in b["fills"]] == pytest.approx(
        [500, 50000 / 110, 500 + 50000 / 110]
    )
    assert b["return_pct"] == pytest.approx(
        ((500 + 50000 / 110) * 130 / 100000 - 1) * 100
    )


def test_pause_blocks_new_exposure_without_forcing_an_exit():
    days = _window()
    days[0]["signals"] = []
    days[0]["pause_left"] = 2
    days[1]["pause_left"] = 1
    a, b, *_ = _groups(days)
    assert (
        a["fills"][0]["date"] == "2026-11-06" and b["fills"][0]["date"] == "2026-11-10"
    )
    days[0]["pause_left"] = 0
    a, b, *_ = _groups(days)
    assert a["return_pct"] == b["return_pct"] and b["trades"] == 1


def test_whole_orders_precede_buys_and_no_margin_is_used():
    days = _window()
    days[0]["signals"] = [_signal(AMD, 100)]
    days[1]["signals"] = [_signal(NVDA, 100)]
    c = _groups(days)[2]
    first, second, third = c["fills"]
    assert first["qty"] == 2000 and second["qty"] == 2000
    assert third["qty"] == 600
    assert second["date"] == third["date"] == days[2]["date"]
    assert c["fees"] == 0 and c["return_pct"] == 20


@pytest.mark.parametrize(
    ("instrument", "field", "value", "affected"),
    [
        (SPY, "close", None, "AB"),
        (SPY, "previous_close", 99, "AB"),
        (AMD, "previous_close", None, "CDE"),
        (AMD, "open", 0, "CDE"),
        (AMD, "volume", 0, "CDE"),
        (AMD, "close", float("nan"), "CDE"),
        (AMD, "previous_close", 15.1, "CDE"),
        (AMD, "open", float("inf"), "CDE"),
    ],
)
def test_missing_price_or_restatement_stops_affected_groups(
    instrument, field, value, affected
):
    days = _window()
    days[1]["quotes"][instrument][field] = value
    report = compare(days, _opinions(), cost_bps=10)
    for g in report["groups"]:
        if g["key"] in affected:
            assert g["gaps"] and not g["complete"]
            assert g["return_pct"] is g["max_drawdown_pct"] is g["delta_pp"] is None
        else:
            assert g["complete"]
    assert report["difference_pp"] is None
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("key", ["br100_pct", "br_change_pp", "pause_left"])
def test_missing_market_state_blocks_active_groups(key):
    days = _window()
    days[1][key] = None
    a, *active = _groups(days)
    assert a["complete"] and all(g["return_pct"] is None for g in active)


def test_same_close_cannot_change_an_earlier_transaction_and_last_day_never_opens():
    days = _window()
    before = compare(days, _opinions(), cost_bps=10)
    days[-1]["quotes"][SPY]["close"] = 500
    days[-1]["signals"] = [_signal(MU)]
    after = compare(days, _opinions(), cost_bps=10)
    assert before["steps"][:-1] == after["steps"][:-1]
    assert before["groups"][0]["fills"] == after["groups"][0]["fills"]
    # The last SPY mark *does* change B and hence C minus B. Every other
    # stock-path field and the D/C and E/D differences must remain identical.
    b, c = after["groups"][1:3]
    assert before["groups"][2]["delta_pp"] != c["delta_pp"]
    assert before["groups"][2] | {"delta_pp": c["return_pct"] - b["return_pct"]} == c
    assert before["groups"][3:] == after["groups"][3:]


def test_invalid_windows_fail_closed_without_skipping_a_session():
    for days in ([], _window()[:1]):
        assert all(not g["complete"] for g in _groups(days))
    for days in (_window()[::-1], _window()[::2], 2 * _window()[:1]):
        with pytest.raises(ValueError):
            _groups(days)
    days = _window()
    days[0]["signals"].append(_signal())
    with pytest.raises(ValueError):
        _groups(days)


@pytest.mark.parametrize("fee", [-1, 501, True, float("nan"), float("inf")])
def test_cost_must_be_the_same_valid_p2b_rate(fee):
    with pytest.raises(ValueError):
        _groups(_window(), fee=fee)


def test_external_decimal_precision_does_not_change_cash_or_fees():
    reference = _groups(_window(), fee=10)
    with localcontext() as ctx:
        ctx.prec = 4
        assert _groups(_window(), fee=10) == reference


def test_incomplete_original_replay_cannot_silently_drop_later_exits():
    days = _window()
    days[1]["equity"] = None
    a, b, *active = _groups(days, _opinions("VETO", "skip"))
    assert a["complete"] and b["complete"]
    for group in active:
        assert group["return_pct"] is None
        assert any("退出" in reason for reason in group["gaps"])


@pytest.mark.parametrize("weight", [0, -1, 101, None, float("inf")])
def test_unusable_weights_do_not_consume_cash(weight):
    days = _window()
    days[0]["signals"][0]["weight_pct"] = weight
    for group in _groups(days)[2:]:
        assert group["return_pct"] is None and not group["fills"]


def test_matched_spy_uses_c_dates_all_in_budgets_and_same_cost_both_ways():
    days = _window()
    result = compare(days, {}, cost_bps=20)
    matched = result["matched_spy"]
    assert matched["return_pct"] == pytest.approx(50 * (110 / 100 * 0.998 / 1.002 - 1))
    assert matched["timing_and_size_pp"] + matched["selection_pp"] == pytest.approx(
        result["groups"][2]["delta_pp"]
    )
    days[2]["quotes"][SPY]["open"] = None
    assert compare(days, {}, cost_bps=20)["matched_spy"] is None
    days = _window()
    days[1]["exits"] = {}
    assert compare(days, {}, cost_bps=20)["matched_spy"] is None


def test_matched_spy_70_day_lesson_matches_independent_review():
    tape = []
    cfg = P2bConfig()
    run_strategy(
        cfg,
        source="demo",
        sessions=70,
        now=datetime(2026, 12, 18, tzinfo=UTC),
        capture=tape,
    )
    result = compare(replay(tape, cfg), {}, cost_bps=cfg.cost_bps)
    assert result["matched_spy"] == pytest.approx(
        {
            "return_pct": 0.05630445337,
            "timing_and_size_pp": -4.52977326829,
            "selection_pp": -0.75556999586,
        }
    )
