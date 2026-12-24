"""Deterministic verification. Never parse an agent conclusion as evidence."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import localcontext

from .contracts import (
    Candidate,
    Disclosure,
    Evidence,
    GuidancePlan,
    ManualGuidance,
    ManualPlan,
    ManualWeekly,
    Plan,
    WeeklyBar,
    WeeklyPlan,
    fingerprint,
)


def snapshot(evidence: Evidence) -> dict:
    body = evidence.model_dump(mode="json")
    # Receipt timestamps belong to the local copy, not to the source revision.
    edition = {
        k: v for k, v in body.items() if k not in ("received_at", "available_at")
    }
    content = {
        k: v
        for k, v in edition.items()
        if k not in ("revision", "published_at", "locator")
    }
    return {
        **body,
        "evidence_id": fingerprint(edition),
        "content_id": fingerprint(content),
    }


def verify(
    plan: Plan, source: Evidence, *, as_of: datetime, candidate: Candidate | None = None
) -> dict:
    """Check scope, recompute from the approved input and only then evaluate the rule."""
    if isinstance(plan, ManualPlan):
        raise TypeError("手动课题不执行自动规则")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of needs a time zone")
    eid = snapshot(source)["evidence_id"]
    base = {
        "as_of": as_of.astimezone(UTC).isoformat(),
        "evidence_id": eid,
        "rule_version": plan.rule_version,
        "execution_status": candidate.execution_status if candidate else "completed",
        "verifier": "phase1/1",
    }

    if source.manual_input:
        base.update(manual_input=True, source_checked=False, verifier="manual/1")

    def gap(code: str, reason: str) -> dict:
        return {
            **base,
            "verification_status": "needs_evidence",
            "route": "gap",
            "code": code,
            "reason": reason,
        }

    if source.available_at > as_of:
        return gap("not_visible", "截止时点尚无这版可用材料")
    if source.instrument != plan.instrument:
        return gap("wrong_instrument", "标的或交易工具不符，不能替代")
    if candidate and candidate.execution_status != "completed":
        return gap("execution_incomplete", "执行未完成，保留原判断")
    if candidate and candidate.verification_status == "needs_evidence":
        return gap("unsupported", "候选结果存在未核实的依据")

    if candidate and candidate.evidence_id != eid:
        return gap("conflict", "候选引用了另一版证据")
    if isinstance(plan, GuidancePlan) and isinstance(
        source, ManualGuidance | Disclosure
    ):
        if isinstance(source, ManualGuidance):
            low, high, line = source.low, source.high, source.locator
        else:
            if (
                source.source_type not in ("issuer", "manual")
                or source.statement != "guidance"
            ):
                return gap("not_guidance", "需要公司正式指引，不能用预测或实绩替代")
            if source.period != plan.period:
                return gap("wrong_period", "财季或实际覆盖区间不一致")
            if not source.rows:
                return gap("missing_table", "原表正文缺失，请补充指定财季的披露")
            if len({row.row for row in source.rows}) != len(source.rows):
                return gap("ambiguous", "表格行号重复，无法唯一定位")
            rows = [
                row
                for row in source.rows
                if (row.metric, row.basis, row.unit)
                == ("gross_margin", "non-GAAP", "%")
            ]
            if not rows:
                return gap(
                    "wrong_basis", "待补同一财季非 GAAP 毛利率指引原表及百分比上下限"
                )
            if len(rows) != 1:
                return gap("ambiguous", "多条同口径记录，需确定唯一原表行")
            low, high, line = rows[0].low, rows[0].high, rows[0].row
        if low is None or high is None or low > high or high > 100:
            return gap("invalid_range", "上下限缺失、倒置或超出毛利率范围")
        with localcontext() as ctx:
            ctx.prec = 40
            value = (low + high) / 2
        metric = "non-GAAP gross_margin midpoint"
        unit, op, hit = "%", "<", value < plan.threshold
        fields = [(line, "low", low), (line, "high", high)]
        formula = "(low + high) / 2"
        label = "毛利率指引中点"
    elif isinstance(plan, WeeklyPlan) and isinstance(source, WeeklyBar | ManualWeekly):
        start = datetime.combine(plan.week_start, time.min, tzinfo=UTC)
        end = start + timedelta(days=7)
        if isinstance(source, WeeklyBar):
            if (
                source.source_type not in ("venue", "manual")
                or source.venue != plan.venue
                or source.basis_id != plan.basis_id
                or source.interval != "1w"
                or source.unit != "normalized"
                or source.opened_at != start
                or source.ends_at != end
            ):
                return gap(
                    "wrong_window", "需要指定场所的 BTC 现货、同基准归一化 UTC 周线"
                )
            if source.published_at < start or source.received_at < start:
                return gap("wrong_window", "材料早于本周开始时点")
            if as_of < end and not source.closed and not source.manual_input:
                return {
                    **base,
                    "verification_status": "not_due",
                    "route": "quiet",
                    "code": "not_due",
                    "reason": "周线尚未收盘，等待确认",
                }
            if not source.closed:
                return gap("no_close", "缺少周末正式收盘回报，不能用盘中报价替代")
        if source.published_at < end or source.received_at < end:
            return gap("no_close", "缺少周末正式收盘回报，不能用盘中报价替代")
        if source.close is None or source.close <= 0:
            return gap("invalid_close", "缺少有效现货周收盘价")
        value = source.close
        metric = "spot weekly close"
        unit, op, hit = "normalized", ">", value > plan.threshold
        fields = [
            (source.locator if source.manual_input else end.isoformat(), "close", value)
        ]
        formula = "close"
        label = "UTC 现货周收盘"
        if (
            not source.manual_input
            and source.observed_at
            and source.observed_at >= end
            and source.last > 0
        ):
            base["current"] = {
                "at": source.observed_at.isoformat(),
                "value": str(source.last),
                "still_above": source.last > plan.threshold,
            }
    else:
        return gap("wrong_kind", "材料类型与任务不符")

    if candidate and candidate.value != value:
        return gap("conflict", "执行者引用的原件或计算结果不一致，请重新核对")
    if source.manual_input:
        # Arithmetic is reproducible. The locator, plan and a matching AI
        # candidate cannot authenticate the underlying disclosure or venue.
        description = (
            f"字段已复算 · 毛利率指引中点 {value}%"
            if isinstance(plan, GuidancePlan)
            else f"手填周收盘 {value}"
        )
        return {
            **gap(
                "manual_unverified", f"本人录入 · {description} · 未对照原件，待补证"
            ),
            "metric": "entered_midpoint"
            if isinstance(plan, GuidancePlan)
            else "entered_close",
            "unit": unit,
            "value": str(value),
            "inputs": [
                {"row": row, "field": field, "value": str(number)}
                for row, field, number in fields
            ],
            "formula": formula,
            "locator": source.locator,
        }
    inputs = [
        {
            "fact_id": fingerprint({"evidence_id": eid, "row": row, "field": field}),
            "row": row,
            "field": field,
            "value": str(number),
        }
        for row, field, number in fields
    ]
    result_id = fingerprint(
        {
            "parents": [p["fact_id"] for p in inputs],
            "formula": formula,
            "verifier": base["verifier"],
        }
    )
    # Keep raw provenance versioned, but do not create a fresh alert because
    # a later price or an unrelated GAAP row changed. The task fixes the window.
    signal_id = fingerprint(
        {
            "source_id": source.source_id,
            "rule": plan.rule_version,
            "inputs": [(field, str(number.normalize())) for _, field, number in fields],
        }
    )
    return {
        **base,
        "signal_id": signal_id,
        "verification_status": "verified",
        "route": "review" if hit else "quiet",
        "code": "triggered" if hit else "not_triggered",
        "reason": f"{label} {value}{'%' if unit == '%' else ''}，"
        f"{'触发复核' if hit else '未触发'}（条件 {op} {plan.threshold}）",
        "fact_id": result_id,
        "metric": metric,
        "unit": unit,
        "value": str(value),
        "inputs": inputs,
        "formula": formula,
        "locator": source.locator,
    }
