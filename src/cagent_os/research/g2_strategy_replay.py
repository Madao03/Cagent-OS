"""P2b signal lifetime and a separate, cash-only shadow portfolio."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Context, Decimal, localcontext

from .g1_market import session
from .g2_strategy_data import SPY

_INITIAL = 100_000.0


def _expiry(day, count):
    while count:
        day += timedelta(days=1)
        if session(SPY, day):
            count -= 1
    return day.isoformat()


def _check(signal, info, metrics, rows, config):
    symbol = signal["instrument"]
    if symbol in metrics:
        row, bar = metrics[symbol], rows[-1]
        signal.update(
            close=row["close"],
            sma20=row["sma20"],
            sma100=row["sma100"],
            open=bar["open"],
            low=bar["low"],
            observed_at=row.get("observed_at"),
            price_revision=row.get("price_revision"),
        )
    else:
        signal.update(close=None, sma20=None, sma100=None, observed_at=None, price_revision=None)
    if any(r["instrument"] == symbol for r in info["excluded"]) and symbol not in metrics:
        return "invalidated", ["移出有效股票池"]
    if info["br100_pct"] is not None and info["br100_pct"] < config.br_low_pct:
        return "invalidated", [f"BR100 低于 {config.br_low_pct:g}%"]
    if (
        symbol not in metrics
        and info.get("revision")
        and not any(r["instrument"] == symbol for r in info["pending"])
    ):
        return "invalidated", ["已不在当期成分内"]
    if symbol not in metrics:
        return "pending", ["当日缺可用量价或广度，无法确认触发"]
    close, sma20, sma100 = row["close"], row["sma20"], row["sma100"]
    if close < sma100:
        return "invalidated", [f"收盘 {close:.2f} 跌破 MA100 {sma100:.2f}"]
    if info["br_change_pp"] is None:
        return "pending", ["缺当日广度或五日变化，无法确认触发"]
    with localcontext(Context(prec=50)):
        upper = Decimal(str(sma20)) * (1 + Decimal(str(config.touch_pct)) / 100)
        lower = Decimal(str(sma20)) * (1 - Decimal(str(config.floor_pct)) / 100)
    tests = [
        (Decimal(str(bar["low"])) <= upper, f"最低 {bar['low']:.2f} ≤ MA20 上界 {upper:.2f}"),
        (close > bar["open"], f"收盘 {close:.2f} > 开盘 {bar['open']:.2f}"),
        (Decimal(str(close)) >= lower, f"收盘 {close:.2f} ≥ MA20 下界 {lower:.2f}"),
    ]
    reasons = [("满足 " if yes else "未满足 ") + text for yes, text in tests]
    if all(yes for yes, _ in tests):
        if not info["pause_left"]:
            return "triggered", reasons
        reasons.append(f"广度急降，暂停新开还剩 {info['pause_left']} 日")
    if signal["age"] == config.wait_days:
        return "expired", [*reasons, "跟踪窗口结束，未产生有效触发"]
    if info["pause_left"]:
        return "paused", reasons
    return "watching", reasons


class Replay:
    """Open fills use orders decided on the previous completed session only."""

    def __init__(self, config):
        self.config = config
        self.cash = self.peak = _INITIAL
        self.fee = config.cost_bps / 10_000
        self.cost = 0.0
        self.trades = []
        self.positions = {}
        self.waiting = {}
        self.buys, self.sells = {}, {}
        self.last_closes = {}
        self.spy = None
        self.session_numbers = {}
        self.warnings = []
        self.halted = False
        self.incomplete = False

    def incumbents(self):
        return {**self.waiting, **self.positions}

    def _buy(self, day, price, symbol, order):
        budget = min(order["budget"], self.cash)
        if budget <= 0:
            return
        shares = budget / ((1 + self.fee) * price)
        cost = shares * price * self.fee
        self.cash -= budget
        self.cost += cost
        record = {
            "instrument": symbol,
            "industry": order["industry"],
            "groups": order["groups"],
            "weight_pct": order["weight_pct"],
            "quantity": shares,
            "cost": cost,
            "signal_date": order["signal_date"],
            "trigger_date": order["trigger_date"],
            "entry_date": day,
            "entry_price": price,
            "exit_date": None,
            "exit_price": None,
            "reason": "尚未平仓",
            "return_pct": None,
        }
        self.trades.append(record)
        self.positions[symbol] = record

    def _sell(self, day, price, symbol, reason):
        record = self.positions.pop(symbol)
        proceeds = record["quantity"] * price
        cost = proceeds * self.fee
        self.cash += proceeds - cost
        self.cost += cost
        net = (price * (1 - self.fee)) / (record["entry_price"] * (1 + self.fee))
        record.update(
            exit_date=day,
            exit_price=price,
            cost=record["cost"] + cost,
            reason=reason,
            return_pct=(net - 1) * 100,
        )

    def open_day(self, info, prices):
        day = info["date"]
        for symbol in sorted(self.positions.keys() | self.buys.keys()):
            rows = prices.get(symbol, [])
            order_due = symbol in self.sells or symbol in self.buys
            if (
                len(rows) < 2
                or rows[-2]["close"] != self.last_closes.get(symbol)
                or (order_due and not rows[-1]["volume"])
            ):
                info["pending"].append(
                    {
                        "instrument": symbol,
                        "reasons": ["缺成交日行情、成交量为零或前收发生修订，暂停模拟账户"],
                    }
                )
                if not self.halted:
                    self.warnings.append(
                        f"{day} 起缺成交依据或前收发生变化，之后的净值和收益留空。"
                    )
                self.halted = True
        if not self.halted:
            for symbol, reason in self.sells.items():
                self._sell(day, prices[symbol][-1]["open"], symbol, reason)
            for symbol, order in self.buys.items():
                self._buy(day, prices[symbol][-1]["open"], symbol, order)
        self.sells.clear()
        self.buys.clear()

    def _mark(self, info, prices, metrics):
        holdings = []
        equity = self.cash
        for symbol, record in self.positions.items():
            rows = prices.get(symbol, [])
            close = rows[-1]["close"] if rows else None
            if not self.halted:
                equity += close * record["quantity"]
                if symbol in metrics:
                    if close < metrics[symbol]["sma100"]:
                        self.sells[symbol] = "收盘跌破 MA100"
                    elif metrics[symbol]["weekly_change_pct"] < 0:
                        self.sells[symbol] = "已完成周线转弱"
                elif any(r["instrument"] == symbol for r in info["excluded"]):
                    self.sells[symbol] = "移出有效股票池"
                elif info["br100_pct"] is not None:
                    self.sells[symbol] = "不在当期成分"
            holdings.append(dict(record, close=close, exit_next_open=self.sells.get(symbol)))
        self.peak = max(equity, self.peak)
        spy = prices.get(SPY, [])
        previous = self.last_closes.get(SPY)
        if not self.session_numbers:
            self.spy = spy[-1]["close"] if spy else None
        elif not spy or len(spy) < 2 or previous != spy[-2]["close"]:
            self.spy = None
        priced = not self.halted and info["br_change_pp"] is not None
        info.update(
            positions=holdings,
            cash=None if self.halted else self.cash,
            equity=equity if priced else None,
            drawdown_pct=100 * (equity / self.peak - 1) if priced else None,
            benchmark=_INITIAL * spy[-1]["close"] / self.spy if self.spy else None,
        )
        self.last_closes = {s: rows[-1]["close"] for s, rows in prices.items() if rows}
        if info["br_change_pp"] is None:
            self.incomplete = True

    def close_day(self, info, prices, metrics, exposure=None):
        self._mark(info, prices, metrics)
        day = date.fromisoformat(info["date"])
        day_number = len(self.session_numbers)
        self.session_numbers[info["date"]] = day_number
        states = {s: ("held", trade["signal_date"]) for s, trade in self.positions.items()}
        for symbol, locked in list(self.waiting.items()):
            signal = dict(locked, age=locked["age"] + 1)
            state, reasons = _check(signal, info, metrics, prices.get(symbol), self.config)
            indirect = exposure.get(symbol, 0) if exposure is not None else None
            signal.update(
                state=state,
                reasons=reasons,
                selection_reasons=locked["reasons"],
                etf_exposure_pct=indirect,
                total_exposure_pct=None if indirect is None else signal["weight_pct"] + indirect,
            )
            states[symbol] = state, locked["signal_date"]
            info["signals"].append(signal)
            if state == "triggered":
                signal["trigger_date"] = info["date"]
                if not self.halted:
                    self.buys[symbol] = dict(
                        signal,
                        budget=info["equity"] * signal["weight_pct"] / 100,
                    )
            if signal["age"] == self.config.wait_days or state in (
                "triggered",
                "invalidated",
            ):
                del self.waiting[symbol]
            else:
                # Keep only the lock values. Each day's evidence is immutable.
                self.waiting[symbol] = dict(locked, age=signal["age"])
        for candidate in info["candidates"]:
            symbol = candidate["instrument"]
            if symbol in states:
                candidate["state"], candidate["signal_date"] = states[symbol]
                candidate["age"] = day_number - self.session_numbers[candidate["signal_date"]]
                continue
            if info["pause_left"]:
                candidate["state"] = "paused"
                continue
            if day.weekday() != 4:
                continue
            try:
                expiry_date = _expiry(day, self.config.wait_days)
            except ValueError:
                info["pending"].append(
                    {
                        "instrument": symbol,
                        "reasons": ["到期日超出已核实交易日历，暂停锁定"],
                    }
                )
                continue
            candidate.update(
                state="locked", signal_date=info["date"], age=0, expiry_date=expiry_date
            )
            self.waiting[symbol] = candidate
            info["signals"].append(candidate)
        if info["signals"]:
            info["signals"].sort(key=lambda row: (row["state"] != "triggered", row["rank"]))

    def summary(self, days):
        last = days[-1]
        ok = not self.halted and not self.incomplete
        if self.incomplete:
            self.warnings.append("区间内有广度缺口，策略总收益和最大回撤留空。")
        if self.spy is None:
            self.warnings.append("SPY 缺同窗报价或前收发生修订，基准收益留空。")
        return {
            "start": days[0]["date"],
            "end": last["date"],
            "initial_cash": _INITIAL,
            "return_pct": 100 * (last["equity"] / _INITIAL - 1) if ok else None,
            "max_drawdown_pct": min(d["drawdown_pct"] for d in days) if ok else None,
            "benchmark_pct": 100 * (last["benchmark"] / _INITIAL - 1) if self.spy else None,
            "trade_count": len(self.trades),
            "closed_count": len(self.trades) - len(self.positions),
            "cost": self.cost,
            "complete": ok,
        }
