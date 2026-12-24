"""Reviewed quarterly disclosures for company research (USD millions, US GAAP).

EX-99.1 alone omits NVIDIA's reportable segments and Micron's "All other".
Pin both source tables per period. A local BriefStore edition can corroborate
a published statement, never supply missing amounts from a different period.
"""

from __future__ import annotations

import re
from calendar import month_name
from dataclasses import asdict, dataclass
from datetime import date

from .brief_rules import _WITHDRAWAL, _time

_MU, _NVDA = "NASDAQ:MU", "NASDAQ:NVDA"
_CIK = {_MU: "723125", _NVDA: "1045810"}
_NV = ("计算与网络", "图形")
_MU_OLD = ("计算与网络", "存储", "移动", "嵌入式", "其他")
_MU_NEW = ("云存储器", "核心数据中心", "移动与客户端", "汽车与嵌入式", "其他")


@dataclass(frozen=True)
class _NonGAAP:
    """As originally released, not a later quarter's recast comparison."""

    gross_margin_pct: float
    gross: int
    opex: int
    op: int
    net: int
    eps: float


@dataclass(frozen=True)
class _Quarter:
    symbol: str
    quarter: str
    end: str
    published: str  # Release date, not the time all supplemental sources became available.
    release: str
    supplement: str
    labels: tuple[str, ...]
    amounts: tuple[int, ...]
    sales: int
    cost: int
    gross: int
    expenses: tuple[int, ...]  # R&D, SG&A, other operating expense (if separately stated)
    op: int
    other: tuple[int, ...]  # Interest income, interest expense, other net OR aggregate
    pre: int
    tax: int  # Subtract a provision; a benefit has negative sign.
    equity: int | None  # No separate post-tax line when None.
    net: int
    eps: float  # Diluted, USD/share
    non_gaap: _NonGAAP
    note: str = ""
    revision: int = 1


# First (quarterly) column of each EX-99.1 operations/income statement.
# Segments come from the indicated 10-Q or EX-99.2, in the order above.
# Non-GAAP: MU Quarterly Financial Results or NVDA GAAP reconciliation
# (both in EX-99.1). NVDA's FY27 Q3 summary rounds to *billions*.
# Revisions to evidence or figures require a distinct revision number.
# fmt: off
_ARCHIVE = (
    _Quarter(
        _MU, "FY2027 Q1", "2026-12-03", "2026-12-17",
        "000072312526000042/a2027q1ex991-pressrelease.htm",
        "000072312526000044/mu-20261203.htm",
        _MU_NEW, (20909, 20892, 13485, 8323, 4),
        sales=63613, cost=8448, gross=55165, expenses=(1855, 544, 3),
        op=52763, other=(1064, 0, 1422), pre=55249, tax=8038, equity=None,
        net=47211, eps=41.19,
        non_gaap=_NonGAAP(87.0, 55332, 2155, 53177, 45895, 39.93),
    ),
    _Quarter(
        _MU, "FY2026 Q4", "2026-09-03", "2026-09-30",
        "000072312526000018/a2026q4ex991-pressrelease.htm",
        "000072312526000044/mu-20261203.htm",
        _MU_NEW, (16283, 18002, 13114, 6824, 6),
        sales=54229, cost=7182, gross=47047, expenses=(1913, 859, 524),
        op=43751, other=(575, 0, -88), pre=44238, tax=6583, equity=46,
        net=37701, eps=32.87,
        non_gaap=_NonGAAP(87.0, 47204, 2568, 44636, 38398, 33.42),
        note="分部取自 FY2027 Q1 的 10-Q 中 FY2026 Q4 比较列。利润表按当季公告列示。",
    ),
    _Quarter(
        _MU, "FY2025 Q2", "2025-02-27", "2025-03-20",
        "000072312525000006/a2025q2ex991-pressrelease.htm",
        "000072312525000009/mu-20250227.htm",
        _MU_OLD, (4564, 1392, 1068, 1025, 4),
        sales=8053, cost=5090, gross=2963, expenses=(898, 285, 7),
        op=1773, other=(108, -112, -11), pre=1758, tax=177, equity=2,
        net=1583, eps=1.41,
        non_gaap=_NonGAAP(37.9, 3053, 1046, 2007, 1783, 1.56),
    ),
    _Quarter(
        _MU, "FY2025 Q1", "2024-11-28", "2024-12-18",
        "000072312524000046/a2025q1ex991-pressrelease.htm",
        "000072312524000047/mu-20241128.htm",
        _MU_OLD, (4395, 1731, 1527, 1052, 4),
        sales=8709, cost=5361, gross=3348, expenses=(888, 288, -2),
        op=2174, other=(107, -118, -11), pre=2152, tax=283, equity=1,
        net=1870, eps=1.67,
        non_gaap=_NonGAAP(39.5, 3441, 1047, 2394, 2037, 1.79),
    ),
    _Quarter(
        _NVDA, "FY2027 Q3", "2026-10-25", "2026-11-17",
        "000104581026000088/q3fy27pr.htm",
        "000104581026000101/nvda-20261025.htm",
        _NV, (105970, 9874),
        sales=115844, cost=29168, gross=86676, expenses=(7454, 1702),
        op=77520, other=(1497,), pre=79017, tax=13730, equity=None,
        net=65287, eps=2.70,
        non_gaap=_NonGAAP(74.9, 86724, 8841, 77883, 64870, 2.68),
        note="分部金额取自 2026-12-09 签署的 10-Q。",
    ),
    _Quarter(
        _NVDA, "FY2027 Q2", "2026-07-26", "2026-08-26",
        "000104581026000073/q2fy27pr.htm",
        "000104581026000075/nvda-20260726.htm",
        _NV, (88299, 7922),
        sales=96221, cost=24079, gross=72142, expenses=(7054, 1354),
        op=63734, other=(7773,), pre=71507, tax=11819, equity=None,
        net=59688, eps=2.46,
        non_gaap=_NonGAAP(75.0, 72188, 8232, 63956, 53954, 2.22),
    ),
    _Quarter(
        _NVDA, "FY2025 Q4", "2025-01-26", "2025-02-26",
        "000104581025000021/q4fy25pr.htm",
        "000104581025000021/q4fy25cfocommentary.htm",
        _NV, (36036, 3295),
        sales=39331, cost=10608, gross=28723, expenses=(3714, 975),
        op=24034, other=(511, -61, 733), pre=25217, tax=3126, equity=None,
        net=22091, eps=0.89,
        non_gaap=_NonGAAP(73.5, 28894, 3378, 25516, 22066, 0.89),
    ),
    _Quarter(
        _NVDA, "FY2025 Q3", "2024-10-27", "2024-11-20",
        "000104581024000315/q3fy25pr.htm",
        "000104581024000315/q3fy25cfocommentary.htm",
        _NV, (31036, 4046),
        sales=35082, cost=8926, gross=26156, expenses=(3390, 897),
        op=21869, other=(472, -61, 36), pre=22316, tax=3007, equity=None,
        net=19309, eps=0.78,
        non_gaap=_NonGAAP(75.0, 26322, 3046, 23276, 20010, 0.81),
    ),
)
# fmt: on


def _equation(values: tuple[int, ...], total: int) -> str:
    if any(type(v) is not int for v in (*values, total)) or sum(values) != total:
        raise ValueError("财报金额未能勾稽")
    terms = "".join(f" {'+' if v >= 0 else '−'} {abs(v):,}" for v in values[1:])
    return f"{values[0]:,}{terms} = {total:,}"


def _non_gaap(q: _Quarter, url: str) -> dict:
    adjusted = q.non_gaap
    if (
        adjusted.gross - adjusted.opex != adjusted.op
        or round(100 * adjusted.gross / q.sales, 1) != adjusted.gross_margin_pct
    ):
        raise ValueError("非 GAAP 营业利润或毛利率未能勾稽")
    notes = "采用公司当季公告披露的调整口径，不套用后续重列值。"
    if q.quarter.startswith("FY2027"):
        notes = (
            "美光自 FY2027 Q1 起剔除股权投资损益，并重列比较期数据。与原公告比较时需留意口径变化。"
            if q.symbol == _MU
            else "英伟达自 FY2027 Q1 起将股权激励费用计入非 GAAP 业绩，并重列比较期数据。"
        )
    return {**asdict(adjusted), "source_url": url, "notes": notes}


def _report(q: _Quarter) -> dict:
    opex, other = sum(q.expenses), sum(q.other)
    checks = [
        ["分部收入合计", _equation(q.amounts, q.sales)],
        ["毛利", _equation((q.sales, -q.cost), q.gross)],
        ["营业费用净额", _equation(q.expenses, opex)],
        ["营业利润", _equation((q.gross, -opex), q.op)],
    ]
    if len(q.other) > 1:
        checks.append(["利息及其他净额", _equation(q.other, other)])
    checks += [
        ["税前利润", _equation((q.op, other), q.pre)],
        [
            "净利润",
            _equation((q.pre, -q.tax) if q.equity is None else (q.pre, -q.tax, q.equity), q.net),
        ],
    ]
    notes = (
        "按报告分部拆分收入。数据中心等市场平台属于另一种分类，不能重复相加。"
        if q.symbol == _NVDA
        else "按本季业务单元拆分收入。美光调整过分部划分，新旧业务单元不能直接比较。"
    )
    notes += "税后单列权益法损益。" if q.equity is not None else "本季未单列税后权益法损益。"
    base = f"https://www.sec.gov/Archives/edgar/data/{_CIK[q.symbol]}/"
    segment_source = (
        "CFO 说明 · 分部收入" if "cfocommentary" in q.supplement else "10-Q · 分部收入"
    )
    segments = [[k, v] for k, v in zip(q.labels, q.amounts, strict=True)]
    ticker = q.symbol.split(":")[1].lower()
    return {
        "symbol": q.symbol,
        "quarter": q.quarter,
        "end": q.end,
        "published": q.published,
        "basis": "US GAAP",
        "unit": "USD millions",
        "eps": q.eps,
        "non_gaap": _non_gaap(q, base + q.release),
        "revision": q.revision,
        "version": f"{ticker}-fy{q.quarter[4:6]}-q{q.quarter[-1]}-v{q.revision}",
        "source_url": base + q.release,
        "sources": [
            {"label": "8-K 附件 99.1 · 季度利润表", "url": base + q.release},
            {"label": segment_source, "url": base + q.supplement},
        ],
        "notes": notes + q.note,
        "checks": checks,
        "highlights": [
            f"{k}收入 {v:,} 百万美元，占营业收入 {v / q.sales:.1%}。"
            for k, v in sorted(segments, key=lambda item: -item[1])[:2]
        ]
        + [f"毛利率 {q.gross / q.sales:.1%}，净利率 {q.net / q.sales:.1%}。"],
        "segments": segments,
        "sales": q.sales,
        "cost": q.cost,
        "gross": q.gross,
        "opex": opex,
        "op": q.op,
        "other": other,
        "pre": q.pre,
        "tax": q.tax,
        "equity": q.equity if q.equity is not None else 0,
        "net": q.net,
        "origin": "archive",
        "doc_id": None,
        "edition": 1,
    }


def _statement_rows(q):
    """The GAAP column of these specific releases, including MU's unnamed subtotal."""
    mu = q.symbol == _MU
    loss = " (loss)" if q.labels == _MU_OLD else ""
    yield "Revenue", q.sales
    yield "Cost of goods sold" if mu else "Cost of revenue", q.cost
    yield "Gross margin" if mu else "Gross profit", q.gross
    if not mu:
        yield "Operating expenses", None
    yield "Research and development", q.expenses[0]
    if mu:
        yield "Selling, general, and administrative", q.expenses[1]
        yield "Other operating (income) expense, net", q.expenses[2]
    else:
        yield "Sales, general and administrative", q.expenses[1]
        yield "Total operating expenses", sum(q.expenses)
    yield "Operating income" + loss, q.op
    if len(q.other) == 3:
        yield "Interest income", q.other[0]
        yield "Interest expense", q.other[1]
        yield "Other non-operating income (expense), net" if mu else "Other, net", q.other[2]
    if mu:
        yield "", q.pre
        yield "Income tax (provision) benefit", -q.tax
        if q.equity is not None:
            yield "Equity in net income (loss) of equity method investees", q.equity
    else:
        yield (
            "Other income (expense), net" if len(q.other) == 3 else "Other income, net",
            sum(q.other),
        )
        yield "Income before income tax", q.pre
        yield "Income tax expense", q.tax
    yield "Net income" + loss, q.net
    if mu:
        yield "Earnings" + loss + " per share", None
    else:
        yield (
            "Net income per share (A):" if q.quarter == "FY2025 Q3" else "Net income per share:",
            None,
        )
    yield "Basic", "skip"
    yield "Diluted", q.eps


def _matches(q: _Quarter, text: str) -> bool:
    """Verify one complete statement in public_feed._plaintext format.

    Require the issuer, first quarterly column, date, scale and full row sequence.
    Keep annual/comparative columns in place to detect a missing current cell.
    """
    if not isinstance(text, str) or _WITHDRAWAL.search(text.casefold()):
        return False
    mu = q.symbol == _MU
    title = (
        "CONSOLIDATED STATEMENTS OF OPERATIONS"
        if mu
        else "CONDENSED CONSOLIDATED STATEMENTS OF INCOME"
    )
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    if lines.count(title) != 1:
        return False
    start = lines.index(title)
    if not start or lines[start - 1] != (
        "MICRON TECHNOLOGY, INC." if mu else "NVIDIA CORPORATION"
    ):
        return False
    unit = "amounts" if mu else "data"
    if lines[start + 1 : start + 3] != [f"(In millions, except per share {unit})", "(Unaudited)"]:
        return False

    rows = [[cell.strip() for cell in s.split("|")] for s in lines[start + 3 : start + 30]]
    if len(rows) < 4:
        return False
    end = date.fromisoformat(q.end)
    day = f"{month_name[end.month]} {end.day},"
    quarter = int(q.quarter[-1])
    if mu:
        width = 3 if quarter == 1 else 5
        if rows[0][0] != f"{('1st', '2nd', '3rd', '4th')[quarter - 1]} Qtr.":
            return False
        if len(rows[1]) != width or rows[1][0] != f"{day} {end.year}":
            return False
        offset = 2
    else:
        width = 4
        if rows[0][0] != "Three Months Ended" or rows[1][0] != day or rows[2][0] != str(end.year):
            return False
        if len(rows[1]) != width or len(rows[2]) != width:
            return False
        offset = 3
    for i, (label, amount) in enumerate(_statement_rows(q), offset):
        if i >= len(rows) or (label and rows[i][0] != label):
            return False
        cells = rows[i][1:] if label else rows[i]
        if amount is None:
            if cells:
                return False
            continue
        values = [v for v in cells if v != "$"]
        if len(values) != width or any(not _NUMBER.fullmatch(v) for v in values):
            return False
        if amount == "skip":
            continue
        if isinstance(amount, float):
            expected = f"{amount:.2f}"
        elif amount < 0:
            expected = f"({-amount:,})"
        else:
            expected = f"{amount:,}" if amount else "—"
        if values[0] != expected:
            return False
    return True


def project(documents: list[dict]) -> tuple[dict, dict]:
    """Never combine editions or resurrect a superseded local citation."""
    result = {symbol: [] for symbol in _CIK}
    warnings = {symbol: "" for symbol in _CIK}
    by_event = {}
    for doc in documents:
        symbol = doc.get("symbol")
        if not isinstance(symbol, str) or symbol not in _CIK or doc.get("source") != "SEC EDGAR":
            continue
        published = _time(doc.get("published_at"))
        if published and published.date().isoformat() > _LATEST[symbol]:
            warnings[symbol] = (
                "本地有更新的 SEC 公告，尚未核齐季度利润表和分部收入。"
                f"已核对的业绩公告截至 {_LATEST[symbol]}。"
            )
        event = doc.get("event_id")
        edition = doc.get("edition")
        if isinstance(event, str) and type(edition) is int and edition > 0:
            by_event.setdefault((symbol, event), []).append(doc)

    for q in _ARCHIVE:
        report = _report(q)
        result[q.symbol].append(report)
        event = f"sec:{_CIK[q.symbol]}:8-K:2.02:{q.published}:99.1"
        candidates = by_event.get((q.symbol, event), [])
        if not candidates:
            continue
        edition = max(d["edition"] for d in candidates)
        latest = [d for d in candidates if d["edition"] == edition]
        doc = latest[0]
        if (
            len(latest) == 1
            and type(doc.get("id")) is int
            and doc["id"] > 0
            and doc.get("url") == report["source_url"]
            and doc.get("occurred_at") == q.published
            and (published := _time(doc.get("published_at")))
            and published.date().isoformat() == q.published
            and isinstance(doc.get("raw_sha256"), str)
            and re.fullmatch("[0-9a-f]{64}", doc["raw_sha256"])
            and _matches(q, doc.get("text", ""))
        ):
            report.update(origin="sec", doc_id=doc["id"], edition=edition)
        elif not warnings[q.symbol]:
            warnings[q.symbol] = (
                f"{q.quarter} 对应的本地 SEC 版本未通过核对。该季仅展示原公告存档。"
            )
    return result, warnings


_LATEST = {sym: max(q.published for q in _ARCHIVE if q.symbol == sym) for sym in _CIK}
_NUMBER = re.compile(r"—|(?P<loss>\()?[0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{2})?(?(loss)\))")


def snapshot(documents: list[dict]) -> dict:
    """Return complete quarterly statements for the two covered issuers, newest first."""
    return project(documents)[0]


def status(documents: list[dict]) -> dict:
    """Coverage warnings, independent of whether a report can be drawn."""
    return project(documents)[1]
