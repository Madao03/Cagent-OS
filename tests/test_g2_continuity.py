"""Goal 02 integration across worker cycles. All sources and clocks are local fixtures."""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research import g2_local_model
from cagent_os.research.g1_demo import create_goal_app
from cagent_os.research.g2_analysis import _checks
from cagent_os.research.g2_desk import Response, _save_version
from cagent_os.research.store import Conflict

A, B = "demo-a", "demo-b"
MU = "NASDAQ:MU"
START = datetime(2026, 12, 23, 22, tzinfo=UTC)


def test_return_after_two_days_without_browser_and_restart(tmp_path):
    clock = [START]
    root = tmp_path / "demo"
    app, _ = create_goal_app(root, offline=True, clock=lambda: clock[0])
    # Never open /workbench or send a request. Advance the injected clock as the
    # existing market scheduler would, and wait for the real lifespan worker.
    with TestClient(app):
        svc = app.state.g2
        previous = svc.read(A)["brief"]
        folder = root / "news" / A
        folder.mkdir(parents=True, exist_ok=True)
        clock[0] += timedelta(days=2)
        incoming = {
            "kind": "call",
            "source": "手工投递",
            "locator": "Q3 §4",
            "title": "验收安排",
            "instruments": [MU],
            "text": "美光 HBM 订单交付推迟，客户验收延期。",
            "published_at": (clock[0] - timedelta(hours=1)).isoformat(),
        }
        (folder / "statement.json").write_text(json.dumps(incoming), encoding="utf-8")
        app.state.g1.last_cycle = clock[0].isoformat()
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            now = svc.read(A, START.isoformat())
            # The report and the worker receipt commit separately. Wait for
            # both within the same deadline before checking the final state.
            if (
                now["arrival"]["count"]
                and now["jobs"]["brief"]["last_success"] == clock[0].isoformat()
            ):
                break
            time.sleep(0.1)
        assert now["arrival"]["count"] == now["arrival"]["related"] == 1
        assert now["brief"]["edition"] > previous["edition"]
        row = next(r for r in now["brief"]["rows"] if r["instrument"] == MU)
        assert row["risk"] and row["evidence"][0]["excerpt"] == incoming["text"]
        assert now["jobs"]["brief"]["last_success"] == clock[0].isoformat()
        assert svc.read(B)["arrival"]["count"] == 0
        assert svc.read(A, clock[0].isoformat())["arrival"]["count"] == 0
    reopened, _ = create_goal_app(root, offline=True, clock=lambda: clock[0])
    with TestClient(reopened):
        svc = reopened.state.g2
        after = svc.read(A)["brief"]
        assert after["edition"] == now["brief"]["edition"]
        assert after["counts"]["evidence"] == 1
        assert svc.edition(A, "brief", previous["edition"])["counts"]["events"] == 0
        assert incoming["text"] not in str(svc.read(B))


def test_demo_links_survive_label_edit_but_do_not_become_real_evidence(tmp_path):
    app, _ = create_goal_app(tmp_path / "demo", offline=True, clock=lambda: START)
    with TestClient(app):
        svc = app.state.g2
        strategy = svc.read(A)["strategy"]
        payload = Response(
            kind="strategy",
            edition=strategy["edition"],
            request_id="test-demo",
            note="模拟股价专有备注",
            instrument=MU,
            action="research",
            question="虚构回踩事件",
            expected_version=0,
        )
        task = svc.act(A, payload)
        app.state.desk.mutate(
            A,
            {
                "action": "label",
                "task_id": task["task_id"],
                "lot": "换一个标签",
                "request_id": "rename",
            },
            START,
        )
        report = svc.job(A, "brief", force=True)
        assert "虚构回踩事件" not in str(report)
        assert "模拟股价专有备注" not in str(report)
        assert svc.read(A)["links"][0]["source"] == "demo"
        assert not svc.read(B)["links"]


def test_early_strategy_retry_obeys_deadline_and_owner(tmp_path, monkeypatch):
    clock = [START]
    app, _ = create_goal_app(tmp_path / "demo", offline=True, clock=lambda: clock[0])
    with TestClient(app):
        svc = app.state.g2
        before = svc.read(A)["strategy"]

        def fail(*_):
            raise ValueError("test")

        with monkeypatch.context() as scoped:
            scoped.setattr(svc, "_strategy", fail)
            with pytest.raises(Conflict):
                svc.job(A, "strategy")
        assert not svc.due()
        clock[0] += timedelta(seconds=30)
        assert svc.due() == [(A, "strategy")]
        svc.job(A, "strategy")
        assert svc.read(A)["strategy"] == before and not svc.due()


def test_apple_review_is_opt_in_minimal_bound_and_retryable(tmp_path, monkeypatch):
    clock = [START]
    app, _ = create_goal_app(tmp_path / "demo", offline=True, clock=lambda: clock[0])
    with TestClient(app):
        svc = app.state.g2
        row = {
            "id": "ref1",
            "kind": "sec",
            "source": "SEC EDGAR",
            "excerpt": "Deliveries were delayed.",
            "paragraph": 3,
            "is_latest": True,
            "synthetic": False,
            "private": "禁止带出",
            "url": "https://www.sec.gov/Archives/edgar/data/1/000000000000000001/x.htm",
        }
        calls = []

        def record(item):
            calls.append(item)
            return {
                "status": "failed" if len(calls) == 1 else "draft",
                "model": "mock",
                "reason": "test",
            }

        monkeypatch.setattr(g2_local_model, "analyze", record)

        def install():
            with svc.store._access(write=True) as db:
                _save_version(
                    db,
                    A,
                    "brief",
                    {
                        "rows": [
                            {
                                "instrument": MU,
                                "evidence": [row],
                                "revisions": [],
                                "lots": [],
                            }
                        ],
                        "sources": [],
                        "events": [],
                    },
                    clock[0],
                )

        install()
        svc.annotate_next(A)
        assert calls == []
        svc.apple_ai = True
        svc.annotate_next(A)
        svc.annotate_next(A)
        assert len(calls) == 1 and "private" not in calls[0]
        assert svc.read(A)["brief"]["rows"][0]["assistant"]["status"] == "failed"
        clock[0] += timedelta(seconds=31)
        svc.annotate_next(A)
        assert (
            len(calls) == 2
            and svc.read(A)["brief"]["rows"][0]["assistant"]["status"] == "draft"
        )
        row["excerpt"] = "A corrected statement."
        install()
        assert "assistant" not in svc.read(A)["brief"]["rows"][0]
        svc.annotate_next(A)
        assert len(calls) == 3 and calls[-1]["excerpt"] == row["excerpt"]
        assert "ref1" not in str(svc.read(B))


def test_only_exact_open_sec_checks_are_inlined():
    case = {
        "id": 1,
        "instrument": MU,
        "symbol": MU,
        "doc_id": 7,
        "edition": 2,
        "task_id": "mu",
        "baseline": {"thesis": "base", "topic": "revenue"},
        "rule": {"reason": "test"},
        "status": "review",
    }
    ev = {"origin_id": 7, "id": "sec7", "revision": 2, "is_latest": True, "kind": "sec"}
    board = {"day": {"brief": {"items": [case]}}}
    assert _checks(board, MU, [ev])[0]["document"] == "sec7"
    for patch in (
        {"origin_id": 6},
        {"is_latest": False},
        {"revision": 1},
        {"kind": "inbox"},
    ):
        assert not _checks(board, MU, [ev | patch])
    for state in ("superseded", "closed", "confirmed", "revised"):
        case["status"] = state
        assert not _checks(board, MU, [ev])


def test_spot_suffix_and_venue_stay_intact_while_watch_aliases_collapse(tmp_path):
    app, _ = create_goal_app(tmp_path / "demo", offline=True, clock=lambda: START)
    with TestClient(app):
        svc = app.state.g2
        for idx, symbol in enumerate(("nasdaq:mu", "NYSE:MU", "BTC/USD:spot")):
            app.state.desk.mutate(
                A,
                {
                    "action": "watch",
                    "instrument": symbol,
                    "request_id": f"watch-spot-{idx}",
                    "label": "同名",
                    "group_name": "核验",
                },
                START,
            )
        summary = svc.job(A, "brief", force=True)
        names = [row["instrument"] for row in summary["rows"]]
        assert names.count(MU) == 1 and "NYSE:MU" in names
        task = svc.act(
            A,
            Response(
                request_id="spot-task",
                kind="brief",
                edition=summary["edition"],
                instrument="BTC/USD:spot",
                action="research",
                note="现货",
                question="周线是否收盘？",
                expected_version=0,
            ),
        )
        assert task["task_id"]
        assert svc.read(A)["links"][0]["instrument"] == "BTC/USD:spot"
