"""Paired, cash-only shadow accounts over one frozen P2b run.

No account, clock, persistence or external prices. Upstream binds opinions to
the correct owner, edition, signal and evidence cutoff. Do not backfill an
unobserved decision with a rule, a rejection, a trade or a claim of no effect.
"""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from decimal import Context, Decimal, localcontext
from math import isfinite

from .g1_market import session
from .g2_strategy_data import SPY

_LABELS = {
    "A": "固定基准",
    "B": "仅按市场择时",
    "C": "加量化筛选",
    "D": "再加 AI 过滤",
    "E": "加入人工调整",
}
_INITIAL = Decimal(100_000)
_ZERO = Decimal(0)
_ONE = Decimal(1)


class _Missing(ValueError):
    """No defensible valuation after a gap. Keep the earlier audit trail."""


def _number(value, reason):
    if type(value) not in (float, int) or abs(value) > 2**53 or not isfinite(value):
        raise _Missing(reason)
    return Decimal(str(value))


def _price(day, symbol, field):
    reason = (
        f"{symbol} 缺有效"
        + {
            "open": "开盘价",
            "close": "收盘价",
            "previous_close": "前收盘价",
            "volume": "成交量",
        }[field]
    )
    row = day.get("quotes", {}).get(symbol) or {}
    price = _number(row.get(field), reason)
    if price <= 0 or (field != "volume" and not isfinite(2**53 / float(price))):
        raise _Missing(reason)
    return price


def _check_series(previous, day, symbol):
    if previous and _price(previous, symbol, "close") != _price(
        day, symbol, "previous_close"
    ):
        raise _Missing(f"{symbol} 前收盘价已修订")


def _timing(day):
    br = _number(day.get("br100_pct"), "缺 BR100")
    change = _number(day.get("br_change_pp"), "缺五日广度变化")
    pause = day.get("pause_left")
    if not 0 <= br <= 100 or abs(change) > 100 or type(pause) is not int or pause < 0:
        raise _Missing("广度或暂停状态无效")
    config = day.get("timing", day)
    low = _number(config.get("br_low_pct", 30), "缺择时下界")
    high = _number(config.get("br_high_pct", 50), "缺择时上界")
    medium, full = config.get("medium_slots", 5), config.get("high_slots", 8)
    if not (
        0 <= low < high <= 100
        and type(medium) is type(full) is int
        and 0 < medium <= full <= 50
    ):
        raise _Missing("择时参数无效")
    if br < low:
        return _ZERO
    return _ONE if br >= high else Decimal(medium) / full


def _votes(days, opinions, synthetic):
    """Assess every trigger with an execution session, even if a path stops early."""
    votes = {"D": {}, "E": {}}
    for day in days[:-1]:
        for signal in day.get("signals", []):
            if signal.get("state") != "triggered":
                continue
            key = (day["date"], signal["instrument"])
            if key in votes["D"]:
                raise ValueError("同一交易日同一标的存在重复触发")
            item = opinions.get(key) or {}
            source, ai, human = item.get("source"), item.get("ai"), item.get("human")
            known = source == "model" or (synthetic and source == "fixture")
            valid = known and ai in ("PASS", "WARN", "VETO")
            votes["D"][key] = ai == "PASS" if valid else None
            votes["E"][key] = (
                human == "include"
                if valid and human in ("include", "skip", "veto")
                else None
            )
    return votes


class _Book:
    """Apply prior close instructions before observing the next close."""

    def __init__(self, rate):
        self.rate = rate
        self.cash = self.equity = self.peak = _INITIAL
        self.fees = self.drawdown = self.spy_target = _ZERO
        self.shares = {}
        self.fills = []

    def _fill(self, previous, day, symbol, notional, reason):
        if not notional:
            return
        price = _price(day, symbol, "open")
        _price(day, symbol, "volume")
        held = self.shares.get(symbol, _ZERO)
        if notional > 0:
            spend = min(self.cash, notional * (1 + self.rate))
            if not spend:
                return
            net = spend / (1 + self.rate)
            qty = net / price
            self.cash -= spend
            self.shares[symbol] = held + qty
        else:
            if -notional >= held * price:
                qty = self.shares.pop(symbol)
            else:
                qty = -notional / price
                self.shares[symbol] -= qty
            net = qty * price
            self.cash += net * (1 - self.rate)
        fee = net * self.rate
        self.fees += fee
        self.fills.append(
            {
                "instrument": symbol,
                "side": "buy" if notional > 0 else "sell",
                "qty": float(qty),
                "price": float(price),
                "fee": float(fee),
                "reason": reason,
                "date": day["date"],
                "signal_date": previous["date"],
            }
        )

    def spy_open(self, previous, day, target, reason):
        if target == self.spy_target:
            return
        price = _price(day, SPY, "open")
        held = self.shares.get(SPY, _ZERO) * price
        # Target a fraction of wealth AFTER fees. The target was fixed before
        # today's execution price was known. Do not rebalance on unchanged days.
        difference = (held + self.cash) * target - held
        factor = 1 + target * self.rate * (1 if difference > 0 else -1)
        self._fill(previous, day, SPY, difference / factor, reason)
        self.spy_target = target

    def stocks_open(self, previous, day, votes):
        if "exits" not in previous or "signals" not in previous:
            raise _Missing("缺原策略信号或退出记录")
        sells = {
            s: reason for s, reason in previous["exits"].items() if s in self.shares
        }
        buys = {}
        for signal in previous["signals"]:
            if signal["state"] != "triggered":
                continue
            symbol = signal["instrument"]
            if previous["pause_left"] or not _timing(previous):
                raise _Missing(f"{symbol} 触发与暂停或广度条件冲突")
            if votes is not None:
                choice = votes[previous["date"], symbol]
                if choice is None:
                    raise _Missing(f"{previous['date']} {symbol} 缺同期有效意见")
                if not choice:
                    continue
            weight = _number(signal.get("weight_pct"), f"{symbol} 缺模拟权重")
            if not 0 < weight <= 100 or symbol in self.shares:
                raise _Missing(f"{symbol} 权重或重复持仓待核")
            buys[symbol] = self.equity * weight / 100
        # A bad leg must not leave a spurious partial set of trades for the open.
        for symbol in sorted(sells.keys() | buys.keys()):
            _check_series(previous, day, symbol)
            _price(day, symbol, "open")
            _price(day, symbol, "volume")
        for symbol, reason in sells.items():
            self._fill(
                previous,
                day,
                symbol,
                -self.shares[symbol] * _price(day, symbol, "open"),
                reason,
            )
        for symbol, amount in buys.items():
            self._fill(previous, day, symbol, amount / (1 + self.rate), "P2b 触发")

    def mark(self, day):
        self.equity = self.cash + sum(
            qty * _price(day, symbol, "close") for symbol, qty in self.shares.items()
        )
        if not isfinite(float(self.equity)):
            raise _Missing("净值超出可计算范围")
        self.peak = max(self.peak, self.equity)
        self.drawdown = min(self.drawdown, 100 * (self.equity / self.peak - 1))


def _score(key, days, rate, votes, steps):
    book = _Book(rate)
    gaps = []
    covered = 0
    previous = None
    target = _ONE
    if len(days) < 2:
        gaps.append("至少需要两个交易日才能模拟次日开盘")
    if votes == {}:
        gaps.append("没有可在下一交易日执行的触发")
    if not gaps:
        for i, day in enumerate(days):
            try:
                if key in ("A", "B"):
                    _check_series(previous, day, SPY)
                    _price(day, SPY, "close")
                    if previous:
                        book.spy_open(
                            previous,
                            day,
                            target,
                            "固定基准" if key == "A" else "市场择时",
                        )
                else:
                    for symbol in book.shares:
                        _check_series(previous, day, symbol)
                    if previous:
                        book.stocks_open(previous, day, votes)
                book.mark(day)
                if key != "A":
                    target = _timing(day)
                    if key == "B" and day["pause_left"]:
                        target = min(target, book.spy_target)
                if key in ("C", "D", "E") and "equity" in day and day["equity"] is None:
                    # G2 stops emitting reliable exits once its account halts.
                    # A path which happened to avoid the bad fill cannot safely
                    # assume the missing exit instructions mean "keep holding".
                    raise _Missing("原 P2b 模拟已暂停，不能核实后续退出条件")
                steps[i]["values"][key] = float(book.equity)
                covered += 1
                previous = day
            except _Missing as exc:
                gaps.append(f"{day['date']} · {exc}")
                break
    total = len(days)
    if votes is not None:
        total = len(votes)
        covered = sum(v is not None for v in votes.values())
        if covered < total:
            requirement = "AI 审查" if key == "D" else "AI 审查或人工终判"
            gaps.append(
                f"{total - covered} 次触发缺同期{requirement}，不能计算整段收益"
            )
    return {
        "key": key,
        "label": _LABELS[key],
        "complete": not gaps,
        "return_pct": float(100 * (book.equity / _INITIAL - 1)) if not gaps else None,
        "max_drawdown_pct": float(book.drawdown) if not gaps else None,
        "covered": covered,
        "total": total,
        "coverage_pct": 100 * covered / total if total else None,
        "coverage_unit": "trigger" if votes is not None else "session",
        "gaps": gaps,
        "trades": len(book.fills),
        "entries": sum(f["side"] == "buy" for f in book.fills),
        "fees": float(book.fees),
        "fills": book.fills,
        "delta_pp": None,
    }


def _check_dates(days):
    previous = None
    for row in days:
        current = date.fromisoformat(row["date"])
        if not session(SPY, current):
            raise ValueError("样本含非交易日")
        if previous:
            expected = previous + timedelta(days=1)
            while not session(SPY, expected):
                expected += timedelta(days=1)
            if current != expected:
                raise ValueError("交易日缺失、重复或顺序不一致")
        previous = current


def _matched_spy(days, groups, rate):
    """Repeat C's completed round trips in SPY, matching each all-in cash budget."""
    a, b, c = groups[:3]
    if not (a["complete"] and b["complete"] and c["complete"] and c["entries"]):
        return None
    prices = {day["date"]: day for day in days}
    held = {}
    cash = _INITIAL
    for fill in c["fills"]:
        day = prices[fill["date"]]
        try:
            price = _price(day, SPY, "open")
            _price(day, SPY, "volume")
        except _Missing:
            return None
        symbol = fill["instrument"]
        if fill["side"] == "buy":
            spend = Decimal(str(fill["qty"])) * Decimal(str(fill["price"])) + Decimal(
                str(fill["fee"])
            )
            # Do not borrow to match an allocation that relied on C's prior gains.
            if spend > cash + Decimal("0.00000001") or symbol in held:
                return None
            cash -= spend
            held[symbol] = spend / (1 + rate) / price
        else:
            if symbol not in held:
                return None
            cash += held.pop(symbol) * price * (1 - rate)
    if held:
        return None
    result = float(100 * (cash / _INITIAL - 1))
    if not isfinite(result):
        return None
    return {
        "return_pct": result,
        "timing_and_size_pp": result - b["return_pct"],
        "selection_pp": c["return_pct"] - result,
    }


def compare(days, opinions, *, cost_bps, synthetic=False):
    """Score five nested choices over consecutive sessions without changing inputs.

    days: G2 daily records enriched with quotes, exits and timing parameters.
    opinions: (date, instrument) -> {source, ai, human}, verified upstream.
    All percentages in this payload are percent units, not fractions.
    """
    if type(synthetic) is not bool:
        raise ValueError("演练标记无效")
    bps = _number(cost_bps, "单边费率无效")
    if not 0 <= bps <= 500:
        raise ValueError("单边费率必须在 0 到 500 个基点之间")
    _check_dates(days)
    votes = _votes(days, opinions, synthetic)
    steps = [{"date": day["date"], "values": dict.fromkeys(_LABELS)} for day in days]
    with localcontext(Context(prec=48)):
        groups = [_score(k, days, bps / 10_000, votes.get(k), steps) for k in _LABELS]
        matched = _matched_spy(days, groups, bps / 10_000)
    for prior, group in itertools.pairwise(groups):
        if prior["complete"] and group["complete"]:
            group["delta_pp"] = group["return_pct"] - prior["return_pct"]
    return {
        "start": days[0]["date"] if days else None,
        "end": days[-1]["date"] if days else None,
        "groups": groups,
        "matched_spy": matched,
        "steps": steps,
        "synthetic": synthetic,
        "initial_cash": int(_INITIAL),
        "cost_bps": cost_bps,
        "difference_pp": groups[-1]["return_pct"] - groups[0]["return_pct"]
        if all(g["complete"] for g in groups)
        else None,
    }
