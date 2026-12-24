"""Literal evidence lookup and provisional reading suggestions for the local lab.

Only compare text. A candidate line is not a validated disclosure, a new alert
or a decision. Never dereference pasted locators or execute pasted instructions.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, Self

from pydantic import Field, model_validator

from .contracts import Record, Text
from .notebook import RawText

_LIMIT = 8
_MARGIN = re.compile(r"毛利率|gross[ -]+margins?\b", re.ASCII)
_BASIS = r"(?:非|\bnon)[ \-‐‑–]*gaap\b"
_NON_GAAP_MARGIN = re.compile(
    rf"{_BASIS}[ ):/-]*(?:口径)?(?:的)?(?:{_MARGIN.pattern})"
    rf"|(?:{_MARGIN.pattern})[ (:/-]*{_BASIS}",
    re.ASCII,
)
_GUIDANCE = re.compile(r"指引|业绩展望|\b(?:guidance|outlook)\b", re.ASCII)
_FORWARD = re.compile(
    r"预(?:期|测|计|估)|估计|目标|展望|\b(?:forecast\w*|expect\w*|estimat\w*|target\w*|projected)\b",
    re.ASCII,
)
_ACTUAL = re.compile(
    r"实际|实绩|实现|录得|\b(?:actual|reported|achieved|came in at)\b", re.ASCII
)
_MISSING = re.compile(
    r"尚未|暂无|未(?:披露|公布|提供|确认)|撤回|待核|未给出|\?|withdrawn|not (?:disclosed|provided)"
)
_PERCENT = re.compile(r"[0-9][ \t]*%")
_CLAUSE = re.compile(r"[,;。!?、]|\.\s+")
_OTHER_METRIC = re.compile(
    r"营收|收入|净利率|每股收益|\b(?:revenue|eps|net margin)\b", re.ASCII
)
_RISK = re.compile(
    r"风险|承压|不确定|反证|隐患|\b(?:risks?|downside|uncertaint\w*)\b", re.ASCII
)
_SUBJECTS = {
    "NASDAQ:MU": ("mu", "micron", "美光"),
    "BTC/USD:spot": ("btc", "btcusd", "bitcoin", "比特币"),
}
_GAPS = {
    "guidance": "没有找到同一行明确写出非 GAAP 毛利率指引及百分数的原文，请补充原表。",
    "actual": "没有找到明确标注实际毛利率及百分数的原文。指引、预测和混合表述不能替代实绩。",
    "risk": "未找到直接提及风险或反证的原文。缺少材料不代表没有风险。",
    "search": "最新版本正文没有匹配的原文行，请换一个关键词或补充材料。",
}


class Lookup(Record):
    question: Literal["guidance", "actual", "risk", "search"]
    query: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def literal_query(self) -> Self:
        if self.question == "search":
            if not self.query or len(self.query.splitlines()) != 1:
                raise ValueError("请输入单行检索词")
        elif self.query is not None:
            raise ValueError("只有关键词检索接受检索词")
        return self


class Draft(Record):
    title: str = Field(min_length=1, max_length=160)
    locator: Text
    text: RawText


def _fold(line: str) -> str:
    return unicodedata.normalize("NFKC", line).casefold()


def _matches(line: str, question: str) -> bool:
    if question == "risk":
        return bool(_RISK.search(line))
    if _MISSING.search(line) or not _MARGIN.search(line) or not _PERCENT.search(line):
        return False
    # Never pair percentages from adjacent claims or quote a mixed line as actuals.
    actual = question == "actual"
    if (actual and (_GUIDANCE.search(line) or _FORWARD.search(line))) or (
        not actual and _ACTUAL.search(line)
    ):
        return False
    for clause in _CLAUSE.split(line):
        if not _PERCENT.search(clause) or _OTHER_METRIC.search(clause):
            continue
        if actual and _MARGIN.search(clause) and _ACTUAL.search(clause):
            return True
        if not actual and _GUIDANCE.search(clause) and _NON_GAAP_MARGIN.search(clause):
            return True
    return False


def lookup(sources: list[dict], question: Lookup) -> dict:
    """Notebook.read returns newest first. Retire an older locator even on a miss."""
    seen = set()
    citations = []
    needle = question.query.casefold() if question.query else None
    for source in sources:
        if source["locator"] in seen:
            continue
        seen.add(source["locator"])
        for number, line in enumerate(source["text"].splitlines(), 1):
            match = (
                needle in line.casefold()
                if needle
                else _matches(_fold(line), question.question)
            )
            if match:
                citations.append(
                    {
                        "source_id": source["id"],
                        "revision": source["revision"],
                        "title": source["title"],
                        "locator": source["locator"],
                        "line": number,
                        "quote": line,
                    }
                )
                if len(citations) > _LIMIT:
                    break
        if len(citations) > _LIMIT:
            break
    if not citations:
        return {"state": "gap", "reason": _GAPS[question.question], "citations": []}
    reason = "仅列本人当前事项中每个出处最新版的匹配原文。请核对主体、期间和口径。"
    if len(citations) > 1:
        reason += "多条原文可能有分歧，请逐条核对，不合并推断。"
    if len(citations) > _LIMIT:
        reason += f"仅展示前 {_LIMIT} 条。"
    return {"state": "found", "reason": reason, "citations": citations[:_LIMIT]}


def _names_instrument(instrument: str, text: str) -> bool:
    ticker = instrument
    if instrument.startswith(("NASDAQ:", "NYSE:", "AMEX:")):
        ticker = instrument.split(":", 1)[1]
    names = _SUBJECTS.get(instrument, (ticker.casefold(),))
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text)
        for name in names
    )


def triage(spec: dict, draft: Draft) -> dict:
    """Keep reading priority separate from the need to revisit this task."""
    text = _fold(draft.text)
    related = _names_instrument(spec["instrument"], _fold(draft.title) + "\n" + text)
    lines = text.splitlines()
    guidance = any(_matches(line, "guidance") for line in lines)
    risk = bool(_RISK.search(text))
    spot = any(
        ("现货" in line or re.search(r"\bspot\b", line, re.ASCII))
        and re.search(r"周(?:线)?收盘|weekly close", line)
        and re.search(r"[0-9]", line)
        and not re.search(r"永续|合约|perpetual|盘中|未收盘", line)
        and not _MISSING.search(line)
        and not _FORWARD.search(line)
        for line in lines
    )
    kind = spec["kind"]
    if related and kind == "mu_guidance" and guidance:
        grade, impact, note = (
            "A",
            "review",
            "标的匹配，正文含非 GAAP 毛利率指引及百分数。请核对财季和原表。",
        )
    elif related and kind == "btc_weekly" and spot:
        grade, impact, note = (
            "A",
            "review",
            "标的匹配，正文含现货周收盘数字。请核对交易场所、周界和单位。",
        )
    elif (
        related
        and kind == "mu_guidance"
        and (_MARGIN.search(text) or _GUIDANCE.search(text))
    ):
        grade, impact, note = (
            "B",
            "gap",
            "涉及美光，但缺少明确的非 GAAP 毛利率指引原文。",
        )
    elif (
        related
        and kind == "btc_weekly"
        and re.search(r"周|收盘|合约|永续|week|close|perpetual", text)
    ):
        grade, impact, note = "B", "gap", "涉及 BTC，仍需补齐同口径现货周收盘依据。"
    elif related and risk:
        grade, impact, note = (
            "B",
            "review",
            "出现当前标的与风险线索，请核对是否影响原判断。",
        )
    elif related or risk or guidance or spot:
        grade, impact, note = (
            "B",
            "quiet",
            "有标的或研究线索，尚未识别到与本事项直接相关的条件变化。",
        )
    else:
        grade, impact, note = (
            "C",
            "quiet",
            "未匹配当前标的或明确的研究线索，建议仅留索引。",
        )
    return {
        "grade": grade,
        "impact": impact,
        "reason": "按关键词建议，待本人确认。" + note,
    }
