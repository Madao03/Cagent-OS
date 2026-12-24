"""In-process ASGI with real test tokens, actual SQLite, and synthetic source tables."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cagent_os.auth.jwt_utils import create_access_token
from cagent_os.interfaces.http.routes_research import mount_research
from cagent_os.research.contracts import evidence_schema, plan_schema
from cagent_os.research.service import ResearchSession
from cagent_os.research.store import ResearchStore
from cagent_os.research.verify import snapshot, verify

DATA = Path(__file__).resolve().parents[1] / "examples" / "phase1"
MU, BTC = [json.loads((DATA / f"{name}.json").read_text()) for name in ("mu", "btc")]
API = "/api/v2/research"


def login(name):
    token = create_access_token(user_id=name, username=name)
    return {"Authorization": "Bearer " + token}


def client(store):
    app = FastAPI()
    mount_research(app, store)
    return TestClient(app)


def send(http, headers, action, tid, key, expected=200, **kwargs):
    result = http.post(
        API + "/commands",
        headers=headers,
        json=dict(action=action, task_id=tid, request_id=key, **kwargs),
    )
    assert result.status_code == expected, result.text
    return result.json()


def get(http, headers, path, status=200):
    response = http.get(API + path, headers=headers)
    assert response.status_code == status, response.text
    if status == 200:
        assert "no-store" in response.headers["cache-control"]
    return response.json()


def run(http, user, task, source, tag, **overrides):
    tid = task["task_id"]
    active = send(http, user, "start", tid, tag + "-start", expected_version=task["version"])
    payload = {
        "run_id": active["run_id"],
        "expected_version": active["version"],
        "evidence": source,
        "as_of": source["available_at"],
    }
    result = send(http, user, "submit", tid, tag + "-report", **(payload | overrides))
    # Simulate loss of the first HTTP response after commit.
    assert send(http, user, "submit", tid, tag + "-report", **(payload | overrides)) == result
    return result


def test_mu_reopen_permissions_correction_and_restore(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    a, b, c = map(login, ("alice", "bob", "visitor"))
    with ResearchStore.create(root, "test") as store, client(store) as h:
        for user, spec in ((a, MU["plan_a"]), (b, MU["plan_b"])):
            task = send(h, user, "create", "mu", "init", spec=spec)
            result = run(h, user, task, MU["gaap"], "r1")
            assert result["status"] == "gap" and result["outcome"]["code"] == "wrong_basis"
            assert get(h, user, "/alerts") == []
        assert get(h, c, "/tasks") == []
        for path in ("", "/events", "/replay"):
            get(h, c, "/tasks/mu" + path, 404)
        send(h, c, "start", "mu", "try", expected=404, expected_version=3)
        get(h, {}, "/tasks", 401)
        send(h, a, "create", "other", "unsafe", expected=422, owner="bob", spec=MU["plan_a"])

    monkeypatch.chdir(tmp_path.parent)
    with ResearchStore.open(root, "test") as store, client(store) as h:
        for user, name, route in ((login("alice"), "a", "quiet"), (login("bob"), "b", "review")):
            ctx = get(h, user, "/tasks/mu")
            assert ctx["status"] == "gap" and "非 GAAP" in ctx["next_step"]
            assert ctx["spec"]["judgment"] == MU["plan_" + name]["judgment"]
            assert "rows" not in str(ctx)
            result = run(h, user, ctx, MU["table"], "r2")
            out = result["outcome"]
            assert (out["value"], out["route"], out["verification_status"]) == ("59", route, "verified")
            assert out["inputs"][0]["row"] == "2"
            assert len(get(h, user, "/alerts")) == (1 if route == "review" else 0)
            assert get(h, user, "/tasks/mu/replay?revision=1")["outcome"]["route"] == "gap"
            assert get(h, user, "/tasks/mu/replay")["reproduced"]
            assert [e["seq"] for e in get(h, user, "/tasks/mu/events?after=3")] == [4, 5]

        assert (
            get(h, a, "/tasks/mu/replay")["evidence_id"] == get(h, b, "/tasks/mu/replay")["evidence_id"]
        )
        correction = deepcopy(MU["table"])
        correction["revision"] = 3
        correction["rows"][1].update(low="59", high="61")
        run(h, b, result, correction, "r3")
        assert not get(h, b, "/alerts")
        assert get(h, b, "/tasks/mu/replay?revision=2")["outcome"]["route"] == "review"
        assert get(h, a, "/tasks/mu")["revision"] == 2
        assert get(h, c, "/alerts") == []
        saved = store.backup(tmp_path / "backup")
    with ResearchStore.open(saved, "test") as store, client(store) as h:
        assert get(h, b, "/tasks/mu/replay")["reproduced"]
        get(h, c, "/tasks/mu/replay", 404)


def test_btc_utc_close_reconnect_and_stale_worker(tmp_path):
    a, b = login("alice"), login("bob")
    with ResearchStore.create(tmp_path / "btc", "btc") as store, client(store) as h:
        task = send(h, a, "create", "w", "init", spec=BTC["plan"])
        task = run(h, a, task, BTC["intraday"], "early")
        assert task["status"] == "waiting" and get(h, a, "/alerts") == []
        task = run(h, a, task, BTC["perp"], "wrong")
        assert task["status"] == "gap" and get(h, a, "/alerts") == []
        task = run(h, a, task, BTC["spot"], "close")
        outcome = task["outcome"]
        assert outcome["value"] == "101" and outcome["route"] == "review"
        assert outcome["current"]["still_above"] is False
        assert len(get(h, a, "/alerts")) == 1 and not get(h, b, "/alerts")
        assert get(h, a, "/tasks/w/replay?revision=2")["outcome"]["code"] == "wrong_instrument"
        active = send(h, a, "start", "w", "restart", expected_version=task["version"])
        worker = ResearchSession(store, "alice").assignment("w", active["run_id"])
        assert "judgment" not in str(worker) and "threshold" not in str(worker)
        stop = send(h, a, "cancel", "w", "stop", expected_version=active["version"])
        send(
            h,
            a,
            "submit",
            "w",
            "late",
            expected=409,
            run_id=active["run_id"],
            expected_version=active["version"],
            as_of=BTC["spot"]["available_at"],
            evidence=BTC["spot"] | {"revision": 4},
        )
        assert get(h, a, "/tasks/w")["version"] == stop["version"]
        assert get(h, a, "/tasks/w/events")[-1]["kind"] == "rejected"


def test_malformed_or_unseen_data_cannot_enter_history(tmp_path):
    with ResearchStore.create(tmp_path / "t", "t") as store, client(store) as h:
        u = login("alice")
        send(h, u, "create", "x", "init", spec=MU["plan_a"])
        r = send(h, u, "start", "x", "start", expected_version=1)
        for evidence, cutoff, code in [
            (MU["table"] | {"owner": "other"}, "2025-01-01T00:00:00Z", 422),
            (MU["table"], "2024-12-18T21:01:15Z", 409),
            (MU["table"], "2024-12-18T21:01:15", 422),
        ]:
            send(
                h,
                u,
                "submit",
                "x",
                "wrong",
                expected=code,
                run_id=r["run_id"],
                expected_version=2,
                evidence=evidence,
                as_of=cutoff,
            )
        get(h, u, "/tasks/x/replay", 404)
        assert get(h, u, "/tasks/x")["status"] == "running"


def test_context_requires_a_choice_and_hides_private_judgment(tmp_path):
    a, b = login("a"), login("b")
    with ResearchStore.create(tmp_path / "r", "w") as store, client(store) as h:
        assert get(h, b, "/context")["state"] == "empty"
        send(h, a, "create", "one", "c1", spec=MU["plan_a"])
        assert get(h, a, "/context")["context"]["spec"]["judgment"] == MU["plan_a"]["judgment"]
        send(h, a, "create", "two", "c2", spec=MU["plan_b"])
        choice = get(h, a, "/context?instrument=NASDAQ:MU")
        assert choice["state"] == "choose" and len(choice["options"]) == 2
        assert "judgment" not in str(choice)
        get(h, b, "/context?task_id=one", 404)
        private = get(h, a, "/context?task_id=two")
        run(h, a, private["context"], MU["table"], "r1")
        independent = get(h, a, "/context?task_id=two&independent=true")["context"]
        assert independent["revision"] == 2
        assert not ({"judgment", "spec", "reason", "route", "threshold"} & independent.keys())


def test_task_receipts_allow_correcting_a_model_without_forging_a_revision(tmp_path):
    u = login("alice")
    with ResearchStore.create(tmp_path / "r", "w") as store, client(store) as h:
        task = send(h, u, "create", "mu", "c", spec=MU["plan_b"])
        evidence_id = snapshot(evidence_schema.validate_python(MU["table"]))["evidence_id"]
        bad = run(
            h,
            u,
            task,
            MU["table"],
            "error",
            candidate={"execution_status": "completed", "value": "12.3", "evidence_id": evidence_id},
        )
        assert bad["status"] == "gap" and get(h, u, "/alerts") == []
        good = run(h, u, bad, MU["table"], "correct")
        assert good["status"] == "completed" and len(get(h, u, "/alerts")) == 1
        original = get(h, u, "/tasks/mu/replay?version=" + str(bad["version"]))
        assert original["outcome"]["code"] == "conflict" and original["reproduced"]
        assert get(h, u, "/tasks/mu/replay?revision=2")["version"] == good["version"]
        before = get(h, u, "/alerts")[0]["at"]
        copy = MU["table"] | {
            "received_at": "2024-12-19T00:00:00Z",
            "available_at": "2024-12-19T00:01:00Z",
        }
        duplicate = run(h, u, good, copy, "duplicate")
        assert get(h, u, "/alerts")[0]["at"] == before
        assert duplicate["outcome"]["fact_id"] == good["outcome"]["fact_id"]


@pytest.mark.parametrize(
    "source,code",
    [
        (BTC["spot"] | {"basis_id": "another-high"}, "wrong_window"),
        (BTC["spot"] | {"interval": "1d"}, "wrong_window"),
        (BTC["spot"] | {"opened_at": "2025-01-06T01:00:00Z"}, "wrong_window"),
        (BTC["spot"] | {"closed": False}, "no_close"),
        (BTC["spot"] | {"close": None}, "invalid_close"),
        (BTC["spot"] | {"close": "100"}, "not_triggered"),
    ],
)
def test_weekly_boundaries(source, code):
    result = verify(
        plan_schema.validate_python(BTC["plan"]),
        evidence_schema.validate_python(source),
        as_of=datetime(2025, 1, 15, tzinfo=UTC),
    )
    assert result["code"] == code and result["route"] != "review"


def test_midpoint_precision_and_ambiguous_row():
    at = datetime(2025, 1, 1, tzinfo=UTC)
    plan = plan_schema.validate_python(MU["plan_a"])
    source = deepcopy(MU["table"])
    source["rows"][1].update(low="57", high="59")
    assert verify(plan, evidence_schema.validate_python(source), as_of=at)["route"] == "quiet"
    source["rows"][1]["low"] = "56.99999"
    assert verify(plan, evidence_schema.validate_python(source), as_of=at)["route"] == "review"
    source["rows"][0]["row"] = "2"
    assert verify(plan, evidence_schema.validate_python(source), as_of=at)["code"] == "ambiguous"


def test_mocked_model_paths_cannot_trigger_a_personal_alert(tmp_path):
    import asyncio
    from decimal import Decimal
    from unittest.mock import AsyncMock, Mock

    from cagent_os.agents import AgentRuntime
    from cagent_os.conversations import (
        ConversationService,
        InMemoryConversationRepository,
    )
    from cagent_os.llm.protocol import ChatMessage, ModelResponse, StreamChunk
    from cagent_os.multi_agent.agent_runner import make_researcher_runner
    from cagent_os.multi_agent.schemas import DataSourceItem, RawDataDump
    from cagent_os.multi_agent.supervisor import Supervisor, SupervisorConfig
    from cagent_os.plugins.executor import ToolDispatcher
    from cagent_os.plugins.registry import ToolRegistry
    from cagent_os.research.contracts import Candidate
    from cagent_os.user_skills.models import UserSkillSnapshot

    class Fake:
        def __init__(self):
            self.responses = iter(("Revenue rose 93.7%.", "证据不足。"))

        def complete(self, request):
            return ModelResponse(ChatMessage("assistant", next(self.responses)), "stop")

        def stream(self, request):
            yield StreamChunk("text", next(self.responses))
            yield StreamChunk("done", finish_reason="stop")

    a = login("a")
    with ResearchStore.create(tmp_path / "r", "w") as store, client(store) as h:
        for path in ("run", "run_stream", "worker"):
            task = send(h, a, "create", path, "init", spec=MU["plan_b"])
            repo = InMemoryConversationRepository()
            service = ConversationService(repo)
            engine = AgentRuntime(
                conversation_service=service,
                event_store=repo,
                llm_backend=Fake(),
                capability_executor=ToolDispatcher(registry=ToolRegistry()),
            )
            skills = UserSkillSnapshot("a")
            if path == "worker":
                skill_service = Mock()
                skill_service.load_snapshot.return_value = skills
                runner = make_researcher_runner(
                    run_engine=engine,
                    conversation_service=service,
                    user_skill_service=skill_service,
                    principal_id="a",
                    user_id="a",
                )
                supervisor = Supervisor(SupervisorConfig(evidence_runner=runner))
                supervisor._run_collector = AsyncMock(
                    return_value=RawDataDump(
                        query="MU",
                        items=[
                            DataSourceItem(source="issuer", metric="guidance", raw_text="请按原表核对")
                        ],
                    )
                )
                terminal = asyncio.run(supervisor.run("MU 毛利率", task_type="research"))
            else:
                conv = service.create_conversation(
                    principal_id="a", user_id="a", user_skill_snapshot=skills
                )
                terminal = list(
                    getattr(engine, path)(
                        conversation_id=conv.conversation_id, principal_id="a", user_content="MU 毛利率"
                    )
                )[-1]
            eid = snapshot(evidence_schema.validate_python(MU["table"]))["evidence_id"]
            wrong = Candidate.from_execution(terminal, evidence_id=eid, value=Decimal("93.7"))
            result = run(h, a, task, MU["table"], "result", candidate=wrong.model_dump(mode="json"))
            assert result["status"] == "gap" and result["outcome"]["code"] == "unsupported"
            assert not get(h, a, "/alerts")


def test_exclusive_offline_cli_and_web_use_same_workspace(tmp_path, monkeypatch, capsys):
    from io import StringIO

    from cagent_os.interfaces.http import app as app_module
    from cagent_os.research.__main__ import main

    monkeypatch.setenv("JWT_SECRET_KEY", "local-isolated-test-signing-key")
    root = tmp_path / "test"
    args = ["--root", str(root), "--workspace", "e2e"]
    assert main(["init", *args]) == 0
    capsys.readouterr()
    monkeypatch.setenv("CAGENT_RESEARCH_ROOT", str(root))
    monkeypatch.setenv("CAGENT_RESEARCH_WORKSPACE", "e2e")
    monkeypatch.setenv("CAGENT_RESEARCH_ONLY", "1")
    monkeypatch.setattr(app_module, "create_backend", lambda *_: pytest.fail("model requested"))
    monkeypatch.setattr(
        app_module, "resolve_project_root", lambda: pytest.fail("legacy path requested")
    )
    token = login("a")
    monkeypatch.setenv("CAGENT_RESEARCH_TOKEN", token["Authorization"].split()[1])
    monkeypatch.setattr(
        "sys.stdin",
        StringIO(
            json.dumps(
                {"action": "create", "request_id": "init", "task_id": "sample", "spec": MU["plan_a"]}
            )
            + "\n"
        ),
    )
    assert main(["session", *args]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pending"
    with TestClient(app_module.create_app()) as h:
        ctx = get(h, token, "/context")["context"]
        assert ctx["task_id"] == "sample"
        run(h, token, ctx, MU["table"], "new")
        assert get(h, login("other"), "/tasks") == []
    monkeypatch.setattr("sys.stdin", StringIO('{"action":"context"}\n'))
    assert main(["session", *args]) == 0
    assert json.loads(capsys.readouterr().out)["context"]["route"] == "quiet"


def test_as_of_replay_is_read_only_and_uses_system_receipt_time(tmp_path):
    a = login("a")
    with ResearchStore.create(tmp_path / "w", "w") as store, client(store) as h:
        task = send(h, a, "create", "mu", "new", spec=MU["plan_a"])
        first = run(h, a, task, MU["table"], "first")
        commit = get(h, a, "/tasks/mu/replay")["at"]
        revised = deepcopy(MU["table"])
        revised.update(
            revision=3,
            published_at="2024-12-19T00:00:00Z",
            received_at="2024-12-19T00:01:00Z",
            available_at="2024-12-19T00:02:00Z",
        )
        revised["rows"][1].update(low="56", high="58")
        latest = run(h, a, first, revised, "correction")
        assert latest["outcome"]["route"] == "review"
        events = get(h, a, "/tasks/mu/events")
        from urllib.parse import urlencode

        read = get(h, a, "/tasks/mu/replay?" + urlencode({"as_of": commit}))
        assert read["revision"] == 2 and read["outcome"]["route"] == "quiet"
        assert get(h, a, "/tasks/mu/events") == events
        assert get(h, a, "/alerts")[0]["revision"] == 3
        get(h, a, "/tasks/mu/replay?as_of=2024-12-15T00:00:00Z", 404)


def test_bad_cli_identity_rejected_before_workspace_open(monkeypatch, tmp_path):
    from cagent_os.research.__main__ import main

    monkeypatch.setenv("JWT_SECRET_KEY", "isolated-test-only")
    monkeypatch.setenv(
        "CAGENT_RESEARCH_TOKEN",
        create_access_token(user_id="alice", username="Alice", expires_in_seconds=-30),
    )
    monkeypatch.setattr(
        ResearchStore, "open", lambda *args: pytest.fail("opened before authentication")
    )
    with pytest.raises(SystemExit):
        main(["session", "--root", str(tmp_path), "--workspace", "lab"])


def test_closed_time_and_conflicting_candidate_fail_before_alert(tmp_path):
    with ResearchStore.create(tmp_path / "w", "w") as store, client(store) as h:
        a = login("actor")
        t = send(h, a, "create", "btc", "init", spec=BTC["plan"])
        result = run(
            h,
            a,
            t,
            BTC["intraday"],
            "id",
            candidate={"execution_status": "completed", "value": "100", "evidence_id": "wrong"},
        )
        assert result["outcome"]["code"] == "conflict"
        result = run(h, a, result, BTC["spot"], "fail", candidate={"execution_status": "timed_out"})
        assert result["outcome"]["route"] == "gap"
        assert not get(h, a, "/alerts")
        corrected = run(h, a, result, BTC["spot"], "recheck")
        assert corrected["outcome"]["route"] == "review"
        assert len(get(h, a, "/alerts")) == 1


def test_quote_after_close_does_not_reissue_weekly_alert(tmp_path):
    a = login("alice")
    with ResearchStore.create(tmp_path / "w", "w") as db, client(db) as http:
        t = send(http, a, "create", "w", "init", spec=BTC["plan"])
        initial = run(http, a, t, BTC["spot"], "initial")
        earlier = get(http, a, "/alerts")[0]
        later = BTC["spot"] | {
            "revision": 4,
            "last": "98",
            "close": "101.00",
            "observed_at": "2025-01-14T02:20:00Z",
            "available_at": "2025-01-14T02:30:00Z",
        }
        run(http, a, initial, later, "later")
        current = get(http, a, "/alerts")[0]
        assert current["at"] == earlier["at"] and current["revision"] == 4
        assert current["outcome"]["current"]["value"] == "98"
        assert get(http, a, "/tasks/w/replay?revision=3")["outcome"]["current"]["value"] == "97"


@pytest.mark.parametrize("status", ["timed_out", "cancelled"])
def test_failed_event_preserves_known_reason(status):
    from cagent_os.conversations.models import JournalEntry
    from cagent_os.research.contracts import Candidate

    t = JournalEntry(type="run.failed", data={"execution_status": status})
    assert Candidate.from_execution(t, evidence_id="sample", value=None).execution_status == status


@pytest.mark.asyncio
async def test_authorized_worker_has_one_input_and_no_private_plan(tmp_path):
    from decimal import Decimal

    from cagent_os.conversations.models import JournalEntry
    from cagent_os.research.service import Submit, WorkerReport
    from cagent_os.research.store import Conflict

    with ResearchStore.create(tmp_path / "workers", "lab") as store, client(store) as h:
        a = login("alice")
        send(h, a, "create", "w", "init", spec=MU["plan_b"])
        active = send(h, a, "start", "w", "first", expected_version=1)
        session = ResearchSession(store, "alice")
        path = "/tasks/w/assignment?run_id=" + active["run_id"]
        get(h, login("another"), path, 404)
        assert get(h, a, path)["allowed_actions"] == ["submit_candidate"]
        job = Submit(
            action="submit",
            request_id="done",
            task_id="w",
            expected_version=2,
            run_id=active["run_id"],
            as_of=MU["table"]["available_at"],
            evidence=MU["table"],
        )
        calls = []

        async def worker(request):
            calls.append(request)
            assert "threshold" not in str(request) and "judgment" not in str(request)
            assert request["target"]["period"] == MU["plan_b"]["period"]
            row = request["evidence"]["rows"][1]
            midpoint = (Decimal(row["low"]) + Decimal(row["high"])) / 2
            return WorkerReport(
                JournalEntry(
                    type="run.completed",
                    data={"execution_status": "completed", "verification_status": "not_checked"},
                ),
                request["evidence"]["evidence_id"],
                midpoint,
            )

        delivery = await session.run_worker(job, worker)
        assert delivery["outcome"]["route"] == "review" and len(get(h, a, "/alerts")) == 1
        with pytest.raises(Conflict):
            await session.run_worker(job, worker)
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("exception,status", [(RuntimeError, "failed"), (TimeoutError, "timed_out")])
async def test_worker_failure_releases_assignment_without_alert(tmp_path, exception, status):
    from cagent_os.research.service import Submit

    async def failed(request):
        raise exception("private upstream details")

    with ResearchStore.create(tmp_path / "w", "w") as store, client(store) as http:
        a = login("a")
        send(http, a, "create", "mu", "init", spec=MU["plan_b"])
        active = send(http, a, "start", "mu", "start", expected_version=1)
        session = ResearchSession(store, "a")
        job = Submit(
            action="submit",
            request_id="fail",
            task_id="mu",
            expected_version=2,
            run_id=active["run_id"],
            as_of=MU["table"]["available_at"],
            evidence=MU["table"],
        )
        result = await session.run_worker(job, failed)
        assert result["status"] == "gap" and result["run_id"] is None
        assert result["outcome"]["execution_status"] == status
        assert "private upstream details" not in str(session.replay("mu"))
        assert get(http, a, "/alerts") == []


def test_no_table_or_wrong_period_retains_a_gap(tmp_path):
    a = login("a")
    with ResearchStore.create(tmp_path / "w", "w") as store, client(store) as http:
        t = send(http, a, "create", "mu", "init", spec=MU["plan_b"])
        empty = run(http, a, t, MU["table"] | {"rows": []}, "empty")
        assert empty["outcome"]["code"] == "missing_table"
        wrong = MU["table"] | {"period": MU["table"]["period"] | {"fiscal_quarter": "FY2025Q3"}}
        absent = run(http, a, empty, wrong, "period")
        assert absent["outcome"]["code"] == "wrong_period" and not get(http, a, "/alerts")
        assert run(http, a, absent, MU["table"], "resolved")["outcome"]["route"] == "review"
