"""One decision uses one frozen book, close and horizon. No external feeds."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from cagent_os.research.g1_market import last_closed
from cagent_os.research.g1_portfolio import G1Portfolio, PortfolioUpdate
from cagent_os.research.g4_scenarios import Scenario, evaluate
from cagent_os.research.store import ResearchStore

NOW = datetime(2026, 12, 23, 22, tzinfo=UTC)
MU, NVDA, BTC = "NASDAQ:MU", "NASDAQ:NVDA", "OKX:BTC-USDT"
HORIZON = "2027-03-31"
PLAN = {
    "valuation": 125,
    "bear": 95,
    "target": 125,
    "bull": 151,
    "stop": 90,
    "buy_cost": "0.75",
    "exit_cost": "0.25",
    "slippage": 1,
    "gap": 2,
    "risk_budget": 250,
    "theme_room": 70,
    "unit": 2,
    "cash_pct": 5,
    "replacement": NVDA,
    "replacement_target": 65,
    "replacement_cost": 1,
}


def _quote(symbol, price, currency="USD"):
    end = last_closed(symbol, NOW).isoformat()
    bar = {
        "closed": True,
        "ends_at": end,
        "available_at": NOW.isoformat(),
        "close": price,
        "revision": 2,
    }
    return {
        "instrument": symbol,
        "currency": currency,
        "status": "ok",
        "source": "演练",
        "as_of": end,
        "price": price,
        "periods": {"1d": [bar]},
    }


@pytest.fixture
def snapshot(tmp_path):
    market = {
        MU: _quote(MU, 100),
        NVDA: _quote(NVDA, 50),
        BTC: _quote(BTC, 60000, "USDT"),
    }
    mu = {"instrument": MU, "currency": "USD", "cost_price": 85}
    rows = [
        mu | {"lot": "底仓", "quantity": 2},
        mu | {"lot": "增量仓", "quantity": 10},
        {"instrument": "CASH:USD", "currency": "USD", "quantity": 750},
        {"instrument": "CASH:USDT", "currency": "USDT", "quantity": 8000},
    ]
    with ResearchStore.create(tmp_path / "book", "training") as store:
        book = G1Portfolio(store)
        book.submit(
            "a",
            PortfolioUpdate(
                request_id="initial",
                expected_version=0,
                format="json",
                content=json.dumps(
                    [r | {"as_of": "2024-10-01T10:00:00Z"} for r in rows]
                ),
            ),
        )
        return {
            "book": book.snapshot("a", market, now=NOW),
            "market": market,
            "instrument": MU,
            "lot_id": 2,
            "horizon": HORIZON,
            "now": NOW,
        }


def test_separate_cost_basis_and_forward_risk_for_the_exact_lot(snapshot):
    before = deepcopy(snapshot)
    result = evaluate(Scenario(**PLAN), **snapshot)
    assert snapshot == before
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["simulated"] and result["book_version"] == 4
    assert result["mark"]["revision"] == 2
    assert result["mark"]["available_at"] == NOW.isoformat()
    inventory = result["inventory"]
    assert inventory["lot"] == "增量仓" and inventory["unrealized_pnl"] == 150
    assert inventory["held"] == 12 and inventory["cash"] == 750
    assert inventory["weight_pct"] == pytest.approx(1200 * 100 / 1950)
    assert result["margin_pct"] == 20
    r = result["returns"]
    assert (r["fee"], r["loss"], r["stress"]) == (1, 12, 14)
    assert [c["gain"] for c in r["cases"]] == [-6, 24, 50]
    assert [c["ratio"] for c in r["cases"]] == [None, 2, pytest.approx(50 / 12)]
    assert result["risk"] == {
        "lot_loss": 132.5,
        "held_loss": 159,
        "add_limit": 4,
        "combined_loss": 215,
        "gap": None,
    }
    snapshot["market"][MU]["price"] = 150
    assert result["mark"]["price"] == 100


def test_unchanged_cash_replacement_have_the_same_start_and_net_exit_cost(snapshot):
    result = evaluate(PLAN, **snapshot)["comparison"]
    hold, cash, replacement = result["rows"]
    assert hold["return_pct"] == 24.75
    assert cash["return_pct"] == 4.7375
    assert cash["vs_hold_pp"] == -20.0125
    assert result["alternative"]["instrument"] == NVDA
    assert replacement["return_pct"] == 27.68
    assert replacement["vs_hold_pp"] == 2.93
    assert replacement["break_even"] == 127.93
    partial = evaluate(PLAN | {"exit_cost": None}, **snapshot)["comparison"]
    assert partial["gap"] and "rows" not in partial
    assert partial["alternative"] == result["alternative"]


def test_record_only_and_empty_watch_never_borrow_another_lot(snapshot):
    blank = evaluate(Scenario(), **{**snapshot, "horizon": None})
    assert blank["assumptions"] == {} and blank["gap"]
    assert blank["margin_pct"] is None and blank["returns"]["gap"]
    watch = evaluate(PLAN, **{**snapshot, "lot_id": None})
    assert watch["inventory"]["quantity"] is None
    assert watch["inventory"]["unrealized_pnl"] is None and watch["comparison"]["gap"]
    closed = evaluate(PLAN, **{**snapshot, "lot_id": 99})
    assert closed["inventory"]["gap"] and closed["risk"].get("lot_loss") is None
    assert closed["comparison"]["gap"]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "stale"},
        {"source": ""},
        {"as_of": "2026-12-22T21:00:00Z"},
        {"currency": "HKD"},
        {"instrument": NVDA},
        {"price": float("nan")},
        {"periods": {"1d": []}},
    ],
)
def test_no_precision_from_stale_incomplete_or_different_quotes(snapshot, change):
    snapshot["market"][MU].update(change)
    result = evaluate(PLAN, **snapshot)
    assert result["gap"] and result["mark"]["price"] is None
    assert result["inventory"].get("unrealized_pnl") is None
    assert result["returns"]["gap"] and not result["returns"].get("cases")
    assert result["risk"]["gap"] and result["comparison"]["gap"]


def test_unavailable_bar_expiry_and_different_horizons(snapshot):
    bar = snapshot["market"][MU]["periods"]["1d"][-1]
    bar["available_at"] = "2026-12-23T22:00:01Z"
    assert evaluate(PLAN, **snapshot)["gap"]
    bar["available_at"] = NOW.isoformat()
    assert evaluate(PLAN, **{**snapshot, "horizon": "2026-12-22"})["gap"]
    for key in ("target_horizon", "stop_horizon"):
        result = evaluate(PLAN | {key: "2027-04-01"}, **snapshot)
        assert result["returns"]["gap"] and result["risk"]["gap"]
    rows = evaluate(PLAN | {"replacement_horizon": "2027-04-01"}, **snapshot)[
        "comparison"
    ]["rows"]
    assert rows[0]["return_pct"] is not None and rows[-1]["return_pct"] is None


def test_future_cash_and_missing_close_availability_cannot_support_a_size(snapshot):
    snapshot["market"][MU]["periods"]["1d"][-1].pop("available_at")
    assert evaluate(PLAN, **snapshot)["mark"]["gap"]
    snapshot["market"][MU] = _quote(MU, 100)
    cash = next(
        p for p in snapshot["book"]["positions"] if p["instrument"] == "CASH:USD"
    )
    cash["as_of"] = "2026-12-23T22:00:01Z"
    result = evaluate(PLAN, **snapshot)
    assert result["inventory"]["gap"] and result["risk"].get("add_limit") is None


def test_mixed_source_in_portfolio_hides_weight_without_losing_lot_pnl(snapshot):
    row = next(p for p in snapshot["book"]["positions"] if p["lot_id"] == 1)
    row.update(instrument=NVDA, price_source="public")
    inventory = evaluate(PLAN, **snapshot)["inventory"]
    assert inventory["weight_pct"] is None and inventory["unrealized_pnl"] == 150


@pytest.mark.parametrize(
    "change", [{"status": "stale"}, {"source": "public"}, {"simulated": False}]
)
def test_no_mixed_source_or_currency_substitution(snapshot, change):
    snapshot["market"][NVDA].update(change)
    for candidate in (NVDA, MU, BTC):
        compare = evaluate(PLAN | {"replacement": candidate}, **snapshot)["comparison"]
        hold, cash, alt = compare["rows"]
        assert hold["return_pct"] and cash["return_pct"]
        assert alt["return_pct"] is None and alt["break_even"] is None and alt["gap"]
    snapshot["book"]["simulated"] = False
    assert evaluate(PLAN, **snapshot)["gap"]


def test_missing_costs_are_not_free_and_missing_valuation_does_not_block_the_trade_case(
    snapshot,
):
    for key in ("stop", "buy_cost", "exit_cost", "slippage"):
        result = evaluate(PLAN | {key: None}, **snapshot)
        assert result["returns"]["gap"] and not result["returns"].get("cases")
        assert result["risk"].get("add_limit") is None
    result = evaluate(
        PLAN | {"valuation": None, "buy_cost": 0, "exit_cost": 0, "slippage": 0},
        **snapshot,
    )
    assert (
        result["margin_pct"] is None and result["returns"]["cases"][1]["ratio"] == 2.5
    )
    assert evaluate(PLAN | {"cash_pct": None}, **snapshot)["comparison"]["rows"][1][
        "gap"
    ]


def test_new_quantity_must_fit_cash_and_both_loss_limits_after_rounding(snapshot):
    rich = PLAN | {"theme_room": 10000, "risk_budget": 10000}
    assert (
        evaluate(PLAN | {"risk_budget": 158}, **snapshot)["risk"]["over_budget_by"] == 1
    )
    for change, expected in [
        ({}, 6),
        ({"risk_budget": 158}, 0),
        ({"risk_budget": 188}, 2),
        ({"theme_room": 28}, 2),
        ({"theme_room": "27.9999"}, 0),
        ({"theme_room": "27.9999", "unit": "0.1"}, 1.9),
    ]:
        assert evaluate(rich | change, **snapshot)["risk"]["add_limit"] == expected
    for change in (
        {"gap": None},
        {"entry_high": 99},
        {"entry_low": 101},
        {"unit": None},
        {"stop": 100},
    ):
        assert evaluate(PLAN | change, **snapshot)["risk"].get("add_limit") is None
    snapshot["book"]["positions"] = [
        p
        for p in snapshot["book"]["positions"]
        if p["currency"] != "USD" or not p["is_cash"]
    ]
    assert evaluate(PLAN, **snapshot)["risk"].get("add_limit") is None


@pytest.mark.parametrize(
    "bad",
    [
        {"unit": 0},
        {"valuation": 0},
        {"buy_cost": -1},
        {"target": "nan"},
        {"trade": True},
    ],
)
def test_invalid_or_execution_fields_are_rejected(bad):
    with pytest.raises(ValidationError):
        Scenario(**bad)
