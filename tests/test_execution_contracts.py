"""Offline regressions at the legacy model/worker/delivery boundaries."""

import asyncio
import inspect
import json
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import Request

from cagent_os.agents import AgentRuntime
from cagent_os.conversations import ConversationService, InMemoryConversationRepository
from cagent_os.domain.models import PolicyView
from cagent_os.interfaces.http.routes_runs import build_runs_router
from cagent_os.interfaces.http.schemas import SupervisorRunRequest
from cagent_os.llm.protocol import ChatMessage, ModelResponse, StreamChunk, ToolCall
from cagent_os.multi_agent.agent_runner import make_researcher_runner
from cagent_os.multi_agent.schemas import DataSourceItem, RawDataDump
from cagent_os.multi_agent.supervisor import Supervisor, SupervisorConfig
from cagent_os.plugins.executor import ToolDispatcher
from cagent_os.plugins.registry import ToolRegistry
from cagent_os.user_skills.models import UserSkillSnapshot


class FixedModel:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        return ModelResponse(ChatMessage("assistant", next(self.answers)), "stop")

    def stream(self, request):
        response = self.complete(request)
        yield StreamChunk("text", response.message.content)
        yield StreamChunk("done", finish_reason="stop")


def runtime(model):
    repo = InMemoryConversationRepository()
    service = ConversationService(repository=repo)
    engine = AgentRuntime(
        conversation_service=service,
        event_store=repo,
        llm_backend=model,
        capability_executor=ToolDispatcher(registry=ToolRegistry()),
    )
    return service, repo, engine


@pytest.mark.parametrize("method", ["run", "run_stream"])
def test_unsourced_candidate_is_retried_before_publication(method):
    model = FixedModel("Revenue rose 93.7%.", "证据不足。")
    service, repo, engine = runtime(model)
    conv = service.create_conversation(
        principal_id="A", user_id="A", user_skill_snapshot=UserSkillSnapshot("A")
    )
    events = list(
        getattr(engine, method)(
            conversation_id=conv.conversation_id, principal_id="A", user_content="查原文"
        )
    )
    assert len(model.requests) == 2
    assert "93.7" in model.requests[1].messages[-1].content
    assert [e.content for e in events if e.type == "message.assistant_added"] == ["证据不足。"]
    for event in [*events, *repo.list_events(conv.conversation_id)]:
        assert "93.7" not in event.content
    assert events[-1].data["execution_status"] == "completed"
    assert events[-1].data["verification_status"] == "needs_evidence"


def test_supervisor_inherits_candidate_failure_and_fetches_before_research():
    model = FixedModel("Revenue rose 93.7%.", "证据不足。")
    service, _, engine = runtime(model)
    skills = Mock()
    skills.load_snapshot.return_value = UserSkillSnapshot("B")
    runner = make_researcher_runner(
        run_engine=engine,
        conversation_service=service,
        user_skill_service=skills,
        principal_id="B",
        user_id="B",
    )
    supervisor = Supervisor(SupervisorConfig(agent_runner=runner))
    supervisor._run_collector = AsyncMock(
        return_value=RawDataDump(
            query="q",
            items=[DataSourceItem(source="official", metric="source text", raw_text="原表缺此项")],
        )
    )
    result = asyncio.run(supervisor.run("请深入研究 MU 毛利率与原假设是否一致"))
    assert result.decision.intent == "research"
    assert result.execution_status == "completed" and result.verification_status == "needs_evidence"
    assert result.analysis is None and result.summary is None
    skills.load_snapshot.assert_called_once_with("B")
    assert any("原表缺此项" in m.content for m in model.requests[0].messages)
    assert supervisor._route_intent("利率多少", task_type="research").intent == "research"


def test_timeout_cannot_become_a_template_report():
    runner = AsyncMock(side_effect=asyncio.TimeoutError)
    supervisor = Supervisor(SupervisorConfig(agent_runner=runner))
    supervisor._run_collector = AsyncMock(return_value=RawDataDump(query="q"))
    result = asyncio.run(supervisor.run("详细分析 MU"))
    assert result.execution_status == "timed_out" and result.errors
    assert result.analysis is None and result.audit is None and result.summary is None


def test_supervisor_http_preserves_report_fields_and_risk_veto():
    payload = {
        "thesis": "需求一定好转",
        "risks": ["周期性"],
        "recommendation": "hold",
        "confidence": "high",
        "pe_ttm": 12,
        "citations": [{"metric": "margin", "source": "same", "value": 2, "confidence": 0.6}] * 3,
    }
    runner = AsyncMock(
        return_value="<!-- ANALYSIS_JSON: " + json.dumps(payload, ensure_ascii=False) + " -->"
    )
    router = build_runs_router(
        run_engine=Mock(), conversation_service=Mock(), user_skill_service=Mock()
    )
    endpoint = next(r.endpoint for r in router.routes if r.path.endswith("/supervisor/run"))
    with (
        patch("cagent_os.interfaces.http.routes_runs.require_principal_id", return_value="alice"),
        patch(
            "cagent_os.multi_agent.agent_runner.make_researcher_runner", return_value=runner
        ) as build,
        patch.object(
            Supervisor,
            "_run_collector",
            new=AsyncMock(
                return_value=RawDataDump(
                    query="q",
                    items=[DataSourceItem(source="official", metric="margin", value=2)],
                )
            ),
        ),
    ):
        result = asyncio.run(
            inspect.unwrap(endpoint)(
                SupervisorRunRequest(query="分析 MU", enable_fred=False, enable_web_search=False),
                Request({"type": "http"}),
            )
        )
    assert build.call_args.kwargs["principal_id"] == build.call_args.kwargs["user_id"] == "alice"
    allowed = build.call_args.kwargs["policy_snapshot"].allowed_capability_ids
    assert "financial.fred" not in allowed and "web.fetch" not in allowed
    assert result.recommendation == "hold" and result.execution_status == "completed"
    assert result.fwd_ps is None
    assert result.audit_severity in {"high", "critical"}
    assert result.confidence == result.summary_confidence == "low"
    assert result.verification_status == "not_checked"


@pytest.mark.parametrize("method", ["run", "run_stream"])
def test_truncated_tool_request_cannot_execute(method):
    model = Mock()
    call = ToolCall("bad", "unlisted", {})
    model.complete.return_value = ModelResponse(
        ChatMessage("assistant", "", tool_calls=[call]), "length"
    )
    model.stream.return_value = iter(
        [StreamChunk("tool_call", tool_call=call), StreamChunk("done", finish_reason="length")]
    )
    service, _, engine = runtime(model)
    conv = service.create_conversation(
        principal_id="A", user_id="A", user_skill_snapshot=UserSkillSnapshot("A")
    )
    events = list(
        getattr(engine, method)(
            conversation_id=conv.conversation_id, principal_id="A", user_content="查原文"
        )
    )
    assert all(not event.type.startswith("run.tool") for event in events)
    assert events[-1].data == {
        "finish_reason": "length",
        "execution_status": "partial",
        "verification_status": "needs_evidence",
    }


def test_stop_during_model_turn_prevents_tool_dispatch():
    cancelled = Event()

    def complete(_request):
        cancelled.set()
        return ModelResponse(
            ChatMessage("assistant", "", tool_calls=[ToolCall("bad", "unlisted", {})]), "tool_calls"
        )

    model = Mock(complete=complete)
    service, _, engine = runtime(model)
    conv = service.create_conversation(
        principal_id="A", user_id="A", user_skill_snapshot=UserSkillSnapshot("A")
    )
    events = list(
        engine.run(
            conversation_id=conv.conversation_id,
            principal_id="A",
            user_content="查",
            stop_requested=cancelled.is_set,
        )
    )
    assert events[-1].data["execution_status"] == "cancelled"
    assert all(not e.type.startswith("run.tool") for e in events)


def test_collector_deadline_prevents_research_and_templates():
    async def pending(_query):
        await asyncio.Event().wait()

    runner = AsyncMock()
    supervisor = Supervisor(SupervisorConfig(agent_runner=runner, timeout_seconds=0.01))
    supervisor._run_collector = pending
    result = asyncio.run(supervisor.run("请研究 MU"))
    assert result.execution_status == "timed_out" and result.verification_status == "needs_evidence"
    assert result.analysis is None and result.errors
    runner.assert_not_awaited()


def test_use_actual_collected_excerpt_and_preserve_source():
    model = FixedModel("Revenue grew 32.9%.")
    service, _, engine = runtime(model)
    skills = Mock()
    skills.load_snapshot.return_value = UserSkillSnapshot("B")
    runner = make_researcher_runner(
        run_engine=engine,
        conversation_service=service,
        user_skill_service=skills,
        principal_id="B",
        user_id="B",
        policy_snapshot=PolicyView(["financial.fred"]),
    )
    supervisor = Supervisor(SupervisorConfig(evidence_runner=runner))
    supervisor._run_collector = AsyncMock(
        return_value=RawDataDump(
            query="q",
            items=[
                DataSourceItem(
                    source="web",
                    metric="release",
                    raw_text="Revenue grew 32.9%.",
                    url="https://example.invalid/filing",
                )
            ],
        )
    )
    result = asyncio.run(supervisor.run("深入研究 MU"))
    assert result.execution_status == "completed" and result.analysis
    assert len(model.requests) == 1
    assert not any("# URL Routing Hint" in message.content for message in model.requests[0].messages)
    assert any("https://example.invalid/filing" in m.content for m in model.requests[0].messages)
    assert result.verification_status == "not_checked"


def test_empty_collection_does_not_recommend():
    report = '<!-- ANALYSIS_JSON: {"thesis":"pending evidence","recommendation":"accumulate","confidence":"high"} -->'
    supervisor = Supervisor(SupervisorConfig(agent_runner=AsyncMock(return_value=report)))
    supervisor._run_collector = AsyncMock(return_value=RawDataDump(query="q"))
    result = asyncio.run(supervisor.run("研究 MU"))
    assert result.verification_status == "needs_evidence" and result.analysis
    assert result.analysis.recommendation is None
    assert result.summary.confidence != "high" and result.analysis.confidence != "high"


def test_cron_preserves_existing_report_when_research_times_out(tmp_path):
    from dataclasses import replace
    from datetime import datetime

    from cagent_os.multi_agent.cron_agent import CronAgent
    from cagent_os.multi_agent.schemas import SupervisorDecision
    from cagent_os.multi_agent.supervisor import SupervisorResult

    cron = CronAgent()
    template = replace(cron.get_template("crypto_daily"), output_dir=tmp_path)
    cron._templates[template.template_id] = template
    previous = tmp_path / f"{datetime.now():%Y-%m-%d}-crypto_daily.md"
    previous.write_text("previous report", encoding="utf-8")
    timed_out = SupervisorResult(
        query=template.query,
        decision=SupervisorDecision(intent="research"),
        errors=["Researcher timed out"],
        execution_status="timed_out",
        verification_status="needs_evidence",
    )
    with (
        patch("cagent_os.multi_agent.agent_runner.build_default_runner", return_value=None),
        patch.object(Supervisor, "run", new=AsyncMock(return_value=timed_out)),
    ):
        result = asyncio.run(cron.run_template(template.template_id))
    assert result.error and not result.output_path
    assert previous.read_text(encoding="utf-8") == "previous report"
