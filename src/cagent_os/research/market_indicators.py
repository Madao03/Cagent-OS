"""Deterministic, read-only indicators for the point-in-time market replay."""

from __future__ import annotations

from datetime import datetime
from decimal import Context, Decimal, localcontext
from itertools import pairwise
from math import isfinite

from .contracts import fingerprint
from .market_store import TIMEFRAMES, Bar, utc, validate_bar

_ALGORITHM = "sma20-ema20-rsi14-macd12.26.9/v1"
RULE_ID = "close_above_sma20"
RULE_VERSION = "1"
_RULE = {"id": RULE_ID, "version": RULE_VERSION}
_FORMULAS = {
    "close": "最后一根已收盘 K 线的收盘价",
    "volume": "最后一根已收盘 K 线的成交量",
    "sma20": "含本期的最近 20 根收盘价的算术平均",
    "ema20": "前 20 根均价为初值，后续每根按 2/21 更新",
    "rsi14": "前 14 次涨跌按均值初始化，后续按 Wilder 1/14 平滑。涨跌均为零时留空",
    "macd": "EMA12 − EMA26，分别以前 12、26 根均价初始化",
    "signal": "MACD 的 EMA9，以前 9 个 MACD 值的均值初始化",
    "histogram": "MACD − 信号线，不乘 2",
}


def _ema(series: list[Decimal], length: int) -> list[Decimal]:
    """Return the first seeded EMA at index length-1 and all subsequent EMAs."""
    if len(series) < length:
        return []
    result = [sum(series[:length]) / length]
    for value in series[length:]:
        result.append(result[-1] + (value - result[-1]) * 2 / (length + 1))
    return result


def _rsi14(prices: list[Decimal]) -> Decimal | None:
    if len(prices) < 15:
        return None
    changes = [b - a for a, b in pairwise(prices)]
    # Smoothing gains and absolute changes gives the same denominator as
    # smoothing gains and losses separately. A flat seed is undefined.
    gains = sum(max(change, Decimal(0)) for change in changes[:14]) / 14
    total = sum(abs(change) for change in changes[:14]) / 14
    for change in changes[14:]:
        gains = (13 * gains + max(change, Decimal(0))) / 14
        total = (13 * total + abs(change)) / 14
    return 100 * gains / total if total else None


def _indicators(bars: list[Bar]) -> dict[str, Decimal | None]:
    prices = [Decimal(str(bar.close)) for bar in bars]
    ema20 = _ema(prices, 20)
    # Align both averages at the first period having a 26-bar EMA.
    fast, slow = _ema(prices, 12)[26 - 12 :], _ema(prices, 26)
    line = [a - b for a, b in zip(fast, slow, strict=True)]
    signal = _ema(line, 9)
    return {
        "close": prices[-1],
        "volume": Decimal(str(bars[-1].volume)),
        "sma20": sum(prices[-20:]) / 20 if len(prices) >= 20 else None,
        "ema20": ema20[-1] if ema20 else None,
        "rsi14": _rsi14(prices),
        "macd": line[-1] if line else None,
        "signal": signal[-1] if signal else None,
        "histogram": line[-1] - signal[-1] if signal else None,
    }


def _iso(t: datetime) -> str:
    return utc(t).isoformat()


def _digest(bars: list[Bar]) -> str:
    # Only the exact visible input set and calculation version determine this
    # digest. Moving the cutoff without new evidence keeps the digest stable.
    return fingerprint(
        {
            "algorithm": _ALGORITHM,
            "bars": [
                [
                    bar.symbol,
                    bar.timeframe,
                    bar.source,
                    bar.adjustment,
                    bar.revision,
                    _iso(bar.opened_at),
                    _iso(bar.ends_at),
                    _iso(bar.published_at),
                    _iso(bar.received_at),
                    _iso(bar.available_at),
                    bar.closed,
                    float(bar.open),
                    float(bar.high),
                    float(bar.low),
                    float(bar.close),
                    float(bar.volume),
                ]
                for bar in bars
            ],
        }
    )


def compute_snapshot(
    symbol: str,
    timeframe: str,
    as_of: datetime,
    bars: list[Bar],
    expected_ends: list[datetime],
) -> dict:
    """Use one visible revision per scheduled close. Never forward-fill a gap.

    The caller supplies the full exchange calendar up to the cutoff separately
    from the query result: a missing record must not shorten the calendar.
    """
    as_of = utc(as_of)
    base = {
        "symbol": symbol,
        "timeframe": timeframe,
        "as_of": _iso(as_of),
    }
    trace = {
        "algorithm": _ALGORITHM,
        "expected_count": len(expected_ends),
        "formulas": _FORMULAS.copy(),
        "missing_end": None,
    }

    def gap(reason: str, missing: datetime | None = None) -> dict:
        return {
            **base,
            "status": "gap",
            "reason": reason,
            "source": None,
            "adjustment": None,
            "currency": None,
            "volume_unit": None,
            "timezone": None,
            "sample_count": 0,
            "last_end": None,
            "last_revision": None,
            "available_at": None,
            "values": dict.fromkeys(_FORMULAS),
            "rule": {**_RULE, "state": "gap", "reason": reason},
            "trace": {
                **trace,
                "digest": None,
                "start": None,
                "end": None,
                "revisions": 0,
                "missing_end": _iso(missing) if missing else None,
            },
        }

    if TIMEFRAMES.get(symbol) != timeframe:
        return gap("标的、交易场所或周期不在本次演练范围内")
    if not expected_ends:
        return gap("截止时点尚无应收盘数据")
    try:
        expected_ends = [utc(t) for t in expected_ends]
    except ValueError:
        return gap("交易日历缺少有效时区或日期")
    if expected_ends != sorted(set(expected_ends)):
        return gap("交易日历重复或顺序异常")
    if expected_ends[-1] > as_of:
        return gap("指定周期尚未收盘")

    visible = []
    for bar in bars:
        stamps = (bar.ends_at, bar.published_at, bar.received_at, bar.available_at)
        # Wall-time comparisons in a shared timezone can reverse the order
        # of two instants during the repeated hour at the end of DST.
        try:
            if any(utc(t) > as_of for t in stamps):
                continue
        except ValueError:
            return gap("行情时点缺少有效时区或日期")
        if (bar.symbol, bar.timeframe) != (symbol, timeframe):
            return gap("混入其他交易工具或周期的行情")
        try:
            validate_bar(bar)
        except ValueError:
            return gap("行情的来源、复权口径、时点或量价未通过核验")
        if not bar.closed:
            return gap("缺少正式收盘确认，不能用盘中报价替代", bar.ends_at)
        visible.append(bar)

    ends = [utc(bar.ends_at) for bar in visible]
    if ends != expected_ends:
        seen = set(ends)
        missing = next((t for t in expected_ends if t not in seen), None)
        if missing:
            return gap("缺少已收盘行情，不能跳过缺失周期计算", missing)
        return gap("行情有重复、乱序或交易日历以外的时点")

    # Decimal comparison prevents a rounding artifact from turning equality
    # into a hit. The caller's numerical context must not affect replay.
    with localcontext(Context(prec=50)):
        raw = _indicators(visible)
    values = {
        key: float(value) if value is not None else None for key, value in raw.items()
    }
    if not all(value is None or isfinite(value) for value in values.values()):
        return gap("计算结果超出可表示范围")

    count = len(visible)
    reason = None
    if raw["sma20"] is None:
        state = "gap"
        rule_reason = reason = f"已收盘样本 {count} 根，SMA20 至少需要 20 根"
    else:
        hit = raw["close"] > raw["sma20"]
        state = "hit" if hit else "miss"
        rule_reason = (
            "收盘价严格高于 SMA20，命中研究条件"
            if hit
            else "收盘价未高于 SMA20，未命中"
        )
        if count < 34:
            reason = f"已收盘样本 {count} 根，MACD 全套指标至少需要 34 根"
    if count >= 15 and raw["rsi14"] is None:
        reason = (reason + "。" if reason else "") + "收盘价无涨跌，RSI14 无定义"

    last = visible[-1]
    return {
        **base,
        "status": "partial" if reason else "ok",
        "reason": reason,
        "source": last.source,
        "adjustment": last.adjustment,
        "currency": last.currency,
        "volume_unit": last.volume_unit,
        "timezone": last.timezone,
        "sample_count": count,
        "last_end": _iso(last.ends_at),
        "last_revision": last.revision,
        "available_at": _iso(max(utc(bar.available_at) for bar in visible)),
        "values": values,
        "rule": {**_RULE, "state": state, "reason": rule_reason},
        "trace": {
            **trace,
            "start": _iso(visible[0].ends_at),
            "end": _iso(last.ends_at),
            "revisions": sum(bar.revision > 1 for bar in visible),
            "digest": _digest(visible),
        },
    }
