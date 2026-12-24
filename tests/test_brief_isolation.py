"""Independent acceptance, temp stores only. All disclosure metadata and numeric
values below are invented fixtures. The model receipt models a trusted test input,
not a real SA result. No network, user workspace, live model or account required.
"""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research import active_brief, brief_worker
from cagent_os.research.active_brief import PILOT, BriefStore, Monitor, ResponseAction
from cagent_os.research.brief_demo import create_brief_app, seed_active
from cagent_os.research.brief_model import prepare
from cagent_os.research.brief_rules import evaluate
from cagent_os.research.notebook import Card
from cagent_os.research.portfolio import Position
from cagent_os.research.store import Conflict, ResearchStore

ROOT = "/api/v2/research"
PUBLIC = ROOT + "/brief"
TICKER = "NYSE:SYNTH"
OWNER = "one"
LOT = "初始批次"
TASK = "capacity"
START = datetime(2024, 3, 11, 8, tzinfo=UTC)
FIRST = "公司完成设备更新融资。"
SECOND = "公司已完成后续债务融资。"


def _create(store, owner, instrument=TICKER):
    store.store.create_task(
        owner,
        TASK,
        {
            "kind": "manual",
            "instrument": instrument,
            "lot": LOT,
            "question": "产能建设的资金条件是否已落实？",
            "judgment": owner + "-private-thesis",
        },
        "make",
    )


def _hold(store, qty, at):
    store.portfolio.submit(
        OWNER,
        Position(
            action="position",
            instrument=TICKER,
            label="测试公司",
            quantity=str(qty),
            currency="USD",
            lot=LOT,
            as_of=at,
            expected_version=store.portfolio.read(OWNER)["version"],
            request_id=f"pos-{qty}",
        ),
    )


def _release(edition, text, at):
    return {
        "source": "fixture",
        "event_id": f"lease-{edition}",
        "symbol": TICKER,
        "locator": f"测试公告 {edition}",
        "url": f"https://example.invalid/{edition}",
        "title": f"模拟设备披露 {edition}",
        "text": text,
        "occurred_at": at.date().isoformat(),
        "published_at": at.isoformat(),
        "received_at": (at + timedelta(minutes=3)).isoformat(),
    }


def _page(doc, cursor="seen"):
    return {"events": [doc], "cursor": cursor, "has_more": False}


def _track(db, *, holding):
    brief = BriefStore(db)
    _create(brief, OWNER)
    if holding:
        _hold(brief, 7, START)
    brief.bind(
        OWNER,
        Monitor(task_id=TASK, symbol=TICKER, topic="financing", holding=holding),
        START,
    )
    brief.check(
        TICKER,
        lambda *_: _page(_release(1, FIRST, START + timedelta(hours=1))),
        clock=lambda: START + timedelta(hours=2),
    )
    (first,) = brief.read(OWNER, START + timedelta(hours=2))["items"]
    assert first["status"] == "review"
    return brief, first


def _assert_closed(brief, first, at):
    view = brief.read(OWNER, at)
    assert not view["plans"][0]["active"]
    (historic,) = view["items"]
    assert historic["status"] == "closed"
    assert historic["id"] == first["id"]
    assert historic["baseline"] == first["baseline"]
    assert brief.document(historic["doc_id"])["text"] == FIRST
    stale = ResponseAction(
        action="confirm", request_id="stale", review_id=first["id"], version=0
    )
    with pytest.raises(Conflict):
        brief.act(OWNER, stale, at)
    brief.check(
        TICKER,
        lambda *_: _page(_release(2, SECOND, at + timedelta(minutes=1)), "second"),
        clock=lambda: at + timedelta(hours=1),
    )
    after = brief.read(OWNER, at + timedelta(hours=2))
    assert len(after["documents"]) == 2
    assert after["items"] == [historic]


def test_exit_and_same_name_reentry_do_not_restore_prior_exposure(tmp_path):
    folder = tmp_path / "desk"
    with ResearchStore.create(folder, "demo") as db:
        brief, first = _track(db, holding=True)
        _hold(brief, 0, START + timedelta(hours=3))
        assert (
            brief.read(OWNER, START + timedelta(hours=3))["items"][0]["status"]
            == "closed"
        )
    with ResearchStore.open(folder, "demo") as db:
        brief = BriefStore(db)
        _hold(brief, 11, START + timedelta(hours=4))
        assert brief.portfolio.read(OWNER)["positions"][0]["quantity"] == "11"
        _assert_closed(brief, first, START + timedelta(hours=5))


@pytest.mark.parametrize("holding", [True, False])
def test_abandon_stops_pending_and_future_review_without_removing_evidence(
    tmp_path, holding
):
    with ResearchStore.create(tmp_path / "desk", "demo") as db:
        brief, first = _track(db, holding=holding)
        at = datetime.now(UTC)
        brief.notebook.submit(
            OWNER,
            TASK,
            Card(
                action="card",
                request_id="abandon",
                expected_version=0,
                decision="abandon",
                thesis="不再跟踪这个扩产假设",
                disproof="合同取消",
                next_step="保留旧记录",
                due=(at + timedelta(days=2)).date().isoformat(),
                source_ids=[],
            ),
        )
        _assert_closed(brief, first, at + timedelta(seconds=2))


def _mock_sec(at, text):
    # This route exercises the exact approved-source shape. Nothing requests this URL.
    return {
        "source": "SEC EDGAR",
        "symbol": PILOT["symbol"],
        "title": "Synthetic acceptance exhibit only",
        "url": "https://www.sec.gov/Archives/edgar/data/999/000000099926000022/synthetic.htm",
        "locator": "offline test file",
        "raw_sha256": "a" * 64,
        "event_id": "synthetic-receipt-test",
        "occurred_at": at.date().isoformat(),
        "published_at": at.isoformat(),
        "received_at": (at + timedelta(minutes=2)).isoformat(),
        "text": text,
    }


def test_model_receipt_is_limited_to_the_approved_input_and_never_shared(
    tmp_path, monkeypatch
):
    at = datetime.fromisoformat(PILOT["confirmed_at"]) + timedelta(hours=18)
    sentence = "Revenue of $23 million versus $20 million for the prior quarter."
    doc = _mock_sec(at, PILOT["fiscal_quarter"] + " results\n" + sentence)
    rule = evaluate(doc, PILOT)
    assert rule["route"] == "review" and rule["quote"] == sentence
    request = prepare(doc, PILOT, rule, approved=True)
    assert request
    receipt = {
        "binding": request["binding"],
        "model": "Codex SA",
        "effect": "counter",
        "reason": "模拟回执，营收增速低于计划门槛，但没有产品交付证据。",
        "next_step": "核对分部出货披露。",
        "quote": sentence,
    }
    calls = []
    original = active_brief.analyze

    def audit(*args, **kwargs):
        if kwargs.get("approved"):
            calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(active_brief, "analyze", audit)
    with ResearchStore.create(tmp_path / "desk", "demo") as db:
        seed_active(db)
        store = BriefStore(db, receipts=[receipt])
        # Same actor, symbol and rule. This unrelated task may not use the synthetic receipt.
        _create(store, "demo-a", PILOT["symbol"])
        store.bind(
            "demo-a",
            Monitor(
                task_id=TASK,
                symbol=PILOT["symbol"],
                topic="revenue",
                threshold="20",
                fiscal_quarter=PILOT["fiscal_quarter"],
            ),
            at - timedelta(hours=1),
        )
        store.check(
            PILOT["symbol"],
            lambda *_: _page(doc),
            clock=lambda: at + timedelta(hours=1),
        )
        a, b = (store.read(u, at + timedelta(hours=1)) for u in ("demo-a", "demo-b"))
        assert len(a["documents"]) == len(b["documents"]) == 1
        assert len(calls) == 1 and "private-thesis" not in str(calls)
        assert all(
            k not in str(calls) for k in ("quantity", "position", "user_id", "owner")
        )
        assert "private-thesis" not in str(b)
        assert receipt["reason"] not in str(b)
        assert all(item["ai"]["status"] == "pending" for item in b["items"])
        mine = {i["task_id"]: i for i in a["items"]}
        assert mine[TASK]["ai"]["status"] == "pending"
        pilot = mine[active_brief.PILOT_TASK]
        assert pilot["ai"]["status"] == "draft" and pilot["ai"]["quote"] == sentence
        assert pilot["status"] == "review" and not pilot["actions"]
        assert "private-thesis" not in str(store.document(pilot["doc_id"]))
        # The cited line hasn't changed, but the rest of the exhibit has.
        corrected = _mock_sec(
            at + timedelta(hours=2), doc["text"] + "\nManagement addendum."
        )
        corrected.update(raw_sha256="b" * 64, locator="offline correction")
        store.check(
            PILOT["symbol"],
            lambda *_: _page(corrected, "fixed"),
            clock=lambda: at + timedelta(hours=3),
        )
        store.apply_receipts()
        revised = [
            i
            for i in store.read("demo-a", at + timedelta(hours=4))["items"]
            if i["task_id"] == active_brief.PILOT_TASK
        ]
        assert len(revised) == 2 and revised[0]["ai"]["status"] == "pending"
        assert revised[1]["status"] == "superseded" and revised[1]["ai"] == pilot["ai"]


def test_api_authorization_no_private_data_sent_and_stale_ack(tmp_path):
    calls = []

    def collector(symbol, cursor):
        calls.append((symbol, cursor))
        return _page(_release(1, FIRST, START))

    app, key = create_brief_app(
        tmp_path / "app",
        symbols=(TICKER,),
        collector=collector,
        seed=False,
        receipts=[],
    )
    with TestClient(app) as client:

        def login(actor):
            r = client.post(ROOT + "/demo/session", json={"key": key, "actor": actor})
            r.raise_for_status()
            return {"Authorization": "Bearer " + r.json()["token"]}

        a, b = login("a"), login("b")
        for method, url in [
            ("GET", ROOT + "/daily"),
            ("GET", PUBLIC + "/document/1"),
            ("POST", PUBLIC + "/poll"),
        ]:
            assert (
                client.request(
                    method, url, headers={"X-Principal-Id": "demo-a"}
                ).status_code
                == 401
            )
        for _ in range(100):
            if app.state.brief.read("demo-a", datetime.now(UTC))["documents"]:
                break
            time.sleep(0.01)
        assert calls == [(TICKER, None)]

        def view(auth):
            response = client.get(ROOT + "/daily", headers=auth)
            response.raise_for_status()
            assert "no-store" in response.headers["cache-control"]
            return response.json()

        assert len(view(b)["day"]["brief"]["documents"]) == 1
        assert not view(b)["day"]["brief"]["items"]
        _create(app.state.brief, "demo-a")
        monitor = {"task_id": TASK, "symbol": TICKER, "topic": "financing"}
        assert (
            client.post(PUBLIC + "/monitor", headers=b, json=monitor).status_code == 404
        )
        assert (
            client.post(
                PUBLIC + "/monitor", headers=a, json=monitor | {"owner": "demo-b"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                PUBLIC + "/monitor", headers=a, json=monitor | {"symbol": "NYSE:OTHER"}
            ).status_code
            == 409
        )
        assert (
            client.post(PUBLIC + "/monitor", headers=a, json=monitor).status_code == 200
        )
        seen = view(a)
        (item,) = seen["day"]["brief"]["items"]
        assert item["status"] == "gap" and item["rule"]["code"] == "missing_baseline"
        action = {
            "request_id": "ack",
            "version": item["version"],
            "review_id": item["id"],
            "action": "request_evidence",
            "note": "a-only-secret",
        }
        assert client.post(PUBLIC + "/act", headers=b, json=action).status_code == 404
        assert (
            client.post(
                PUBLIC + "/act", headers=a, json=action | {"owner": "demo-b"}
            ).status_code
            == 422
        )
        assert client.post(PUBLIC + "/act", headers=a, json=action).status_code == 200
        assert (
            client.post(
                ROOT + "/desk/actions",
                headers=a,
                json={
                    "action": "checkpoint",
                    "request_id": "old",
                    "snapshot": seen["snapshot"],
                },
            ).status_code
            == 409
        )
        assert client.get(PUBLIC + "/document/1", headers=b).json()["text"] == FIRST
        assert (
            client.get(PUBLIC + "/document/1?owner=demo-a", headers=b).status_code
            == 422
        )
        other = json.dumps(view(b))
        assert "a-only-secret" not in other and "demo-a-private-thesis" not in other
        assert "a-only-secret" not in client.get(PUBLIC + "/document/1", headers=b).text
        assert calls == [(TICKER, None)]


def test_worker_subprocess_has_no_inherited_user_context(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def stub(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(
            stdout='{"events":[],"cursor":"end","has_more":false}', returncode=0
        )

    monkeypatch.setenv("DUMMY_PRIVATE_TOKEN", "private-for-test")
    monkeypatch.setattr(brief_worker.subprocess, "run", stub)
    assert brief_worker.fetch_public(TICKER, None)["cursor"] == "end"
    assert len(calls) == 1
    cmd, params = calls[0]
    assert cmd[
        -1
    ] == "cagent_os.research.public_feed" and "private-for-test" not in str(calls)
    payload = json.loads(params["input"])
    assert payload["symbol"] == TICKER and set(payload) <= {
        "symbol",
        "cursor",
        "since",
        "until",
    }
    assert not (
        {"JWT_SECRET_KEY", "DUMMY_PRIVATE_TOKEN", "HOME", "OPENAI_API_KEY"}
        & params["env"].keys()
    )
