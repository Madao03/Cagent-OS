"""Offline acceptance of the combined desk, its frozen editions and personal decisions."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cagent_os.research import g2_analysis, g2_news_sources
from cagent_os.research.g1_demo import create_goal_app
from cagent_os.research.store import Conflict

API = "/api/v2/research"
G2 = API + "/g2"
MU = "NASDAQ:MU"
NOW = datetime(2026, 12, 23, 22, tzinfo=UTC)
CLOSE = NOW - timedelta(hours=1)
SOURCE = {
    "kind": "call", "source": "本人获准归档材料", "title": "美光订单交付",
    "text": "问答节选\nHBM 客户订单交付推迟，验收延期，库存积压。",
    "locator": "问答第 7 条", "published_at": (CLOSE - timedelta(hours=1)).isoformat(),
    "instruments": [MU],
}


def _save(lab, name="q7", **updates):
    folder = lab.root / "news" / "demo-a"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (name + ".json")).write_text(json.dumps(SOURCE | updates), encoding="utf-8")


def _no_public(*args):
    pytest.fail("offline mode launched a public provider")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(g2_news_sources, "_read_feed", _no_public)
    lab = SimpleNamespace(root=tmp_path / "lab", now=NOW)
    app, key = create_goal_app(lab.root, offline=True, clock=lambda: lab.now)
    with TestClient(app) as client:
        lab.web = client
        lab.service = app.state.g2
        for actor in ("a", "b"):
            res = client.post(API + "/demo/session", json={"key": key, "actor": actor})
            res.raise_for_status()
            setattr(lab, actor, {"Authorization": "Bearer " + res.json()["token"]})
        yield lab


def _daily(lab, actor="a"):
    reply = lab.web.get(API + "/daily", headers=getattr(lab, actor))
    reply.raise_for_status()
    return reply.json()


def _call(lab, path, body=None, *, actor="a", status=200):
    headers = {} if not actor else getattr(lab, actor)
    if body is not None:
        reply = lab.web.post(G2 + path, headers=headers, json=body)
    else:
        reply = lab.web.get(G2 + path, headers=headers)
    assert reply.status_code == status, reply.text
    if status == 200:
        assert "no-store" in reply.headers["cache-control"]
    return reply.json()


def _row(brief):
    return next(x for x in brief["rows"] if x["instrument"] == MU)


def test_daily_delivery_corrected_evidence_does_not_rewrite_old_report_or_leak(lab):
    before = _daily(lab)["g2"]
    assert before["strategy"]["source"] == "demo"
    assert before["jobs"]["brief"]["last_success"]
    assert before["brief"]["counts"]["evidence"] == 0
    _save(lab)
    original = _call(lab, "/check", {})["edition"]
    assert original == before["brief"]["edition"] + 1
    assert _call(lab, "/check", {})["edition"] == original
    history = _call(lab, f"/brief/versions/{original}")
    row = _row(history)
    assert row["held"] and row["risk"] and row["question"]
    item, = row["evidence"]
    assert "反证" in item["cue"] and item["memory_index"] is not None
    assert item["paragraph"] == 2 and "验收延期" in item["excerpt"]
    doc = "/document/" + item["id"]
    assert _call(lab, doc)["text"].splitlines()[1] == item["excerpt"]
    _call(lab, doc, actor="b", status=404)
    _call(lab, f"/brief/versions/{original}", actor="b", status=404)
    query = {"query": "验收延期", "instrument": MU}
    assert _call(lab, "/search", query)["hits"][0]["id"] == item["id"]
    assert not _call(lab, "/search", query, actor="b")["hits"]
    assert SOURCE["source"] not in str(_daily(lab, "b"))
    lab.now += timedelta(minutes=15)
    _save(lab, text="客户本周完成验收。", revision=2)
    corrected = _call(lab, "/check", {})["edition"]
    assert corrected == original + 1
    new = _row(_daily(lab)["g2"]["brief"])
    assert not new["risk"] and new["evidence"][0]["revision"] == 2
    assert not _call(lab, doc)["is_latest"]
    assert _call(lab, f"/brief/versions/{original}") == history
    old = {
        "kind": "brief", "edition": original, "instrument": MU, "action": "research",
        "question": "验收是否延后？", "note": "核对原文", "request_id": "old", "expected_version": 0,
    }
    _call(lab, "/act", old, status=409)
    assert not _daily(lab)["g2"]["links"]


def test_strategy_validation_replay_keeps_old_config_and_simulation_out_of_book(lab):
    board = _daily(lab)
    before = board["g2"]["strategy"]
    original = _call(lab, f"/strategy/versions/{before['edition']}")
    cmd = {
        "source": "demo", "request_id": "config-1", "expected_version": before["edition"],
        "sessions": 18, "config": {"touch_pct": 3, "cost_bps": 25},
    }
    _call(lab, "/run", cmd, actor=None, status=401)
    for changed in (
        {"owner": "demo-b"}, {"sessions": True}, {"sessions": 121}, {"source": "account"},
        {"config": {"cost_bps": -1}}, {"config": {"high_slots": 1}},
        {"config": {"br_low_pct": 80}}, {"config": {"max_correlation": 1.2}},
        {"config": {"submit_orders": True}},
    ):
        _call(lab, "/run", cmd | changed, status=422)
    receipt = _call(lab, "/run", cmd)
    assert receipt["edition"] == before["edition"] + 1
    assert _call(lab, "/run", cmd) == receipt
    _call(lab, "/run", cmd | {"sessions": 19}, status=409)
    _call(lab, "/run", cmd | {"request_id": "stale"}, status=409)
    _call(lab, f"/strategy/versions/{receipt['edition']}", actor="b", status=404)
    full = _call(lab, f"/strategy/versions/{receipt['edition']}")
    assert len(full["days"]) == 18 and full["config"]["cost_bps"] == 25
    assert full["version"] != original["version"] and full["reviews"]
    assert _call(lab, f"/strategy/versions/{before['edition']}") == original
    after = _daily(lab)
    assert after["g1"]["book"] == board["g1"]["book"]
    assert after["g2"]["brief"] == board["g2"]["brief"]
    assert _daily(lab, "b")["g2"]["strategy"]["edition"] == before["edition"]
    assert _call(lab, "/run", cmd, actor="b") == receipt


def test_actions_are_versioned_and_replayed_once_even_after_status_refresh(lab):
    desk = _daily(lab)["g2"]
    action = {
        "kind": "brief", "edition": desk["brief"]["edition"], "instrument": MU,
        "request_id": "my-thesis", "action": "initial", "expected_version": 0,
        "note": "私人初判，等待个人补充证据",
    }
    _call(lab, "/act", action | {"owner": "demo-b"}, status=422)
    _call(lab, "/act", action, actor=None, status=401)
    first = _call(lab, "/act", action)
    assert first["version"] == 1
    assert _call(lab, "/act", action) == first
    _call(lab, "/act", action | {"note": "改写"}, status=409)
    _call(lab, "/act", action | {"request_id": "stale"}, status=409)
    _call(lab, "/act", action | {"request_id": "again", "expected_version": 1}, status=409)
    opened = action | {
        "request_id": "to-research", "expected_version": 1, "action": "research",
        "question": "订单交付何时完成？",
    }
    receipt = _call(lab, "/act", opened)
    assert receipt["task_id"] and receipt["version"] == 2
    assert _call(lab, "/act", opened) == receipt
    _call(lab, "/act", opened | {"request_id": "duplicate", "expected_version": 2}, status=409)
    own = _daily(lab)
    assert len(own["g2"]["links"]) == 1
    assert sum(row["task_id"] == receipt["task_id"] for row in own["items"]) == 1
    assert action["note"] not in str(_daily(lab, "b"))
    _call(lab, "/check", {})
    assert _call(lab, "/act", opened) == receipt
    refreshed = _daily(lab)["g2"]
    assert len(refreshed["links"]) == 1
    responses = _row(refreshed["brief"])["responses"]
    assert [r["action"] for r in responses] == ["initial", "research"]
    _call(lab, "/act", opened | {
        "request_id": "same-lead", "edition": refreshed["brief"]["edition"],
        "expected_version": len(responses),
    }, status=409)


def test_review_cutoff_requires_known_public_and_receipt_times(lab):
    _save(lab, name="unknown", locator="定向投递", published_at=None)
    _save(lab, name="late", text="客户交付推迟，订单取消，库存积压。")
    lab.service.news.sync("demo-a", NOW)
    day = {"close_time": CLOSE.isoformat(), "signals": [{"instrument": MU}], "candidates": []}
    review = lab.service._review("demo-a", day, "local")[MU]
    assert review["grade"] == "待补证" and not any(x["evidence"] for x in review["checks"])
    day["close_time"] = (CLOSE + timedelta(days=1)).isoformat()
    review = lab.service._review("demo-a", day, "local")[MU]
    visible = [x["evidence"] for x in review["checks"] if x["evidence"]]
    assert visible and all(x["locator"] == SOURCE["locator"] for x in visible)
    assert lab.service._review("demo-b", day, "local")[MU]["grade"] == "待补证"
    preview = lab.service._review("demo-a", day, "demo")[MU]
    assert preview["synthetic"] and SOURCE["source"] not in str(preview)
    assert all(x["evidence"]["synthetic"] for x in preview["checks"] if x["evidence"])


def test_brief_job_failure_holds_checkpoint_and_only_retries_when_due(lab, monkeypatch):
    service = lab.service
    before = service.read("demo-a")
    lab.now += timedelta(minutes=1)
    prior = service.read_board
    calls = []

    def unavailable(owner):
        calls.append(owner)
        raise RuntimeError("private failure detail")

    monkeypatch.setattr(service, "read_board", unavailable)
    with pytest.raises(Conflict):
        service.job("demo-a", "brief")
    failed = service.read("demo-a")
    assert failed["brief"] == before["brief"]
    assert "private failure detail" not in str(failed)
    job = failed["jobs"]["brief"]
    assert job["failures"] == 1
    assert job["last_success"] == before["jobs"]["brief"]["last_success"]
    assert not service.read("demo-b")["jobs"]["brief"]["failures"]
    service.job("demo-a", "brief")
    assert calls == ["demo-a"]
    monkeypatch.setattr(service, "read_board", prior)
    lab.now = datetime.fromisoformat(job["retry_at"])
    service.job("demo-a", "brief")
    recovered = service.read("demo-a")["jobs"]["brief"]
    assert recovered["failures"] == 0 and recovered["retry_at"] is None
    assert recovered["last_success"] == lab.now.isoformat()


def test_same_close_relative_move_and_late_evidence_are_explicit():
    def quote(change, end=CLOSE, ccy="USD"):
        bars = [{"ends_at": (end - timedelta(days=d)).isoformat()} for d in (1, 0)]
        return {"currency": ccy, "change_pct": change, "as_of": bars[-1]["ends_at"],
                "status": "ok", "periods": {"1d": bars}}

    quotes = {MU: quote(-5), "NASDAQ:SOXX": quote(-2), "NYSE:SPY": quote(-1)}
    row = g2_analysis.attribution(quotes, MU)
    assert row["change"] == row["market"] + row["sector_spread"] + row["residual"]
    material = {"published_at": SOURCE["published_at"], "available_at": NOW.isoformat()}
    assert "事后收到" in g2_analysis.window(material, row)
    assert "收盘后" in g2_analysis.window(material | {"published_at": NOW.isoformat()}, row)
    assert "不明" in g2_analysis.window(material | {"published_at": None}, row)
    for benchmark in (quote(-1, end=CLOSE - timedelta(days=1)), quote(-1, ccy="EUR")):
        quotes["NYSE:SPY"] = benchmark
        row = g2_analysis.attribution(quotes, MU)
        assert row["sector_spread"] is None and row["vs_market"] is None


def test_strategy_action_replay_rejects_old_runs_and_keeps_duplicate_signal_views_in_sync(lab):
    report = _daily(lab)["g2"]["strategy"]
    edition = report["edition"]
    initial = {
        "request_id": "signal-initial", "kind": "strategy", "action": "initial",
        "edition": edition, "instrument": MU, "expected_version": 0, "note": "待核对客户验收",
    }
    receipt = _call(lab, "/act", initial)
    assert receipt == {"task_id": None, "version": 1}
    question = initial | {
        "request_id": "signal-task", "action": "research", "expected_version": 1,
        "question": "模拟信号的催化是否持续？",
    }
    task = _call(lab, "/act", question)
    assert _call(lab, "/act", question) == task
    assert task["task_id"] and task["version"] == 2
    own = _daily(lab)["g2"]
    latest = own["strategy"]["latest"]
    visible = [r for r in latest["signals"] + latest["candidates"] if r["instrument"] == MU]
    assert visible and all(r["responses"][-1]["task_id"] == task["task_id"] for r in visible)
    assert not _daily(lab, "b")["g2"]["links"]
    run = {"source": "demo", "request_id": "new-run", "expected_version": edition,
           "sessions": 40, "config": {"cost_bps": 29}}
    next_edition = _call(lab, "/run", run)["edition"]
    assert next_edition == edition + 1
    assert _call(lab, "/act", question) == task
    _call(lab, "/act", initial | {"request_id": "late-initial"}, status=409)
    fresh = _daily(lab)["g2"]
    assert len(fresh["links"]) == 1 and fresh["links"][0]["edition"] == edition
    assert all(not r["responses"] for r in fresh["strategy"]["latest"]["signals"])
    frozen = _call(lab, f"/strategy/versions/{edition}")
    assert frozen["config"]["cost_bps"] == report["config"]["cost_bps"]


def test_frozen_report_rejects_replay_from_an_older_clock(lab):
    initial = _daily(lab)["g2"]
    lab.now -= timedelta(days=1)
    _call(lab, "/check", {}, status=409)
    assert lab.service.read("demo-a")["brief"] == initial["brief"]
    _call(lab, "/run", {
        "source": "demo", "request_id": "backdated", "expected_version": initial["strategy"]["edition"],
        "config": {"cost_bps": 21},
    }, status=409)
    assert lab.service.read("demo-a")["strategy"] == initial["strategy"]


def test_search_and_versions_require_a_principal_without_owner_override(lab):
    query = {"query": "订单"}
    _call(lab, "/search", query, actor=None, status=401)
    _call(lab, "/search", query | {"owner": "demo-b"}, status=422)
    _call(lab, "/search?owner=demo-b", query, status=422)
    _call(lab, "/brief/versions/1", actor=None, status=401)
    _call(lab, "/strategy/versions/1?owner=demo-b", status=422)
    _call(lab, "/brief/versions/999", status=404)
    for value in (0, -1, 2**63):
        _call(lab, f"/brief/versions/{value}", status=422)
    _call(lab, "/document/unknown", actor=None, status=401)
    _call(lab, "/check", {}, actor=None, status=401)
