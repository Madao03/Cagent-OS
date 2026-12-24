"""Check one confirmed lot rule against immutable public earnings releases."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from sqlite3 import Connection
from typing import Literal

from pydantic import Field, field_validator

from . import brief_archive, brief_rules
from .active_brief import stamp
from .contracts import FiscalQuarter, Record
from .public_feed import SOURCE


class Rule(Record):
    """Non-GAAP gross margin guidance midpoint, strictly below a percentage."""

    quarter: FiscalQuarter
    threshold: str = Field(pattern=r"^-?(0|[1-9][0-9]{0,3})(\.[0-9]{1,12})?$")

    @field_validator("threshold")
    @classmethod
    def normalize(cls, value: str) -> str:
        limit = Decimal(value)
        if limit > 100:
            raise ValueError("毛利率复核线不能超过 100%")
        return brief_rules._format(limit) if limit else "0"


def _plan(instrument, rule, since, now):
    return {
        "symbol": instrument,
        "topic": "guidance",
        "fiscal_quarter": rule.quarter,
        "threshold": rule.threshold,
        "thesis": f"{rule.quarter} 非 GAAP 毛利率指引中点低于 {rule.threshold}% 时复核",
        "confirmed_at": stamp(since),
        "as_of": stamp(now),
    }


def _evaluate(doc, plan):
    doc = doc | {"as_of": plan["as_of"]}
    # A correction that removes an entire paragraph still needs a time check.
    # Check the same boundary for older editions inspected by evaluate_edition.
    if (
        doc.get("synthetic")
        or doc.get("simulated")
        or brief_rules._timing(doc, plan, None)
    ):
        return brief_rules._unrelated() | {"code": "wrong_scope"}
    result = brief_rules.evaluate(doc, plan)
    if result["value"] is not None and brief_rules._SEGMENT.search(
        brief_rules._fold(result["quote"])
    ):
        return brief_rules._gap(
            (result["line"], result["quote"]),
            "wrong_scope",
            "原文涉及业务分部，不能代替公司整体的毛利率指引。",
        )
    if result["route"] != "gap":
        return result

    # The morning brief reports all unmatched margins as gaps. A lot should
    # only see its own quarter. Quote that line even after an earlier actual.
    target = plan["fiscal_quarter"]
    periods = set(
        brief_rules._periods(brief_rules._fold(doc["title"] + "\n" + doc["text"]))
    )
    if target not in periods:
        # If an amendment removed the prior quarter, evaluate_edition will
        # reopen the missing claim instead of reusing the superseded number.
        return brief_rules._unrelated()
    if len(periods) == 1 or result["code"] != "wrong_scope":
        return result
    for number, line in enumerate(doc["text"].splitlines(), 1):
        for passage in brief_rules._passages(line):
            folded = brief_rules._fold(passage)
            if brief_rules._MARGIN.search(folded) and target in brief_rules._periods(
                folded
            ):
                if len(passage) > 2000:
                    return result | {"quote": "", "line": number}
                return result | {"quote": passage, "line": number}
    return brief_rules._unrelated()


def _evidence(doc, version, rule, result, doc_id=None):
    simulated = doc["source"] != SOURCE
    return {
        "evidence_key": f"{doc['event_id']}:v{version}",
        "state": result["route"],
        "reason": ("模拟 MU · " if simulated else "") + result["reason"],
        **{
            k: result[k]
            for k in ("code", "quote", "line", "value", "low", "high", "formula")
        },
        "previous_value": None,
        "delta_pp": None,
        "quarter": rule.quarter,
        "threshold": rule.threshold,
        "doc_id": doc_id,
        "version": version,
        "simulated": simulated,
        **{k: doc[k] for k in ("source", "title", "event_id", "url", "locator")},
        "raw_sha256": doc.get("raw_sha256"),
        "published_at": doc["published_at"],
        "received_at": doc["received_at"],
        "available_at": max(
            stamp(datetime.fromisoformat(doc[key]))
            for key in ("received_at", "fetched_at", "available_at")
            if doc.get(key)
        ),
    }


def _compare(item, previous):
    item["previous_value"] = previous
    if previous is not None and item["value"] is not None:
        with localcontext(prec=40):
            change = Decimal(item["value"]) - Decimal(previous)
            item["delta_pp"] = brief_rules._format(change)
            if change:
                direction = "下降" if change < 0 else "上升"
                amount = brief_rules._format(abs(change))
                item["reason"] += (
                    f"较原中点 {previous}% {direction} {amount} 个百分点。"
                )
    return item


def check(
    db: Connection, instrument: str, rule: Rule, since: datetime, now: datetime
) -> dict | None:
    """Return the newest applicable edition visible at the cutoff, without writing."""
    plan = _plan(instrument, rule, since, now)
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='brief_origins'"
    ).fetchone():
        return None
    # The archive binds cik: origins only for verified Item 2.02 EX-99.1
    # filings. Do not use today's latest edition for an earlier replay.
    rows = db.execute(
        """SELECT d.* FROM brief_docs d WHERE source=? AND symbol=?
           AND published_at>? AND published_at<=? AND received_at<=?
           AND EXISTS (SELECT 1 FROM brief_origins o WHERE o.doc_id=d.id AND o.issuer LIKE 'cik:%')
           ORDER BY published_at DESC, id DESC""",
        (SOURCE, instrument, plan["confirmed_at"], plan["as_of"], plan["as_of"]),
    )
    latest = None
    for row in rows:
        result = brief_archive.evaluate_edition(db, row, plan, _evaluate)
        if result["route"] == "unrelated":
            continue
        if latest:
            return _compare(latest, result["value"])
        latest = _evidence(
            json.loads(row["document"]), row["edition"], rule, result, row["id"]
        )
        if result["route"] == "gap":
            break
        # A late older disclosure cannot retroactively become the baseline.
        plan["as_of"] = latest["available_at"]
    return latest


def exercise(
    rule: Rule, case: Literal["base", "hit", "gap", "clear"], now: datetime
) -> dict:
    """Independent synthetic MU releases. No archive or clock access."""
    cases = {
        "base": (1, "非 GAAP 毛利率指引为 59%–61%。"),
        "gap": (2, "GAAP 毛利率指引为 56%。"),
        "hit": (3, "非 GAAP 毛利率指引为 56%–58%。"),
        "clear": (4, "非 GAAP 毛利率指引为 58%–60%。"),
    }
    if case not in cases:
        raise ValueError("未知的 MU 演练材料")
    version, line = cases[case]
    plan = _plan("NASDAQ:MU", rule, now - timedelta(seconds=1), now)
    doc = {
        "source": "模拟 MU · 合成材料",
        "symbol": plan["symbol"],
        "event_id": f"exercise:MU:{rule.quarter}",
        "title": f"模拟 MU · {rule.quarter} 毛利率指引",
        "text": f"模拟 MU · {rule.quarter} {line}",
        "url": "",
        "locator": f"模拟公告 v{version} · 第 1 行",
        "published_at": plan["as_of"],
        "received_at": plan["as_of"],
    }
    item = _evidence(doc, version, rule, _evaluate(doc, plan))
    return (
        item if case == "base" else _compare(item, exercise(rule, "base", now)["value"])
    )
