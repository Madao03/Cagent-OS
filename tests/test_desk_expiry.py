"""Observe the local desk against an external test clock. No scheduler or live feeds."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cagent_os.research import store as store_module
from cagent_os.research.desk_store import DeskStore
from cagent_os.research.service import ResearchSession, command_schema
from cagent_os.research.store import ResearchStore
from cagent_os.research.workbench import Workbench

BTC = json.loads(
    (Path(__file__).resolve().parents[1] / "examples/phase1/btc.json").read_text(encoding="utf-8")
)
START = datetime(2025, 1, 14, 2, 0, tzinfo=UTC)
RETURN = START + timedelta(days=2)
OWNER = "demo-test"


@pytest.fixture
def clock(monkeypatch):
    # The same clock stamps the synthetic receipts and drives the view's now parameter.
    ticks = [START]
    monkeypatch.setattr(store_module, "_now", lambda: ticks[0].isoformat())

    def set_time(instant):
        ticks[0] = instant
        return instant

    return set_time


def board(store):
    return Workbench(ResearchSession(store, OWNER), DeskStore(store))


def check(desk, tid, source):
    store = desk.store
    version = store.get_task(OWNER, tid)["version"]
    current = store.start(OWNER, tid, f"start-{version}", version)
    return desk.session.execute(
        command_schema.validate_python(
            {
                "action": "submit",
                "task_id": tid,
                "request_id": f"submit-{version}",
                "run_id": current["run_id"],
                "expected_version": current["version"],
                "evidence": source,
                "as_of": source["available_at"],
            }
        )
    )


def closed_week(desk, tid="week"):
    desk.store.create_task(OWNER, tid, BTC["plan"], "create")
    return check(desk, tid, BTC["spot"])


def test_snooze_expires_at_the_exact_instant_without_a_write(tmp_path, clock):
    with ResearchStore.create(tmp_path, "test") as store:
        desk = board(store)
        initial = closed_week(desk)
        desk.state.mutate(
            OWNER,
            {
                "action": "snooze",
                "task_id": "week",
                "expected_version": initial["version"],
                "request_id": "after-48-hours",
                "until": "2025-01-16T10:00:00+08:00",
            },
            START,
        )
        changes = store._db.total_changes
        for instant, expected in (
            (RETURN - timedelta(microseconds=1), "snoozed"),
            (RETURN, "review"),
            (RETURN + timedelta(days=1), "review"),
        ):
            today = desk.read(now=clock(instant))
            detail = desk.read(task_id="week", now=instant)
            assert today["counts"][expected] == 1
            assert today["items"][0]["queue"] == detail["queue"] == expected
            assert detail["active_alert"] and detail["scope"] == f"alert:{initial['version']}"
        assert store._db.total_changes == changes
        assert len(store.alerts(OWNER)) == 1


def test_new_quote_retains_first_trigger_until_close_actually_changes(tmp_path, clock):
    with ResearchStore.create(tmp_path, "test") as store:
        desk = board(store)
        first = closed_week(desk)
        quote = BTC["spot"] | {
            "last": "102",
            "observed_at": "2025-01-14T02:03:00Z",
            "available_at": "2025-01-14T02:04:00Z",
            "revision": 4,
        }
        clock(START + timedelta(minutes=4))
        refreshed = check(desk, "week", quote)
        for view in (desk.read(now=RETURN)["items"][0], desk.read(task_id="week", now=RETURN)):
            assert view["last_trigger"]["version"] == first["version"]
            assert datetime.fromisoformat(view["last_trigger"]["at"]) == START
            assert view["last_verified"]["version"] == refreshed["version"]
            assert view["latest_observation"]["value"] == "102"
            assert view["latest_observation"]["still_above"] is True

        clock(START + timedelta(minutes=5))
        changed = check(desk, "week", quote | {"revision": 5, "close": "103"})
        after = desk.read(task_id="week", now=RETURN)
        assert after["last_trigger"]["version"] == changed["version"]
        original = desk.session.replay("week", version=first["version"])
        assert original["outcome"]["value"] == "101" and original["reproduced"]


def test_two_lots_survive_reopen_and_confirmed_signal_still_reports_a_gap(tmp_path, clock):
    with ResearchStore.create(tmp_path, "test") as store:
        desk = board(store)
        for tid, lot in (("base", "原仓"), ("second", "增量仓")):
            closed_week(desk, tid)
            desk.state.mutate(
                OWNER,
                {"action": "label", "task_id": tid, "lot": lot, "request_id": f"lot-{tid}"},
                START,
            )
        desk.state.mutate(
            OWNER,
            {
                "action": "confirm",
                "request_id": "confirmed",
                "task_id": "base",
                "expected_version": store.get_task(OWNER, "base")["version"],
                "note": "只确认原仓",
            },
            START,
        )
        desk.state.mutate(OWNER, {"action": "checkpoint", "request_id": "checkpoint"}, START)
        clock(START + timedelta(minutes=10))
        missing = BTC["perp"] | {"revision": 4, "available_at": "2025-01-14T02:10:00Z"}
        check(desk, "base", missing)

    with ResearchStore.open(tmp_path, "test") as restored:
        desk = board(restored)
        today = desk.read(now=clock(RETURN))
        rows = {item["task_id"]: item for item in today["items"]}
        assert set(rows) == {"base", "second"}
        assert rows["base"]["lot"] == "原仓" and rows["second"]["lot"] == "增量仓"
        assert rows["base"]["target"] == rows["second"]["target"]
        assert rows["base"]["scope"] == rows["second"]["scope"]
        assert rows["base"]["updated"] and not rows["second"]["updated"]
        assert today["counts"]["gaps"] == today["counts"]["confirmed"] == today["counts"]["review"] == 1
        for item in (rows["base"], desk.read(task_id="base", now=RETURN)):
            assert item["queue"] == "confirmed" and item["has_gap"]
            assert item["latest_attempt"]["outcome"]["code"] == "wrong_instrument"
            assert item["last_verified"]["outcome"]["value"] == "101"
            assert item["latest_observation"]["value"] == "97"
        assert rows["second"]["queue"] == "review" and not rows["second"]["has_gap"]
        assert rows["second"]["disposition"] is None
        assert len(desk.read(task_id="base", now=RETURN)["actions"]) == 1
        assert desk.read(task_id="second", now=RETURN)["actions"] == []


def test_reading_another_case_does_not_move_cursor_checkpoint_or_disposition(tmp_path, clock):
    with ResearchStore.create(tmp_path, "test") as store:
        desk = board(store)
        closed_week(desk, "first")
        closed_week(desk, "second")
        desk.state.mutate(OWNER, {"action": "resume", "request_id": "open", "task_id": "first"}, START)
        desk.state.mutate(OWNER, {"action": "checkpoint", "request_id": "ack"}, START)
        profile = desk.state.state(OWNER)
        events = store.events(OWNER, "second")
        changes = store._db.total_changes

        for _ in range(2):
            assert desk.read(task_id="second", now=clock(RETURN))["queue"] == "review"
            assert "disposition" not in desk.read(task_id="second", independent=True, now=RETURN)
            assert desk.session.replay("second")["reproduced"]
            assert desk.read(now=RETURN)["counts"]["review"] == 2

        assert desk.state.state(OWNER) == profile
        assert profile["actions"] == [] and profile["cursor"] == "first"
        assert profile["checkpoint"] == START.isoformat()
        assert store.events(OWNER, "second") == events
        assert store._db.total_changes == changes
