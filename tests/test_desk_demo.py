"""Standalone desk fixtures and identity exchange. All stores live under pytest's temporary directory."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cagent_os.auth.jwt_utils import decode_access_token
from cagent_os.interfaces.http.routes_research import mount_research
from cagent_os.research.desk_demo import WORKSPACE, create_demo_app
from cagent_os.research.desk_store import DeskStore
from cagent_os.research.store import ResearchStore

API = "/api/v2/research"


def login(client, key, actor):
    response = client.post(API + "/demo/session", json={"key": key, "actor": actor})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    token = response.json()["token"]
    assert decode_access_token(token)["sub"] == f"demo-{actor}"
    return {"Authorization": f"Bearer {token}"}


def test_demo_switches_only_fixture_actors_and_preserves_the_gap(tmp_path):
    app, key = create_demo_app(tmp_path / "demo")
    with TestClient(app) as client:
        assert client.get(API + "/tasks").status_code == 401
        assert (
            client.post(API + "/demo/session", json={"key": "wrong", "actor": "a"}).status_code == 403
        )
        assert (
            client.post(API + "/demo/session", json={"key": key, "actor": "real-user"}).status_code
            == 422
        )
        assert (
            client.post(
                API + "/demo/session", json={"key": key, "actor": "a", "role": "admin"}
            ).status_code
            == 422
        )
        for actor, expect in (("a", "quiet"), ("b", "review")):
            auth = login(client, key, actor)
            tasks = {t["task_id"]: t for t in client.get(API + "/tasks", headers=auth).json()}
            assert set(tasks) == {"btc-core", "mu-core", "mu-add", "mu-next"}
            assert tasks["mu-core"]["route"] == expect
            assert tasks["mu-add"]["route"] == tasks["btc-core"]["route"] == "gap"
            assert tasks["mu-next"]["route"] == "review"
            assert tasks["mu-next"]["spec"]["period"] != tasks["mu-core"]["spec"]["period"]
            alerts = client.get(API + "/alerts", headers=auth).json()
            btc = next(item for item in alerts if item["task_id"] == "btc-core")
            assert btc["outcome"]["value"] == "101" and btc["outcome"]["current"]["value"] == "97"


def test_persistent_demo_reopen_does_not_seed_again(tmp_path):
    started = datetime.now(UTC)
    root = tmp_path / "training"
    app, key = create_demo_app(root)
    with TestClient(app) as client:
        a = login(client, key, "a")
        assert not client.get(API + "/tasks/saved", headers=a).is_success
        example = client.get(API + "/tasks/mu-core", headers=a).json()
        result = client.post(
            API + "/commands",
            headers=a,
            json={
                "action": "create",
                "request_id": "demo-user-create",
                "task_id": "saved",
                "spec": example["spec"],
            },
        )
        assert result.is_success
    reopened, new_key = create_demo_app(root)
    assert key != new_key
    with TestClient(reopened) as client:
        assert client.post(API + "/demo/session", json={"key": key, "actor": "a"}).status_code == 403
        a = login(client, new_key, "a")
        assert client.get(API + "/tasks/saved", headers=a).is_success
        assert client.get(API + "/tasks/saved", headers=login(client, new_key, "b")).status_code == 404
    with ResearchStore.open(root / "workspace", WORKSPACE) as store:
        profile = DeskStore(store).state("demo-a")
        assert {w["instrument"] for w in profile["watchlist"]} == {
            "NASDAQ:MU",
            "NASDAQ:NVDA",
            "NASDAQ:CRWV",
            "BTC/USD:spot",
        }
        assert profile["lots"] == {
            "btc-core": "底仓",
            "mu-core": "底仓",
            "mu-add": "增量仓",
            "mu-next": "下一财季",
        }
        seeded = datetime.fromisoformat(profile["checkpoint"]) + timedelta(days=2)
        assert started <= seeded <= datetime.now(UTC)


def test_refuses_other_workspace_and_its_symlink(tmp_path):
    original = tmp_path / "ordinary"
    with ResearchStore.create(original, "other"):
        pass
    marker = original / "research.db"
    before = marker.stat()
    with pytest.raises(ValueError, match="专用演练标识"):
        create_demo_app(original)
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接"):
        create_demo_app(alias)
    assert marker.stat().st_size == before.st_size
    assert marker.stat().st_mtime_ns == before.st_mtime_ns


def test_demo_cleanup_and_normal_router_separation(tmp_path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "synthetic-unit-test-setting")
    with pytest.raises(ValueError, match="签名密钥"):
        create_demo_app(tmp_path / "unopened")
    monkeypatch.delenv("JWT_SECRET_KEY")
    app, _ = create_demo_app()
    with TestClient(app):
        workspace = app.state.research_store.root
        assert workspace.is_dir()
    assert not workspace.exists()
    with ResearchStore.create(tmp_path / "normal", "normal") as store:
        ordinary = FastAPI()
        mount_research(ordinary, store)
        with TestClient(ordinary) as client:
            assert client.post(API + "/demo/session", json={"key": "", "actor": "a"}).status_code == 404
