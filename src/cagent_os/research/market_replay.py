"""Walk forward through the last scheduled checks, retaining the original evidence."""

from __future__ import annotations

from datetime import datetime, timedelta

from .market_demo import expected_ends
from .market_indicators import RULE_ID, RULE_VERSION, compute_snapshot
from .market_store import MarketStore, utc

_DELAY_MINUTES = 30
_MAX_ROWS = 12


def _entry(snapshot: dict) -> dict:
    return {
        "close": snapshot["values"]["close"],
        "sma20": snapshot["values"]["sma20"],
        "state": snapshot["rule"]["state"],
        "reason": snapshot["rule"]["reason"],
        "revision": snapshot["last_revision"],
        "digest": snapshot["trace"]["digest"],
    }


def replay_signals(
    store: MarketStore, symbol: str, timeframe: str, as_of: datetime
) -> dict:
    """Count initial conditions and compare with corrections visible by as_of.

    Both columns end at the same period. Later bars cannot affect a historical
    comparison, even if their prices are visible by the time of this replay.
    """
    cutoff = utc(as_of)
    delay = timedelta(minutes=_DELAY_MINUTES)
    due = [
        end for end in expected_ends(symbol, timeframe, cutoff) if end + delay <= cutoff
    ]
    rows = []
    counts = {"hit": 0, "miss": 0, "gap": 0, "changed": 0}
    latest = store.history(symbol, timeframe, cutoff) if due else []
    for end in due[-_MAX_ROWS:]:
        checked_at = end + delay
        # Keep missing periods in the calendar: skipping one changes the SMA.
        prefix = expected_ends(symbol, timeframe, checked_at)
        then = _entry(
            compute_snapshot(
                symbol,
                timeframe,
                checked_at,
                store.history(symbol, timeframe, checked_at),
                prefix,
            )
        )
        revised = _entry(
            compute_snapshot(
                symbol,
                timeframe,
                cutoff,
                [bar for bar in latest if bar.ends_at <= end],
                prefix,
            )
        )
        rows.append(
            {
                "end": end.isoformat(),
                "checked_at": checked_at.isoformat(),
                "then": then,
                "revised": revised,
            }
        )
        counts[then["state"]] += 1
        counts["changed"] += int(then["state"] != revised["state"])

    return {
        "synthetic": True,
        "symbol": symbol,
        "timeframe": timeframe,
        "as_of": cutoff.isoformat(),
        "rule_id": RULE_ID,
        "rule_version": RULE_VERSION,
        "delay_minutes": _DELAY_MINUTES,
        "rows": rows,
        "counts": counts,
    }
