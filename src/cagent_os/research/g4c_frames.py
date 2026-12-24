"""Freeze the inputs actually consumed by G2 and replay one P2b rule change.

A day contains the publishable pool and the valid price suffixes as seen on
that day. Rolling windows usually need one new bar per symbol. A restatement
or gap replaces a window on that day only, never a past price or prior signal.
"""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from datetime import datetime

from .g1_market import last_closed, utc
from .g1_universe import _Fund, read_membership, visible_edition
from .g2_strategy import P2bConfig, _screen, _simulate
from .g2_strategy_data import _SYMBOLS, LABELS, SPY, _load, _pool, _visible_bars, frames

_TIMING = ("br_low_pct", "br_high_pct", "high_slots", "medium_slots", "low_slots")
_DAY = ("date", "close_time", "as_of")
_LEGACY = "P2b-frames-1"
_FORMAT = "P2b-frames-2"


def freeze(observations, capture, config, source):
    """Tap a single read before screening mutates the raw frame in-place."""
    if not isinstance(capture, list) or capture:
        raise ValueError("请为本次回放提供空的记录列表")
    pool = None
    previous = {}
    for info, prices, spans in observations:
        row = {k: info[k] for k in _DAY}
        row["index"] = len(capture)
        if not capture:
            row.update(format=_FORMAT, source=source, config=config.model_dump())
        # Membership snapshots (including explicit exclusions) can stay
        # unchanged across many sessions. Record each change before use.
        snapshot = {k: v for k, v in info.items() if k not in _DAY}
        if snapshot["fund"] is not None:
            snapshot["fund"] = snapshot["fund"].model_dump(mode="json")
        if snapshot != pool:
            pool = row["pool"] = deepcopy(snapshot)
        row["spans"] = [
            [a.isoformat(), b.isoformat()]
            for a, b in (spans[-1:] if capture else spans)
        ]
        updates = {}
        windows = {}
        for symbol, bars in prices.items():
            prior = previous.get(symbol, [])
            tail = prior[1:] if len(prior) == len(spans) else prior
            if bars and bars[:-1] == tail:
                updates[symbol] = deepcopy(bars[-1])
                windows[symbol] = [*tail, updates[symbol]]
            else:
                # A list resets the entire visible suffix. [] means no quote.
                updates[symbol] = windows[symbol] = deepcopy(bars)
        previous = windows
        row["prices"] = updates
        capture.append(row)
        yield info, prices, spans
        # A failed observation can be followed by successful observations.
        # Keep each gap identifiable even after later sessions have closed.
        if info.get("br100_pct") is None:
            row["missing_breadth"] = True


def _prices(row, prior, spans, cutoff):
    prices = {}
    for symbol, update in row["prices"].items():
        reset = isinstance(update, list)
        bars = update if reset else [update]
        if bars:
            # Re-check only newly stored values. Earlier suffixes have already
            # been validated against their own (no later) availability cutoff.
            quote = {
                "instrument": symbol,
                "currency": "USD",
                "status": "ok",
                "source": "P2b",
                "periods": {"1d": bars},
                "as_of": row["close_time"],
            }
            if len(_visible_bars(quote, symbol, spans, cutoff, False)) != len(bars):
                raise ValueError("冻结行情与当日时点不符")
        prices[symbol] = (
            bars if reset else [*prior.get(symbol, []), update][-len(spans) :]
        )
    return prices


def _restore(capture, config, *, enrich=True):
    """Expand updates forward without looking up any contemporary data."""
    spans, prices, pool = [], {}, {}
    window = config.min_listing_days
    timing = {k: getattr(config, k) for k in _TIMING}
    previous = None
    for index, row in enumerate(capture):
        cutoff = datetime.fromisoformat(row["as_of"])
        if row["index"] != index or (previous and cutoff < previous):
            raise ValueError("策略样本日期不连续或可见时点倒退")
        previous = cutoff
        if "pool" in row:
            pool = deepcopy(row["pool"])
            if pool["fund"] is not None:
                pool["fund"] = _Fund.model_validate_json(json.dumps(pool["fund"]))
        info = {**deepcopy(pool), **{k: row[k] for k in _DAY}}
        spans = (
            spans
            + [
                (datetime.fromisoformat(a), datetime.fromisoformat(b))
                for a, b in row["spans"]
            ]
        )[-window:]
        close = datetime.fromisoformat(row["close_time"])
        if (
            len(spans) != window
            or spans[-1][1] != close
            or close > cutoff
            or row["date"] != close.date().isoformat()
            or pool["available_at"]
            and datetime.fromisoformat(pool["available_at"]) > cutoff
            or pool["effective_on"]
            and pool["effective_on"] > row["date"]
        ):
            raise ValueError("成分或日历与当日时点不符")
        prices = _prices(row, prices, spans, cutoff)
        if not enrich:
            yield info, prices, spans
            continue
        info["timing"] = timing.copy()
        info["quotes"] = {
            symbol: {
                "open": bars[-1]["open"],
                "close": bars[-1]["close"],
                "volume": bars[-1]["volume"],
                "previous_close": bars[-2]["close"] if len(bars) >= 2 else None,
            }
            for symbol, bars in prices.items()
            if bars
        }
        yield info, prices, spans


def _fill_prices(info, prices, spans, quotes, symbols, sample):
    # Never mutate _restore's rolling window. A later archived delta relies on
    # the old window, even if a missing price was recovered in this edition.
    filled = prices.copy()
    cutoff = datetime.fromisoformat(info["as_of"])
    unsupported = set(info.get("unsupported", ()))
    for symbol in symbols:
        quote = quotes.get(symbol)
        if not isinstance(quote, dict):
            continue
        before = prices.get(symbol, [])
        bars = _visible_bars(quote, symbol, spans, cutoff, sample)
        if len(bars) > len(before) and (not before or bars[-len(before) :] == before):
            filled[symbol] = bars
            unsupported.discard(symbol)
        elif (
            not before
            and symbol in info["members"]
            and quote.get("status") == "unsupported"
        ):
            unsupported.add(symbol)
    if unsupported:
        info["unsupported"] = sorted(unsupported)
    else:
        info.pop("unsupported", None)
    return filled


def _history(capture, through, config, source, market, universe, tracked):
    """Reuse complete days and retry gaps strictly at their archived cutoffs."""
    sample = source == "sample"
    legacy = capture[0]["format"] == _LEGACY
    # Public backtests share one as-of across many sessions. Read one slice
    # per vintage. Local sessions each have their own point-in-time cutoff.
    sizes = Counter(row["as_of"] for row in capture) if sample else {}
    cached_at, cached = None, {}
    outstanding = set()
    manifest = None
    if (
        not sample
        and universe is not None
        and any(
            row.get("pool", {}).get("revision", 1) is None for row in capture[:through]
        )
    ):
        try:
            manifest = read_membership(universe.path)
        except (ValueError, OSError, OverflowError, RecursionError):
            pass
    for index, (info, prices, spans) in enumerate(
        _restore(capture[:through], config, enrich=False)
    ):
        gap = capture[index].get("missing_breadth")
        if legacy:
            check = info.copy()
            _screen(check, prices, spans, config)
            gap = check["br100_pct"] is None
        cutoff = datetime.fromisoformat(info["as_of"])
        if gap and info["revision"] is None and manifest is not None:
            # If the original pool was unavailable, only an edition already
            # disclosed by this date can supply its missing membership.
            try:
                name, edition = visible_edition(manifest, spans[-1][1], cutoff)
                if edition is not None:
                    info.update(_pool(edition, spans, cutoff, config.etf, len(spans)))
                    info["universe"] = f"本地时点样本 · {name}"
            except (ValueError, OverflowError):
                pass
        tracked.update(info["members"])
        if gap and sample:
            if cached_at != cutoff:
                cached_at = cutoff
                cached = _load(market, cutoff, len(spans) + sizes[info["as_of"]] - 1)
            prices = _fill_prices(info, prices, spans, cached, _SYMBOLS, True)
        elif not sample:
            # A symbol removed from today's breadth can still be held or
            # awaiting execution. Its missing open must not strand the lot.
            missing = {s for s in outstanding if len(prices.get(s, [])) < 2}
            if gap and info["members"]:
                missing.update(
                    s
                    for s in info["members"].keys() | {SPY, config.etf}
                    if len(prices.get(s, [])) < 100
                )
            if missing:
                needed = tuple(sorted(missing))
                quotes = _load(market, cutoff, len(spans), needed)
                prices = _fill_prices(info, prices, spans, quotes, needed, False)
        yield info, prices, spans
        # The state machine finishes the yielded day before asking for more.
        outstanding = {p["instrument"] for p in info.get("positions", ())}
        outstanding.update(
            s["instrument"]
            for s in info.get("signals", ())
            if s["state"] == "triggered"
        )


def continue_frames(capture, config, source, now, market, universe):
    """Resume from one owner's verified archive, independent of chart length.

    Recover an interior gap or tail without refreshing complete earlier days.
    Only today's session can advance its cutoff and accept current revisions.
    """
    if (
        not capture
        or capture[0].get("format") not in (_LEGACY, _FORMAT)
        or capture[0].get("source") != source
        or capture[0].get("config") != config.model_dump()
        or len(capture) <= config.pause_days + 5
    ):
        raise ValueError("日常接续需要同一来源和规则版本的完整样本")
    end = last_closed(SPY, now)
    previous = datetime.fromisoformat(capture[-1]["close_time"])
    if previous > end or datetime.fromisoformat(capture[-1]["as_of"]) > utc(now):
        raise ValueError("日常跟踪时点不能倒退")
    through = len(capture) - (previous == end)
    tracked = set()
    yield from _history(capture, through, config, source, market, universe, tracked)
    after = datetime.fromisoformat(capture[through - 1]["close_time"]).date()
    yield from frames(
        source,
        now,
        0,
        config,
        market,
        universe,
        after=after,
        tracked=tracked,
    )


def replay(capture: list, config: P2bConfig, *, start: str | None = None) -> list[dict]:
    """Start from cash on an optional held-out session, retaining regime history."""
    if (
        not capture
        or capture[0].get("format") not in (_LEGACY, _FORMAT)
        or capture[0].get("source") not in LABELS
    ):
        raise ValueError("缺少本版可重放的策略样本")
    settings = config.model_dump()
    if settings != {**capture[0]["config"], "wait_days": config.wait_days}:
        raise ValueError("同一份样本只能调整观察交易日")
    # Revalidate copied models too, including the trial's observation period.
    config = P2bConfig(**settings)
    dates = [row["date"] for row in capture[config.pause_days + 5 :]]
    if not dates or start is not None and start not in dates:
        raise ValueError("样本外起点须为已记录窗口内的交易日")
    days, _ = _simulate(
        config,
        _restore(capture, config),
        start=start,
        dated_factors=capture[0]["format"] != _LEGACY,
    )
    for day in days:
        day["exits"] = {
            holding["instrument"]: holding["exit_next_open"]
            for holding in day["positions"]
            if holding["exit_next_open"]
        }
    return days
