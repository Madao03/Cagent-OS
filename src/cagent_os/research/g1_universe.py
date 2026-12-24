"""Read-only breadth and ETF checks for an optional, explicitly local sample.

Each revision is a full replacement for one membership effective date, not
a delta. Neither this file nor the absence of one establishes index coverage.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .g1_market import last_closed, session, utc

_SAMPLE = ("NASDAQ:MU", "NASDAQ:NVDA", "NASDAQ:AMD")
_MAX_FILE = 1024 * 1024
_INSTRUCTIONS = (
    "可选文件 sample_membership.json。使用 version=1、name、snapshots 数组。"
    "每版写 effective_on（生效日）、available_at（含时区）、revision、members 全量名单。"
    "成员写 instrument、industry、listed_on，可选 index、delisted_on、exclusion_reasons。"
    "etfs 可选，每项写 instrument 和 holdings 数组，持仓写 instrument、weight_pct。"
    "ETF 可另填 leveraged、effective_on 与 available_at，时间缺省沿用该版。"
)
_Symbol = Annotated[str, Field(pattern=r"^(NASDAQ|NYSE|AMEX):[A-Z][A-Z0-9.-]{0,11}$")]
_Label = Annotated[str, Field(min_length=1, max_length=80)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class _Member(_Input):
    instrument: _Symbol
    industry: _Label
    listed_on: date
    delisted_on: date | None = None
    index: _Label | None = None
    exclusion_reasons: list[_Label] = Field(default_factory=list, max_length=10)


class _Holding(_Input):
    instrument: _Symbol
    weight_pct: Decimal = Field(gt=0, le=100, decimal_places=8)


class _Fund(_Input):
    instrument: _Symbol
    effective_on: date | None = None
    available_at: AwareDatetime | None = None
    holdings: list[_Holding] = Field(min_length=1)
    leveraged: bool | None = None


class _Edition(_Input):
    effective_on: date
    available_at: AwareDatetime
    revision: int = Field(gt=0)
    members: list[_Member] = Field(min_length=1)
    etfs: list[_Fund] = Field(default_factory=list)


class _Manifest(_Input):
    version: Literal[1]
    name: _Label
    snapshots: list[_Edition] = Field(min_length=1)


def read_membership(path: Path) -> _Manifest:
    """Read and validate one bounded, immutable-in-use copy for a whole run."""
    if path.is_symlink() or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError
    return _Manifest.model_validate_json(raw)


def visible_edition(manifest: _Manifest, close: datetime, now: datetime):
    visible = {}
    for item in manifest.snapshots:
        if item.effective_on > close.date() or item.available_at > now:
            continue
        key = (item.effective_on, item.revision)
        if key in visible and visible[key] != item:
            raise ValueError
        visible[key] = item
    return manifest.name, visible[max(visible)] if visible else None


def _select(path, close, now):
    return visible_edition(read_membership(path), close, now)


def _members(edition, day):
    # Index overlap is intentional. Contradictory listing dates or industry
    # assignments for the same instrument cannot be resolved by input order.
    canonical = {}
    indices = defaultdict(set)
    for row in edition.members:
        if row.delisted_on and row.delisted_on <= row.listed_on:
            raise ValueError
        data = row.model_dump(exclude={"index"})
        if canonical.setdefault(row.instrument, data) != data:
            raise ValueError
        if row.index:
            indices[row.instrument].add(row.index)
    active, excluded = {}, {}
    for key, row in canonical.items():
        if row["listed_on"] > day:
            excluded[key] = "尚未上市"
        elif row["delisted_on"] and row["delisted_on"] <= day:
            excluded[key] = "已退市"
        else:
            active[key] = {**row, "indices": sorted(indices[key])}
    return active, excluded


def _exposure(edition, active, close, now):
    exposure, incomplete = {}, []
    seen = set()
    for fund in edition.etfs:
        effective = fund.effective_on or edition.effective_on
        available = fund.available_at or edition.available_at
        if effective > close.date() or available > now:
            continue
        if fund.instrument in seen:
            raise ValueError
        seen.add(fund.instrument)
        weights = {h.instrument: h.weight_pct for h in fund.holdings}
        if len(weights) != len(fund.holdings) or sum(weights.values()) > 100:
            raise ValueError
        if sum(weights.values()) != 100 or weights.keys() - active.keys():
            incomplete.append(fund.instrument)
            continue
        industries = defaultdict(Decimal)
        for key, weight in weights.items():
            industries[active[key]["industry"]] += weight
        exposure[fund.instrument] = {
            "effective_on": effective.isoformat(),
            "available_at": utc(max(available, edition.available_at)).isoformat(),
            "industry_pct": {key: float(value) for key, value in industries.items()},
        }
    return exposure, incomplete


def _schedule(close):
    expected = []
    day = close.date()
    while len(expected) < 100:
        if span := session(_SAMPLE[0], day):
            expected.append(span)
        day -= timedelta(days=1)
    return expected[::-1]


def _above(symbol, quote, schedule, now):
    """Independently check exactly 100 visible sessions, including this close."""
    if (
        not quote
        or quote.get("status") != "ok"
        or not quote.get("source")
        or quote.get("instrument") != symbol
        or quote.get("currency") != "USD"
    ):
        return None
    try:
        bars = quote["periods"]["1d"][-100:]
        if utc(datetime.fromisoformat(quote["as_of"])) != schedule[-1][1]:
            return None
        prices = []
        for bar, (start, end) in zip(bars, schedule, strict=True):
            if (
                bar["closed"] is not True
                or utc(datetime.fromisoformat(bar["opened_at"])) != start
                or utc(datetime.fromisoformat(bar["ends_at"])) != end
                or not end <= utc(datetime.fromisoformat(bar["available_at"])) <= now
                or type(bar["close"]) not in (float, int)
                or not 0 < bar["close"] <= 2**53
            ):
                return None
            prices.append(Decimal(str(bar["close"])))
        return prices[-1] * 100 > sum(prices)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


class Universe:
    def __init__(self, path: Path):
        self.path = Path(path)

    def snapshot(self, market: dict, now: datetime) -> dict:
        now = utc(now)
        result = {
            "sample": True,
            "universe": "本地样本",
            "status": "",
            "complete": False,
            "eligible": 0,
            "total": 0,
            "above": 0,
            "br100_pct": None,
            "coverage": "0/0",
            "as_of": None,
            "effective_on": None,
            "available_at": None,
            "revision": None,
            "members": [],
            "excluded": {},
            "industry_exposure": {},
            "incomplete_etfs": [],
            "instructions": _INSTRUCTIONS,
        }
        try:
            close = last_closed(_SAMPLE[0], now)
            schedule = _schedule(close)
            result["as_of"] = close.isoformat()
            if not self.path.exists() and not self.path.is_symlink():
                active = {symbol: {} for symbol in _SAMPLE}
                result["universe"] = "MU、NVDA、AMD 三股样本"
                label = "仅含 MU、NVDA、AMD，未接入指数成分"
            else:
                name, edition = _select(self.path, close, now)
                if not edition:
                    result["status"] = "该时点没有已生效且可见的本地成分样本"
                    return result
                active, excluded = _members(edition, close.date())
                exposure, incomplete = _exposure(edition, active, close, now)
                result.update(
                    universe=f"本地样本 · {name}",
                    revision=edition.revision,
                    effective_on=edition.effective_on.isoformat(),
                    available_at=utc(edition.available_at).isoformat(),
                    excluded=excluded,
                    industry_exposure=exposure,
                    incomplete_etfs=incomplete,
                )
                label = "仅核对本地样本，未验证指数覆盖"
        except (ValueError, OSError, OverflowError, RecursionError):
            result["status"] = "本地成分文件或交易日历未通过核对，暂停计算"
            return result

        for key, member in sorted(active.items()):
            if member.get("listed_on", date.min) > schedule[0][0].date():
                hit = None
            else:
                hit = _above(key, market.get(key), schedule, now)
            result["members"].append(
                {
                    "instrument": key,
                    "industry": member.get("industry"),
                    "indices": member.get("indices", []),
                    "above_sma100": hit,
                }
            )
            result["eligible"] += int(hit is not None)
            result["above"] += int(hit is True)
        total, count = len(active), result["eligible"]
        result.update(total=total, coverage=f"{count}/{total}", complete=count == total > 0)
        if result["complete"]:
            result["br100_pct"] = result["above"] * 100 / count
            result["status"] = f"{label}。按最近 100 个交易日收盘计算"
        else:
            result["status"] = f"{label}。连续 100 日行情覆盖 {count}/{total}，暂不计算广度"
        return result
