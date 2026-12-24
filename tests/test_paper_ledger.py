"""Local MU buy rehearsals only, with two isolated synthetic researchers."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.desk_demo import create_demo_app

API = "/api/v2/research"
PAPER = API + "/paper/"
BOOK = API + "/notebook/"
MU = "mu-core"
PLAN = {"action": "plan", "card_id": 1, "request_id": "plan", "expected_version": 0, "planned": 10}
FILL = {
    "action": "fill",
    "card_id": 1,
    "request_id": "fill",
    "expected_version": 1,
    "price": "105.25",
    "ref": "demo-fill",
    "quantity": 4,
}
CANCEL = {
    "action": "cancel",
    "card_id": 1,
    "request_id": "cancel",
    "expected_version": 2,
    "quantity": 6,
}


def login(client, key, actor):
    token = client.post(API + "/demo/session", json={"actor": actor, "key": key}).json()["token"]
    return {"Authorization": "Bearer " + token}


def card(client, auth, task=MU, version=0, decision="wait"):
    client.post(
        BOOK + task,
        headers=auth,
        json={
            "request_id": f"decision-{task}-{version}",
            "expected_version": version,
            "action": "card",
            "decision": decision,
            "thesis": "模拟判断",
            "disproof": "模拟反证",
            "next_step": "核验新证据",
            "due": "2099-12-31",
            "source_ids": [],
        },
    ).raise_for_status()


@pytest.fixture
def lab(tmp_path):
    app, key = create_demo_app(tmp_path / "training", lab=True)
    with TestClient(app) as client:
        a, b = login(client, key, "a"), login(client, key, "b")
        card(client, a)
        yield client, a, b


def test_ledger_only_in_lab_and_requires_personal_mu_card(lab, tmp_path):
    app, key = create_demo_app(tmp_path / "regular")
    with TestClient(app) as regular:
        assert regular.get(PAPER + MU, headers=login(regular, key, "a")).status_code == 404
        with app.state.research_store._access() as db:
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'paper_%'"
            ).fetchall()
    client, a, b = lab
    assert client.get(PAPER + MU, headers={"X-Principal-Id": "demo-a"}).status_code == 401
    assert client.post(PAPER + MU, json=PLAN).status_code == 401
    assert client.post(PAPER + MU, headers=b, json=PLAN).status_code == 404
    assert client.post(PAPER + "mu-add", headers=a, json=PLAN).status_code == 404
    card(client, a, "btc-core")
    assert client.get(PAPER + "btc-core", headers=a).status_code == 404
    assert client.post(PAPER + "btc-core", headers=a, json=PLAN).status_code == 404
    result = client.get(PAPER + MU, headers=a)
    assert result.json() == {"task_id": MU, "version": 0, "plans": []}
    assert "no-store" in result.headers["cache-control"]
    assert (
        client.post(PAPER + MU, headers=a, json=FILL | {"expected_version": 0}).status_code == 404
    )


def test_partial_buy_then_cancel_and_replay_persists_without_desk_changes(tmp_path):
    root = tmp_path / "lab"
    app, key = create_demo_app(root, lab=True)
    with TestClient(app) as client:
        a = login(client, key, "a")
        card(client, a)
        before = {
            path: client.get(path, headers=a).json()
            for path in [API + "/alerts", API + "/desk/" + MU, BOOK + MU]
        }
        receipt = client.post(PAPER + MU, headers=a, json=PLAN).json()
        assert not receipt["duplicate"] and receipt["plans"][0]["average_price"] is None
        partial = client.post(PAPER + MU, headers=a, json=FILL).json()
        assert partial["plans"][0]["remaining"] == 6
        assert partial["plans"][0]["average_price"] == "105.25"
        duplicate = FILL | {"request_id": "again", "expected_version": 2, "price": "105.250000"}
        assert client.post(PAPER + MU, headers=a, json=duplicate).json() == partial | {
            "duplicate": True
        }
        for action in (CANCEL, FILL | {"ref": "another", "request_id": "another"}):
            overflow = action | {"quantity": 7, "expected_version": 2}
            assert client.post(PAPER + MU, headers=a, json=overflow).status_code == 409
        complete = client.post(PAPER + MU, headers=a, json=CANCEL).json()
        (plan,) = complete["plans"]
        assert complete["version"] == 3 and len(plan["fills"]) == 1
        assert [plan[k] for k in ("planned", "filled", "cancelled", "remaining")] == [10, 4, 6, 0]
        assert plan["average_price"] == "105.25"
        assert plan["fills"][0]["ref"] == "demo-fill"
        assert all(client.get(path, headers=a).json() == value for path, value in before.items())
    reopened, key = create_demo_app(root, lab=True)
    with TestClient(reopened) as client:
        a = login(client, key, "a")
        for body, expected in [
            (PLAN, receipt),
            (FILL, partial),
            (CANCEL, complete),
            (duplicate, partial | {"duplicate": True}),
        ]:
            assert client.post(PAPER + MU, headers=a, json=body).json() == expected
        assert client.get(PAPER + MU, headers=a).json()["plans"] == [plan]


def test_decimal_cost_is_weighted_without_intermediate_rounding(lab):
    client, a, _ = lab
    client.post(PAPER + MU, headers=a, json=PLAN).raise_for_status()
    for i, (price, qty, expected) in enumerate(
        [("1.000001", 1, "1.000001"), ("1", 1, "1.000001"), ("2.125", 8, "1.90")]
    ):
        body = FILL | {
            "request_id": f"f{i}",
            "ref": f"r{i}",
            "expected_version": 1 + i,
            "price": price,
            "quantity": qty,
        }
        result = client.post(PAPER + MU, headers=a, json=body).json()
        assert result["plans"][0]["average_price"] == expected
    assert result["plans"][0]["remaining"] == 0


def test_distinct_request_and_fill_keys_are_owner_scoped(lab):
    client, a, b = lab
    for body in [PLAN, FILL]:
        assert client.post(PAPER + MU, headers=a, json=body).is_success
    assert client.get(PAPER + MU, headers=b).json()["plans"] == []
    assert (
        client.post(PAPER + MU, headers=b, json=FILL | {"expected_version": 0}).status_code == 404
    )
    card(client, b)
    assert (
        client.post(PAPER + MU, headers=b, json=FILL | {"expected_version": 0}).status_code == 404
    )
    for body in [PLAN, FILL]:
        assert client.post(PAPER + MU, headers=b, json=body).is_success
    card(client, a, "mu-add")
    new_plan = PLAN | {"request_id": "alternate"}
    assert client.post(PAPER + "mu-add", headers=a, json=new_plan).is_success
    other = FILL | {"request_id": "alternate-fill"}
    assert client.post(PAPER + "mu-add", headers=a, json=other).status_code == 409
    assert client.post(PAPER + MU, headers=a, json=FILL | {"quantity": 3}).status_code == 409
    conflict = other | {"expected_version": 2, "price": "105.26"}
    assert client.post(PAPER + MU, headers=a, json=conflict).status_code == 409
    changed = other | {"expected_version": 2, "quantity": 3}
    assert client.post(PAPER + MU, headers=a, json=changed).status_code == 409
    assert client.get(PAPER + MU, headers=a).json()["version"] == 2
    card(client, a, version=1)
    second = PLAN | {"request_id": "second", "expected_version": 2, "card_id": 2}
    assert client.post(PAPER + MU, headers=a, json=second).is_success
    cross_card = other | {"card_id": 2, "expected_version": 3}
    assert client.post(PAPER + MU, headers=a, json=cross_card).status_code == 409
    plans = client.get(PAPER + MU, headers=a).json()["plans"]
    assert [(p["card_id"], p["filled"]) for p in plans] == [(2, 0), (1, 4)]


def test_no_plan_or_fills_for_abandoned_or_reviewed_thesis(lab):
    client, a, _ = lab
    card(client, a, version=1, decision="abandon")
    assert client.post(PAPER + MU, headers=a, json=PLAN | {"card_id": 2}).status_code == 409
    card(client, a, version=2)
    assert client.post(PAPER + MU, headers=a, json=PLAN).is_success
    for i, card_id in enumerate([1, 3]):
        body = {
            "action": "review",
            "card_id": card_id,
            "result": "unclear",
            "note": "已复盘",
            "expected_version": 3 + i,
            "request_id": f"review-{card_id}",
        }
        client.post(BOOK + MU, headers=a, json=body).raise_for_status()
    command = PLAN | {"request_id": "another", "card_id": 3, "expected_version": 1}
    assert client.post(PAPER + MU, headers=a, json=command).status_code == 409
    assert client.post(PAPER + MU, headers=a, json=FILL).status_code == 409
    close = CANCEL | {"expected_version": 1, "quantity": 10}
    assert client.post(PAPER + MU, headers=a, json=close).json()["plans"][0]["remaining"] == 0


def test_strict_inputs_and_no_overwrite(lab):
    client, a, _ = lab
    client.post(PAPER + MU, headers=a, json=PLAN).raise_for_status()
    for change in (
        [
            {"price": value}
            for value in [
                0,
                1.5,
                "0",
                "0.000000",
                "-5",
                "0.1234567",
                "1e4",
                "1000000000",
                "NaN",
                "Infinity",
            ]
        ]
        + [{"quantity": q} for q in [0, -1, 1.5, True, "1", 1_000_001]]
        + [
            {"owner": "demo-b"},
            {"ref": " "},
            {"ref": "x" * 97},
            {"card_id": False},
            {"side": "sell"},
        ]
    ):
        assert client.post(PAPER + MU, headers=a, json=FILL | change).status_code == 422
    assert (
        client.post(PAPER + MU, headers=a, json=FILL | {"expected_version": 0}).status_code == 409
    )
    repeated = PLAN | {"request_id": "replan", "expected_version": 1}
    assert client.post(PAPER + MU, headers=a, json=repeated).status_code == 409
    assert client.get(PAPER + MU, headers=a).json()["version"] == 1


def test_atomic_concurrent_fill_deduplication(lab):
    client, a, _ = lab
    client.post(PAPER + MU, headers=a, json=PLAN).raise_for_status()

    def post(i):
        return client.post(PAPER + MU, headers=a, json=FILL | {"request_id": f"attempt-{i}"})

    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(post, range(4)))
    assert all(r.is_success and r.json()["version"] == 2 for r in replies)
    assert sum(r.json()["duplicate"] for r in replies) == 3
    assert client.get(PAPER + MU, headers=a).json()["plans"][0]["filled"] == 4
