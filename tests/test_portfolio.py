"""Isolated personal inventory and inbox regressions, with no provider or trading account."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.desk_demo import create_demo_app

API = "/api/v2/research"
ENDPOINT = API + "/portfolio"
EMPTY = {"version": 0, "positions": [], "inbox": []}
POSITION = {
    "action": "position",
    "request_id": "hk-1",
    "expected_version": 0,
    "label": "同一家公司",
    "instrument": "hkex:100",
    "lot": "底仓",
    "quantity": "25.000",
    "currency": "hkd",
    "as_of": "2024-12-13T17:00:00+08:00",
}
CAPTURE = {
    "action": "capture",
    "request_id": "source-1",
    "expected_version": 0,
    "title": "行业研究",
    "locator": "原件一",
    "text": "\n原件摘录\n 第一行  100\n",
}
LINK = {
    "action": "link",
    "request_id": "add-links",
    "expected_version": 1,
    "id": 1,
    "instruments": ["hkex:100", "OKX:XMINIMAXUSDT"],
    "task_ids": ["mu-next"],
}


def login(client, key, actor):
    token = client.post(
        API + "/demo/session", json={"actor": actor, "key": key}
    ).json()["token"]
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def lab(tmp_path):
    app, key = create_demo_app(tmp_path / "training", lab=True)
    with TestClient(app) as client:
        yield client, login(client, key, "a"), login(client, key, "b")


def get(client, auth):
    response = client.get(ENDPOINT, headers=auth)
    response.raise_for_status()
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def send(client, auth, body, expected=200):
    response = client.post(ENDPOINT, headers=auth, json=body)
    assert response.status_code == expected, response.text
    if expected == 200:
        assert "no-store" in response.headers["cache-control"]
    return response.json()


def test_only_in_lab_and_authentication_required(tmp_path, lab):
    app, key = create_demo_app(tmp_path / "normal")
    with TestClient(app) as normal:
        assert normal.get(ENDPOINT, headers=login(normal, key, "a")).status_code == 404
        with app.state.research_store._access() as db:
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'portfolio_%'"
            ).fetchall()
    client, a, _ = lab
    assert client.get(ENDPOINT, headers={"X-Principal-Id": "demo-a"}).status_code == 401
    assert client.post(ENDPOINT, json=POSITION).status_code == 401
    assert client.get(ENDPOINT + "?owner=demo-b", headers=a).status_code == 422
    send(client, a, POSITION | {"owner": "demo-b"}, 422)
    assert get(client, a) == EMPTY


def test_disambiguate_exact_tools_lots_and_coexisting_owners(lab):
    client, a, b = lab
    first = send(client, a, POSITION)
    assert not first["duplicate"]
    (p,) = first["positions"]
    assert (
        p["instrument"] == "HKEX:100"
        and p["currency"] == "HKD"
        and p["quantity"] == "25"
    )
    assert p["as_of"] == "2024-12-13T09:00:00+00:00"
    assert send(
        client,
        a,
        POSITION
        | {
            "expected_version": 1,
            "request_id": "repeat",
            "as_of": "2024-12-13T09:00:00Z",
            "quantity": "25",
        },
    ) == first | {"duplicate": True}
    send(
        client,
        a,
        POSITION
        | {
            "instrument": "OKX:XMINIMAXUSDT",
            "request_id": "other",
            "expected_version": 1,
            "currency": "usdt",
            "quantity": "0.000000000001",
        },
    )
    send(
        client,
        a,
        POSITION
        | {"lot": "增量", "request_id": "lot", "expected_version": 2, "quantity": "50"},
    )
    close = POSITION | {
        "as_of": "2024-12-14T00:00:00Z",
        "expected_version": 3,
        "request_id": "exit",
        "quantity": "0",
    }
    final = send(client, a, close)
    assert {
        (p["instrument"], p["lot"], p["currency"], p["quantity"])
        for p in final["positions"]
    } == {
        ("HKEX:100", "底仓", "HKD", "0"),
        ("HKEX:100", "增量", "HKD", "50"),
        ("OKX:XMINIMAXUSDT", "底仓", "USDT", "0.000000000001"),
    }
    assert send(client, a, POSITION) == first
    assert get(client, b) == EMPTY
    second = send(client, b, POSITION | {"quantity": "201"})
    assert second["positions"][0]["quantity"] == "201"
    assert get(client, a)["positions"] == final["positions"]


def test_snapshot_conflicts_rejected_without_changing_state(lab):
    client, a, _ = lab
    send(client, a, POSITION)
    initial = get(client, a)
    for changes in [
        {"quantity": "1"},
        {"as_of": "2024-12-13T08:00:00Z"},
        {"as_of": "2024-12-14T09:00:00Z", "currency": "USD"},
        {"as_of": (datetime.now(UTC) + timedelta(days=2)).isoformat()},
        {"as_of": "2024-12-14T09:00:00Z", "expected_version": 0},
    ]:
        send(
            client,
            a,
            POSITION | {"request_id": "new", "expected_version": 1} | changes,
            409,
        )
    send(client, a, POSITION | {"quantity": "45"}, 409)
    for bad in [
        {"as_of": "2024-12-13T18:00:00"},
        {"as_of": "0001-01-01T00:00:00+14:00"},
        {"as_of": 17281234},
        {"as_of": "2025-06-01T15:00:00.1234567Z"},
        {"instrument": "HKEX:100,OKX"},
        {"currency": "HKD USD"},
        {"lot": "  "},
        {"owner": "b"},
        {"expected_version": False},
        {"action": "trade"},
        *[
            {"quantity": item}
            for item in ["-1", "1.00000000000001", "1e99", "NaN", "", True, 19]
        ],
    ]:
        send(client, a, POSITION | bad, 422)
    assert get(client, a) == initial


def test_unassigned_capture_link_exact_edition_and_replay(tmp_path):
    root = tmp_path / "lab"
    app, key = create_demo_app(root, lab=True)
    with TestClient(app) as client:
        a, b = login(client, key, "a"), login(client, key, "b")
        paths = [API + "/alerts", API + "/notebook/mu-next", API + "/desk/mu-next"]
        before = [client.get(p, headers=a).json() for p in paths]
        first = send(client, a, CAPTURE)
        (entry,) = first["inbox"]
        assert entry["is_latest"] and entry["revision"] == 1
        assert entry["task_ids"] == entry["instruments"] == []
        assert entry["text"] == CAPTURE["text"]
        duplicate = CAPTURE | {
            "request_id": "copy",
            "expected_version": 1,
            "title": "转载",
            "locator": "https://example.invalid/never-fetch",
            "text": "原件摘录 第一行 100",
        }
        assert send(client, a, duplicate) == first | {"duplicate": True}
        assert get(client, b) == EMPTY
        send(client, b, LINK | {"expected_version": 0}, 404)
        linked = send(client, a, LINK)
        (target,) = linked["inbox"]
        assert target["id"] == entry["id"] and target["task_ids"] == ["mu-next"]
        assert target["instruments"] == ["HKEX:100", "OKX:XMINIMAXUSDT"]
        assert target["linked_at"] >= target["at"]
        assert send(
            client, a, LINK | {"request_id": "repeat", "expected_version": 2}
        ) == linked | {"duplicate": True}
        update = CAPTURE | {
            "request_id": "correct",
            "text": "更正",
            "expected_version": 2,
            "instruments": ["BTC/USD:spot", "btc/usd:SPOT"],
            "replaces_id": entry["id"],
        }
        after = send(client, a, update)
        latest, older = after["inbox"]
        assert older == target | {"is_latest": False}
        assert latest["id"] == 3 and latest["revision"] == 2 and latest["is_latest"]
        assert latest["instruments"] == ["BTC/USD:spot"] and latest["task_ids"] == []
        assert [client.get(p, headers=a).json() for p in paths] == before
        snapshot = send(client, a, POSITION | {"expected_version": 3})
    reopened, key = create_demo_app(root, lab=True)
    with TestClient(reopened) as client:
        a = login(client, key, "a")
        assert get(client, a)["positions"] == snapshot["positions"]
        assert get(client, a)["inbox"] == after["inbox"]
        assert send(client, a, CAPTURE) == first
        assert send(client, a, duplicate) == first | {"duplicate": True}
        assert send(client, a, LINK) == linked
        assert send(client, a, update) == after


def test_task_links_are_authorized_and_atomic(lab):
    client, a, b = lab
    client.post(
        API + "/commands",
        headers=b,
        json={
            "action": "create",
            "request_id": "secret",
            "task_id": "private-b",
            "spec": {
                "kind": "manual",
                "instrument": "NASDAQ:XYZ",
                "question": "为何变化",
                "judgment": "待核对",
            },
        },
    ).raise_for_status()
    send(client, a, CAPTURE | {"task_ids": ["private-b"]}, 404)
    assert get(client, a) == EMPTY
    send(client, a, CAPTURE)
    send(client, a, LINK | {"task_ids": ["mu-next", "private-b"]}, 404)
    send(client, a, LINK | {"task_ids": [], "instruments": []}, 422)
    send(client, a, LINK | {"id": 33}, 404)
    send(client, a, LINK | {"id": True}, 422)
    send(
        client,
        a,
        CAPTURE | {"expected_version": 1, "request_id": "wrong", "replaces_id": 22},
        409,
    )
    first = get(client, a)
    assert first["version"] == 1 and first["inbox"][0]["instruments"] == []
    second = send(client, a, LINK)
    third = send(
        client,
        a,
        LINK
        | {"expected_version": 2, "request_id": "add-task", "task_ids": ["mu-core"]},
    )
    assert third["inbox"][0]["task_ids"] == ["mu-core", "mu-next"]
    assert third["inbox"][0]["instruments"] == second["inbox"][0]["instruments"]


def test_one_version_for_concurrent_retries(lab):
    client, a, _ = lab
    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = list(pool.map(lambda _: send(client, a, CAPTURE), range(3)))
    assert replies[0] == replies[1] == replies[2]
    assert len(get(client, a)["inbox"]) == 1
    send(client, a, LINK | {"expected_version": 0}, 409)
    send(
        client,
        a,
        CAPTURE | {"request_id": "bad", "text": "  ", "expected_version": 1},
        422,
    )
    send(
        client,
        a,
        CAPTURE | {"request_id": "bad", "text": "a" * 20001, "expected_version": 1},
        422,
    )
    send(
        client,
        a,
        CAPTURE
        | {"request_id": "bad", "instruments": ["not valid"], "expected_version": 1},
        422,
    )
    assert get(client, a)["version"] == 1
