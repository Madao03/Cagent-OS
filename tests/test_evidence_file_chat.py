"""Exercise the real provenance retry and dispatch boundary without an external model."""
from unittest.mock import Mock

from cagent_os.agents import AgentRuntime
from cagent_os.conversations import ConversationService, InMemoryConversationRepository
from cagent_os.llm.protocol import ChatMessage, ModelResponse, ToolCall
from cagent_os.plugins.executor import ToolDispatcher
from cagent_os.plugins.read.evidence_file import EvidenceFileRegistry
from cagent_os.user_skills.models import UserSkillSnapshot


def test_retry_preserves_original_question_and_rejects_unlisted_tool(tmp_path):
    path = tmp_path / "filing.txt"
    original = "A named transaction is documented in this filing."
    path.write_text(original, encoding="utf-8")
    registry = EvidenceFileRegistry(path)
    path.write_text("Replaced after selection.", encoding="utf-8")

    backend = Mock()
    backend.complete.side_effect = [
        ModelResponse(ChatMessage("assistant", "", tool_calls=[ToolCall("r1", "docs.read", {})]), "tool_calls"),
        ModelResponse(ChatMessage("assistant", "Revenue growth was 93.7%."), "stop"),
        ModelResponse(ChatMessage("assistant", "", tool_calls=[ToolCall("r2", "financial.edgar.facts", {})]), "tool_calls"),
    ]
    repo = InMemoryConversationRepository()
    service = ConversationService(repository=repo)
    conv = service.create_conversation(principal_id="test", user_id="test",
                                       user_skill_snapshot=UserSkillSnapshot("test"))
    engine = AgentRuntime(conversation_service=service, event_store=repo, llm_backend=backend,
                          capability_executor=ToolDispatcher(registry=registry))
    question = "Use only the attached filing."
    events = list(engine.run(conversation_id=conv.conversation_id, principal_id="test", user_content=question))

    retry = backend.complete.call_args.args[0]
    assert [tool.name for tool in retry.tools] == ["docs.read"]
    assert any(m.role == "tool" and m.content == original for m in retry.messages)
    assert any(m.role == "user" and m.content == question for m in retry.messages)
    assert "[系统溯源校验]" in retry.messages[-1].content
    assert "financial.edgar" not in retry.messages[-1].content
    assert events[-1].type == "run.failed"
    assert events[-1].data["reason"] == "capability_denied"
    assert [e.data["name"] for e in events if e.type == "run.tool_completed"] == ["docs.read"]
