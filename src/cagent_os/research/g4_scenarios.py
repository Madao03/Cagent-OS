"""Read-only long spot scenarios for a single decision and a G1 simulated book."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Annotated

from pydantic import Field

from . import g1_market
from .contracts import Record
from .portfolio import Instrument

Amount = Annotated[Decimal, Field(ge=0, max_digits=28, decimal_places=12)]
Positive = Annotated[Decimal, Field(gt=0, max_digits=28, decimal_places=12)]


class Scenario(Record):
    """Assumptions use the instrument's currency and plan horizon unless specified."""

    valuation: Positive | None = None
    bear: Amount | None = None
    target: Amount | None = None
    bull: Amount | None = None
    stop: Amount | None = None
    buy_cost: Amount | None = None
    exit_cost: Amount | None = None
    slippage: Amount | None = None
    gap: Amount | None = None
    entry_low: Positive | None = None
    entry_high: Positive | None = None
    risk_budget: Amount | None = None
    theme_room: Amount | None = None
    unit: Positive | None = None
    cash_pct: Decimal | None = Field(
        default=None, ge=-100, max_digits=16, decimal_places=8
    )
    replacement: Instrument | None = None
    replacement_target: Amount | None = None
    replacement_cost: Amount | None = None
    target_horizon: date | None = None
    stop_horizon: date | None = None
    replacement_horizon: date | None = None


def _mark(symbol, market, now):
    """Only the visible, completed daily close can be used as an entry mark."""
    q = market.get(symbol) or {}
    days = q.get("periods", {}).get("1d", [])
    bar = days[-1] if days else {}
    mark = {
        "instrument": symbol,
        "currency": q.get("currency"),
        "source": q.get("source"),
        "as_of": q.get("as_of"),
        "available_at": bar.get("available_at"),
        "revision": bar.get("revision"),
        "price": None,
        "gap": None,
    }
    if symbol not in g1_market.SYMBOLS:
        mark["gap"] = "尚未覆盖该工具的收盘行情"
    elif (
        q.get("instrument") != symbol
        or q.get("currency") != g1_market.metadata(symbol)["currency"]
    ):
        mark["gap"] = "缺少同一工具、同一币种的行情"
    elif q.get("status") != "ok" or not mark["source"]:
        mark["gap"] = "行情过期或来源待核"
    else:
        try:
            end = datetime.fromisoformat(q["as_of"])
            price = Decimal(str(q["price"]))
            valid = (
                price.is_finite()
                and Decimal("1e-30") <= price <= 2**53
                and end == g1_market.last_closed(symbol, now)
                and bar.get("closed") is True
                and bar.get("ends_at") == q["as_of"]
                and bar.get("close") == q["price"]
                and end <= datetime.fromisoformat(mark["available_at"]) <= now
            )
        except (KeyError, ValueError, TypeError, ArithmeticError):
            valid = False
        if valid:
            mark["price"] = price
        else:
            mark["gap"] = "缺少当时可见的最新完整日收盘"
    return mark


def _inventory(book, mark, lot_id, now):
    symbol, currency, price = mark["instrument"], mark["currency"], mark["price"]
    rows = book["positions"]
    same = [p for p in rows if p["instrument"] == symbol]
    lot = next((p for p in same if p["lot_id"] == lot_id), None)
    total = next((t for t in book["totals"] if t["currency"] == currency), None)
    # No cash row means the owner has not declared a balance in this currency.
    cash = [
        p
        for p in rows
        if p["instrument"] == f"CASH:{currency}" and p["currency"] == currency
    ]
    gap = None
    if book.get("simulated") is False or any(p.get("simulated") is False for p in rows):
        gap = "只支持模拟持仓"
    elif any(datetime.fromisoformat(p["as_of"]) > now for p in same + cash):
        gap = "持仓或现金快照晚于决策时点"
    elif lot_id is not None and not lot:
        gap = "未找到原批次，不能套用其他批次"
    elif currency and any(p["currency"] != currency for p in same):
        gap = "持仓与报价币种不一致"
    elif price and any(
        p.get("price_as_of") != mark["as_of"]
        or p.get("price_source") != mark["source"]
        or p.get("price") != float(price)
        for p in same
    ):
        gap = "持仓估值与行情时点、来源或价格不一致"
    if gap:
        return {"gap": gap}
    held = sum((Decimal(p["quantity"]) for p in same), Decimal(0))
    # An unrelated mark on another clock cannot enter the denominator. The
    # selected lot can still be evaluated on its own confirmed close.
    weight = None
    if (
        price
        and total
        and total["complete"]
        and total["market_value"]
        and all(
            p["price_as_of"] == mark["as_of"]
            and p["price_source"] == mark["source"]
            and datetime.fromisoformat(p["as_of"]) <= now
            for p in rows
            if p["currency"] == currency and not p["is_cash"]
        )
    ):
        weight = 100 * held * price / Decimal(str(total["market_value"]))
    return {
        "gap": None,
        "lot": lot and lot["lot"],
        "quantity": lot and lot["quantity"],
        "cost_price": lot and lot["cost_price"],
        "unrealized_pnl": lot and lot["unrealized_pnl"] if price else None,
        "held": held,
        "cash": sum(Decimal(p["quantity"]) for p in cash) if cash else None,
        "weight_pct": weight,
    }


def _returns(s, price, gap):
    prices = [s.bear, s.target, s.bull]
    known = [p for p in prices if p is not None]
    if not gap and known != sorted(known):
        gap = "请核对保守、基准与乐观情景的顺序"
    if not gap and (
        s.entry_low is not None
        and price < s.entry_low
        or s.entry_high is not None
        and price > s.entry_high
    ):
        gap = "收盘已在计划区间外，暂停新增试算"
    if not gap and s.stop is None:
        gap = "失效时预计价格是多少？"
    if not gap and s.stop >= price:
        gap = "失效价已达到或超过收盘，需重估"
    if not gap and None in (s.buy_cost, s.exit_cost, s.slippage):
        gap = "待核买入、退出费用和失效滑点"
    if gap:
        return {"gap": gap}
    fee = s.buy_cost + s.exit_cost
    loss = price - s.stop + fee + s.slippage
    cases = []
    for label, target in zip(("保守", "基准", "乐观"), prices):
        if target is not None:
            gain = target - price - fee
            cases.append(
                {
                    "label": label,
                    "target": target,
                    "gain": gain,
                    "ratio": gain / loss if gain > 0 else None,
                }
            )
    return {
        "gap": None if cases else "缺少目标价，暂只看下行",
        "fee": fee,
        "loss": loss,
        "cases": cases,
        "stress": loss + s.gap if s.gap is not None else None,
    }


def _risk(s, price, inventory, returns, gap):
    # The original buy is sunk. Existing lots face only future exit costs.
    if not gap and (s.stop is None or s.stop >= price):
        gap = "待确认低于现价的失效价"
    if not gap and None in (s.exit_cost, s.slippage, s.gap):
        gap = "待核退出费用、滑点和额外跳空损失"
    if gap:
        return {"gap": gap}
    stress = price - s.stop + s.exit_cost + s.slippage + s.gap
    held = stress * inventory["held"]
    qty = inventory["quantity"]
    risk = {"lot_loss": stress * Decimal(qty) if qty else None, "held_loss": held}
    if s.risk_budget is not None and held > s.risk_budget:
        risk["over_budget_by"] = held - s.risk_budget
    if not returns.get("stress"):
        gap = returns["gap"]
    elif None in (s.risk_budget, s.theme_room, s.unit):
        gap = "待核总损失预算、主题剩余额度和交易单位"
    elif inventory["cash"] is None:
        gap = "未记录同币种现金"
    else:
        block_loss = returns["stress"] * s.unit
        blocks = min(
            max(0, s.risk_budget - held) // block_loss,
            s.theme_room // block_loss,
            inventory["cash"] // ((price + s.buy_cost) * s.unit),
        )
        risk.update(add_limit=blocks * s.unit, combined_loss=held + blocks * block_loss)
    return {**risk, "gap": gap}


def _comparison(s, mark, inventory, market, now, horizon, gap):
    """Same starting unit of the original lot, including liquidation friction."""
    price = mark["price"]
    alt = _mark(s.replacement, market, now) if s.replacement else None
    if not gap and not inventory["quantity"]:
        gap = "仅观察，未指定可替换的原批次"
    if not gap and (s.exit_cost is None or s.exit_cost >= price):
        gap = "待核原仓每单位退出费用"
    if gap:
        return {"gap": gap, "alternative": alt}
    proceeds = price - s.exit_cost
    hold = cash = replacement = None
    if s.target is not None and s.target_horizon in (None, horizon):
        hold = s.target - s.exit_cost
    if s.cash_pct is not None:
        cash = proceeds * (1 + s.cash_pct / 100)
    if not alt or s.replacement == mark["instrument"]:
        reason = "待选另一工具"
    elif alt["gap"]:
        reason = alt["gap"]
    elif alt["currency"] != mark["currency"] or alt["as_of"] != mark["as_of"]:
        reason = "替换工具的币种或收盘时点不同"
    elif alt["source"] != mark["source"] or any(
        market[s.replacement].get(k) != market[mark["instrument"]].get(k)
        for k in ("simulated", "sample", "synthetic")
    ):
        reason = "行情来源或演练口径不同"
    elif s.replacement_horizon not in (None, horizon):
        reason = "替换期限不同"
    elif None in (s.replacement_target, s.replacement_cost):
        reason = "待补替换目标价与往返费用"
    else:
        replacement = (
            proceeds * (s.replacement_target - s.replacement_cost) / alt["price"]
        )
        reason = None
    rows = []
    for label, end, missing in (
        ("持有不动", hold, "待补同期限基准价"),
        ("保留现金", cash, "待补同期现金收益率"),
        ("替换", replacement, reason),
    ):
        rows.append(
            {
                "label": label,
                "gap": missing if end is None else None,
                "return_pct": 100 * (end - price) / price if end is not None else None,
                "vs_hold_pp": 100 * (end - hold) / price
                if end is not None and hold is not None
                else None,
                "break_even": end + s.exit_cost
                if end is not None and label != "持有不动"
                else None,
            }
        )
    return {"gap": None, "alternative": alt, "rows": rows}


def _numbers(value):
    if isinstance(value, dict):
        return {k: _numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_numbers(v) for v in value]
    return float(value) if isinstance(value, Decimal) else value


def evaluate(scenario, *, instrument, lot_id, market, book, now, horizon) -> dict:
    """Freeze inputs and the applicable calculations without changing any records."""
    s = Scenario.model_validate(scenario or {})
    until = date.fromisoformat(horizon) if horizon else None
    with localcontext() as ctx:
        ctx.prec = 80
        mark = _mark(instrument, market, now)
        inventory = _inventory(book, mark, lot_id, now)
        price = mark["price"]
        gap = mark["gap"] or inventory["gap"]
        if not gap and not until:
            gap = "待确认持有期限"
        if not gap and until < now.date():
            gap = "计划已到期"
        plan_gap = gap
        if not gap and (
            s.stop_horizon not in (None, until) or s.target_horizon not in (None, until)
        ):
            plan_gap = "目标与失效须使用同一计划期限"
        returns = _returns(s, price, plan_gap)
        return _numbers(
            {
                "at": now.isoformat(),
                "horizon": horizon,
                "lot_id": lot_id,
                "book_version": book["version"],
                "simulated": True,
                "assumptions": s.model_dump(mode="json", exclude_none=True),
                "mark": mark,
                "inventory": inventory,
                "gap": gap,
                "margin_pct": 100 * (s.valuation - price) / s.valuation
                if not gap and s.valuation
                else None,
                "returns": returns,
                "risk": _risk(s, price, inventory, returns, plan_gap),
                "comparison": _comparison(s, mark, inventory, market, now, until, gap),
            }
        )
