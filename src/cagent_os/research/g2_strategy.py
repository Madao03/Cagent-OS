"""P2b research replay based on the Workflow v3 example, not an execution API."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from decimal import Context, Decimal, localcontext
from itertools import pairwise
from math import expm1, fsum, isfinite, log, sqrt
from statistics import StatisticsError, correlation, stdev
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import fingerprint
from .g1_market import bounds
from .g2_strategy_data import LABELS, SOXX, SPY, WARNINGS, frames
from .g2_strategy_replay import Replay

# Bump on changes to signal/execution semantics, even with identical parameters.
# This is server code identity, never a caller-supplied strategy parameter.
P2B_ALGORITHM_VERSION = "P2b-1"


def version_fields(version: str) -> dict:
    """Decode only known RC1-compatible rule IDs, never relabel old runs as current."""
    match = re.fullmatch(r"(P2b-[0-9]+)-([0-9a-f]{12})", version)
    return {
        "algorithm_version": match[1] if match else None,
        "parameter_version": match[2] if match else None,
    }


_GROUPS = (("趋势组", "clenow90"), ("风险调整组", "sharpe90"))


class P2bConfig(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        validate_default=True,
        allow_inf_nan=False,
    )

    min_listing_days: int = Field(100, ge=100, le=500)
    liquidity_top: int = Field(350, ge=1, le=1000)
    br_high_pct: float = Field(50, gt=0, le=100)
    br_low_pct: float = Field(30, ge=0, lt=100)
    shock_pp: float = Field(12, gt=0, le=100)
    pause_days: int = Field(5, ge=1, le=20)
    high_slots: int = Field(8, ge=1, le=50)
    medium_slots: int = Field(5, ge=1, le=50)
    low_slots: int = Field(2, ge=1, le=50)
    industry_limit: int = Field(2, ge=1, le=50)
    max_correlation: float = Field(0.75, ge=-1, le=1)
    overlap_cap: float = Field(1.3, ge=1, le=2)
    touch_pct: float = Field(2, ge=0, le=25)
    floor_pct: float = Field(2, ge=0, le=25)
    wait_days: int = Field(10, ge=1, le=30)
    cost_bps: float = Field(10, ge=0, le=500)
    etf_weight_pct: float = Field(15, ge=0, le=100)
    etf: Literal["NASDAQ:SOXX", "NASDAQ:QQQ", "NYSE:SPY"] = SOXX

    @model_validator(mode="after")
    def consistent(self):
        if self.br_high_pct <= self.br_low_pct:
            raise ValueError("广度上界须高于下界")
        if not self.high_slots >= self.medium_slots >= self.low_slots:
            raise ValueError("各档名额须随广度不减")
        return self

    @property
    def parameter_version(self):
        return fingerprint(self.model_dump())[:12]

    @property
    def algorithm_version(self):
        return P2B_ALGORITHM_VERSION

    @property
    def version(self):
        return f"{self.algorithm_version}-{self.parameter_version}"


def _completed_change(closes, spans, period):
    latest = []
    for value, (_, end) in zip(reversed(closes), reversed(spans)):
        if bounds(SPY, period, end.date())[1] == end:
            latest.append(value)
            if len(latest) == 2:
                return 100 * (latest[0] / latest[1] - 1)
    raise ValueError("缺两个已完成周期")


def _returns(rows):
    return [b["close"] / a["close"] - 1 for a, b in pairwise(rows)]


def _factors(rows, spans):
    """Last 90 log prices for regression, 90 simple returns for Sharpe."""
    closes = [r["close"] for r in rows[-100:]]
    values = [log(price) for price in closes[-90:]]
    center = fsum(values) / 90
    x = [i - 44.5 for i in range(90)]
    variance = fsum(v * v for v in x)
    slope = fsum(a * (b - center) for a, b in zip(x, values)) / variance
    total = fsum((value - center) ** 2 for value in values)
    r2 = min(1.0, slope**2 * variance / total) if total else 0
    returns = _returns(rows[-91:])
    sigma = stdev(returns)
    distance = fsum(abs(b - a) for a, b in pairwise(closes[-61:]))
    sides = [closes[i - 1] * 20 > fsum(closes[i - 20 : i]) for i in range(40, 101)]
    with localcontext(Context(prec=50)):
        decimals = [Decimal(str(v)) for v in closes]
        sma100 = sum(decimals) / 100
        sma20 = sum(decimals[-20:]) / 20
    weekly = _completed_change(closes, spans, "1w")
    monthly = _completed_change(closes, spans, "1mo")
    return {
        "close": closes[-1],
        "sma100": float(sma100),
        "sma20": float(sma20),
        "weekly_change_pct": weekly,
        "monthly_change_pct": monthly,
        "weekly_up": weekly > 0,
        "monthly_up": monthly > 0,
        "clenow90": 100 * expm1(252 * slope) * r2,
        "r2": r2,
        "sharpe90": fsum(returns) / 90 / sigma * sqrt(252) if sigma else None,
        "volatility60_pct": 100 * stdev(returns[-60:]) * sqrt(252),
        "efficiency60": abs(closes[-1] - closes[-61]) / distance if distance else 0,
        "crossings60": sum(a != b for a, b in pairwise(sides)),
        "observed_at": max(row["available_at"] for row in rows[-100:]),
        "price_revision": rows[-1]["revision"],
    }


def _amount(rows):
    return fsum(row["close"] * row["volume"] for row in rows[-20:]) / 20


def _etf(info, prices, config):
    """Illustrative allocation only. Never assume missing look-through weight is zero."""
    fund = info.pop("fund")
    rows, spy = prices.get(config.etf, []), prices.get(SPY, [])
    issues = []
    amount = _amount(rows) if len(rows) >= 20 else None
    if not fund:
        issues.append("缺少当时已披露的完整 ETF 成分")
    elif fund.leveraged is None:
        issues.append("待核实 ETF 是否带杠杆")
    elif fund.leveraged:
        issues.append("排除杠杆 ETF")
    if amount is None:
        issues.append("缺少 ETF 连续 20 日量价")
    elif amount < 20_000_000:
        issues.append("ETF 近 20 日日均成交额估算低于 2,000 万美元")
    relative = None
    if min(len(rows), len(spy)) >= 61:
        relative = 100 * (
            rows[-1]["close"] / rows[-61]["close"] - spy[-1]["close"] / spy[-61]["close"]
        )
    info["etf"] = {
        "instrument": config.etf,
        "weight_pct": config.etf_weight_pct,
        "amount20": amount,
        "relative_spy60_pct": relative,
        "reasons": issues,
    }
    if not config.etf_weight_pct:
        return {}
    if issues:
        target = (
            "excluded"
            if (fund and fund.leveraged) or (amount is not None and amount < 20_000_000)
            else "pending"
        )
        info[target].append({"instrument": config.etf, "reasons": issues})
        return None
    return {h.instrument: float(h.weight_pct) * config.etf_weight_pct / 100 for h in fund.holdings}


def _note(symbol, reason):
    return {"instrument": symbol, "reasons": [reason]}


def _screen(info, prices, spans, cfg):
    members = info.pop("members")
    excluded = [_note(s, r) for s, r in info.pop("excluded").items()]
    pending = [_note(s, r) for s, r in info.pop("pending").items()]
    info.update(excluded=excluded, pending=pending, candidates=[], signals=[])
    amounts = {}
    for symbol in members:
        rows = prices.get(symbol, [])
        if symbol in info.get("unsupported", ()):
            pending.append(_note(symbol, "当前行情来源不支持此代码，仍保留在应覆盖名单中"))
        elif len(rows) < 20:
            pending.append(_note(symbol, "缺当时可见的连续 20 日量价，无法排序成交额"))
        else:
            amounts[symbol] = _amount(rows)
    # Missing turnover can change the top-N set. Do not silently shrink it.
    uncertain = bool(pending)
    eligible = {}
    # Local editions already establish the listing date independently of
    # price history. The fixed post-hoc watchlist has no such evidence.
    required = 100 if info["revision"] is not None else cfg.min_listing_days
    for n, symbol in enumerate(sorted(amounts, key=lambda s: (-amounts[s], s)), 1):
        rows = prices[symbol]
        if n > cfg.liquidity_top:
            excluded.append(
                _note(symbol, f"近 20 日日均成交额估算第 {n}，超出前 {cfg.liquidity_top}")
            )
            continue
        if len(rows) < required:
            pending.append(_note(symbol, f"连续日线不足 {required} 个交易日"))
            continue
        try:
            metrics = _factors(rows, spans)
            if not all(isfinite(v) for v in metrics.values() if isinstance(v, float)):
                raise ValueError
        except (ValueError, ArithmeticError):
            pending.append(_note(symbol, "因子或日历超出可计算范围"))
            continue
        eligible[symbol] = dict(
            instrument=symbol,
            **members[symbol],
            **metrics,
            liquidity_rank=n,
            amount20=amounts[symbol],
            data_source="收盘价 × 成交量",
        )
    total = min(len(members), cfg.liquidity_top)
    details = []
    for symbol in sorted(eligible):
        row = eligible[symbol]
        details.append(
            {
                "instrument": symbol,
                "industry": row["industry"],
                "indices": row["indices"],
                "close": row["close"],
                "sma100": row["sma100"],
                "amount20": row["amount20"],
                "liquidity_rank": row["liquidity_rank"],
                "above_sma100": row["close"] > row["sma100"],
                "price_revision": row["price_revision"],
                "observed_at": row["observed_at"],
            }
        )
    above = sum(m["above_sma100"] for m in details)
    complete = not uncertain and len(eligible) == total > 0
    info.update(
        coverage=f"{len(eligible)}/{total}",
        above=above,
        br100_pct=above * 100 / total if complete else None,
        members=sorted(eligible),
        member_details=details,
        universe_size=len(members),
    )
    return eligible


def _regime(info, breadth, pause, cfg):
    current = info["br100_pct"]
    previous = breadth[-5] if len(breadth) >= 5 else None
    change = None if current is None or previous is None else current - previous
    # One drop remains in the trailing window for up to five observations.
    # Arm a pause on the crossing only, even for a one-day configuration.
    threshold = -cfg.shock_pp + 1e-10
    was_below = (
        len(breadth) >= 6
        and breadth[-1] is not None
        and breadth[-6] is not None
        and breadth[-1] - breadth[-6] <= threshold
    )
    if not was_below and change is not None and change <= threshold:
        pause = cfg.pause_days
    slots = 0
    if current is not None:
        slots = (
            cfg.high_slots
            if current >= cfg.br_high_pct
            else (cfg.medium_slots if current >= cfg.br_low_pct else cfg.low_slots)
        )
        if pause:
            slots = min(slots, cfg.medium_slots)
        if previous is None:
            info["pending"].append(_note("BR100", "缺五个交易日前广度，暂停新增"))
    info.update(br_change_pp=change, slots=slots, pause_left=pause)
    breadth.append(current)
    return max(0, pause - 1)


def _conflict(symbol, reserved, prices, limit):
    for other in sorted(reserved - {symbol}):
        if min(len(prices.get(other, [])), len(prices.get(symbol, []))) < 61:
            return "pending", f"缺少与 {other} 对齐的 60 日收益"
        try:
            value = correlation(_returns(prices[symbol][-61:]), _returns(prices[other][-61:]))
        except StatisticsError:
            return "pending", f"与 {other} 的相关系数无定义"
        if value > limit:
            return "excluded", f"与 {other} 的 60 日相关系数 {value:.3f} 高于 {limit:g}"
    return None, ""


def _rank(info, metrics, prices, incumbents, exposure, cfg):
    slots = info["slots"]
    passed = {}
    for symbol, row in metrics.items():
        failures = []
        if row["close"] <= row["sma100"]:
            failures.append("收盘未高于 MA100")
        if not row["weekly_up"]:
            failures.append("已完成周线未向上")
        if not row["monthly_up"]:
            failures.append("已完成月线未向上")
        if failures:
            info["excluded"].append(dict(row, reasons=failures))
        elif not slots or info["br_change_pp"] is None:
            info["pending"].append(_note(symbol, "广度或五日变化缺失"))
        elif info["br100_pct"] < cfg.br_low_pct:
            info["excluded"].append(_note(symbol, "BR100 低于 P2b 撤销线"))
        else:
            passed[symbol] = row
    if not passed:
        return
    selected, rejected = {}, {}
    reserved = set(incumbents)
    for group, field in _GROUPS:
        occupied = [r for r in incumbents.values() if group in r["groups"]]
        counts = Counter(r["industry"] for r in occupied)
        free = slots - len(occupied)
        scores = sorted(
            (s for s in passed if passed[s][field] is not None),
            key=lambda s: (-passed[s][field], s),
        )
        for rank, symbol in enumerate(scores, 1):
            row = passed[symbol]
            industry = row["industry"]
            if symbol in incumbents:
                if group not in incumbents[symbol]["groups"]:
                    continue
            else:
                if free <= 0:
                    rejected.setdefault(symbol, ("excluded", "组内名额已满，后排不递补"))
                    continue
                if counts[industry] >= cfg.industry_limit:
                    rejected.setdefault(symbol, ("excluded", f"{industry} 已达组内行业上限"))
                    continue
                state, reason = _conflict(symbol, reserved, prices, cfg.max_correlation)
                if state:
                    rejected[symbol] = state, reason
                    continue
                free -= 1
                counts[industry] += 1
                reserved.add(symbol)
            pick = selected.setdefault(symbol, dict(row, groups=[], group_ranks={}))
            pick["groups"].append(group)
            pick["group_ranks"][group] = rank
    order = sorted(
        selected,
        key=lambda s: (
            min(selected[s]["group_ranks"].values()),
            -selected[s]["clenow90"],
            s,
        ),
    )
    for rank, symbol in enumerate(order, 1):
        pick = selected[symbol]
        vol = pick["volatility60_pct"]
        factor = 1.15 if vol <= 25 else (0.65 if vol > 55 else 1)
        multiple = factor if len(pick["groups"]) == 1 else min(cfg.overlap_cap, 2 * factor)
        weight = incumbents[symbol]["weight_pct"] if symbol in incumbents else 35 / slots * multiple
        indirect = exposure.get(symbol, 0) if exposure is not None else None
        reasons = [
            f"成交额估算第 {pick['liquidity_rank']}，已完成周线和月线向上",
            f"收盘 {pick['close']:.2f} 高于 MA100 {pick['sma100']:.2f}",
            "、".join(f"{group}第 {n}" for group, n in pick["group_ranks"].items()),
            f"60 日年化波动 {vol:.1f}%，模拟权重 {weight:.2f}%",
            "ETF 重复暴露待核" if indirect is None else f"含 ETF 模拟暴露 {weight + indirect:.2f}%",
        ]
        pick.update(
            rank=rank,
            score=pick["clenow90"],
            reasons=reasons,
            weight_pct=weight,
            etf_exposure_pct=indirect,
            total_exposure_pct=None if indirect is None else weight + indirect,
            state="ranked",
        )
        info["candidates"].append(pick)
    for symbol in sorted(passed.keys() - selected.keys()):
        state, reason = rejected.get(symbol, ("pending", "缺少有效的组内排名"))
        info[state].append(_note(symbol, reason))


def _simulate(config, observations, *, start=None, dated_factors=True):
    """Both the daily desk and rule trials use this exact state machine."""
    replay = Replay(config)
    days, breadth, pause = [], [], 0
    for info, prices, spans in observations:
        metrics = _screen(info, prices, spans, config)
        pause = _regime(info, breadth, pause, config)
        if len(breadth) <= config.pause_days + 5 or (start and info["date"] < start):
            continue
        exposure = _etf(info, prices, config)
        replay.open_day(info, prices)
        _rank(info, metrics, prices, replay.incumbents(), exposure, config)
        replay.close_day(info, prices, metrics, exposure)
        if dated_factors:
            # The original scores explain the Friday lock. Show current scores
            # independently, even if that name no longer passes today's ranking.
            for signal in info["signals"]:
                current = metrics.get(signal["instrument"])
                signal["today_factors"] = (
                    {
                        "date": info["date"],
                        "clenow90": current["clenow90"],
                        "sharpe90": current["sharpe90"],
                        "observed_at": current["observed_at"],
                    }
                    if current
                    else None
                )
        days.append(info)
    return days, replay


def run_strategy(
    config: P2bConfig,
    *,
    source: str = "demo",
    now: datetime,
    market=None,
    universe=None,
    sessions: int = 40,
    capture: list | None = None,
    previous_capture: list | None = None,
) -> dict:
    """Run a cash-start backtest, or continue one owner's saved observations."""
    if source not in LABELS:
        raise ValueError("行情来源无效")
    if type(sessions) is not int or not 1 <= sessions <= 120:
        raise ValueError("回放窗口须为 1 到 120 个交易日")
    if previous_capture is not None and source != "demo":
        from .g4c_frames import continue_frames

        observations = continue_frames(previous_capture, config, source, now, market, universe)
    else:
        observations = frames(source, now, sessions, config, market, universe)
    if capture is not None:
        from .g4c_frames import freeze

        observations = freeze(observations, capture, config, source)
    days, replay = _simulate(config, observations)
    summary = replay.summary(days)
    warnings = [
        WARNINGS[source],
        "按 Workflow v3 示例演算，尚未对拍原始配置。成交额用收盘价乘成交量估算，周月趋势比较最近两个完整收盘。",
        "窗口起点从现金和空观察名单开始。周五锁定，触发或退出条件成立后次日开盘模拟成交。ETF 仅试算重复暴露。基准为同期 SPY 价格涨跌。",
    ]
    result = {
        "source": source,
        "sample": True,
        "label": LABELS[source],
        "version": config.version,
        "algorithm_version": config.algorithm_version,
        "parameter_version": config.parameter_version,
        "config": config.model_dump(),
        "warnings": warnings + replay.warnings,
        "days": days,
        "summary": summary,
        "trades": replay.trades,
    }
    if source != "demo":
        result["monitor"] = {
            "start": summary["start"],
            "sessions": len(days),
            "display_sessions": sessions,
        }
    return result
