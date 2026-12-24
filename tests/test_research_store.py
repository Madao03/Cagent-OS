"""Exercise only isolated, synthetic workspaces. No model or market service."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from cagent_os.research.store import Conflict, NotFound, ResearchStore, StoreError


@pytest.fixture
def store(tmp_path):
    with ResearchStore.create(tmp_path / "测试 #1", "lab") as instance:
        yield instance


def create(store, owner="alice", task="017", threshold="58"):
    return store.create_task(
        owner,
        task,
        {
            "kind": "mu_guidance",
            "threshold": threshold,
            "judgment": f"由 {owner} 决定",
        },
        "create",
    )


def start(store, task, request="start", owner="alice"):
    return store.start(owner, task["task_id"], request, task["version"])


def packet(revision, route="review", *, at="2026-01-28T15:00:00Z", extra=None, **fields):
    evidence = {
        "source_id": "original",
        "content_id": f"body-{revision}",
        "evidence_id": f"input-{revision}",
        "revision": revision,
        "rows": ["58%", "60%"],
        "published_at": "2026-01-28T13:00:00Z",
        **(extra or {}),
    }
    outcome = {
        "route": route,
        "reason": "演练",
        "as_of": at,
        "evidence_id": evidence["evidence_id"],
        "execution_status": "completed",
        "verification_status": "needs_evidence" if route == "gap" else "verified",
        **fields,
    }
    return evidence, outcome


def submit(store, task, revision, route="review", *, owner="alice", request="finish", **fields):
    evidence, outcome = packet(revision, route, **fields)
    return store.finish(
        owner=owner,
        task_id=task["task_id"],
        run_id=task["run_id"],
        request_id=request,
        expected_version=task["version"],
        evidence=evidence,
        outcome=outcome,
    )


def test_explicit_workspace_identity_and_version(tmp_path, monkeypatch):
    root = tmp_path / "研究"
    with pytest.raises(StoreError):
        ResearchStore.create(root.relative_to(tmp_path), "lab")
    with pytest.raises(StoreError):
        ResearchStore.open(root, "lab")
    assert not root.exists()
    with ResearchStore.create(root, "lab") as writer:
        task = create(writer)
        with pytest.raises(Conflict):
            ResearchStore.open(root, "lab")
    with pytest.raises(Conflict):
        ResearchStore.create(root, "lab")
    with pytest.raises(Conflict):
        ResearchStore.open(root, "other")
    monkeypatch.chdir(tmp_path)
    with ResearchStore.open(root, "lab") as reopened:
        assert reopened.get_task("alice", "017") == task
    with sqlite3.connect(root / "research.db") as db:
        db.execute("PRAGMA user_version=999")
    db.close()
    with pytest.raises(Conflict):
        ResearchStore.open(root, "lab")


def test_missing_volume_does_not_create_a_new_database(store, tmp_path):
    root = store.root
    root.rename(tmp_path / "old")
    root.mkdir()
    with pytest.raises(StoreError):
        create(store)
    assert not (root / "research.db").exists()
    store.close()
    with pytest.raises(StoreError):
        store.list_tasks("alice")


def test_owner_isolation_immutable_plan_and_event_cursor(store):
    alice = create(store)
    assert alice["status"] == "pending" and alice["run_id"] is None
    alice["spec"]["threshold"] = "0"
    assert store.get_task("alice", "017")["spec"]["threshold"] == "58"
    for read in [store.get_task, store.events, store.history]:
        with pytest.raises(NotFound):
            read("bob", "017")
    with pytest.raises(NotFound):
        store.start("bob", "017", "start", alice["version"])
    assert store.list_tasks("bob") == []
    bob = create(store, owner="bob", threshold="59.5")
    submit(store, start(store, alice), 1, "quiet")
    finished = submit(store, start(store, bob, owner="bob"), 1, owner="bob")
    assert store.alerts("alice") == []
    assert [a["task_id"] for a in store.alerts("bob")] == ["017"]
    assert [x["outcome"]["route"] for x in store.history("alice", "017")] == ["quiet"]
    assert store.list_tasks("bob") == [finished]
    assert finished["spec"] == bob["spec"]
    assert [e["seq"] for e in store.events("bob", "017", after=1)] == [2, 3]
    assert store.events("bob", "017", after=3) == []


def test_replay_after_disconnect_and_correction(store):
    initial = create(store)
    first = start(store, initial)
    gap = submit(store, first, 1, "gap")
    store.close()
    with ResearchStore.open(store.root, "lab") as other:
        assert other.get_task("alice", "017") == gap
        second = start(other, gap, "retry")
        result = submit(other, second, 2, request="accepted")
        assert result["status"] == "completed"
        assert result["evidence"]["revision"] == 2
        assert submit(other, second, 2, request="accepted") == result
        assert submit(other, first, 1, "gap") == gap
        assert create(other) == initial
        assert start(other, initial) == first
        assert len(other.events("alice", "017")) == 5
        with pytest.raises(Conflict):
            submit(other, second, 2, "quiet", request="accepted")
        with pytest.raises(Conflict):
            create(other, threshold="72")
        assert submit(other, second, 2, request="other") == result
        again = start(other, result, "repeat")
        same = submit(other, again, 2, request="repeat-done", at="2026-02-01T15:00:00Z")
        assert same["status"] == "completed" and not same["run_id"]
        assert same["outcome"] == result["outcome"]
        assert len(other.alerts("alice")) == 1
        assert [h["revision"] for h in other.history("alice", "017")] == [1, 2]


def test_interrupt_late_response_and_explicit_stop(store):
    first = start(store, create(store))
    store.close()
    with ResearchStore.open(store.root, "lab") as other:
        recovered = other.get_task("alice", "017")
        assert recovered["status"] == "interrupted" and not recovered["run_id"]
        second = start(other, recovered, "next")
        assert second["run_id"] != first["run_id"]
        for _ in range(2):
            with pytest.raises(Conflict):
                submit(other, first, 1)
        assert other.get_task("alice", "017") == second
        stopped = other.cancel("alice", "017", "stop", second["version"])
        assert other.cancel("alice", "017", "stop", second["version"]) == stopped
        with pytest.raises(Conflict):
            submit(other, second, 1, request="late")
        with pytest.raises(Conflict):
            start(other, stopped, "restart")
        assert other.get_task("alice", "017") == stopped
        assert not other.history("alice", "017") and not other.alerts("alice")
        assert [e["kind"] for e in other.events("alice", "017")] == [
            "created",
            "started",
            "interrupted",
            "started",
            "rejected",
            "cancelled",
            "rejected",
        ]


def test_one_winner_and_idempotent_concurrent_finish(store):
    initial = create(store)

    def claim(n):
        try:
            return start(store, initial, f"start-{n}")
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        (active,) = [row for row in pool.map(claim, range(12)) if row]
        outcomes = list(pool.map(lambda _: submit(store, active, 1), range(12)))
    assert all(o == outcomes[0] for o in outcomes)
    assert len(store.history("alice", "017")) == len(store.alerts("alice")) == 1
    assert len(store.events("alice", "017")) == 3


def test_earlier_cutoff_revisions_and_unverified_rechecks(store):
    triggered = submit(store, start(store, create(store)), 2)
    recheck = start(store, triggered, "retry")
    for rev in (1, 2):
        with pytest.raises(Conflict):
            submit(store, recheck, rev, "quiet", request=f"stale-{rev}")
    with pytest.raises(Conflict):
        submit(store, recheck, 3, "quiet", request="old", at="2026-01-28T16:00:00+02:00")
    with pytest.raises(Conflict):
        submit(
            store,
            recheck,
            3,
            "quiet",
            request="old-source",
            extra={"published_at": "2026-01-27T23:00:00Z"},
        )
    assert store.get_task("alice", "017") == recheck
    failed = submit(store, recheck, 3, "gap", request="partial", execution_status="partial")
    (alert,) = store.alerts("alice")
    assert (alert["revision"], alert["current_revision"], alert["current_status"]) == (2, 3, "gap")
    updated = submit(store, start(store, failed, "updated"), 4, "quiet", request="correction")
    assert updated["status"] == "completed" and store.alerts("alice") == []
    assert [h["revision"] for h in store.history("alice", "017")] == [2, 3, 4]


def test_unclosed_bar_waits_until_next_revision(store):
    plan = store.create_task("alice", "week", {"kind": "btc_weekly"}, "create")
    waiting = submit(store, start(store, plan), 1, "quiet", verification_status="not_due")
    assert waiting["status"] == "waiting" and not store.alerts("alice")
    active = start(store, waiting, "retry")
    with pytest.raises(StoreError):
        submit(store, active, 2, verification_status="not_due")
    final = submit(store, active, 2, request="closed", verification_status="verified")
    assert final["status"] == "completed"
    assert len(store.alerts("alice")) == 1


def test_transaction_rollback_on_failed_receipt(store):
    create(store)
    store.close()
    with sqlite3.connect(store.root / "research.db") as db:
        db.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON task_events
                      WHEN NEW.kind='finished' BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
    db.close()
    with ResearchStore.open(store.root, "lab") as other:
        active = start(other, other.get_task("alice", "017"))
        with pytest.raises(StoreError):
            submit(other, active, 1)
        assert other.get_task("alice", "017") == active
        assert other.history("alice", "017") == other.alerts("alice") == []
        assert len(other.events("alice", "017")) == 2


def test_consistent_reopenable_backup(store, tmp_path):
    result = submit(store, start(store, create(store)), 1)
    in_flight = start(store, create(store, task="018"))
    target = store.backup(tmp_path / "backup")
    with pytest.raises(Conflict):
        store.backup(target)
    with ResearchStore.open(target, "lab") as restored:
        assert restored.get_task("alice", "017") == result
        assert restored.history("alice", "017") == store.history("alice", "017")
        assert restored.events("alice", "017") == store.events("alice", "017")
        assert restored.alerts("alice") == store.alerts("alice")
        assert restored.get_task("alice", "018")["status"] == "interrupted"
        assert restored.list_tasks("bob") == []
    assert store.get_task("alice", "018") == in_flight


def test_only_complete_verified_delivery_can_raise_an_alert(store):
    active = start(store, create(store))
    evidence, outcome = packet(1)
    for name in ("execution_status", "verification_status", "as_of", "evidence_id"):
        bad = outcome.copy()
        del bad[name]
        with pytest.raises(StoreError):
            store.finish("alice", "017", active["run_id"], "invalid", active["version"], evidence, bad)
    for bad in (
        {"execution_status": "partial"},
        {"execution_status": "timed_out"},
        {"verification_status": "not_checked"},
        {"verification_status": "needs_evidence"},
        {"evidence_id": "wrong"},
        {"as_of": "2026-01-28"},
    ):
        with pytest.raises(StoreError):
            store.finish(
                "alice", "017", active["run_id"], "invalid", active["version"], evidence, outcome | bad
            )
    assert store.get_task("alice", "017") == active
    assert store.alerts("alice") == store.history("alice", "017") == []


def test_gap_does_not_advance_verified_revision_or_block_retry(store):
    bad = submit(store, start(store, create(store)), 99, "gap", at="2026-01-30T15:00:00Z")
    timeout = submit(
        store, start(store, bad, "s2"), 1, "gap", request="t2", execution_status="timed_out"
    )
    corrected = submit(store, start(store, timeout, "s3"), 1, request="t3")
    assert corrected["status"] == "completed"
    history = store.history("alice", "017")
    assert [(h["version"], h["revision"]) for h in history] == [(3, 99), (5, 1), (7, 1)]
    assert [a["origin_version"] for a in store.alerts("alice")] == [7]


def test_redistribution_does_not_issue_another_alert(store):
    first = submit(store, start(store, create(store)), 1)
    (original,) = store.alerts("alice")
    second = submit(
        store, start(store, first, "s2"), 1, request="t2", extra={"received_at": "2026-01-28T14:55:00Z"}
    )
    assert len(store.history("alice", "017")) == 1
    third = submit(
        store,
        start(store, second, "s3"),
        2,
        request="t3",
        extra={"content_id": "body-1", "published_at": "2026-01-28T14:00:00Z"},
    )
    failed = submit(store, start(store, third, "s4"), 3, "gap", request="t4")
    submit(
        store,
        start(store, failed, "s5"),
        2,
        request="t5",
        extra={"content_id": "body-1", "published_at": "2026-01-28T14:00:00Z"},
    )
    (latest,) = store.alerts("alice")
    assert latest["origin_version"] == original["origin_version"]
    assert latest["at"] == original["at"]
    assert latest["revision"] == 2 and latest["current_status"] == "completed"
    assert [r["revision"] for r in store.history("alice", "017")] == [1, 2, 3, 2]


def test_compact_tasks_use_one_query_without_source_json(store):
    for tid in ("001", "002"):
        submit(
            store,
            start(store, create(store, task=tid)),
            1,
            code="triggered",
            inputs=[{"row": "A"}],
            candidate={"value": "59"},
        )
    pending = create(store, task="003")
    queries = []
    store._db.set_trace_callback(queries.append)

    def guard(operation, table, column, *_):
        if operation == sqlite3.SQLITE_READ and (table, column) == ("deliveries", "evidence"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    store._db.set_authorizer(guard)
    try:
        rows = store.list_tasks("alice", compact=True)
        assert len(queries) == 1
        assert len(rows) == 3 and rows[2] == pending
        assert rows[0] == store.get_task("alice", "001", compact=True)
        assert rows[0]["evidence"] == {"revision": 1, "evidence_id": "input-1"}
        assert set(rows[0]["outcome"]) == {"route", "code", "as_of", "verification_status", "reason"}
    finally:
        store._db.set_authorizer(None)
        store._db.set_trace_callback(None)
    full = store.get_task("alice", "001")
    assert full["outcome"]["inputs"] and full["evidence"]["rows"]
