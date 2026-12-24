"""Run the actual Goal 01 routes and SQLite stores over offline synthetic sessions."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from cagent_os.research import g1_market
from cagent_os.research.active_brief import PILOT_TASK
from cagent_os.research.g1_demo import create_goal_app

API = "/api/v2/research"
PLAN = API + "/g1/plan"
SYMBOL = "NASDAQ:MU"
START = datetime(2024, 9, 27, 12, tzinfo=UTC)  # Before the Friday open
MONDAY = datetime(2024, 9, 30, 21, tzinfo=UTC)
CREATE = {
    "action": "create",
    "request_id": "start",
    "expected_version": 0,
    "instrument": SYMBOL,
    "task_id": "shared-name",
    "relation": "close_above",
    "period": "1d",
    "threshold": "100",
    "expires_at": "2024-11-01T00:00:00Z",
    "thesis": "预期改善",
    "invalidation": "验证未通过",
    "next_question": "订单交付如何？",
}


@contextmanager
def lab(root, clock, *, seed=False):
    app, key = create_goal_app(root, offline=True, seed=seed, clock=clock)
    with TestClient(app) as client:

        def login(actor):
            reply = client.post(API + "/demo/session", json={"actor": actor, "key": key})
            reply.raise_for_status()
            return {"Authorization": "Bearer " + reply.json()["token"]}

        yield client, login("a"), login("b")


def state(client, auth):
    reply = client.get(API + "/daily", headers=auth)
    reply.raise_for_status()
    assert "no-store" in reply.headers["cache-control"]
    return reply.json()


def plans(client, auth):
    return state(client, auth)["g1"]["plan"]


def submit(client, auth, body, expected=200):
    reply = client.post(PLAN, headers=auth, json=body)
    assert reply.status_code == expected, reply.text
    if expected == 200:
        assert "no-store" in reply.headers["cache-control"]
    return reply.json()


def task(client, auth):
    client.post(
        API + "/commands",
        headers=auth,
        json={
            "action": "create",
            "request_id": "create",
            "task_id": CREATE["task_id"],
            "spec": {
                "kind": "manual",
                "instrument": SYMBOL,
                "question": "订单交付如何？",
                "judgment": "待核对",
            },
        },
    ).raise_for_status()


def publish(monkeypatch, client, now, prices):
    # The public reader is replaced before invoking refresh. Everything after
    # the boundary (validation, receipt, revision, worker evaluation) is real.
    rows = [[day, price, price + 1, price - 1, price, 10] for day, price in prices.items()]
    monkeypatch.setattr(g1_market, "_fetch", lambda *_: rows)
    monkeypatch.setattr(g1_market, "_now", lambda: now)
    desk = client.app.state.g1
    desk.market.refresh(SYMBOL, now)
    desk.evaluate()


def test_plan_route_requires_owner_scope_and_supported_instrument(tmp_path):
    with lab(tmp_path / "goal", lambda: START) as (client, a, b):
        task(client, b)
        submit(client, {"X-Principal-Id": "demo-b"}, CREATE, 401)
        submit(client, a, CREATE, 404)
        submit(client, b, CREATE | {"owner": "demo-a"}, 422)
        assert client.post(PLAN + "?owner=demo-b", headers=a, json=CREATE).status_code == 422
        submit(client, b, CREATE | {"instrument": "NASDAQ:AMD"}, 409)
        submit(client, b, CREATE | {"instrument": "OKX:BTC-USDT-SWAP"}, 422)
        submit(client, b, CREATE | {"threshold": 100}, 422)
        submit(client, b, CREATE | {"create_topic": "false"}, 422)
        submit(client, b, CREATE | {"expires_at": "2024-10-01"}, 422)
        submit(client, b, CREATE | {"action": "trade"}, 422)
        assert plans(client, b)["version"] == 0
        original = submit(client, b, CREATE)
        assert submit(client, b, CREATE | {"create_topic": False}) == original
        assert original["version"] == 1
        assert plans(client, a) == {"version": 0, "plans": [], "triggers": []}
        submit(
            client,
            a,
            {
                "request_id": "stop",
                "action": "cancel",
                "expected_version": 0,
                "plan_id": 1,
            },
            404,
        )
        assert plans(client, b) == original
        for path in ("/desk?independent=true", "/desk/shared-name?independent=true"):
            reply = client.get(API + path, headers=b)
            reply.raise_for_status()
            assert "g1" not in reply.json() and CREATE["thesis"] not in reply.text


def test_create_topic_and_plan_are_one_versioned_operation(tmp_path):
    root = tmp_path / "goal"
    with lab(root, lambda: START) as (client, a, b):
        task(client, a)
        submit(client, a, CREATE)
        cmd = CREATE | {
            "create_topic": True,
            "task_id": "new-topic",
            "request_id": "together",
            "next_question": "提问" * 100,
            "thesis": "假设" * 300,
        }
        submit(client, a, cmd, 409)  # Another window has already committed v1.
        assert client.get(API + "/tasks/new-topic", headers=a).status_code == 404
        cmd["expected_version"] = 1
        submit(client, a, cmd | {"lot_id": 999}, 404)
        submit(client, a, cmd | {"task_id": CREATE["task_id"]}, 409)
        assert client.get(API + "/tasks/new-topic", headers=a).status_code == 404
        holding = client.post(
            API + "/portfolio",
            headers=a,
            json={
                "action": "position",
                "request_id": "hold",
                "expected_version": 0,
                "instrument": SYMBOL,
                "lot": "第二批",
                "label": "测试",
                "quantity": "7",
                "currency": "USD",
                "as_of": START.isoformat(),
            },
        )
        holding.raise_for_status()
        cmd["lot_id"] = holding.json()["positions"][0]["lot_id"]
        saved = submit(client, a, cmd)
        linked = saved["plans"][0]
        assert linked["next_question"] == cmd["next_question"] and linked["thesis"] == cmd["thesis"]
        assert linked["lot"] == "第二批" and linked["task_id"] == "new-topic"
        assert client.get(API + "/tasks/new-topic", headers=b).status_code == 404
        submit(client, a, cmd | {"create_topic": False}, 409)
        submit(client, a, cmd | {"thesis": "更改"}, 409)
        # The same task id in another scope is a separate, unbound observation.
        other = submit(client, b, cmd | {"expected_version": 0, "lot_id": None})
        assert other["plans"][0]["lot"] is None

    with lab(root, lambda: START) as (client, a, _):
        assert submit(client, a, cmd) == saved
        expected = {
            "kind": "manual",
            "instrument": SYMBOL,
            "lot": "第二批",
            "question": cmd["next_question"][:160],
            "judgment": cmd["thesis"][:500],
        }
        reply = client.post(
            API + "/commands",
            headers=a,
            json={
                "action": "create",
                "request_id": cmd["request_id"],
                "task_id": cmd["task_id"],
                "spec": expected,
            },
        )
        reply.raise_for_status()
        events = client.get(API + "/tasks/new-topic/events", headers=a).json()
        assert [event["kind"] for event in events] == ["created"]
        assert plans(client, a)["version"] == 2


def test_worker_catchup_and_correction_keep_one_private_history(tmp_path, monkeypatch):
    root, now = tmp_path / "goal", START
    prices = {"2024-09-26": 130, "2024-09-27": 110, "2024-09-30": 95}
    cmd = CREATE | {"dimensions": {"timing": "甲的个人观察期"}}
    with lab(root, lambda: now) as (client, a, b):
        for auth in (a, b):
            task(client, auth)
        created = submit(client, a, cmd)
        assert created["plans"][0]["state"] == "pending"
        submit(client, b, CREATE | {"threshold": "120"})
        now = MONDAY
        publish(monkeypatch, client, now, prices)
        day = plans(client, a)
        (hit,) = day["triggers"]
        assert hit["value"] == 110 and hit["still_met"] is False
        assert hit["ends_at"].startswith("2024-09-27")
        assert hit["action"] is None and hit["task_id"] == CREATE["task_id"]
        assert plans(client, b)["triggers"] == []
        wait = {
            "action": "wait",
            "trigger_id": hit["trigger_id"],
            "request_id": "wait",
            "note": "甲的个人意见",
            "expected_version": 1,
        }
        submit(client, b, wait, 404)
        submit(client, a, wait, 409)
        wait["expected_version"] = day["version"]
        receipt = submit(client, a, wait)
        submit(client, a, wait | {"note": "篡改"}, 409)
        assert "甲的个人" not in str(state(client, b))
        now += timedelta(minutes=10)
        prices["2024-09-27"] = 90
        publish(monkeypatch, client, now, prices)
        (old,) = plans(client, a)["triggers"]
        assert old["corrected"] and old["action"] == "wait" and old["note"] == wait["note"]
        assert old["revision"] == 1 and old["value"] == 110
        assert old["correction"]["revision"] == 2 and old["correction"]["value"] == 90
        now = MONDAY + timedelta(days=1)
        prices["2024-10-01"] = 111
        publish(monkeypatch, client, now, prices)
        result = plans(client, a)
        current, history = result["triggers"]
        assert current["value"] == 111 and not current["corrected"]
        assert current["action"] is None and history["corrected"]
        assert history["trigger_id"] == hit["trigger_id"] != current["trigger_id"]
        assert "甲的个人" not in str(state(client, b))
    with lab(root, lambda: now) as (client, a, b):
        client.app.state.g1.evaluate()
        assert plans(client, a) == result
        assert submit(client, a, cmd) == created
        assert submit(client, a, wait) == receipt
        dismissed = submit(
            client,
            a,
            {
                "action": "dismiss",
                "request_id": "end",
                "expected_version": result["version"],
                "trigger_id": current["trigger_id"],
            },
        )
        client.app.state.g1.evaluate()
        assert plans(client, a) == dismissed
        assert plans(client, b)["triggers"] == []
        bars = client.get(API + f"/g1/bars/{SYMBOL}/1d", headers=b)
        bars.raise_for_status()
        assert "甲的个人" not in bars.text and bars.json()["bars"][1]["revision"] == 2


def test_missing_sessions_wait_for_backfill_then_replay_once(tmp_path, monkeypatch):
    now = START
    with lab(tmp_path / "goal", lambda: now) as (client, a, _):
        task(client, a)
        submit(client, a, CREATE)
        now = MONDAY
        publish(monkeypatch, client, now, {"2024-09-26": 105, "2024-09-30": 106})
        partial = plans(client, a)
        assert partial["plans"][0]["state"] == "gap" and not partial["triggers"]
        now += timedelta(minutes=5)
        publish(monkeypatch, client, now, {"2024-09-27": 105, "2024-09-30": 106})
        # A partial backfill dropped a previously known day. The market
        # archive withholds this price basis until a complete poll arrives.
        assert plans(client, a)["plans"][0]["state"] == "stale"
        now += timedelta(minutes=5)
        publish(
            monkeypatch,
            client,
            now,
            {
                "2024-09-26": 105,
                "2024-09-27": 105,
                "2024-09-30": 106,
            },
        )
        visible = plans(client, a)
        (hit,) = visible["triggers"]
        assert hit["ends_at"].startswith("2024-09-27")
        assert hit["source"] == g1_market.metadata(SYMBOL)["source"]
        client.app.state.g1.evaluate()
        assert plans(client, a) == visible
        now += timedelta(days=1)
        stale = plans(client, a)
        assert stale["plans"][0]["state"] == "stale"
        assert stale["triggers"][0]["still_met"] is None
        assert stale["version"] == visible["version"]


def test_frozen_holding_cannot_follow_same_label_after_reopening(tmp_path):
    with lab(tmp_path / "goal", lambda: datetime.now(UTC), seed=True) as (client, a, b):
        before = state(client, a)
        other = plans(client, b)
        bound = next(p for p in before["g1"]["plan"]["plans"] if p["task_id"] == PILOT_TASK)
        cmd = CREATE | {
            "task_id": PILOT_TASK,
            "expected_version": before["g1"]["plan"]["version"],
            "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
        }
        initial = submit(client, a, cmd)
        assert initial["plans"][0]["lot_id"] == bound["lot_id"]
        positions = before["portfolio"]
        for qty in ("0", "4"):
            positions = client.post(
                API + "/portfolio",
                headers=a,
                json={
                    "action": "position",
                    "request_id": "qty-" + qty,
                    "expected_version": positions["version"],
                    "instrument": SYMBOL,
                    "lot": bound["lot"],
                    "quantity": qty,
                    "currency": "USD",
                    "label": "修改后的显示名称",
                    "as_of": datetime.now(UTC).isoformat(),
                },
            ).json()
        reopened = next(p for p in positions["positions"] if p["instrument"] == SYMBOL)
        assert reopened["lot_id"] != bound["lot_id"]
        after = plans(client, a)
        assert all(p["state"] == "lot_closed" for p in after["plans"] if p["task_id"] == PILOT_TASK)
        fresh = cmd | {"expected_version": after["version"], "request_id": "new"}
        submit(client, a, fresh | {"lot_id": reopened["lot_id"]}, 409)
        submit(client, a, fresh, 404)
        assert plans(client, b) == other


def test_quote_revision_precedes_worker_and_blocks_a_stale_decision(tmp_path, monkeypatch):
    now = START
    with lab(tmp_path / "goal", lambda: now) as (client, a, _):
        submit(client, a, CREATE | {"create_topic": True})
        now = MONDAY
        publish(monkeypatch, client, now, {"2024-09-27": 110, "2024-09-30": 95})
        before = plans(client, a)
        (alert,) = before["triggers"]
        now += timedelta(minutes=1)
        rows = [
            ["2024-09-27", 85, 86, 84, 85, 10],
            ["2024-09-30", 95, 96, 94, 95, 10],
        ]
        monkeypatch.setattr(g1_market, "_fetch", lambda *_: rows)
        monkeypatch.setattr(g1_market, "_now", lambda: now)
        desk = client.app.state.g1
        assert desk.market.refresh(SYMBOL, now) == 1
        # The other symbols are still updating. No new evaluation has run.
        between = plans(client, a)
        (preview,) = between["triggers"]
        assert between["version"] == before["version"]
        assert preview["corrected"] and preview["correction"]["pending"]
        assert preview["value"] == 110 and preview["correction"]["value"] == 85
        response = {
            "request_id": "ack",
            "action": "ack",
            "expected_version": before["version"],
            "trigger_id": alert["trigger_id"],
        }
        submit(client, a, response, 409)
        another = CREATE | {
            "request_id": "second",
            "expected_version": between["version"],
            "threshold": "125",
        }
        saved = submit(client, a, another)
        desk.evaluate()
        after = plans(client, a)
        assert after["version"] == saved["version"] + 1
        (original,) = after["triggers"]
        assert original["action"] is None and original["corrected"]
        assert original["correction"]["revision"] == 2 and "pending" not in original["correction"]
        assert submit(client, a, another) == saved
        submit(client, a, response | {"expected_version": after["version"]}, 409)


def test_closed_lot_or_cancelled_task_cannot_receive_old_form_decision(tmp_path, monkeypatch):
    now = START
    with lab(tmp_path / "goal", lambda: now) as (client, a, b):
        pos = {
            "action": "position",
            "request_id": "hold",
            "expected_version": 0,
            "instrument": SYMBOL,
            "lot": "底仓",
            "label": "测试",
            "quantity": "8",
            "currency": "USD",
            "as_of": now.isoformat(),
        }
        client.post(API + "/portfolio", headers=a, json=pos).raise_for_status()
        submit(client, a, CREATE | {"create_topic": True, "lot_id": 1})
        submit(client, b, CREATE | {"create_topic": True})
        now = MONDAY
        publish(monkeypatch, client, now, {"2024-09-27": 110, "2024-09-30": 95})
        response = {
            "action": "dismiss",
            "request_id": "dismiss",
            "trigger_id": 2,
            "expected_version": 2,
        }
        assert plans(client, a)["version"] == plans(client, b)["version"] == 2
        pos.update(request_id="close", quantity="0", expected_version=1, as_of=now.isoformat())
        client.post(API + "/portfolio", headers=a, json=pos).raise_for_status()
        client.post(
            API + "/commands",
            headers=b,
            json={
                "action": "cancel",
                "request_id": "stop",
                "task_id": CREATE["task_id"],
                "expected_version": 1,
            },
        ).raise_for_status()
        for auth, reason in ((a, "lot_closed"), (b, "cancelled")):
            submit(client, auth, response, 409)
            view = plans(client, auth)
            assert view["plans"][0]["state"] == reason
            assert view["triggers"][0]["action"] is None
