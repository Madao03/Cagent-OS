"""Three separate data vintages for P2b. No refresh, network, or account access."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite, sin
from zoneinfo import ZoneInfo

from .g1_market import last_closed, session, utc
from .g1_universe import _Edition, _exposure, _members, read_membership, visible_edition

SPY, QQQ, SOXX = "NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:SOXX"
MU, NVDA, AMD = "NASDAQ:MU", "NASDAQ:NVDA", "NASDAQ:AMD"
_SYMBOLS = (MU, NVDA, AMD, SPY, QQQ, SOXX)
_NY = ZoneInfo("America/New_York")
_DEMO_END = datetime(2026, 12, 18, 5, tzinfo=UTC)
_ONE_DAY = timedelta(days=1)
_INDEX = {
    "SP500",
    "S&P500",
    "SPX",
    "标普500",
    "NDX",
    "NASDAQ100",
    "纳指100",
    "纳斯达克100",
}
LABELS = {
    "demo": "合成演练 · 虚构行情、成分和 ETF 权重",
    "sample": "公开行情事后回放 · 固定三股模拟池",
    "local": "本地时点样本 · 仅当日已公开并已归档的数据",
}
WARNINGS = {
    "demo": "所有日线、成分、公告排除项和持仓均为合成，借用代码方便演练，不能用作历史表现。",
    "sample": "固定 MU、NVDA、AMD 观察组，用运行时可见的历史修订。含幸存者和修订偏差，未核实当期成分、披露和公司行动。",
    "local": "以纽约当日末或运行时刻较早者为准。只用当时可见的本地样本，无历史版本不回填。未核实全指数覆盖、退市收益、公司行动及使用权。",
}


def calendar(end, count):
    spans = []
    day = end.date()
    while len(spans) < count:
        if hours := session(SPY, day):
            spans.append(hours)
        day -= _ONE_DAY
    return spans[::-1]


def _synthetic_edition(day):
    names = {
        NVDA: "计算",
        AMD: "计算",
        "NYSE:DEMOA": "材料",
        "NYSE:DEMOB": "消费",
        "NYSE:DEMOC": "运输",
        "NYSE:DEMOD": "能源",
        "NYSE:DEMOE": "公用事业",
        "NYSE:IPO": "机械",
        "NYSE:DELAY": "服务",
        "NYSE:OLD": "零售",
    }
    joined = day >= date(2026, 12, 11)
    if joined:
        names[MU] = "存储"
    members = []
    for symbol, industry in names.items():
        row = {
            "instrument": symbol,
            "industry": industry,
            "listed_on": date(2020, 1, 2),
            "index": "NASDAQ 100" if symbol.startswith("NASDAQ:") else "S&P 500",
        }
        if symbol == "NYSE:IPO":
            row["listed_on"] = date(2026, 12, 4)
        if symbol == "NYSE:DELAY":
            row["exclusion_reasons"] = ["模拟披露延期"]
        if symbol == "NYSE:OLD":
            row["delisted_on"] = date(2025, 5, 1)
        members.append(row)
        if symbol == NVDA:
            members.append({**row, "index": "S&P 500"})
    effective = date(2026, 12, 11) if joined else date(2025, 1, 2)
    holdings = [(NVDA, 50), (AMD, 30 if joined else 50)]
    if joined:
        holdings.append((MU, 20))
    return _Edition(
        members=members,
        effective_on=effective,
        revision=1,
        available_at=datetime.combine(effective, time(13), UTC),
        etfs=[
            {
                "instrument": SOXX,
                "leveraged": False,
                "available_at": None if joined else datetime(2026, 10, 27, 13, tzinfo=UTC),
                "holdings": [
                    {"instrument": symbol, "weight_pct": Decimal(weight)}
                    for symbol, weight in holdings
                ],
            }
        ],
    )


def _synthetic_quotes(spans):
    # Reproducible paths anchored to the final session, independent of the
    # requested backtest length. Feed OHLCV only, never precomputed signals.
    quotes = {}
    for i, symbol in enumerate((*_SYMBOLS, *(f"NYSE:DEMO{x}" for x in "ABCDE"))):
        bars = []
        for t, (start, end) in enumerate(spans, 1 - len(spans)):
            drift = (
                0.0021,
                0.0028,
                0.0024,
                0.0006,
                0.0008,
                0.001,
                0.0011,
                0.001,
                0.0009,
                0.0008,
                -0.001,
            )[i]
            close = (150 + 5 * i) * (1 + drift) ** t * (1 + 0.005 * sin((i + 1) * 0.73 * t))
            if symbol == NVDA and t >= -21:
                close *= 0.83
            if symbol == AMD and t >= -8:
                close *= 0.94
            if symbol == "NYSE:DEMOD" and t >= -27:
                close *= 0.75
            green = (
                (symbol == MU and t == 0)
                or (symbol == NVDA and t in (-32, -31, -30))
                or (symbol == AMD and t in (-34, -17, -16, -15, -7))
                or (symbol in (SPY, QQQ, SOXX) and t % 2 == 0)
            )
            opening = close * (0.992 if green else 1.002)
            bars.append(
                {
                    "opened_at": start.isoformat(),
                    "ends_at": end.isoformat(),
                    "available_at": (end + timedelta(minutes=31)).isoformat(),
                    "closed": True,
                    "revision": 1,
                    "open": opening,
                    "high": max(close, opening) * 1.003,
                    "low": min(close, opening) * 0.99,
                    "close": close,
                    "volume": 2_000_000 + i * 50_000,
                }
            )
        quotes[symbol] = {
            "instrument": symbol,
            "currency": "USD",
            "status": "ok",
            "source": "合成日线",
            "periods": {"1d": bars},
            "as_of": bars[-1]["ends_at"],
        }
    return quotes


def _load(market, cutoff, count, symbols=_SYMBOLS):
    if market is None:
        return {}
    try:
        if not hasattr(market, "daily_slice"):
            data = market.snapshot(cutoff)
        else:
            data = market.daily_slice(cutoff, symbols, count)
        return data if isinstance(data, dict) else {}
    except (KeyError, ValueError):
        # Some adapters reject the whole batch for a single unknown ticker.
        # Keep the remaining symbols, but do not count a smaller denominator.
        if not hasattr(market, "daily_slice") or not symbols:
            return {}
        if len(symbols) == 1:
            return {symbols[0]: {"status": "unsupported"}}
        pivot = len(symbols) // 2
        return _load(market, cutoff, count, symbols[:pivot]) | _load(
            market, cutoff, count, symbols[pivot:]
        )
    except (OSError, sqlite3.Error):
        # An unavailable archive must not stop the rest of the daily desk.
        return {}


def _visible_bars(quote, symbol, expected, cutoff, historical_slice):
    """Return a contiguous suffix only. Reject incomplete or mismatched editions."""
    if (
        not isinstance(quote, dict)
        or quote.get("instrument") != symbol
        or quote.get("currency") != "USD"
        or not quote.get("source")
        or not (quote.get("status") == "ok" or historical_slice and quote.get("status") == "stale")
    ):
        return []
    rows = []
    try:
        bars = quote["periods"]["1d"]
        latest = utc(datetime.fromisoformat(quote["as_of"]))
        if latest != utc(datetime.fromisoformat(bars[-1]["ends_at"])):
            return []
        end = expected[-1][1]
        if quote["status"] == "stale" and end == last_closed(SPY, cutoff):
            return []
        if historical_slice:
            bars = [b for b in bars if utc(datetime.fromisoformat(b["ends_at"])) <= end]
        for bar, (start, finish) in zip(reversed(bars), reversed(expected)):
            o, h, low, close, volume = (
                bar[key] for key in ("open", "high", "low", "close", "volume")
            )
            if (
                bar["closed"] is not True
                or utc(datetime.fromisoformat(bar["opened_at"])) != start
                or utc(datetime.fromisoformat(bar["ends_at"])) != finish
                or not finish <= utc(datetime.fromisoformat(bar["available_at"])) <= cutoff
                or type(bar["revision"]) is not int
                or bar["revision"] < 1
                or any(
                    type(x) not in (int, float) or not isfinite(x) or x > 2**53
                    for x in (o, h, low, close, volume)
                )
                or not (0 < low <= o <= h and low <= close <= h and volume >= 0)
                or not isfinite(2**53 / low)
            ):
                break
            rows.append(bar)
    except (TypeError, ValueError, IndexError, KeyError, OverflowError):
        return []
    return rows[::-1]


def _pool(edition, spans, cutoff, etf, min_listing_days):
    close = spans[-1][1]
    active, excluded = _members(edition, close.date())
    exposure, incomplete = _exposure(edition, active, close, cutoff)
    members, pending = {}, {}
    for symbol, row in sorted(active.items()):
        indices = {i.upper().replace(" ", "").replace("-", "") for i in row["indices"]}
        if not indices:
            pending[symbol] = "缺少当期指数归属"
        elif symbol in (SPY, SOXX, QQQ) or indices.isdisjoint(_INDEX):
            excluded[symbol] = "不在当期标普 500 与纳指 100 并集"
        elif row["listed_on"] > spans[-min_listing_days][0].date():
            excluded[symbol] = f"上市未满 {min_listing_days} 个交易日"
        elif row["exclusion_reasons"]:
            excluded[symbol] = "、".join(row["exclusion_reasons"])
        else:
            members[symbol] = {"industry": row["industry"], "indices": row["indices"]}
    fund = None
    if etf in exposure:
        fund = next(
            item
            for item in edition.etfs
            if item.instrument == etf
            and (item.available_at or edition.available_at) <= cutoff
            and (item.effective_on or edition.effective_on) <= close.date()
        )
    return {
        "revision": edition.revision,
        "effective_on": edition.effective_on.isoformat(),
        "available_at": utc(edition.available_at).isoformat(),
        "members": members,
        "excluded": excluded,
        "pending": pending,
        "exposure": exposure,
        "incomplete_etfs": incomplete,
        "fund": fund,
    }


def frames(source, now, sessions, config, market, universe, *, after=None, tracked=()):
    """One stream for both daily inspection and historical simulation."""
    now = _DEMO_END if source == "demo" else utc(now)
    window = config.min_listing_days
    end = last_closed(SPY, now)
    needs = sessions + config.pause_days + 5
    if after is not None:
        # Prior days, including the breadth warm-up, have already been sealed.
        day = end.date()
        needs = 0
        while day > after:
            if session(SPY, day):
                needs += 1
            day -= _ONE_DAY
        if not needs:
            return
    spans = calendar(end, window + needs - 1)
    tracked = set(tracked)
    manifest = None
    if source == "demo":
        archive = _synthetic_quotes(spans)
    elif source == "sample":
        archive = _load(market, now, len(spans))
    elif universe is not None:
        try:
            manifest = read_membership(universe.path)
        except (ValueError, OSError, OverflowError, RecursionError):
            pass
    # Warm up both trailing five-session changes plus any ongoing pause.
    for stop in range(window, len(spans) + 1):
        expected = spans[stop - window : stop]
        close = expected[-1][1]
        day = close.date()
        cutoff = min(now, datetime.combine(day, time.max, _NY).astimezone(UTC))
        as_of = now if source == "sample" else cutoff
        name, edition = LABELS[source], None
        info = {
            "date": day.isoformat(),
            "as_of": as_of.isoformat(),
            "close_time": close.isoformat(),
            "revision": None,
            "available_at": None,
            "effective_on": None,
            "universe": name,
            "exposure": {},
            "incomplete_etfs": [],
            "members": {},
            "excluded": {},
            "pending": {},
            "fund": None,
        }
        if source == "sample":
            for symbol, group in ((MU, "存储"), (NVDA, "计算"), (AMD, "计算")):
                info["members"][symbol] = {"industry": group, "indices": ["固定观察组"]}
        else:
            try:
                if source == "demo":
                    edition = _synthetic_edition(day)
                elif manifest is not None:
                    name, edition = visible_edition(manifest, close, cutoff)
                    info["universe"] = f"本地时点样本 · {name}"
                if edition is None:
                    info["pending"]["股票池"] = (
                        "缺少有效的 sample_membership.json"
                        if manifest is None
                        else "当日尚无已生效且已公开的成分版本"
                    )
                else:
                    info.update(_pool(edition, expected, cutoff, config.etf, window))
            except (ValueError, OverflowError):
                info["pending"]["股票池"] = "成分、行业或 ETF 披露存在冲突，暂停筛选"
        if source == "local":
            # Resolve the *visible* constituents before requesting any bars.
            # An excluded or removed name may still have a queued order or
            # position. Retain its quotes without adding it back to breadth.
            tracked.update(info["members"])
            requested = tuple(sorted(tracked | {SPY, config.etf}))
            quotes = _load(market, cutoff, window, requested)
            unavailable = [
                s for s in info["members"]
                if isinstance(quotes.get(s), dict) and quotes[s].get("status") == "unsupported"
            ]
            if unavailable:
                info["unsupported"] = unavailable
        else:
            quotes = archive
            requested = tuple(archive) if source == "demo" else _SYMBOLS
        prices = {
            symbol: _visible_bars(quotes[symbol], symbol, expected, as_of, source != "local")
            for symbol in requested if symbol in quotes
        }
        yield info, prices, expected
