"""Deterministic virtual market. All prices, volumes and receipt times are made up."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from .market_store import TIMEFRAMES, Bar, MarketStore, session_window, utc

DEMO_GAP = datetime(2024, 2, 8, 22, tzinfo=UTC)  # ten MU sessions
DEMO_BEFORE = datetime(2024, 5, 6, 20, 30, tzinfo=UTC)
DEMO_AS_OF = datetime(2024, 5, 6, 22, tzinfo=UTC)


def _calendar(symbol: str, first: date, missing: date) -> tuple[tuple[datetime, datetime], ...]:
    # The extra expected but unseeded close detects stale requests. Never
    # extrapolate the sample's trading days into a live exchange calendar.
    sessions = []
    day = first
    while day <= missing:
        if window := session_window(symbol, day):
            sessions.append(window)
        day += timedelta(days=1)
    return tuple(sessions)


_SESSIONS = {
    "NASDAQ:MU": _calendar("NASDAQ:MU", date(2024, 1, 26), date(2024, 5, 7)),
    "COINBASE:BTCUSD": _calendar("COINBASE:BTCUSD", date(2023, 1, 9), date(2024, 5, 13)),
}


def expected_ends(symbol: str, timeframe: str, as_of: datetime) -> list[datetime]:
    """Expected closes through the first unseeded slot of this fixture."""
    if symbol not in TIMEFRAMES or TIMEFRAMES[symbol] != timeframe:
        raise ValueError("演练标的与周期不匹配")
    cutoff = utc(as_of)
    return [end for _, end in _SESSIONS[symbol] if end <= cutoff]


def _bar(symbol: str, i: int, start: datetime, end: datetime) -> Bar:
    if symbol == "NASDAQ:MU":
        opening = round(92 + 0.24 * i, 2)
        spread = 1.60
        close = round(opening + ((i * 7) % 13 - 6) * 0.52, 2)
        volume = 20_000_000 + (i * 883_031) % 8_000_000
    else:
        opening = 65_000 - i * 138
        spread = 1_300
        close = opening + ((i * 19) % 13 - 6) * 340
        volume = 42_000 + (i * 503) % 16_000
    return Bar(
        symbol=symbol,
        timeframe=TIMEFRAMES[symbol],
        opened_at=start,
        ends_at=end,
        published_at=end + timedelta(seconds=60),
        received_at=end + timedelta(seconds=65),
        available_at=end + timedelta(seconds=70),
        open=opening,
        high=round(max(opening, close) + spread, 2),
        low=round(min(opening, close) - spread, 2),
        close=close,
        volume=volume,
        closed=True,
        revision=1,
    )


def seed_market(store: MarketStore) -> int:
    """Insert 70 periods per series plus one delayed MU correction, once."""
    bars = []
    for symbol, windows in _SESSIONS.items():
        series = [_bar(symbol, i, *window) for i, window in enumerate(windows[:-1])]
        if symbol == "NASDAQ:MU":
            first = replace(series[-1], high=111.0, low=102.0, close=103.0)
            series[-1] = first
            series.append(
                replace(
                    first,
                    close=109.0,
                    revision=2,
                    published_at=first.ends_at + timedelta(hours=1),
                    received_at=first.ends_at + timedelta(hours=1, seconds=5),
                    available_at=first.ends_at + timedelta(hours=1, seconds=10),
                )
            )
        else:
            series[-1] = replace(series[-1], close=53_400.0, low=52_100.0)
        bars.extend(series)
    return store.ingest(bars)
