"""Today's feed separates read position, check attempts, facts and local coverage."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from test_research_e2e import BTC, MU, client, get, login, run, send
from test_workbench_acceptance import act

from cagent_os.research import store as store_module
from cagent_os.research.notebook import Notebook, Source
from cagent_os.research.portfolio import Capture, Portfolio
from cagent_os.research.store import ResearchStore


@pytest.fixture
def workspace(tmp_path):
    with (
        ResearchStore.create(tmp_path / "lab", "reader") as store,
        client(store) as http,
    ):
        yield store, http, login("a")


def watch(h, who, symbol):
    return act(
        h,
        who,
        "watch",
        "watch-" + str(len(symbol)),
        instrument=symbol,
        label="合成",
        group_name="测试",
    )


def ack(h, who, page, key, expected=200):
    return act(h, who, "checkpoint", key, expected=expected, snapshot=page["snapshot"])


def test_retry_preserves_the_original_material_change_and_disposition(workspace):
    _, h, a = workspace
    task = send(h, a, "create", "mu", "initial", spec=MU["plan_b"])
    first = run(h, a, task, MU["table"], "check")
    original = get(h, a, "/desk")["items"][0]
    duplicate = run(h, a, first, MU["table"], "retry")
    page = get(h, a, "/desk")
    assert page["counts"]["changed"] == 1
    assert page["items"][0]["latest_attempt"]["kind"] == "duplicate"
    assert page["items"][0]["changed_at"] == original["changed_at"]
    ack(h, a, page, "read")
    retry = run(h, a, duplicate, MU["table"], "after-read")
    item = get(h, a, "/desk/mu")
    assert not item["updated"] and item["active_alert"]
    assert item["last_check"] == item["latest_attempt"]["checked_at"]
    assert item["scope"] == original["scope"]
    assert len(get(h, a, "/alerts")) == 1
    # A revision to an unrelated GAAP line is visible in the log only.
    revised = deepcopy(MU["table"])
    revised["revision"] += 1
    revised["rows"][0]["low"] = "54"
    newer = run(h, a, retry, revised, "gaap-correction")
    assert get(h, a, "/desk")["counts"]["changed"] == 0
    revised["revision"] += 1
    revised["rows"][1]["low"] = "56"
    run(h, a, newer, revised, "relevant-correction")
    assert get(h, a, "/desk")["counts"]["changed"] == 1


def test_coverage_is_per_exact_tool_excludes_cancelled_and_never_guesses(workspace):
    _, h, a = workspace
    for symbol in ("HKEX:100", "OKX:XMINIMAXUSDT", "NASDAQ:MU"):
        watch(h, a, symbol)
    manual = {
        "kind": "manual",
        "instrument": "HKEX:100",
        "question": "继续等吗？",
        "judgment": "复核旧条件",
    }
    send(h, a, "create", "manual", "m", spec=manual)
    page = get(h, a, "/desk")
    assert len(page["coverage"]) == page["counts"]["unchecked"] == 3
    assert all(
        c["status"] == "unmonitored" and c["last_check"] is None
        for c in page["coverage"]
    )
    assert page["counts"]["gaps"] == page["counts"]["changed"] == 0
    assert get(h, login("b"), "/desk")["coverage"] == []
    assert "coverage" not in get(h, a, "/desk?independent=true")

    def coverage():
        return next(
            c for c in get(h, a, "/desk")["coverage"] if c["instrument"] == "NASDAQ:MU"
        )

    first = send(h, a, "create", "mu", "make", spec=MU["plan_a"])
    assert coverage()["status"] == "incomplete"
    run(h, a, first, MU["table"], "verify")
    assert coverage()["status"] == "checked" and coverage()["last_check"]
    second = send(h, a, "create", "second", "more", spec=MU["plan_b"])
    gap = run(h, a, second, MU["gaap"], "wrong")
    assert coverage()["status"] == "incomplete"
    assert coverage()["incomplete_ids"] == ["second"]
    ack(h, a, get(h, a, "/desk"), "read")
    assert coverage()["status"] == "incomplete"
    send(h, a, "cancel", "second", "stop", expected_version=gap["version"])
    assert coverage()["status"] == "checked"


def test_stale_view_cannot_ack_unseen_quiet_result_or_use_another_users_token(
    workspace,
):
    _, h, a = workspace
    b = login("b")
    first = send(h, a, "create", "mu", "init", spec=MU["plan_a"])
    send(h, b, "create", "mu", "init", spec=MU["plan_a"])
    old = get(h, a, "/desk")
    ack(h, b, old, "wrong-owner", 409)
    assert get(h, b, "/desk")["checkpoint"] is None
    result = run(h, a, first, MU["table"], "silent")
    assert result["outcome"]["route"] == "quiet"
    ack(h, a, old, "stale", 409)
    new = get(h, a, "/desk")
    assert new["checkpoint"] is None and new["counts"]["changed"] == 1
    assert old["snapshot"] != new["snapshot"]
    # Navigating within the same list is safe, as is activity by another user.
    act(h, a, "resume", "resume", task_id="mu")
    watch(h, b, "NASDAQ:MU")
    receipt = ack(h, a, new, "current")
    assert get(h, a, "/desk")["counts"]["changed"] == 0
    run(h, a, result, MU["table"] | {"revision": 4, "rows": []}, "gap")
    assert ack(h, a, new, "current") == receipt
    assert get(h, a, "/desk")["counts"]["changed"] == 1
    ack(h, a, new, "stale-again", 409)
    act(h, a, "checkpoint", "tamper", snapshot="a" * 64, expected=409)


def test_local_version_marks_survive_same_clock_tick_and_restart(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(store_module, "_now", lambda: now.isoformat())
    a = login("a")
    root = tmp_path / "desk"
    with ResearchStore.create(root, "equal-time") as store, client(store) as h:
        first = send(h, a, "create", "mu", "init", spec=MU["plan_a"])
        ack(h, a, get(h, a, "/desk"), "mark")
        run(h, a, first, MU["table"], "same-tick")
    with ResearchStore.open(root, "equal-time") as store, client(store) as h:
        latest = get(h, a, "/desk")
        assert latest["counts"]["changed"] == 1
        assert datetime.fromisoformat(latest["checkpoint"]) >= now
        ack(h, a, latest, "mark2")
        assert not get(h, a, "/desk/mu")["updated"]


def test_original_weekly_signal_and_new_observation_are_separate(workspace):
    _, h, a = workspace
    first = send(h, a, "create", "btc", "init", spec=BTC["plan"])
    result = run(h, a, first, BTC["spot"], "spot")
    ack(h, a, get(h, a, "/desk"), "mark")
    quote = BTC["spot"] | {
        "last": "102",
        "revision": 4,
        "observed_at": "2025-01-14T02:03:00Z",
        "available_at": "2025-01-14T02:04:00Z",
    }
    next_check = run(h, a, result, quote, "new-quote")
    today = get(h, a, "/desk")
    assert today["counts"]["changed"] == 1
    assert today["items"][0]["last_trigger"]["version"] == result["version"]
    ack(h, a, today, "mark2")
    run(h, a, next_check, quote, "same-quote")
    assert get(h, a, "/desk")["counts"]["changed"] == 0


def test_checkpoint_checks_lab_versions_without_acknowledging_another_user(workspace):
    store, h, a = workspace
    portfolio = Portfolio(store)
    notebook = Notebook(store)
    send(h, a, "create", "mu", "init", spec=MU["plan_a"])
    source = {
        "action": "capture",
        "title": "模拟",
        "locator": "示例一",
        "text": "测试消息",
        "request_id": "clip",
        "expected_version": 0,
    }
    old = get(h, a, "/desk")
    portfolio.submit("b", Capture(**source))
    assert get(h, a, "/desk")["snapshot"] == old["snapshot"]
    portfolio.submit("a", Capture(**source))
    ack(h, a, old, "late-capture", 409)
    latest = get(h, a, "/desk")
    notebook.submit(
        "a",
        "mu",
        Source(
            **(
                source
                | {
                    "action": "source",
                    "grade": "A",
                    "impact": "gap",
                    "reason": "复查披露",
                }
            )
        ),
    )
    ack(h, a, latest, "late-notes", 409)
    assert get(h, a, "/desk")["checkpoint"] is None


def test_old_manual_delivery_cannot_take_over_an_earlier_verified_source(workspace):
    store, h, a = workspace
    watch(h, a, "NASDAQ:MU")
    task = send(h, a, "create", "mu", "init", spec=MU["plan_b"])
    trusted = run(h, a, task, MU["table"], "primary")
    # Reconstruct a pre-migration stored receipt, not a command accepted by today's verifier.
    active = store.start("a", "mu", "historical", trusted["version"])
    old = store.finish(
        "a",
        "mu",
        active["run_id"],
        "old",
        active["version"],
        trusted["evidence"]
        | {
            "evidence_id": "manual-source",
            "source_id": "manual-mu",
            "revision": 3,
            "content_id": "manual-data",
        },
        trusted["outcome"]
        | {"evidence_id": "manual-source", "signal_id": "manual-signal"},
    )
    assert old["outcome"]["verification_status"] == "verified"
    assert store.manual_versions("a") == {("mu", old["version"])}
    assert store.manual_versions("b") == set()
    item = get(h, a, "/desk/mu")
    assert item["last_verified"]["version"] == trusted["version"]
    assert item["has_gap"] and item["latest_attempt"]["manual_input"]
    assert item["latest_attempt"]["outcome"]["verification_status"] == "needs_evidence"
    assert item["route"] == "gap"
    assert get(h, a, "/desk")["coverage"][0]["status"] == "incomplete"
    assert store.timeline("a", "mu")["last_verified"]["version"] == trusted["version"]
    assert len(store.history("a", "mu")) == 2
    assert not store.alerts("a")
    restored = run(h, a, old, MU["table"], "restored")
    # Explicitly rechecking the original source after the legacy record
    # gives the new alert a real delivery and not a manually entered origin.
    (alert,) = store.alerts("a")
    assert alert["origin_version"] == restored["version"]
    assert not get(h, a, "/desk/mu")["has_gap"]


def test_same_unresolved_check_does_not_count_as_new_until_recovery(workspace):
    _, h, a = workspace
    t = send(h, a, "create", "mu", "init", spec=MU["plan_a"])
    gap = run(h, a, t, MU["gaap"], "wrong")
    ack(h, a, get(h, a, "/desk"), "seen")
    retry = run(h, a, gap, MU["gaap"] | {"locator": "新定位", "revision": 2}, "retry")
    data = get(h, a, "/desk")
    assert data["counts"]["changed"] == 0 and data["counts"]["gaps"] == 1
    run(h, a, retry, MU["table"], "fixed")
    resolved = get(h, a, "/desk")
    assert resolved["counts"]["changed"] == 1 and resolved["counts"]["gaps"] == 0
