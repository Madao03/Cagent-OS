"""The generated success types must describe the real, offline RC1 wire format."""

import pytest
from pydantic import ValidationError
from test_g4d_isolation import API, MU, TASK, session
from test_merge_lesson import _daily

from cagent_os.interfaces.http import research_responses as out
from cagent_os.research.dual import create_dual_app


def test_success_schema_for_every_research_operation_and_valid_examples(tmp_path):
    doc = create_dual_app(tmp_path / "empty").openapi()
    schemas = doc["components"]["schemas"]

    def check(model):
        if "$ref" in model:
            target = schemas[model["$ref"].split("/")[-1]]
            assert target.get("properties") and target.get("required")
        elif "anyOf" in model:
            for branch in model["anyOf"]:
                check(branch)
        else:
            assert model.get("type") == "array"
            check(model["items"])

    # Output types may not rename the public input components in generated clients.
    assert {
        "Position",
        "Decision",
        "Feedback",
        "Trial",
        "PortfolioUpdate",
        "Card",
    } <= set(schemas)
    operations = {}
    for path, methods in doc["paths"].items():
        if not path.startswith(API + "/"):
            continue
        for method, operation in methods.items():
            model = operation["responses"]["200"]["content"]["application/json"][
                "schema"
            ]
            check(model)
            operations[method, path.removeprefix(API)] = model
    assert len(operations) >= 56
    assert set(operations) >= {
        ("get", "/daily"),
        ("get", "/desk"),
        ("post", "/desk/actions"),
        ("post", "/g2/run"),
        ("post", "/g2/act"),
        ("post", "/g2/lesson/trial"),
        ("get", "/g2/lesson/history"),
        ("post", "/g2/triggers/ack"),
        ("post", "/g4/decisions"),
        ("post", "/g1/portfolio"),
        ("post", "/portfolio"),
        ("post", "/notebook/{task_id}"),
        ("post", "/g3/memory"),
        ("get", "/tasks/{task_id}/replay"),
    }
    assert operations["get", "/daily"]["$ref"].endswith("/DailyBoard")
    watch_types = operations["post", "/desk/actions"]["anyOf"]
    assert any(x["$ref"].endswith("/WatchReceipt") for x in watch_types)
    for model in (
        out.Day,
        out.Watch,
        out.StrategyDay,
        out.ValidationTrial,
        out.StrategyAction,
        out.DecisionReceipt,
        out.NoteReceipt,
    ):
        examples = schemas[model.__name__]["examples"]
        assert examples
        for example in examples:
            assert (
                model.model_validate(example).model_dump(exclude_unset=True) == example
            )


def test_previous_response_fields_survive_and_invalid_core_types_fail():
    # Old reports lack the new version pair. The public response must neither
    # drop legacy evidence nor manufacture null version fields on serialization.
    leg = {
        "version": "legacy",
        "wait_days": 3,
        "score": {"trades": 1},
        "signals": [],
        "frozen": {"custom": {"input": "old"}},
    }
    old = out.TrialLeg.model_validate(leg)
    assert old.model_dump(exclude_unset=True) == leg
    with pytest.raises(ValidationError):
        out.TrialLeg.model_validate(dict(leg, wait_days="3"))
    with pytest.raises(ValidationError):
        out.WatchReceipt.model_validate({"action": "watch", "instrument": MU})
    assert (
        out.TaskTarget.model_validate(
            {
                "task_id": TASK,
                "version": 1,
                "instrument": MU,
                "kind": "mu_guidance",
                "period": {
                    "fiscal_quarter": "FY2025Q2",
                    "start": "2024-11-29",
                    "end": "2025-02-27",
                },
            }
        ).period["end"]
        == "2025-02-27"
    )


def test_watch_portfolio_evidence_daily_and_independent_shape(tmp_path):
    with session(tmp_path / "watch") as (a, b):
        cmd = {
            "request_id": "watch-a",
            "action": "watch",
            "instrument": MU,
            "label": "样本",
            "group_name": "个人观察",
        }
        receipt = a.read("/desk/actions", cmd)
        assert a.read("/desk/actions", cmd) == receipt
        assert out.WatchReceipt.model_validate(receipt).version is None
        a.task()
        a.capture()
        correction = a.capture(revision=2)
        assert correction["inbox"][0]["replaces_id"] == 1
        a.position(3, version=2)
        report = a.read("/daily")
        validated = out.DailyBoard.model_validate(report)
        assert validated.model_dump(exclude_unset=True) == report
        assert validated.watchlist[0].instrument == MU
        assert validated.g1.book.positions[0].quantity == "3"
        assert validated.portfolio.inbox[0].revision == 2
        assert not a.read("/desk?independent=true").keys() - {
            "items",
            "cursor",
            "independent",
        }
        assert b.read("/daily")["watchlist"] == []
        assert b.read("/portfolio")["positions"] == []
        assert b.read("/portfolio")["inbox"] == []


def test_strategy_to_research_and_decision_revisions(tmp_path):
    with session(tmp_path / "strategy") as (a, b):
        initial = _daily(a)
        edition = initial["g2"]["strategy"]["edition"]
        version = initial["g1"]["book"]["version"]
        terms = {"thesis": "用合成数据核对流程"}
        start = {
            "action": "start",
            "request_id": "start",
            "expected_version": 0,
            "book_version": version,
            "instrument": MU,
            "origin": {"kind": "strategy", "version": edition},
            "intent": "wait",
            "words": "独立初判",
            "terms": terms,
        }
        first = a.read("/g4/decisions", start)
        assert (first["version"], first["revision"]) == (1, 0)
        confirm = {
            "action": "confirm",
            "request_id": "confirm",
            "plan": first["plan"],
            "expected_version": first["version"],
            "book_version": version,
            "choice": "wait",
            "terms": terms,
        }
        saved = a.read("/g4/decisions", confirm)
        assert (saved["version"], saved["revision"]) == (2, 1)
        assert saved == a.read("/g4/decisions", confirm)
        a.read("/g4/decisions", dict(confirm, request_id="stale"), 409)
        research = {
            "kind": "strategy",
            "instrument": MU,
            "edition": edition,
            "request_id": "open",
            "action": "research",
            "question": "信号对应哪次披露？",
            "note": "待补证",
            "expected_version": 0,
        }
        linked = a.read("/g2/act", research)
        result = out.DailyBoard.model_validate(a.read("/daily"))
        assert result.g4.items[0].initial.origin.version == edition
        assert result.g4.items[0].revision == saved["revision"]
        assert result.g2.links[0].task_id == linked["task_id"]
        assert a.read("/tasks/" + linked["task_id"])["spec"]["instrument"] == MU
        b.read("/tasks/" + linked["task_id"], status=404)
        assert not b.read("/daily")["g4"]["items"]
        assert not result.g1.book.positions
