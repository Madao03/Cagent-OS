"""Service-worker boundary exercises. No real network, model or user state."""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.active_brief import PILOT
from cagent_os.research.brief_demo import create_brief_app
from cagent_os.research.brief_worker import model_mailbox

ROOT = "/api/v2/research"
STAMP = datetime.fromisoformat(PILOT["confirmed_at"]) + timedelta(hours=25)


def login(c, key, who="a"):
    token = c.post(ROOT + "/demo/session", json={"actor": who, "key": key}).json()[
        "token"
    ]
    return {"Authorization": "Bearer " + token}


def get(c, auth):
    resp = c.get(ROOT + "/daily", headers=auth)
    resp.raise_for_status()
    return resp.json()


def release(symbol="NASDAQ:MU"):
    return {
        "source": "SEC EDGAR",
        "symbol": symbol,
        "title": "Synthetic revenue announcement",
        "event_id": "sec:test-01",
        "locator": "Offline · revenue",
        "url": "https://www.sec.gov/Archives/edgar/data/999/000000099926000022/synthetic.htm",
        "raw_sha256": "a" * 64,
        "occurred_at": STAMP.date().isoformat(),
        "published_at": STAMP.isoformat(),
        "received_at": (STAMP + timedelta(minutes=2)).isoformat(),
        "text": "Fiscal Q1 2027 Highlights\nRevenue of $22 million versus $20 million for the prior quarter.",
    }


def await_worker(app, symbol):
    for _ in range(250):
        items = app.state.brief.read("demo-a", datetime.now(UTC))["feeds"]
        if any(
            s["symbol"] == symbol and s["status"] in {"updated", "quiet", "failed"}
            for s in items
        ):
            return
        time.sleep(0.01)
    raise AssertionError("worker did not settle")


def test_operator_receipt_race_and_reopen(tmp_path):
    root = tmp_path / "demo"

    def collect(symbol, cursor):
        return {
            "events": [] if cursor else [release()],
            "cursor": "v1",
            "has_more": False,
        }

    app, key = create_brief_app(root, collector=collect)
    with TestClient(app) as client:
        await_worker(app, "NASDAQ:MU")
        model_mailbox(app.state.brief)
        (job,) = (root / "model-jobs").glob("*.request.json")
        payload = json.loads(job.read_text())
        assert payload["plan"] == PILOT
        assert not any(
            t in job.read_text()
            for t in ("demo-a", "quantity", "观察仓", "demo-b", "交易账户")
        )
        reply = job.with_name(job.name.replace(".request.", ".response."))
        answer = {
            "binding": payload["binding"],
            "model": "Codex SA",
            "effect": "counter",
            "reason": "测试结果与假设不一致。",
            "next_step": "核对同口径披露。",
            "quote": payload["source"]["quote"],
        }
        auth = login(client, key)
        pre = get(client, auth)
        for text in (
            "{",
            json.dumps(answer | {"quote": "凭空修改"}),
            json.dumps(answer | {"binding": "0" * 64}),
        ):
            reply.write_text(text)
            model_mailbox(app.state.brief)
            assert (
                get(client, auth)["day"]["brief"]["items"][0]["ai"]["status"]
                == "pending"
            )
        reply.write_text(json.dumps(answer))
        model_mailbox(app.state.brief)
        snap = get(client, auth)
        assert snap["snapshot"] != pre["snapshot"]
        assert snap["day"]["brief"]["items"][0]["ai"]["status"] == "draft"
        assert snap["day"]["coverage"][0]["status"] == "checked"
        assert snap["day"]["positions"][0]["coverage"] == "checked"
        assert (
            client.post(
                ROOT + "/desk/actions",
                headers=auth,
                json={
                    "action": "checkpoint",
                    "request_id": "outdated",
                    "snapshot": pre["snapshot"],
                },
            ).status_code
            == 409
        )
        peer = get(client, login(client, key, "b"))
        assert answer["reason"] not in json.dumps(peer, ensure_ascii=False)
    app, key = create_brief_app(root, collector=collect)
    with TestClient(app) as client:
        await_worker(app, "NASDAQ:MU")
        fresh = get(client, login(client, key))["day"]["brief"]
        assert len(fresh["documents"]) == len(fresh["items"]) == 1
        assert fresh["feeds"][0]["status"] == "quiet"
        assert fresh["items"][0]["ai"]["reason"] == answer["reason"]


def test_scope_change_missing_baseline_and_timeout(tmp_path):
    root = tmp_path / "test"
    symbol = "NASDAQ:SECOND"

    def collect(sym, _):
        return {"events": [release(sym)], "cursor": "first", "has_more": False}

    app, key = create_brief_app(root, symbols=(symbol,), collector=collect, seed=False)
    with TestClient(app) as client:
        await_worker(app, symbol)
        auth = login(client, key)
        data = get(client, auth)["day"]["brief"]
        assert len(data["documents"]) == 1 and not data["items"]
        cmd = {
            "action": "create",
            "request_id": "create",
            "task_id": "second",
            "spec": {
                "kind": "manual",
                "instrument": symbol,
                "lot": "单独观察",
                "question": "收入？",
                "judgment": "看到后才补的预测",
            },
        }
        client.post(ROOT + "/commands", json=cmd, headers=auth).raise_for_status()
        bind = {
            "task_id": "second",
            "symbol": symbol,
            "topic": "revenue",
            "threshold": "30",
        }
        client.post(ROOT + "/brief/monitor", json=bind, headers=auth).raise_for_status()
        result = get(client, auth)["day"]["brief"]
        assert result["items"][0]["rule"]["code"] == "missing_baseline"
        assert result["items"][0]["status"] == "gap"
        assert not (root / "model-jobs").exists() or not list(
            (root / "model-jobs").iterdir()
        )

    def fail(sym, cursor):
        raise TimeoutError

    app, key = create_brief_app(
        root, symbols=("NASDAQ:MU",), collector=fail, seed=False
    )
    with TestClient(app) as client:
        await_worker(app, "NASDAQ:MU")
        data = get(client, login(client, key))["day"]["brief"]
        assert not data["plans"][0]["subscribed"]
        assert {f["status"] for f in data["feeds"]} == {"disabled", "failed"}


def test_existing_directory_never_used(tmp_path):
    root = tmp_path / "existing"
    root.mkdir()
    with pytest.raises(ValueError):
        create_brief_app(root)
    assert not list(root.iterdir())
