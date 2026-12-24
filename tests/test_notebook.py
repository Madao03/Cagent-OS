"""Private lab notebook. The only identities and data here are local fixtures."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.desk_demo import create_demo_app

API = "/api/v2/research"
BASE = API + "/notebook"
TASK = BASE + "/mu-core"
SOURCE = {
    "action": "source",
    "request_id": "memo",
    "expected_version": 0,
    "title": "模拟指引",
    "locator": "公告第 3 页",
    "text": "模拟毛利率 58% 至 60%",
    "grade": "A",
    "impact": "review",
    "reason": "对照上一版",
}


def day(delta=0):
    return (datetime.now(UTC).date() + timedelta(days=delta)).isoformat()


def card(version=1, **kwargs):
    return {
        "action": "card",
        "request_id": "judgment",
        "expected_version": version,
        "decision": "wait",
        "thesis": "等待同口径披露",
        "disproof": "下一版毛利率下修",
        "next_step": "复核原件",
        "due": day(),
        "source_ids": [1],
        **kwargs,
    }


def review(version=2, **kwargs):
    return {
        "action": "review",
        "request_id": "revisit",
        "expected_version": version,
        "card_id": 2,
        "result": "unclear",
        "note": "没有新增原表",
        **kwargs,
    }


def login(client, key, actor):
    response = client.post(API + "/demo/session", json={"actor": actor, "key": key})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def desk(tmp_path):
    app, key = create_demo_app(tmp_path / "lab", lab=True)
    with TestClient(app) as client:
        yield client, login(client, key, "a"), login(client, key, "b")


def test_only_in_lab_and_requires_bearer(tmp_path, desk):
    app, _ = create_demo_app(tmp_path / "regular")
    with TestClient(app) as ordinary:
        assert ordinary.get(TASK).status_code == 404
        assert ordinary.get(BASE).status_code == 404
        with app.state.research_store._access() as db:
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'notebook_%'"
            ).fetchall()
    client, a, _ = desk
    assert client.get(BASE).status_code == 401
    assert client.get(TASK, headers={"X-Principal-Id": "demo-a"}).status_code == 401
    assert client.post(TASK, json=SOURCE).status_code == 401
    assert client.get(TASK, headers=a, params={"owner": "demo-b"}).status_code == 422
    assert client.get(BASE + "/missing", headers=a).status_code == 404
    assert client.post(BASE + "/missing", headers=a, json=SOURCE).status_code == 404
    initial = client.get(TASK, headers=a)
    assert initial.json() == {
        "version": 0,
        "task_id": "mu-core",
        "sources": [],
        "cards": [],
    }
    assert "no-store" in initial.headers["cache-control"]


def test_source_repost_dedup_and_immutable_pinned_revision(desk):
    client, a, _ = desk
    before = client.get(API + "/alerts", headers=a).json()
    first = client.post(TASK, headers=a, json=SOURCE).json()
    assert first["version"] == 1 and not first["duplicate"]
    assert first["sources"][0]["revision"] == first["sources"][0]["id"] == 1
    assert datetime.fromisoformat(first["sources"][0]["at"]).utcoffset() == timedelta(0)
    repost = SOURCE | {
        "request_id": "copy",
        "expected_version": 1,
        "title": "转载",
        "locator": "转载地址",
        "text": "模拟毛利率\n   58% 至 60%",
    }
    duplicate = client.post(TASK, headers=a, json=repost).json()
    assert duplicate == first | {"duplicate": True}
    original_card = card()
    old = client.post(TASK, headers=a, json=original_card).json()
    assert old["version"] == 2 and old["cards"][0]["source_ids"] == [1]
    correction = SOURCE | {
        "request_id": "correction",
        "expected_version": 2,
        "text": "模拟毛利率 55% 至 57%",
    }
    current = client.post(TASK, headers=a, json=correction).json()
    assert [s["revision"] for s in current["sources"]] == [2, 1]
    assert current["sources"][-1] == first["sources"][0]
    assert current["cards"] == old["cards"]
    assert current["version"] == 3
    for command, snapshot in (
        (SOURCE, first),
        (repost, duplicate),
        (original_card, old),
    ):
        assert client.post(TASK, headers=a, json=command).json() == snapshot
    assert client.get(API + "/alerts", headers=a).json() == before


def test_no_cross_task_or_owner_disclosure(desk):
    client, a, b = desk
    assert client.post(TASK, headers=a, json=SOURCE).is_success
    assert client.post(TASK, headers=a, json=card()).is_success
    for path, identity in [(BASE + "/mu-add", a), (TASK, b)]:
        state = client.get(path, headers=identity).json()
        assert state["version"] == 0 and not state["cards"] and not state["sources"]
        assert (
            client.post(
                path, headers=identity, json=card(0, request_id="invalid-pin")
            ).status_code
            == 404
        )
        assert client.post(path, headers=identity, json=review(0)).status_code == 404
    assert client.get(BASE, headers=b).json() == {"due": []}
    b_copy = client.post(TASK, headers=b, json=SOURCE | {"text": "乙的记录"}).json()
    assert b_copy["sources"][0]["text"] == "乙的记录" and b_copy["version"] == 1
    assert client.get(TASK, headers=a).json()["sources"][0]["text"] == SOURCE["text"]


def test_due_and_single_review_survive_reopen(tmp_path):
    root = tmp_path / "saved"
    app, key = create_demo_app(root, lab=True)
    decision = card()
    with TestClient(app) as client:
        a = login(client, key, "a")
        client.post(TASK, headers=a, json=SOURCE).raise_for_status()
        initial = client.post(TASK, headers=a, json=decision).json()
        assert initial["cards"][0]["review"] is None
        future = card(2, due=day(3), request_id="future", decision="revise")
        assert client.post(TASK, headers=a, json=future).is_success
        assert client.get(BASE, headers=a).json()["due"] == [
            {
                "task_id": "mu-core",
                "card_id": 2,
                "thesis": decision["thesis"],
                "due": decision["due"],
            }
        ]
        receipt = client.post(TASK, headers=a, json=review(3)).json()
        assert receipt["cards"][1]["review"]["result"] == "unclear"
        assert receipt["version"] == 4
    reopened, new_key = create_demo_app(root, lab=True)
    with TestClient(reopened) as client:
        a = login(client, new_key, "a")
        assert client.get(BASE, headers=a).json() == {"due": []}
        assert client.get(TASK, headers=a).json()["cards"] == receipt["cards"]
        again = review(4, request_id="another", result="supported")
        assert client.post(TASK, headers=a, json=again).status_code == 409
        assert client.post(TASK, headers=a, json=decision).json() == initial
        assert client.post(TASK, headers=a, json=review(3)).json() == receipt


def test_strict_commands_scope_and_stale_writes(desk):
    client, a, _ = desk
    invalid = [
        SOURCE | {"owner": "demo-b"},
        SOURCE | {"at": day()},
        SOURCE | {"text": "  "},
        SOURCE | {"grade": "D"},
        SOURCE | {"expected_version": False},
        SOURCE | {"impact": "purchase"},
        card(0, due="2024-02-31"),
        card(0, due=day() + "T00:00:00Z"),
        card(0, source_ids=[True]),
        card(0, source_ids=[1, 1]),
        card(0, decision="trade"),
        review(0, card_id=0),
        review(0, note=" "),
    ]
    for command in invalid:
        assert client.post(TASK, headers=a, json=command).status_code == 422
    assert client.get(TASK, headers=a).json()["version"] == 0
    assert client.post(TASK, headers=a, json=SOURCE).is_success
    assert (
        client.post(TASK, headers=a, json=SOURCE | {"text": "伪造重试"}).status_code
        == 409
    )
    assert client.post(BASE + "/mu-add", headers=a, json=SOURCE).status_code == 409
    assert client.post(TASK, headers=a, json=card(due=day(-1))).status_code == 409
    assert client.post(TASK, headers=a, json=card(0)).status_code == 409
    assert client.get(TASK, headers=a).json()["version"] == 1


def test_concurrent_idempotency_and_optimistic_conflict(desk):
    client, a, _ = desk

    def post(command):
        return client.post(TASK, headers=a, json=command)

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(post, [SOURCE] * 4))
        assert all(r.is_success and r.json() == outcomes[0].json() for r in outcomes)
        choices = [card(request_id=f"one-{i}") for i in range(4)]
        assert sorted(r.status_code for r in pool.map(post, choices)) == [
            200,
            409,
            409,
            409,
        ]
    state = client.get(TASK, headers=a).json()
    assert state["version"] == 2 and len(state["cards"]) == len(state["sources"]) == 1


def test_explicit_correction_can_restore_text_but_repost_cannot(desk):
    client, a, _ = desk
    first = SOURCE | {"text": "\n\n  模拟非 GAAP 毛利率指引为 58% 至 60%。\n"}
    assert (
        client.post(TASK, headers=a, json=first).json()["sources"][0]["text"]
        == first["text"]
    )
    correction = SOURCE | {
        "request_id": "v2",
        "expected_version": 1,
        "replaces_id": 1,
        "text": "已撤回原文。",
    }
    assert client.post(TASK, headers=a, json=correction).json()["version"] == 2
    repost = first | {"request_id": "repost", "expected_version": 2}
    assert client.post(TASK, headers=a, json=repost).json()["duplicate"]
    wrong = repost | {"request_id": "old", "replaces_id": 1}
    assert client.post(TASK, headers=a, json=wrong).status_code == 409
    restore = repost | {"request_id": "v3", "replaces_id": 2}
    result = client.post(TASK, headers=a, json=restore).json()
    assert [s["revision"] for s in result["sources"]] == [3, 2, 1]
    answer = client.post(
        TASK + "/lookup", headers=a, json={"question": "guidance"}
    ).json()
    assert answer["version"] == 3
    assert answer["citations"][0]["source_id"] == 3
    assert answer["citations"][0]["line"] == 3
