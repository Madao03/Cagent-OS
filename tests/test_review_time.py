"""Time, replay and commit regressions using the repository's synthetic weekly bars."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from cagent_os.research.contracts import evidence_schema, plan_schema
from cagent_os.research.service import ResearchSession, command_schema
from cagent_os.research.store import Conflict, NotFound, ResearchStore
from cagent_os.research.verify import snapshot, verify

BTC = json.loads(
    (Path(__file__).resolve().parents[1] / "examples/phase1/btc.json").read_text(encoding="utf8")
)


def command(user, action, tag, **fields):
    return user.execute(
        command_schema.validate_python(
            {"action": action, "task_id": "week", "request_id": tag, **fields}
        )
    )


def setup_user(store, owner="A"):
    user = ResearchSession(store, owner)
    command(user, "create", "new", spec=BTC["plan"])
    return user


def submission(user, source, tag):
    active = command(user, "start", f"s-{tag}", expected_version=user.resume("week")["version"])
    return {
        "run_id": active["run_id"],
        "expected_version": active["version"],
        "evidence": source,
        "as_of": source["available_at"],
    }


def deliver(user, source, tag):
    return command(user, "submit", tag, **submission(user, source, tag))


def correction(revision, **fields):
    return {
        **BTC["spot"],
        "revision": revision,
        "published_at": "2025-01-14T02:04:00Z",
        "received_at": "2025-01-14T02:04:01Z",
        "available_at": "2025-01-14T02:05:00Z",
        **fields,
    }


@pytest.mark.parametrize("sample", ["intraday", "perp"])
def test_earlier_incomplete_check_releases_worker_without_rewinding(tmp_path, sample):
    with ResearchStore.create(tmp_path, "lab") as store:
        user = setup_user(store)
        original = deliver(user, BTC["spot"], "close")
        stale = submission(user, BTC[sample], "old")
        for _ in range(2):
            with pytest.raises(Conflict):
                command(user, "submit", "old", **stale)
        assert len(store.events("A", "week")) == 5
        assert store.events("A", "week")[-1]["kind"] == "stale"

    with ResearchStore.open(tmp_path, "lab") as store:
        restored = ResearchSession(store, "A")
        task = store.get_task("A", "week", compact=True)
        assert task["status"] == "completed" and task["run_id"] is None
        assert task["delivery_version"] == original["version"] < task["version"]
        assert task["outcome"]["route"] == "review" and task["evidence"]["revision"] == 3
        assert len(store.alerts("A")) == 1
        assert restored.replay("week")["reproduced"]
        assert restored.replay("week")["version"] == original["version"]
        snapshot = store.timeline("A", "week")
        assert snapshot["latest_attempt"]["kind"] == "stale"
        assert snapshot["latest_attempt"]["revision"] == BTC[sample]["revision"]
        assert snapshot["last_verified"]["version"] == original["version"]
        assert snapshot["latest_observation"]["value"] == "97"
        assert [x["kind"] for x in store.history("A", "week", include_stale=True)] == [
            "finished",
            "stale",
        ]
        # Manual continuation remains possible after the failed worker.
        assert deliver(restored, correction(4), "continue")["status"] == "completed"


def test_real_gap_does_not_erase_prior_signal_or_count_as_a_quote(tmp_path):
    with ResearchStore.create(tmp_path, "lab") as store:
        user = setup_user(store)
        assert all(x is None for x in store.timeline("A", "week").values())
        triggered = deliver(user, BTC["spot"], "close")
        sample = correction(4, closed=False, observed_at="2025-01-14T02:03:00Z", last="120")
        missing = deliver(user, sample, "missing")
        assert missing["status"] == "gap"
        view = store.timeline("A", "week")
        assert view["latest_attempt"]["outcome"]["route"] == "gap"
        assert view["last_verified"]["version"] == triggered["version"]
        assert view["latest_observation"]["value"] == "97"
        (alert,) = store.alerts("A")
        assert alert["current_status"] == "gap"
        assert alert["outcome"]["current"] == view["latest_observation"]
        with pytest.raises(NotFound):
            store.timeline("B", "week")


def test_close_can_be_corrected_independently_of_latest_observation(tmp_path):
    with ResearchStore.create(tmp_path, "lab") as store:
        user = setup_user(store)
        first = deliver(user, BTC["spot"], "close")
        # Later publication changes the confirmed close but contains an older quote.
        changed = correction(4, close="99", observed_at="2025-01-14T01:00:00Z", last="102")
        second = deliver(user, changed, "below")
        assert second["outcome"]["route"] == "quiet" and store.alerts("A") == []
        view = store.timeline("A", "week")
        assert view["last_verified"]["outcome"]["value"] == "99"
        assert view["latest_observation"]["value"] == "97"
        assert view["latest_observation"]["version"] == first["version"]
        # A newer, valid close without a quote must not drop the best available observation.
        deliver(user, correction(5, close="103", observed_at=None, last=None), "above")
        (alert,) = store.alerts("A")
        assert alert["revision"] == 5
        assert alert["outcome"]["current"] == view["latest_observation"]
        for result in (first, second):
            replay = user.replay("week", version=result["delivery_version"])
            assert replay["reproduced"] and replay["outcome"] == result["outcome"]
        assert second["outcome"]["current"]["value"] == "102"


def test_equal_timestamp_conflict_is_explicit_until_a_newer_observation(tmp_path):
    with ResearchStore.create(tmp_path, "lab") as store:
        alice, bob = setup_user(store), setup_user(store, "B")
        for user in (alice, bob):
            deliver(user, BTC["spot"], "first")
        same_time = "2025-01-14T09:59:00+08:00"
        deliver(alice, correction(4, observed_at=same_time, last="97.00"), "same")
        assert not store.timeline("A", "week")["latest_observation"]["conflict"]
        deliver(alice, correction(5, observed_at=same_time, last="102"), "conflict")
        quote = store.timeline("A", "week")["latest_observation"]
        assert quote["conflict"] and quote["value"] is None and quote["still_above"] is None
        assert [row["revision"] for row in quote["candidates"]] == [4, 5]
        (original_alert,) = store.alerts("A")
        assert original_alert["outcome"]["current"] == quote
        assert store.timeline("B", "week")["latest_observation"]["value"] == "97"
        deliver(alice, correction(6, observed_at="2025-01-14T02:03:00Z", last="103"), "newer")
        (latest,) = store.alerts("A")
        assert latest["origin_version"] == original_alert["origin_version"]
        updated = latest["outcome"]["current"]
        assert not updated["conflict"] and updated["value"] == "103" and updated["still_above"]


def test_deadline_inside_transaction_rolls_back_and_replay_skips_the_hook(tmp_path):
    with ResearchStore.create(tmp_path, "lab") as store:
        user = setup_user(store)
        draft = submission(user, BTC["spot"], "one")
        source = evidence_schema.validate_python(draft["evidence"])
        decision = verify(
            plan_schema.validate_python(BTC["plan"]),
            source,
            as_of=datetime.fromisoformat(draft["as_of"]),
        )
        args = (
            "A",
            "week",
            draft["run_id"],
            "done",
            draft["expected_version"],
            snapshot(source),
            decision,
        )
        calls = []

        def expired():
            assert store._db.in_transaction
            assert store._db.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 1
            assert store._db.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == 3
            calls.append(True)
            raise TimeoutError

        with pytest.raises(TimeoutError):
            store.finish(*args, before_commit=expired)
        assert len(store.events("A", "week")) == 2
        assert store.alerts("A") == store.history("A", "week") == []
        assert store.get_task("A", "week")["run_id"] == draft["run_id"]
        first = store.finish(*args)
        duplicate = deliver(user, BTC["spot"], "again")
        assert duplicate["version"] == 5 and duplicate["delivery_version"] == first["version"] == 3
        assert store.finish(*args, before_commit=expired) == first
        assert calls == [True]
        assert store.timeline("A", "week")["latest_attempt"]["kind"] == "duplicate"
        assert store.events("A", "week")[-1]["delivery_version"] == 3
