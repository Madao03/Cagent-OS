"""Offline one-lot reviews. All quotes, balances and reports are synthetic."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.g4b_outcomes import evaluate
from cagent_os.research.g4b_reconcile import project

BTC = "OKX:BTC-USDT"
ETH = "OKX:ETH-USDT"
START = datetime(2026, 10, 1, tzinfo=UTC)
END = START + timedelta(days=28)


def _mark(instrument, price):
    return {
        "instrument": instrument,
        "price": price,
        "source": "演练",
        "currency": "USDT",
        "as_of": START.isoformat(),
        "available_at": START.isoformat(),
    }


def _decision(choice="reduce", lot_id=2):
    lot = (
        {
            "instrument": BTC,
            "lot_id": lot_id,
            "quantity": "10",
            "currency": "USDT",
            "cost_price": "70",
        }
        if lot_id
        else None
    )
    return {
        "instrument": BTC,
        "lot_id": lot_id,
        "active": {
            "revision": 2,
            "choice": choice,
            "at": START.isoformat(),
            "terms": {
                "benchmark": ETH,
                "horizon": END.date().isoformat(),
                "scenario": {"cash_pct": "0", "exit_cost": "0.5"},
                "execution": {
                    "side": "sell",
                    "qty": "10",
                    "price": "101",
                    "expires_on": "2026-10-08",
                    "benchmark_cost": "0.25",
                },
            },
            "frame": {
                "lot": lot,
                "evaluation": {"mark": _mark(BTC, 100)},
                "benchmark_mark": _mark(ETH, 50),
                "unchanged": "保持该批次 10 单位" if lot else "继续空仓观察",
            },
        },
    }


def _event(kind, day, *, received=None, **data):
    when = START + timedelta(days=day)
    return {
        "kind": kind,
        "event_id": kind,
        "at": when.isoformat(),
        "ingested_at": (received or when).isoformat(),
        **data,
    }


def _trade():
    return [
        _event("order", 1, side="sell", qty="10", price="100"),
        _event("fill", 2, order_id="order", qty="4", price="102", fee="2"),
        _event("cancel", 3, order_id="order", qty="6"),
        _event(
            "outcome",
            28,
            price="119",
            low="102",
            benchmark_price="55",
            benchmark_cost="0.4",
        ),
    ]


def _review(decision, events, *, at=END, known_at=END):
    rows = [dict(event, seq=i) for i, event in enumerate(events, 1)]
    opening = (decision["active"]["frame"]["lot"] or {}).get("quantity", "0")
    execution = project(rows, opening=opening, at=at, known_at=known_at)
    before = deepcopy((decision, rows, execution))
    result = evaluate(decision, rows, execution, at=at, known_at=known_at)
    assert (decision, rows, execution) == before
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def _no_comparison(result):
    for key in (
        "actual_pct",
        "hold_pct",
        "benchmark_pct",
        "vs_hold_pp",
        "vs_benchmark_pp",
        "opportunity_cost_pp",
    ):
        assert result[key] is None


def test_btc05_no_fill_quantity_or_return_inferred_from_claim_or_timeout():
    events = [
        _event("intent", 1),
        _event("self_report", 2),
        _event("timeout", 3),
        _trade()[-1],
    ]
    result = _review(_decision(), events)
    assert result["category"] == "pending" and result["gaps"]
    assert result["deviation"]["filled_qty"] is None
    assert result["deviation"]["vs_plan_qty"] is None
    assert result["fees"] is None
    _no_comparison(result)


def test_btc06_one_partial_sale_deducts_total_fees_once_and_marks_the_remaining_six():
    result = _review(_decision(), _trade())
    assert result["due"] and result["category"] == "executed" and not result["gaps"]
    assert result["capital"] == "1000"  # Current lot value, not original cost.
    assert result["fees"] == "2"
    assert result["actual_pct"] == "11.7"  # 4×102 − 2 + 6×118.5 = 1117
    assert result["hold_pct"] == "18.5"
    assert result["benchmark_pct"] == "9.5"
    assert result["benchmark_cost_delta"] == "0.15"
    assert result["vs_hold_pp"] == "-6.8" and result["vs_benchmark_pp"] == "2.2"
    d = result["deviation"]
    assert (d["planned_qty"], d["ordered_qty"], d["filled_qty"]) == ("10", "10", "4")
    assert d["vs_order_qty"] == d["vs_plan_qty"] == "-6"
    assert d["average_price"] == "102" and d["vs_plan_price"] == "1"
    assert d["vs_order_price"] == "2" and d["side_match"] and d["late_qty"] == "0"


def test_btc07_unfilled_first_week_keeps_cash_and_never_borrows_limit_for_start():
    decision = _decision("wait", None)
    terms = decision["active"]["terms"]
    terms["benchmark"] = "BTC-USDT 演练基准"
    terms["execution"].update(
        side="buy", capital="1000", price="100", benchmark_cost="0"
    )
    terms["scenario"].pop("exit_cost")
    decision["active"]["frame"]["benchmark_mark"] = None
    events = [
        _event(
            "order",
            0,
            side="buy",
            qty="10",
            price="100",
            expires_at="2026-10-08T00:00:00Z",
        ),
        _event("outcome", 28, low="102", price="119", benchmark_price="119"),
    ]
    result = _review(decision, events)
    assert (
        result["category"] == "unfilled"
        and result["cash_result"] == result["cash_pct"] == "0"
    )
    assert result["low"] == "102" and result["end_price"] == "119"
    assert result["deviation"]["average_price"] is None
    assert result["benchmark_start"] is None and any(
        "起点" in gap for gap in result["gaps"]
    )
    _no_comparison(result)


@pytest.mark.parametrize("choice", ["skip", "abandon", "reject", "study", "hold"])
def test_non_trades_are_separate_from_executed_results(choice):
    decision = _decision(choice, None)
    decision["active"]["terms"]["execution"] = {
        "capital": "1000",
        "benchmark_cost": "0",
    }
    result = _review(decision, [_trade()[-1]])
    assert result["category"] == choice
    assert result["opportunity_cost_pp"] == "10"
    assert result["hold_pct"] == "0" and result["actual_pct"] is None
    assert result["vs_benchmark_pp"] is None and result["vs_hold_pp"] is None


def test_late_fill_reconstructs_the_original_and_corrected_outcome_separately():
    events = _trade()
    later = END + timedelta(hours=1)
    events[1]["ingested_at"] = later.isoformat()
    original = _review(_decision(), events)
    assert original["category"] == "unfilled" and original["actual_pct"] is None
    corrected = _review(_decision(), events, known_at=later)
    assert corrected["category"] == "executed" and corrected["actual_pct"] == "11.7"
    assert _review(_decision(), events) == original


def test_horizon_excludes_new_activity_and_invisible_or_wrong_window_close():
    events = _trade()
    later = END + timedelta(days=1)
    events += [
        _event("order", 29, event_id="new", side="buy", qty="1"),
        _event("fill", 29, order_id="new", qty="1", price="2", fee="1"),
    ]
    assert _review(_decision(), events, at=later, known_at=later) == _review(
        _decision(), _trade()
    )
    before = _review(_decision(), events, at=END - timedelta(seconds=1))
    assert not before["due"] and before["end_price"] is None
    _no_comparison(before)
    events[3]["ingested_at"] = later.isoformat()
    assert _review(_decision(), events)["end_price"] is None
    assert _review(_decision(), events, known_at=later)["actual_pct"] == "11.7"
    events[3]["at"] = (END - timedelta(seconds=1)).isoformat()
    wrong = _review(_decision(), events, known_at=later)
    assert wrong["gaps"] and wrong["end_price"] is None
    _no_comparison(wrong)


@pytest.mark.parametrize(
    "change",
    [
        {"available_at": "2026-10-01T00:00:01Z"},
        {"available_at": None},
        {"as_of": "2026-09-30T00:00:00Z"},
        {"price": None},
        {"currency": "USD"},
        {"instrument": BTC},
        {"source": "另一行情源"},
    ],
)
def test_unavailable_benchmark_cannot_be_backfilled_by_later_prices(change):
    decision = _decision()
    decision["active"]["frame"]["benchmark_mark"].update(change)
    result = _review(decision, _trade())
    assert result["gaps"] and result["benchmark_start"] is None
    _no_comparison(result)


@pytest.mark.parametrize(
    "missing",
    [
        "fee",
        "benchmark_cost",
        "price",
        "benchmark_price",
        "horizon",
        "benchmark",
        "exit_cost",
        "cash_pct",
        "start_price",
    ],
)
def test_no_precise_comparison_from_missing_inputs(missing):
    decision, events = _decision(), _trade()
    terms = decision["active"]["terms"]
    if missing == "fee":
        events[1].pop("fee")
    elif missing == "benchmark_cost":
        terms["execution"].pop("benchmark_cost")
        events[-1].pop("benchmark_cost")
    elif missing in {"price", "benchmark_price"}:
        events[-1].pop(missing)
    elif missing in {"horizon", "benchmark"}:
        terms.pop(missing)
    elif missing == "start_price":
        decision["active"]["frame"]["evaluation"]["mark"]["available_at"] = (
            END.isoformat()
        )
    else:
        terms["scenario"].pop(missing)
    result = _review(decision, events)
    assert result["gaps"]
    _no_comparison(result)


def test_cash_return_is_prorated_to_the_fill_time_and_idle_balance_only():
    decision = _decision("add", None)
    terms = decision["active"]["terms"]
    terms["execution"].update(side="buy", capital="1000")
    terms["scenario"].update(cash_pct="2", exit_cost="0")
    events = [
        _event("order", 1, side="buy", qty="5"),
        _event("fill", 14, order_id="order", qty="5", price="100", fee="0"),
        _event("outcome", 28, price="110", benchmark_price="51"),
    ]
    result = _review(decision, events)
    assert result["actual_pct"] == "6.5"  # 550 + 500 + (1000 + 500) × 1%
    assert result["hold_pct"] == "2" and result["vs_hold_pp"] == "4.5"
    assert (
        result["deviation"]["late_qty"] == "5"
        and result["deviation"]["vs_order_price"] is None
    )
    for capital in (None, "499"):
        terms["execution"]["capital"] = capital
        _no_comparison(_review(decision, events))


def test_plan_deviations_require_prior_terms_and_matching_side():
    decision = _decision()
    terms = decision["active"]["terms"]
    terms.pop("execution")
    result = _review(decision, _trade())
    d = result["deviation"]
    assert d["planned_qty"] is d["vs_plan_price"] is d["vs_plan_qty"] is None
    assert d["vs_order_price"] == "2" and d["vs_order_qty"] == "-6"
    assert result["benchmark_cost"] == "0.4" and result["benchmark_cost_delta"] is None
    terms["execution"] = {"side": "buy", "qty": "10", "price": "100"}
    d = _review(decision, _trade())["deviation"]
    assert d["side_match"] is False and d["vs_plan_qty"] is d["vs_plan_price"] is None


def test_confirmation_with_nonzero_lot_and_extra_cash_uses_the_same_capital():
    decision = _decision("add")
    terms = decision["active"]["terms"]
    terms["execution"].update(side="buy", capital="200")
    terms["scenario"].update(cash_pct="2", exit_cost="0")
    events = [
        _event("order", 0, side="buy", qty="2"),
        _event("fill", 14, order_id="order", qty="2", price="99", fee="2"),
        _event("outcome", 28, price="110", benchmark_price="51"),
    ]
    result = _review(decision, events)
    assert not result["gaps"] and result["capital"] == "1200"
    # Twelve units, plus 2 interest. Holding leaves ten units and 204 in cash.
    assert result["actual_pct"] == "10.166666666667"
    assert result["hold_pct"] == "8.666666666667"
    assert result["vs_hold_pp"] == "1.5"


def test_multiple_order_references_are_weighted_by_filled_quantity():
    events = [
        _event("order", 1, event_id="a", side="sell", qty="5", price="100"),
        _event("order", 1, event_id="b", side="sell", qty="5", price="110"),
        _event("fill", 2, event_id="f1", order_id="a", qty="3", price="101", fee="0"),
        _event("fill", 2, event_id="f2", order_id="b", qty="1", price="112", fee="0"),
        _trade()[-1],
    ]
    d = _review(_decision(), events)["deviation"]
    assert d["average_price"] == "103.75"
    assert d["vs_plan_price"] == "2.75" and d["vs_order_price"] == "1.25"


def test_conflicting_close_or_snapshot_blocks_all_numeric_comparisons():
    events = _trade()
    for conflict in (
        _event("balance", 4, qty="10"),
        _event("outcome", 28, event_id="other", price="118"),
    ):
        result = _review(_decision(), events + [conflict])
        assert result["gaps"]
        _no_comparison(result)
    pending = _review(_decision(), [events[0], _event("self_report", 2), events[-1]])
    assert pending["category"] == "pending"
    assert pending["deviation"]["filled_qty"] is None


def test_cash_benchmark_respects_currency_and_uses_net_rate():
    decision = _decision()
    terms = decision["active"]["terms"]
    terms["benchmark"] = "CASH:USDT"
    decision["active"]["frame"]["benchmark_mark"] = None
    events = _trade()
    events[-1].pop("benchmark_price")
    result = _review(decision, events)
    assert result["benchmark_pct"] == "0"
    assert result["actual_pct"] == result["vs_benchmark_pp"] == "11.7"
    terms["benchmark"] = "CASH:USD"
    _no_comparison(_review(decision, events))


def test_same_instrument_cannot_have_different_prices_at_the_same_instant():
    decision = _decision()
    decision["active"]["terms"]["benchmark"] = BTC
    decision["active"]["frame"]["benchmark_mark"] = _mark(BTC, 100)
    _no_comparison(_review(decision, _trade()))


def test_the_current_projection_does_not_backfill_the_original_view():
    rows = [dict(event, seq=i) for i, event in enumerate(_trade(), 1)]
    later = END + timedelta(days=1)
    rows[1]["ingested_at"] = later.isoformat()
    latest = project(rows, opening="10", at=later, known_at=later)
    assert latest["filled"] == "4"
    original = evaluate(_decision(), rows, latest, at=END, known_at=END)
    assert original["deviation"]["filled_qty"] == "0"
    assert original["category"] == "unfilled" and original["actual_pct"] is None


def test_cash_result_survives_an_invisible_instrument_mark_but_comparisons_do_not():
    decision = _decision("skip", None)
    decision["active"]["terms"]["execution"]["capital"] = "1000"
    decision["active"]["frame"]["evaluation"]["mark"]["available_at"] = END.isoformat()
    result = _review(decision, [_trade()[-1]])
    assert result["cash_result"] == "0" and result["gaps"]
    _no_comparison(result)


@pytest.mark.parametrize(
    "bad_lot",
    [
        {"currency": "USD"},
        {"instrument": ETH},
        {"lot_id": 3},
        {"as_of": END.isoformat()},
    ],
)
def test_wrong_lot_or_a_later_position_cannot_supply_the_starting_capital(bad_lot):
    decision = _decision()
    decision["active"]["frame"]["lot"].update(bad_lot)
    result = _review(decision, _trade())
    assert result["gaps"] and result["capital"] is None
    _no_comparison(result)


def test_equivalent_utc_offsets_share_the_same_frozen_close():
    decision = _decision()
    decision["active"]["frame"]["benchmark_mark"]["as_of"] = "2026-10-01T08:00:00+08:00"
    assert _review(decision, _trade())["actual_pct"] == "11.7"
