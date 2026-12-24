"""Typed, versioned inputs for the two offline research policies.

These are records transcribed from a source, not a provider authentication
protocol. Raw text, numbers and their locators survive replay.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
    model_validator,
)

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][-a-zA-Z0-9_.:]{0,95}$")]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Number = Annotated[
    Decimal, Field(max_digits=28, decimal_places=12, allow_inf_nan=False)
]
Instant = Annotated[AwareDatetime, AfterValidator(lambda t: t.astimezone(UTC))]
FiscalQuarter = Annotated[str, Field(pattern=r"^FY[0-9]{4}Q[1-4]$")]


def fingerprint(payload: dict) -> str:
    data = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Period(Record):
    fiscal_quarter: FiscalQuarter
    start: date
    end: date

    @model_validator(mode="after")
    def check_order(self):
        if not 70 <= (self.end - self.start).days + 1 <= 105:
            raise ValueError("首版仅接受 70 至 105 天的常规单季区间")
        return self


class GuidancePlan(Record):
    kind: Literal["mu_guidance"]
    instrument: Literal["NASDAQ:MU"]
    period: Period
    threshold: Number
    judgment: Text
    lot: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    rule_version: Literal["mu.midpoint.lt/1"] = "mu.midpoint.lt/1"


class WeeklyPlan(Record):
    kind: Literal["btc_weekly"]
    instrument: Literal["BTC/USD:spot"]
    venue: Identifier
    basis_id: Identifier
    week_start: date
    threshold: Number = Field(gt=0)
    judgment: Text
    lot: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    rule_version: Literal["btc.utc.close.gt/1"] = "btc.utc.close.gt/1"

    @model_validator(mode="after")
    def check_week(self):
        if self.week_start.weekday() != 0:
            raise ValueError("UTC 周线从周一开始")
        return self


class ManualPlan(Record):
    """An open question uses human follow-ups only. No inferred price or period."""

    kind: Literal["manual"]
    instrument: Annotated[str, Field(pattern=r"^[A-Za-z0-9][-A-Za-z0-9_./:]{0,95}$")]
    question: Annotated[str, Field(min_length=1, max_length=160)]
    judgment: Text
    lot: Annotated[str, Field(min_length=1, max_length=64)] | None = None


Plan = Annotated[GuidancePlan | WeeklyPlan | ManualPlan, Field(discriminator="kind")]
plan_schema = TypeAdapter(Plan)


class Source(Record):
    source_id: Identifier
    source_type: Literal["issuer", "venue", "commentary", "manual"]
    locator: Text
    published_at: Instant
    received_at: Instant
    available_at: Instant
    revision: int = Field(strict=True, gt=0, le=2**31 - 1)

    @property
    def manual_input(self) -> bool:
        # Older desk forms wrote issuer/venue even when a person typed everything.
        return self.source_type == "manual" or self.source_id.casefold().startswith(
            "manual-"
        )

    @model_validator(mode="after")
    def check_timeline(self):
        if self.available_at < max(self.published_at, self.received_at):
            raise ValueError("可用时点不能早于公开和收到时点")
        return self


class GuidanceRow(Record):
    row: Text
    metric: Text
    basis: Text
    unit: Text
    low: Number | None = None
    high: Number | None = None


class Disclosure(Source):
    kind: Literal["guidance_table"]
    instrument: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][-a-zA-Z0-9_.:/]{0,95}$")]
    period: Period
    statement: Literal["guidance", "actual", "forecast"]
    rows: tuple[GuidanceRow, ...] = Field(max_length=100)


class _Observation(Source):
    # A later spot observation describes current state, never the past close.
    last: Number | None = None
    observed_at: Instant | None = None

    @model_validator(mode="after")
    def check_observation(self):
        if (self.last is None) != (self.observed_at is None):
            raise ValueError("现价与观察时间须成对提供")
        if self.observed_at and self.observed_at > self.available_at:
            raise ValueError("观察时点晚于快照可用时点")
        return self


class WeeklyBar(_Observation):
    kind: Literal["weekly_bar"]
    instrument: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][-a-zA-Z0-9_.:/]{0,95}$")]
    venue: Identifier
    basis_id: Identifier
    interval: Identifier
    unit: Identifier
    opened_at: Instant
    ends_at: Instant
    closed: StrictBool
    close: Number | None = None


class ManualGuidance(Source):
    """User transcription. The plan cannot supply the issuer's fiscal period or basis."""

    kind: Literal["manual_guidance"]
    source_type: Literal["manual"]
    instrument: Literal["NASDAQ:MU"]
    low: Number
    high: Number


class ManualWeekly(_Observation):
    """No implied venue, reference basis, period or official close confirmation."""

    kind: Literal["manual_weekly"]
    source_type: Literal["manual"]
    instrument: Literal["BTC/USD:spot"]
    close: Number


Evidence = Annotated[
    Disclosure | WeeklyBar | ManualGuidance | ManualWeekly, Field(discriminator="kind")
]
evidence_schema = TypeAdapter(Evidence)


class Candidate(Record):
    """Optional proposal from an executor. No model may set the business route."""

    execution_status: Literal[
        "completed", "partial", "timed_out", "failed", "cancelled"
    ]
    evidence_id: Identifier | None = None
    value: Number | None = None
    # A completed run can still contain unsupported or contradictory statements.
    verification_status: Literal["not_checked", "needs_evidence"] = "not_checked"

    @classmethod
    def from_execution(
        cls, terminal, *, evidence_id: str, value: Decimal | None
    ) -> Candidate:
        """Read the completion receipt, never interpret arbitrary prose as a fact."""
        if hasattr(terminal, "data"):  # AgentRuntime JournalEntry, sync or stream
            if terminal.type not in ("run.completed", "run.failed"):
                raise ValueError("需要终态事件")
            execution = terminal.data.get("execution_status", "failed")
            verification = terminal.data.get("verification_status", "needs_evidence")
            if terminal.type == "run.failed" and execution == "completed":
                execution = "failed"
        else:  # SupervisorResult
            execution = terminal.execution_status
            verification = terminal.verification_status
        return cls(
            execution_status=execution,
            verification_status=verification,
            evidence_id=evidence_id,
            value=value,
        )
