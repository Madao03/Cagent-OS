"""Stable JSON contracts shared across personal workbench views.

The service owns presentation extensions and archive fields. Preserve them, and
use exclude_unset on each route so older records do not acquire new nulls.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Projection(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)


class VersionReceipt(Projection):
    version: int


class Edition(Projection):
    edition: int = Field(examples=[1], description="个人存档版次")


class TrialNumber(Projection):
    number: int = Field(examples=[1], description="本人试验序号")


class ValidationTrial(TrialNumber):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"number": 1, "edition": 1}]}
    )
    edition: int


class Retained(Projection):
    kept: Literal[True]


Adoption = Retained | Edition


class FeedbackRevision(Projection):
    revision: int = Field(examples=[2])


class TriggerAck(Projection):
    handled: Literal[True]
    event_id: str
    handled_at: str


class StrategyVersion(Projection):
    version: str = Field(description="兼容字段，策略配置版本")
    algorithm_version: str | None = None
    parameter_version: str | None = None


class Signal(Projection):
    instrument: str = Field(examples=["NASDAQ:AMD"])
    state: str
    signal_date: str | None = None
    trigger_date: str | None = None


class StrategyDay(Projection):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "date": "2026-10-29",
                    "signals": [
                        {
                            "instrument": "NASDAQ:AMD",
                            "state": "triggered",
                            "signal_date": "2026-10-23",
                            "trigger_date": "2026-10-29",
                        }
                    ],
                    "candidates": [],
                }
            ]
        }
    )
    date: str
    signals: list[Signal]
    candidates: list[Signal]


class TrialLeg(StrategyVersion):
    wait_days: int
    cost_bps: float | None = None
    score: dict[str, Any]
    signals: list[Signal]


class TrialView(TrialNumber):
    old: TrialLeg
    new: TrialLeg
    change_pp: float | None
    start: str
    end: str
    sessions: int


class LessonFeedback(Projection):
    at: str
    note: str


class LessonTrial(TrialView):
    revision: int
    feedback: list[LessonFeedback]
    action: str | None
    result: int | None


class ArchivedLesson(StrategyVersion):
    example: str
    read_only: bool
    cost_bps: float | None
    trials: list[LessonTrial]


class LessonHistory(Projection):
    examples: list[ArchivedLesson]


class StrategyComparison(StrategyVersion):
    read_only: bool = False
    gap: str | None = None
    edition: int | Literal["lesson"]
    source: str
    config: dict[str, Any]
    synthetic: bool
    missing: bool
    days: list[StrategyDay]
    rows: list[dict[str, Any]]
    comparison: dict[str, Any]
    trials: list[TrialView]


class Lesson(StrategyComparison):
    example: str
    trials: list[LessonTrial]
    archived_examples: int | None = None


class Watch(Projection):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "instrument": "NASDAQ:PLTR",
                    "label": "Palantir",
                    "group_name": "测试组",
                }
            ]
        }
    )
    instrument: str = Field(examples=["NASDAQ:PLTR"])
    label: str
    group_name: str


class DeskReceipt(Projection):
    request_id: str
    task_id: str | None
    action: str
    at: str
    version: int | None
    scope: str | None
    note: str
    until: str | None


class WatchReceipt(Watch, DeskReceipt):
    model_config = ConfigDict(json_schema_extra={})
    action: Literal["watch"]


class RemoveReceipt(DeskReceipt):
    action: Literal["unwatch"]
    instrument: str


class OtherReceipt(DeskReceipt):
    action: Literal[
        "label",
        "resume",
        "checkpoint",
        "confirm",
        "snooze",
        "request_evidence",
        "opinion",
        "reopen",
    ]


class Task(VersionReceipt):
    task_id: str
    status: str
    spec: dict[str, Any]
    delivery_version: int | None


class TaskEvent(VersionReceipt):
    task_id: str
    kind: str
    at: str
    seq: int


class Replay(VersionReceipt):
    at: str
    evidence: dict[str, Any]
    outcome: dict[str, Any]
    reproduced: bool
    recomputed: dict[str, Any]


class Item(VersionReceipt):
    task_id: str
    instrument: str
    kind: str
    target: dict[str, Any]
    status: str | None = None
    queue: str | None = None
    events: list[TaskEvent] | None = None
    actions: list[DeskReceipt] | None = None


class IndependentDesk(Projection):
    items: list[Item]
    independent: Literal[True]
    cursor: str | None


class Desk(Projection):
    independent: Literal[False]
    cursor: str | None
    checkpoint: str | None
    as_of: str
    items: list[Item]
    actions: list[DeskReceipt]
    watchlist: list[Watch]
    snapshot: str
    counts: dict[str, int]


class PositionView(Projection):
    instrument: str
    lot: str
    lot_id: int
    currency: str
    quantity: str = Field(description="十进制字符串，保留精度")
    as_of: str


class Evidence(Projection):
    id: int
    title: str
    text: str
    locator: str
    at: str
    revision: int | None = None
    replaces_id: int | None = None


class Portfolio(VersionReceipt):
    positions: list[PositionView]
    inbox: list[Evidence]


class PortfolioReceipt(Portfolio):
    duplicate: bool


class PortfolioUpdateReceipt(VersionReceipt):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"version": 1, "count": 1, "duplicate": False}]}
    )
    count: int
    duplicate: bool


class CardView(Projection):
    id: int
    decision: str
    thesis: str
    source_ids: list[int]
    inbox_ids: list[int] | None = None
    review: dict[str, Any] | None


class Notebook(VersionReceipt):
    task_id: str
    sources: list[Evidence]
    cards: list[CardView]


class NoteReceipt(Notebook):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version": 1,
                    "task_id": "example-task",
                    "sources": [
                        {
                            "id": 1,
                            "revision": 1,
                            "title": "测试原件",
                            "text": "测试正文",
                            "locator": "第三行",
                            "at": "2026-01-01T00:00:00+00:00",
                        }
                    ],
                    "cards": [],
                    "duplicate": False,
                }
            ]
        }
    )
    duplicate: bool


class EvidenceLookup(VersionReceipt):
    portfolio_version: int
    state: str
    reason: str
    citations: list[dict[str, Any]]


class ResearchMemory(VersionReceipt):
    items: list[dict[str, Any]]
    shared: list[dict[str, Any]]


class ResearchView(Projection):
    memory: ResearchMemory
    reports: dict[str, Any]
    coverage: dict[str, Any]
    reading: dict[str, Any]


class NewsHit(Projection):
    id: str
    title: str
    kind: str
    source: str
    revision: int
    locator: str
    available_at: str
    excerpt: str
    is_latest: bool
    replaces_id: str | None = None


class NewsDocument(NewsHit):
    text: str


class NewsSearch(Projection):
    hits: list[NewsHit]
    truncated: bool
    as_of: str
    sources: list[dict[str, Any]]


class ResearchLink(Edition):
    task_id: str
    instrument: str
    document_id: str


class DocumentReceipt(Projection):
    document_id: str
    duplicate: bool


class MarkRead(Edition):
    document_ids: list[str]


class StrategyAction(VersionReceipt):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"version": 2, "task_id": "example-task"}]}
    )
    task_id: str | None = Field(description="转为研究时返回课题 ID，普通动作可为空")


class StrategyAlert(Edition):
    event_id: str
    instrument: str
    signal_date: str
    triggered: str
    handled: bool
    handled_at: str | None
    state: str


class StrategyRecord(StrategyVersion, Edition):
    at: str
    source: str
    config: dict[str, Any]
    sessions: int
    summary: dict[str, Any]


class StrategyArchive(StrategyRecord):
    days: list[StrategyDay]


class StrategySummary(StrategyRecord):
    latest: StrategyDay


class Brief(Edition):
    at: str
    rows: list[dict[str, Any]]
    sources: list[dict[str, Any]]


class ResearchSource(Edition):
    kind: str
    instrument: str
    task_id: str


class Intelligence(Projection):
    strategy: StrategySummary | None
    strategy_alerts: list[StrategyAlert]
    brief: Brief | None
    links: list[ResearchSource]
    feed: dict[str, Any]
    runtime: dict[str, Any] | None = None


class DecisionReceipt(VersionReceipt):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"plan": 1, "version": 3, "revision": 1, "task_id": "question-a"}
            ]
        }
    )
    plan: int
    revision: int = Field(description="本人确认的决策修订号，与事件版本分开")
    task_id: str | None


class DecisionOrigin(Projection):
    kind: str
    version: int
    instrument: str
    synthetic: bool


class InitialDecision(Projection):
    instrument: str
    words: str
    choice: str
    origin: DecisionOrigin | None
    terms: dict[str, Any]


class DecisionView(VersionReceipt):
    initial: InitialDecision

    id: int
    revision: int
    instrument: str
    state: str
    history: list[dict[str, Any]]


class Decisions(Projection):
    items: list[DecisionView]
    exercise: bool


class LedgerUpdate(VersionReceipt):
    added: int
    duplicates: int


class LedgerReview(VersionReceipt):
    number: int


class LedgerReplay(VersionReceipt):
    plan: int
    revision: int
    account: str
    venue: str
    instrument: str
    at: str
    known_at: str
    execution: dict[str, Any]
    outcome: dict[str, Any]
    basis_id: str
    reviews: list[dict[str, Any]]


class Condition(Projection):
    plan_id: int
    instrument: str
    task_id: str
    state: str


class PriceTrigger(Projection):
    plan_id: int
    trigger_id: int
    instrument: str
    task_id: str


class PricePlan(VersionReceipt):
    plans: list[Condition]
    triggers: list[PriceTrigger]


class MarkedPosition(PositionView):
    status: str
    market_value: float | None
    daily_pnl: float | None
    price: float | None


class Book(VersionReceipt):
    positions: list[MarkedPosition]
    totals: list[dict[str, Any]]
    history: list[dict[str, Any]]


class Market(Projection):
    quotes: dict[str, Any]
    offline: bool
    updating: bool
    plan: PricePlan
    book: Book
    agenda: dict[str, Any]


class Day(Projection):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "as_of": "2026-01-01T00:00:00+00:00",
                    "contexts": {},
                    "positions": [],
                    "priority": [],
                    "gaps": [],
                    "due": [],
                    "signals": [],
                }
            ]
        }
    )
    as_of: str
    contexts: dict[str, Any]
    due: list[dict[str, Any]]
    priority: list[str]
    positions: list[dict[str, Any]]
    gaps: list[str]
    signals: list[dict[str, Any]]


class LedgerIndex(Projection):
    exercise: bool
    streams: list[dict[str, Any]]


class DailyBoard(Desk):
    """A base lab returns day and portfolio. Goal modules are present when mounted."""

    day: Day
    portfolio: Portfolio
    g1: Market | None = None
    g2: Intelligence | None = None
    g3: ResearchView | None = None
    g4: Decisions | None = None
    g4b: LedgerIndex | None = None


class TaskTarget(VersionReceipt):
    task_id: str
    instrument: str
    kind: str
    period: str | dict[str, str] | None


class TargetChoice(Projection):
    state: Literal["empty", "choose"]
    options: list[TaskTarget]


class ResumedTask(Projection):
    state: Literal["ready"]
    context: Task | TaskTarget


class Assignment(Projection):
    run_id: str
    expected_version: int
    target: dict[str, Any]
    required: str
    allowed_actions: list[str]


class Alert(VersionReceipt):
    task_id: str
    origin_version: int
    outcome: dict[str, Any]
    at: str


class DueItem(Projection):
    task_id: str
    card_id: int
    thesis: str
    due: str


class DueList(Projection):
    due: list[DueItem]


class SuggestedGrade(Projection):
    grade: str
    impact: str
    reason: str


class PaperPlans(VersionReceipt):
    task_id: str
    plans: list[dict[str, Any]]


class PaperReceipt(PaperPlans):
    duplicate: bool


class Filing(Projection):
    id: int
    edition: int
    symbol: str
    source: str
    title: str
    locator: str
    text: str
    published_at: str
    received_at: str


class MonitorReceipt(Projection):
    task_id: str


class BriefAction(VersionReceipt):
    at: str


class PollReceipt(Projection):
    queued: Literal[True]


class MarketCheck(Projection):
    accepted: bool
    reason: str | None = None


class AgendaReceipt(VersionReceipt):
    item_id: int


class Bars(Projection):
    instrument: str
    period: Literal["1h", "1d", "1w", "1mo"]
    currency: str
    source: str
    status: str
    bars: list[dict[str, Any]]
    indicators: dict[str, Any]
