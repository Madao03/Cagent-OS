"""Regression probes for private time boundaries, old caches and explicit waits."""

import json
from datetime import datetime

import pytest
import test_brief_return as sample
from test_brief_projection_fix import _project

from cagent_os.research.active_brief import BriefStore, Monitor
from cagent_os.research.store import Conflict, ResearchStore

now = sample.now
OWNER = "alpha"
TASK = "financing"


def create_plan(brief, topic=TASK, **options):
    spec = sample.ManualPlan(
        kind="manual",
        instrument=sample.SYMBOL,
        question="是否如期交割？",
        lot="设备仓",
        judgment="按原期限交割",
    )
    brief.store.create_task(OWNER, TASK, spec.model_dump(), "task-fixture")
    return Monitor(task_id=TASK, symbol=sample.SYMBOL, topic=topic, **options)


def test_old_card_does_not_backdate_a_new_threshold(tmp_path, now):
    with ResearchStore.create(tmp_path / "db", sample.WORKSPACE) as store:
        b = BriefStore(store)
        plan = create_plan(b)
        sample.write_card(b, now(1), 0, "新期限待确认")
        saved = sample.write_card(b, now(2), 1, "最新已确认版本")["cards"][0]
        sample.collect(b, now(4), sample.release("late", sample.FIRST, now(3)))
        b.bind(OWNER, plan, now(5))
        b.reindex(OWNER, TASK, now(6))
        first = b.read(OWNER, now(7))
        params = first["plans"][0]["params"]
        assert params["card_id"] == saved["id"]
        assert params["confirmed_at"] == saved["at"]
        assert datetime.fromisoformat(params["bound_at"]) == now(5)
        assert first["items"][0]["rule"]["code"] == "missing_baseline"
        sample.write_card(b, now(10), 2, "后知信息不能覆盖原判断")
        sample.collect(
            b, now(11), sample.release("next", sample.SECOND, now(8)), expected="c1"
        )
        current, old = b.read(OWNER, now(12))["items"]
        assert (
            current["status"] == "review"
            and current["baseline"]["thesis"] == saved["thesis"]
        )
        assert old["status"] == "gap"
        update = sample.response(current, "decide", "revise", note="改判，核对新条款")
        b.act(OWNER, update, now(13))
        sample.collect(
            b, now(16), sample.release("third", sample.THIRD, now(15)), expected="c1"
        )
        new = b.read(OWNER, now(17))["items"][0]["baseline"]
        assert new["thesis"] == update.note and new["revision_id"] == 1
        assert "card_id" not in new and "disproof" not in new
        _, day = _project(b, now(17))
        assert day["contexts"][TASK]["judgment"] == update.note
        assert day["contexts"][TASK]["disproof"] is None
        assert day["contexts"][TASK]["waiting_for"] and TASK in day["waiting"]


@pytest.mark.parametrize("note", ["", "保留上一轮交割核对"])
def test_both_known_at_submission_survive_restart(tmp_path, now, note):
    root = tmp_path / "db"
    with ResearchStore.create(root, sample.WORKSPACE) as store:
        b = BriefStore(store)
        sample.track(b, OWNER, TASK, now())
        sample.collect(
            b,
            now(5),
            sample.release("a", sample.FIRST, now(1)),
            sample.release("b", sample.SECOND, now(2)),
        )
        _, original = b.read(OWNER, now(5))["items"]
        choice = sample.response(original, "pause", "snooze", note=note, until=now(48))
        receipt = b.act(OWNER, choice, now(5))
    with ResearchStore.open(root, sample.WORKSPACE) as store:
        b = BriefStore(store)
        assert b.act(OWNER, choice, now(6)) == receipt
        assert b.read(OWNER, now(7))["items"][1]["status"] == "waiting"
        assert b.read(OWNER, now(48))["items"][1]["status"] == "due"


def test_new_financing_cannot_supplant_a_specific_followup(tmp_path, now):
    with ResearchStore.create(tmp_path / "db", sample.WORKSPACE) as store:
        b = BriefStore(store)
        sample.track(b, OWNER, TASK, now())
        sample.collect(b, now(2), sample.release("loan", sample.FIRST, now(1)))
        (item,) = b.read(OWNER, now(3))["items"]
        b.act(
            OWNER,
            sample.response(
                item, "pause", "snooze", note="只核对六年期债权", until=now(48)
            ),
            now(3),
        )
        sample.collect(
            b, now(9), sample.release("second", sample.SECOND, now(8)), expected="c1"
        )
        new, old = b.read(OWNER, now(10))["items"]
        assert old["status"] == "waiting"
        b.act(OWNER, sample.response(new, "seen", "confirm"), now(11))
        assert b.read(OWNER, now(48))["items"][1]["status"] == "due"
        sample.collect(
            b,
            now(51),
            sample.release("loan", "融资交割已完成，期限改为五年。", now(50), 2),
            expected="c1",
        )
        latest, other, old = b.read(OWNER, now(52))["items"]
        assert [latest["status"], other["status"], old["status"]] == [
            "review",
            "confirmed",
            "superseded",
        ]
        with pytest.raises(Conflict):
            b.act(OWNER, sample.response(old, "late", "snooze", until=now(72)), now(52))


@pytest.mark.parametrize(
    "new_text", ["FY2025Q2 已完成融资。", "本次融资完成，未披露具体财季。"]
)
def test_uncertain_or_unrelated_period_same_event_does_not_end_wait(
    tmp_path, now, new_text
):
    with ResearchStore.create(tmp_path / "db", sample.WORKSPACE) as store:
        b = BriefStore(store)
        b.bind(OWNER, create_plan(b, fiscal_quarter="FY2025Q1"), now())
        sample.collect(b, now(3), sample.release("loan", "FY2025Q1 融资完成。", now(1)))
        (item,) = b.read(OWNER, now(3))["items"]
        b.act(OWNER, sample.response(item, "pause", "snooze", until=now(25)), now(4))
        sample.collect(
            b, now(8), sample.release("loan", new_text, now(7), 2), expected="c1"
        )
        assert b.read(OWNER, now(26))["items"][-1]["status"] == "due"


def test_old_confirmed_false_quiet_rechecked_once_without_rewriting_history(
    tmp_path, now
):
    root = tmp_path / "db"
    with ResearchStore.create(root, sample.WORKSPACE) as store:
        b = BriefStore(store)
        plan = create_plan(
            b, "guidance", fiscal_quarter="FY2025Q1", threshold="58", holding=True
        )
        sample.hold(b, OWNER, TASK, now(), "5")
        b.bind(OWNER, plan, now())
        text = (
            "Outlook withdrawn.\nFY2025Q1 non-GAAP gross margin guidance: 58% to 60%."
        )
        sample.collect(b, now(2), sample.release("outlook", text, now(1)))
        (item,) = b.read(OWNER, now(2))["items"]
        b.act(OWNER, sample.response(item, "old", "confirm"), now(3))
        # Recreate only the *test database's* pre-upgrade cached verdict, binding and tables.
        with store._access(write=True) as db:
            old = item["rule"] | {
                "route": "quiet",
                "code": "not_triggered",
                "value": "59",
            }
            raw = json.dumps(old)
            db.execute(
                "UPDATE brief_reviews SET result=?,draft=?", (raw, '{"status":"draft"}')
            )
            db.execute("UPDATE brief_plans SET params=json_remove(params,'$.bound_at')")
            db.execute("DROP TABLE brief_rechecks")
            db.execute("DROP TABLE brief_lots")
        snapshot = b.desk.read_boundary(OWNER)[0]
        prior = item | {"version": 1}
    with ResearchStore.open(root, sample.WORKSPACE) as store:
        b = BriefStore(store)
        (item,) = b.read(OWNER, now(5))["items"]
        assert item["rechecked"] and item["held"] and item["lot_id"] == 1
        assert item["status"] == "gap" and item["rule"]["value"] is None
        assert item["ai"]["status"] == "pending"
        assert item["actions"][0]["action"] == "confirm"
        assert b.desk.read_boundary(OWNER)[0] != snapshot
        with pytest.raises(Conflict):
            b.act(OWNER, sample.response(prior, "stale", "confirm"), now(6))
        choice = sample.response(item, "new", "confirm")
        receipt = b.act(OWNER, choice, now(6))
        assert b.act(OWNER, choice, now(7)) == receipt
    with ResearchStore.open(root, sample.WORKSPACE) as store:
        b = BriefStore(store)
        (item,) = b.read(OWNER, now(7))["items"]
        assert item["status"] == "confirmed" and len(item["actions"]) == 2
        assert item["version"] == receipt["version"]
        with store._access() as db:
            assert db.execute("SELECT result FROM brief_reviews").fetchone()[0] == raw
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
