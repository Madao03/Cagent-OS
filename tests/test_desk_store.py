"""Workspace-local desk behavior. All identities, plans and observations are synthetic."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cagent_os.research.desk_store import DeskStore
from cagent_os.research.service import ResearchSession, command_schema
from cagent_os.research.store import Conflict, NotFound, ResearchStore, StoreError

NOW = datetime(2025, 2, 3, 12, 0, tzinfo=UTC)
WATCH = {
    "action": "watch",
    "instrument": "BTC/USD:spot",
    "label": "模拟现货",
    "group_name": "观察",
    "request_id": "watch",
}
BTC = json.loads(
    (Path(__file__).resolve().parents[1] / "examples/phase1/btc.json").read_text(encoding="utf8")
)


@pytest.fixture
def store(tmp_path):
    with ResearchStore.create(tmp_path / "work", "lab") as repo:
        yield repo


def create(store, owner="alice", tid="week"):
    return store.create_task(owner, tid, BTC["plan"], "create")


def decision(action, task, request_id=None, **fields):
    return {
        "request_id": request_id or action,
        "action": action,
        "task_id": task["task_id"],
        "expected_version": task["version"],
        **fields,
    }


def check(store, task, source):
    ver = task["version"]
    active = store.start("alice", task["task_id"], f"start-{ver}", ver)
    report = command_schema.validate_python(
        {
            "task_id": task["task_id"],
            "request_id": f"finish-{ver}",
            "expected_version": active["version"],
            "action": "submit",
            "run_id": active["run_id"],
            "as_of": source["available_at"],
            "evidence": source,
        }
    )
    return ResearchSession(store, "alice").execute(report)


def test_opt_in_schema_and_private_bookmarks_survive_restore(store, tmp_path):
    task = create(store)
    create(store, tid="extra")
    desk = DeskStore(store)
    empty = {"cursor": None, "checkpoint": None, "watchlist": [], "actions": [], "lots": {}}
    assert desk.state("alice") == empty
    desk.mutate("alice", WATCH, NOW)
    for tid, label in (("week", "底仓"), ("extra", "增量")):
        desk.mutate("alice", {"action": "label", "request_id": tid, "task_id": tid, "lot": label}, NOW)
    desk.mutate("alice", {"action": "resume", "request_id": "read", "task_id": "extra"}, NOW)
    earlier = NOW - timedelta(days=2)
    desk.mutate("alice", {"action": "checkpoint", "request_id": "last"}, earlier)
    snapshot = desk.state("alice")
    assert snapshot["checkpoint"] == earlier.isoformat()
    assert snapshot["cursor"] == "extra"
    assert snapshot["lots"] == {"week": "底仓", "extra": "增量"}
    assert not snapshot["actions"]
    assert desk.state("bob") == empty
    assert store.get_task("alice", "week") == task
    assert len(store.events("alice", "week")) == 1
    backup = store.backup(tmp_path / "offline")
    with ResearchStore.open(backup, "lab") as restored:
        assert DeskStore(restored).state("alice") == snapshot
        assert DeskStore(restored).state("bob") == empty
        assert restored.get_task("alice", "week") == task


def test_reading_and_checkpoints_do_not_confirm_or_reopen(store):
    desk = DeskStore(store)
    task = create(store)
    confirm = desk.mutate("alice", decision("confirm", task), NOW)
    assert confirm["scope"] == "delivery:0"
    desk.mutate("alice", {"action": "resume", "task_id": "week", "request_id": "read"}, NOW)
    checkpoint = {"action": "checkpoint", "request_id": "progress"}
    first = desk.mutate("alice", checkpoint, NOW)
    assert desk.mutate("alice", checkpoint, NOW + timedelta(days=1)) == first
    with pytest.raises(Conflict):
        desk.mutate("alice", checkpoint | {"request_id": "past"}, NOW - timedelta(days=1))
    state = desk.state("alice")
    assert state["cursor"] == "week" and state["checkpoint"] == NOW.isoformat()
    assert state["actions"] == [confirm]
    assert store.get_task("alice", "week") == task


def test_watchlist_upserts_and_removal_are_independent_of_tasks(store):
    desk = DeskStore(store)
    create(store)
    added = desk.mutate("alice", WATCH, NOW)
    desk.mutate("bob", WATCH, NOW)
    amended = WATCH | {"request_id": "change", "label": "BTC", "group_name": "长期"}
    desk.mutate("alice", amended, NOW)
    assert desk.state("alice")["watchlist"] == [
        {"instrument": WATCH["instrument"], "label": "BTC", "group_name": "长期"}
    ]
    desk.mutate(
        "alice", {"action": "unwatch", "instrument": WATCH["instrument"], "request_id": "del"}, NOW
    )
    assert desk.mutate("alice", WATCH, NOW) == added
    assert desk.state("alice")["watchlist"] == []
    assert desk.state("bob")["watchlist"][0]["label"] == "模拟现货"
    assert store.get_task("alice", "week")["status"] == "pending"
    with pytest.raises(Conflict):
        desk.mutate("alice", WATCH | {"group_name": "其他"}, NOW)


def test_decision_applies_to_one_signal_not_future_corrections(store):
    desk = DeskStore(store)
    first = check(store, create(store), BTC["spot"])
    confirmed = desk.mutate("alice", decision("confirm", first, note="已对照周线"), NOW)
    assert confirmed["scope"] == f"alert:{first['version']}"
    updated = BTC["spot"] | {
        "revision": 4,
        "last": "102",
        "observed_at": "2025-01-14T02:10:00Z",
        "available_at": "2025-01-14T02:11:00Z",
    }
    second = check(store, first, updated)
    (alert,) = store.alerts("alice")
    assert DeskStore.scope(second, alert) == confirmed["scope"]
    assert desk.mutate("alice", decision("confirm", first, note="已对照周线"), NOW) == confirmed
    with pytest.raises(Conflict):
        desk.mutate("alice", decision("confirm", first, "wrong-version"), NOW)
    amendment = check(store, second, updated | {"revision": 5, "close": "99"})
    assert not store.alerts("alice")
    assert DeskStore.scope(amendment, None) == f"delivery:{amendment['delivery_version']}"
    reissued = check(store, amendment, updated | {"revision": 6})
    (alert,) = store.alerts("alice")
    assert DeskStore.scope(reissued, alert) != confirmed["scope"]
    assert desk.state("alice")["actions"] == [confirmed]


def test_overlapping_ids_do_not_share_notes_versions_or_bookmarks(store):
    alice = create(store)
    desk = DeskStore(store)
    note = decision("opinion", alice, note="只给本人看")
    desk.mutate("alice", note, NOW)
    for other in (
        note,
        {"action": "label", "request_id": "label", "task_id": "week", "lot": "A"},
        {"action": "resume", "request_id": "resume", "task_id": "week"},
    ):
        with pytest.raises(NotFound):
            desk.mutate("bob", other, NOW)
    bob = create(store, "bob")
    desk.mutate("bob", decision("opinion", bob, note="另一个人的笔记"), NOW)
    assert desk.state("bob")["actions"][0]["note"] == "另一个人的笔记"
    assert desk.state("alice")["actions"][0]["note"] == "只给本人看"
    assert not desk.state("bob")["lots"] and desk.state("bob")["cursor"] is None


def test_decisions_are_append_only_and_snooze_expiry_does_not_break_retry(store):
    task = create(store)
    desk = DeskStore(store)
    after = "2025-02-03T21:00:00+08:00"
    snooze = decision("snooze", task, until=after, note="稍后看")
    first = desk.mutate("alice", snooze, NOW)
    assert first["until"] == (NOW + timedelta(hours=1)).isoformat()
    assert desk.mutate("alice", snooze, NOW + timedelta(days=1)) == first
    for offset in (-1, 0):
        until = NOW + timedelta(seconds=offset)
        with pytest.raises(Conflict):
            desk.mutate("alice", decision("snooze", task, "too-early", until=until), NOW)
    for invalid in (
        decision("snooze", task, until="2025-02-04T00:00:00"),
        decision("opinion", task, note="  "),
        decision("confirm", task, owner="bob"),
    ):
        with pytest.raises(ValueError):
            desk.mutate("alice", invalid, NOW)
    for action in ("request_evidence", "opinion", "reopen", "confirm"):
        desk.mutate("alice", decision(action, task, note=action), NOW)
    actions = desk.state("alice")["actions"]
    assert [r["action"] for r in actions] == [
        "confirm",
        "reopen",
        "opinion",
        "request_evidence",
        "snooze",
    ]
    assert all(r["version"] == task["version"] for r in actions)
    assert store.get_task("alice", "week") == task


def test_atomic_command_failure_and_cross_thread_retries(store):
    task = create(store)
    desk = DeskStore(store)
    with store._access(write=True) as db:
        db.execute(
            """CREATE TRIGGER reject_watch BEFORE INSERT ON desk_changes WHEN NEW.action='watch'
               BEGIN SELECT RAISE(ABORT,'mock journal error'); END"""
        )
    with pytest.raises(StoreError):
        desk.mutate("alice", WATCH, NOW)
    assert not desk.state("alice")["watchlist"]

    def reply(n):
        return desk.mutate("alice", decision("confirm", task), NOW + timedelta(seconds=n))

    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(reply, range(8)))
    assert all(r == replies[0] for r in replies)
    assert desk.state("alice")["actions"] == [replies[0]]
