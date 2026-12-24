"""Single-decision review using only its frozen 04A inputs and simulated reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, Decimal, localcontext

from . import g1_market
from .g4b_reconcile import project


def _time(value: str | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def _amount(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _number(value):
    if not isinstance(value, Decimal):
        return value
    # Keep small non-zero marks distinct from zero while limiting repeating ratios.
    exponent = min(-12, value.adjusted() - 11)
    if value.as_tuple().exponent < exponent:
        value = value.quantize(Decimal(1).scaleb(exponent))
    if not value:
        return "0"
    digits = format(value, "f")
    return digits.rstrip("0").rstrip(".") if "." in digits else digits


def _frozen_price(mark, instrument, started):
    """Both the close and its availability must predate confirmation."""
    if not mark or mark.get("gap") or mark.get("instrument") != instrument:
        return None
    try:
        price = Decimal(str(mark["price"]))
        end = _time(mark["as_of"])
        if (
            price.is_finite()
            and price > 0
            and mark["source"]
            and mark["currency"] == g1_market.metadata(instrument)["currency"]
            and end == g1_market.last_closed(instrument, started)
            and end <= _time(mark["available_at"]) <= started
        ):
            return price
    except (ValueError, KeyError, TypeError, ArithmeticError):
        pass
    return None


def _category(choice, execution):
    if execution["pending"] or execution["state"] == "mismatch":
        return "pending"
    if choice in {"skip", "reject", "abandon", "study"}:
        return choice
    if execution["fills"]:
        return "executed"
    if execution["orders"]:
        return "unfilled"
    return "hold" if choice == "hold" else "waiting"


def _midnight(day):
    # The deadline is the first instant of the UTC date, as in 04A monitoring.
    return datetime.combine(date.fromisoformat(day), time.min, UTC) if day else None


def _deviation(plan, execution):
    """Compare like sides only. Order prices are weighted by their actual fills."""
    orders, fills = execution["orders"], execution["fills"]
    sides = {order["side"] for order in orders}
    same_side = None
    if plan.get("side") and sides:
        same_side = sides == {plan["side"]}
    target = _amount(plan.get("qty"))
    limit = _amount(plan.get("price"))
    ordered = sum(Decimal(o["qty"]) for o in orders) if orders else None
    pending = execution["pending"] or execution["state"] == "mismatch"
    filled = _amount(execution["filled"]) if orders and (fills or not pending) else None
    deadline = _midnight(plan.get("expires_on"))
    late = None
    if deadline and filled is not None:
        late = sum(
            (Decimal(f["qty"]) for f in fills if _time(f["at"]) >= deadline), Decimal(0)
        )
    average = vs_plan = vs_order = None
    if filled and len(sides) == 1:
        gross = sum(Decimal(f["qty"]) * Decimal(f["price"]) for f in fills)
        average = gross / filled
        if limit is not None and same_side:
            vs_plan = average - limit
        prices = {o["order_id"]: _amount(o.get("price")) for o in orders}
        if all(prices.get(f["order_id"]) is not None for f in fills):
            ref = sum(Decimal(f["qty"]) * prices[f["order_id"]] for f in fills)
            vs_order = (gross - ref) / filled
    if filled is not None:
        summary = f"委托 {_number(ordered)}，成交 {_number(filled)}，未成 {_number(ordered - filled)}"
    elif orders:
        summary = f"委托 {_number(ordered)}，成交量未知"
    else:
        summary = "尚无委托回报"
    if same_side is False:
        summary += "，方向与事前计划不符"
    if late:
        summary += f"，其中 {_number(late)} 在等待截止后成交"
    if pending:
        summary += "，待核对"
    return {
        "planned_qty": _number(target),
        "ordered_qty": _number(ordered),
        "filled_qty": _number(filled),
        "vs_order_qty": _number(filled - ordered) if filled is not None else None,
        "vs_plan_qty": _number(filled - target)
        if filled is not None and same_side and target
        else None,
        "average_price": _number(average),
        "vs_order_price": _number(vs_order),
        "vs_plan_price": _number(vs_plan),
        "side_match": same_side,
        "late_qty": _number(late),
        "summary": summary,
    }


def _closing_report(events, deadline, known_at, gaps):
    reports = [
        event
        for event in events
        if event["kind"] == "outcome"
        and _time(event["at"]) == deadline
        and _time(event["ingested_at"]) <= known_at
    ]
    if len(reports) != 1:
        gaps.append("期末回报有冲突，请更正" if reports else "缺同一截止时点的期末回报")
        return {}
    return reports[0]


def _benchmark(result, frame, plan, report, started):
    name, gaps = result["benchmark"], result["gaps"]
    mark = frame["evaluation"]["mark"]
    if not name:
        gaps.append("未事先指定基准")
        return None
    if name in {"现金", "CASH:" + str(mark.get("currency"))}:
        if result["cash_pct"] is None:
            gaps.append("缺同期现金净收益率")
        return result["cash_pct"]

    base = frame.get("benchmark_mark") or {}
    start = _frozen_price(base, name, started)
    if (
        start is not None
        and result["start_price"] is not None
        and (
            mark["currency"] != base["currency"]
            or mark["source"] != base["source"]
            or _time(mark["as_of"]) != _time(base["as_of"])
        )
    ):
        start = None
    end = _amount(report.get("benchmark_price"))
    assumed, reported = (
        _amount(plan.get("benchmark_cost")),
        _amount(report.get("benchmark_cost")),
    )
    cost = assumed if assumed is not None else reported
    result.update(benchmark_start=start, benchmark_end=end, benchmark_cost=cost)
    if assumed is not None and reported is not None:
        result["benchmark_cost_delta"] = reported - assumed
    if start is None:
        gaps.append("缺决策时已可见、同币种同收盘的基准起点")
    prices = [(start, result["start_price"]), (end, result["end_price"])]
    if name == mark.get("instrument") and any(
        left != right
        for left, right in prices
        if left is not None and right is not None
    ):
        gaps.append("同一工具的标的与基准价格不一致")
    if end is None:
        gaps.append("缺基准期末价")
    if cost is None:
        gaps.append("缺基准每单位往返费用")
    if None not in (start, end, cost):
        return 100 * (end - cost - start) / start
    return None


def _cash_end(cash, fills, rate, started, deadline, gaps):
    """Prorate the agreed simple cash return over each interval between fills."""
    elapsed_cash = Decimal(0)
    previous = started
    tick = timedelta(microseconds=1)
    for fill in fills:
        when = _time(fill["at"])
        if not previous <= when <= deadline:
            gaps.append("成交与决策期限不符")
            return None
        elapsed_cash += cash * ((when - previous) // tick)
        gross = Decimal(fill["qty"]) * Decimal(fill["price"])
        cash += (gross if fill["side"] == "sell" else -gross) - Decimal(fill["fee"])
        if cash < 0:
            gaps.append("成交及费用超出事前投入的现金")
            return None
        previous = when
    elapsed_cash += cash * ((deadline - previous) // tick)
    if not elapsed_cash:
        return cash
    if rate is None:
        gaps.append("缺期间现金净收益率")
        return None
    return cash + elapsed_cash * rate / 100 / ((deadline - started) // tick)


def _compare(result, decision, execution, plan, report, started, deadline):
    active = decision["active"]
    frame, gaps = active["frame"], result["gaps"]
    lot = frame.get("lot")
    mark = frame["evaluation"]["mark"]
    capital_cash = _amount(plan.get("capital")) or Decimal(0)
    initial = _amount(lot["quantity"]) if lot else Decimal(0)
    start, end = result["start_price"], result["end_price"]
    if (
        (lot or {}).get("lot_id") != decision["lot_id"]
        or lot
        and (
            lot["instrument"] != decision["instrument"]
            or lot["currency"] != mark.get("currency")
        )
        or initial != _amount(execution["opening"])
    ):
        gaps.append("期初批次、币种或数量不符")
        return
    if lot and lot.get("as_of") and _time(lot["as_of"]) > started:
        gaps.append("期初持仓快照晚于决定时点")
        return
    rate = result["cash_pct"]
    capital = capital_cash
    if initial and start is not None:
        capital += initial * start
    if capital and (not initial or start is not None):
        result["capital"] = capital
        if not initial and not execution["fills"] and not gaps and rate is not None:
            result["cash_result"] = capital * rate / 100
    if start is None:
        gaps.append("缺决策时可见的标的起始价")
    benchmark = _benchmark(result, frame, plan, report, started)
    if end is None:
        gaps.append("缺标的期末价")
    if not initial and not capital and execution["fills"]:
        gaps.append("缺事前投入本金")
    if execution["fills"] and result["category"] != "executed":
        gaps.append("执行与决定状态待核")
    if (not initial or capital_cash) and rate is None:
        gaps.append("缺不动方案的现金净收益率")
    exit_cost = _amount(active["terms"]["scenario"].get("exit_cost"))
    if (initial or _amount(execution["position"])) and exit_cost is None:
        gaps.append("缺每单位退出费用")
    if gaps:
        return
    net = end - (exit_cost or 0)
    hold = rate
    if initial:
        hold_end = initial * net + capital_cash + capital_cash * (rate or 0) / 100
        hold = 100 * (hold_end - capital) / capital
    if result["category"] == "executed":
        cash = _cash_end(
            capital_cash, execution["fills"], rate, started, deadline, gaps
        )
        if cash is None:
            return
        actual_end = cash + Decimal(execution["position"]) * net
        actual = 100 * (actual_end - capital) / capital
        result.update(
            actual_pct=actual,
            vs_hold_pp=actual - hold,
            vs_benchmark_pp=actual - benchmark,
        )
    else:
        result["opportunity_cost_pp"] = benchmark - hold
    result.update(hold_pct=hold, benchmark_pct=benchmark)


def evaluate(
    decision,
    events,
    execution,
    *,
    at: datetime,
    known_at: datetime,
    anchor_gap: str | None = None,
) -> dict:
    """Review one confirmed revision. Late receipts may clarify a past deadline."""
    active = decision["active"]
    terms = active["terms"]
    plan = terms.get("execution") or {}
    started = _time(active["at"])
    deadline = _midnight(terms.get("horizon"))
    due = bool(deadline and started < deadline <= at)
    if due:
        # The live projection can include newer receipts or activity after expiry.
        execution = project(
            events, opening=execution["opening"], at=deadline, known_at=known_at
        )
        if anchor_gap:
            execution["gaps"].append(anchor_gap)
            execution["state"] = "mismatch"
    with localcontext(Context(prec=100)):
        gaps = list(execution["gaps"])
        result = {
            "due": due,
            "horizon": terms.get("horizon"),
            "category": _category(active["choice"], execution),
            "deviation": _deviation(plan, execution),
            "gaps": gaps,
            "method": (
                "期初批次市值加投入现金。按模拟成交扣费，余仓按期末价扣退出费，"
                "现金按持有时长折算单利。价格基准扣每单位往返费用。未参与的机会成本为基准减不动。"
            ),
            "benchmark": terms.get("benchmark"),
            "start_price": _frozen_price(
                active["frame"]["evaluation"]["mark"], decision["instrument"], started
            ),
            "fees": execution["fees"] if execution["fills"] else None,
            "cash_pct": _amount(terms["scenario"].get("cash_pct")) if due else None,
            "cash_result": None,
            "actual_pct": None,
            "hold_pct": None,
            "benchmark_pct": None,
            "vs_hold_pp": None,
            "vs_benchmark_pp": None,
            "opportunity_cost_pp": None,
            "benchmark_start": None,
            "benchmark_end": None,
            "benchmark_cost": None,
            "benchmark_cost_delta": None,
            "end_price": None,
            "low": None,
            "capital": None,
        }
        if not deadline or deadline <= started:
            gaps.append("缺有效的事前期限")
        elif due:
            report = _closing_report(events, deadline, known_at, gaps)
            result.update(
                end_price=_amount(report.get("price")), low=_amount(report.get("low"))
            )
            _compare(result, decision, execution, plan, report, started, deadline)
        return {key: _number(value) for key, value in result.items()}
