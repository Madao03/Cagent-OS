"""Test the model boundary with the actual dispatcher, agent loop and an offline model stub."""

import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cagent_os.agents import AgentRuntime
from cagent_os.conversations import ConversationService, InMemoryConversationRepository
from cagent_os.interfaces.http.routes_research import mount_research
from cagent_os.llm.protocol import ChatMessage, ModelResponse, ToolCall
from cagent_os.plugins.contracts import ToolRequest
from cagent_os.research.desk_demo import create_demo_app
from cagent_os.research.market_demo import (
    DEMO_AS_OF,
    DEMO_BEFORE,
    DEMO_GAP,
    seed_market,
)
from cagent_os.research.market_store import MarketStore
from cagent_os.research.market_tools import CAPABILITY, MarketReader
from cagent_os.research.store import ResearchStore
from cagent_os.user_skills.models import UserSkillSnapshot

ROOT = "/api/v2/research"
BASE = ROOT + "/market"
QUERY = {"symbol": "NASDAQ:MU", "timeframe": "1d", "as_of": DEMO_AS_OF.isoformat()}


@pytest.fixture
def market(tmp_path):
    with MarketStore(tmp_path / "market.db") as store:
        seed_market(store)
        yield store


def login(client, key, actor):
    r = client.post(ROOT + "/demo/session", json={"key": key, "actor": actor})
    assert r.status_code == 200 and r.json()["market"] and r.json()["lab"]
    return {"Authorization": "Bearer " + r.json()["token"]}


def test_read_only_tool_and_as_of(market):
    watched = {"NASDAQ:MU"}
    dispatcher = MarketReader(market, "A", watched.copy).dispatcher()

    def read(owner="A", **updates):
        return dispatcher.execute(
            ToolRequest(CAPABILITY, QUERY | updates, {"user_id": owner})
        )

    assert read("B").error_code == "market_scope"
    assert read(timeframe="1w").error_code == "market_scope"
    assert read(symbol="COINBASE:BTCUSD", timeframe="1w").error_code == "market_scope"
    assert read(user_id="B").error_code == "market_query"
    assert read(as_of="2024-05-06T20:30:00").error_code == "market_query"
    assert read(as_of="1700000000").error_code == "market_query"
    assert (
        read(as_of=(DEMO_AS_OF + timedelta(seconds=1)).isoformat()).error_code
        == "market_query"
    )
    latest = read().content
    assert latest["values"]["close"] == 109 and latest["values"]["sma20"] == 106.25
    assert latest["tool"] == CAPABILITY and latest["synthetic"]
    assert latest["rule"]["state"] == "hit"
    assert len(latest["window"]) == 20 and latest["window"][-1]["revision"] == 2
    early = read(as_of=DEMO_BEFORE.isoformat()).content
    assert early["values"]["close"] == 103 and early["values"]["sma20"] == 105.95
    assert early["rule"]["state"] == "miss" and early["window"][-1]["revision"] == 1
    assert early["trace"]["digest"] != latest["trace"]["digest"]
    assert read(as_of="2024-05-07T04:30:00+08:00").content == early
    partial = read(as_of=DEMO_GAP.isoformat()).content
    assert partial["sample_count"] == 10 and partial["values"]["sma20"] is None
    assert partial["rule"]["state"] == "gap"
    watched.clear()
    assert read().error_code == "market_scope"


def test_provisional_never_leaks_into_window(market, tmp_path):
    from dataclasses import replace

    completed = market.history("NASDAQ:MU", "1d", DEMO_AS_OF)
    provisional = replace(
        completed[-1],
        revision=1,
        closed=False,
        published_at=completed[-1].opened_at,
        received_at=completed[-1].opened_at,
        available_at=completed[-1].opened_at,
    )
    with MarketStore(tmp_path / "provisional.db") as staging:
        staging.ingest([*completed[:-1], provisional])
        args = QUERY | {
            "as_of": (provisional.ends_at - timedelta(minutes=2)).isoformat()
        }
        tool = MarketReader(staging, "A", lambda: {"NASDAQ:MU"}).dispatcher()
        payload = tool.execute(ToolRequest(CAPABILITY, args, {"user_id": "A"})).content
        assert (
            payload["last_end"]
            == payload["window"][-1]["end"]
            == completed[-2].ends_at.isoformat()
        )
        assert len(payload["window"]) == 20


def test_model_receives_tool_result_without_network(market):
    model = Mock()
    model.complete.side_effect = [
        ModelResponse(
            ChatMessage(
                "assistant", "", tool_calls=[ToolCall("m1", CAPABILITY, QUERY)]
            ),
            "tool_calls",
        ),
        ModelResponse(
            ChatMessage("assistant", "该模拟样本命中，请核对修订版本。"), "stop"
        ),
    ]
    repo = InMemoryConversationRepository()
    conversations = ConversationService(repository=repo)
    chat = conversations.create_conversation(
        principal_id="A", user_id="A", user_skill_snapshot=UserSkillSnapshot("A")
    )
    dispatcher = MarketReader(market, "A", lambda: {"NASDAQ:MU"}).dispatcher()
    engine = AgentRuntime(
        conversation_service=conversations,
        event_store=repo,
        llm_backend=model,
        capability_executor=dispatcher,
    )
    events = list(
        engine.run(
            conversation_id=chat.conversation_id,
            principal_id="A",
            user_content="核对模拟日线。",
        )
    )
    first, second = [call.args[0] for call in model.complete.call_args_list]
    assert [tool.name for tool in first.tools] == [CAPABILITY]
    schema = first.tools[0].parameters
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"symbol", "timeframe", "as_of"}
    (tool_result,) = [m.content for m in second.messages if m.role == "tool"]
    assert (
        "synthetic-v1" in tool_result
        and "106.25" in tool_result
        and "digest" in tool_result
    )
    assert [e.data["name"] for e in events if e.type == "run.tool_completed"] == [
        CAPABILITY
    ]
    assert events[-1].type == "run.completed"


def test_authenticated_api_snapshot_and_unwatch_are_isolated(tmp_path):
    app, key = create_demo_app(tmp_path / "demo", lab=True)
    with TestClient(app) as client:
        assert (
            client.get(
                BASE + "/screen", headers={"X-Principal-Id": "demo-a"}
            ).status_code
            == 401
        )
        assert client.get(BASE + "/snapshot", params=QUERY).status_code == 401
        a, b = login(client, key, "a"), login(client, key, "b")
        original = client.get(ROOT + "/alerts", headers=a).json()
        for window in ("latest", "before", "short"):
            screen = client.get(BASE + "/screen", params={"window": window}, headers=a)
            assert (
                screen.status_code == 200
                and "no-store" in screen.headers["cache-control"]
            )
            data = screen.json()
            assert len(data["rows"]) == 2
            assert set(data["uncovered"]) == {"NASDAQ:NVDA", "NASDAQ:CRWV"}
            args = QUERY | {"as_of": data["as_of"]}
            r = client.get(BASE + "/snapshot", params=args, headers=a)
            assert r.status_code == 200
            assert r.json() == data["rows"][0]["snapshot"]
            assert not any(
                k in json.dumps(data)
                for k in ("threshold", "judgment", "demo-a", "btc-core")
            )
        replay = client.get(BASE + "/replay", params=QUERY, headers=a)
        assert replay.status_code == 200
        assert replay.json()["counts"] == {"hit": 9, "miss": 3, "gap": 0, "changed": 1}
        then = replay.json()["rows"][-1]["then"]
        assert then["state"] == "miss" and then["close"] == 103
        for invalid in (
            {"as_of": "0001-01-01T00:00:00+14:00"},
            {"as_of": "2024-05-06T21:00:10.0000001Z"},
            {"owner": "demo-b"},
            {"as_of": "2024-05-07T00:00:00Z"},
            {"as_of": "2024-05-05T12:00:00"},
            {"as_of": "1710000000"},
        ):
            assert (
                client.get(
                    BASE + "/snapshot", params=QUERY | invalid, headers=a
                ).status_code
                == 422
            )
        assert client.get(BASE + "/screen?window=invalid", headers=a).status_code == 422
        assert client.get(ROOT + "/alerts", headers=a).json() == original
        assert (
            client.post(
                ROOT + "/desk/actions",
                headers=a,
                json={
                    "action": "unwatch",
                    "instrument": "NASDAQ:MU",
                    "request_id": "remove-a",
                },
            ).status_code
            == 200
        )
        assert (
            client.get(BASE + "/snapshot", params=QUERY, headers=a).status_code == 404
        )
        assert client.get(BASE + "/replay", params=QUERY, headers=a).status_code == 404
        assert "NASDAQ:MU" not in client.get(BASE + "/screen", headers=a).text
        assert (
            client.get(BASE + "/snapshot", params=QUERY, headers=b).status_code == 200
        )
    with ResearchStore.create(tmp_path / "ordinary", "regular") as db:
        normal = FastAPI()
        mount_research(normal, db)
        with TestClient(normal) as client:
            assert client.get(BASE + "/screen", headers=a).status_code == 404
