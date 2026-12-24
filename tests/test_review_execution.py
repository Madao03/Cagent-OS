"""A missing completion receipt must not publish or dispatch a candidate."""

import pytest

from cagent_os.agents import AgentRuntime
from cagent_os.conversations import ConversationService, InMemoryConversationRepository
from cagent_os.llm.protocol import ChatMessage, ModelResponse, StreamChunk, ToolCall
from cagent_os.plugins.executor import ToolDispatcher
from cagent_os.plugins.registry import ToolRegistry
from cagent_os.user_skills.models import UserSkillSnapshot


@pytest.mark.parametrize("mode", ["run", "run_explicit_none", "run_stream", "stream_without_done"])
@pytest.mark.parametrize("with_tool", [False, True])
def test_missing_finish_reason_retains_only_partial_receipt(mode, with_tool):
    draft = "unconfirmed response"
    calls = [ToolCall("call-1", "unlisted", {})] if with_tool else []

    class IncompleteModel:
        def complete(self, request):
            message = ChatMessage("assistant", draft, tool_calls=calls)
            return (
                ModelResponse(message, None) if mode == "run_explicit_none" else ModelResponse(message)
            )

        def stream(self, request):
            yield StreamChunk("text", text=draft)
            for call in calls:
                yield StreamChunk("tool_call", tool_call=call)
            if mode != "stream_without_done":
                yield StreamChunk("done", finish_reason=None)

    repo = InMemoryConversationRepository()
    service = ConversationService(repository=repo)
    conv = service.create_conversation(
        principal_id="reader", user_id="reader", user_skill_snapshot=UserSkillSnapshot("reader")
    )
    engine = AgentRuntime(
        conversation_service=service,
        event_store=repo,
        llm_backend=IncompleteModel(),
        capability_executor=ToolDispatcher(registry=ToolRegistry()),
    )
    run = engine.run if mode in ("run", "run_explicit_none") else engine.run_stream
    emitted = list(
        run(conversation_id=conv.conversation_id, principal_id="reader", user_content="查原文")
    )
    for events in (emitted, repo.list_events(conv.conversation_id)):
        assert events[-1].type == "run.completed"
        assert events[-1].data == {
            "finish_reason": "missing_finish_reason",
            "execution_status": "partial",
            "verification_status": "needs_evidence",
        }
        assert not any(e.type.startswith(("message.assistant", "run.tool")) for e in events)
        assert all(draft not in e.content for e in events)


@pytest.mark.parametrize("entry", ["run", "run_stream"])
def test_incomplete_tool_frame_does_not_publish_text(entry):
    class EmptyToolFrame:
        def complete(self, request):
            return ModelResponse(ChatMessage("assistant", "unfinished"), "tool_calls")

        def stream(self, request):
            yield StreamChunk("text", text="unfinished")
            yield StreamChunk("done", finish_reason="tool_calls")

    repo = InMemoryConversationRepository()
    service = ConversationService(repository=repo)
    conv = service.create_conversation(
        principal_id="a", user_id="a", user_skill_snapshot=UserSkillSnapshot("a")
    )
    engine = AgentRuntime(
        conversation_service=service,
        event_store=repo,
        llm_backend=EmptyToolFrame(),
        capability_executor=ToolDispatcher(registry=ToolRegistry()),
    )
    result = list(
        getattr(engine, entry)(
            conversation_id=conv.conversation_id, principal_id="a", user_content="check"
        )
    )
    assert result[-1].data["execution_status"] == "partial"
    assert not any(e.type.startswith("message.assistant") for e in result)
