"""Verify calendar reminders against a temporary offline workspace."""

from datetime import UTC, datetime

import pytest

from cagent_os.research.contracts import fingerprint
from cagent_os.research.g1_agenda import Agenda, Change, DatedItem, Reschedule
from cagent_os.research.g1_calendar import Calendar
from cagent_os.research.store import Conflict, ResearchStore


def test_public_event_remains_unique_per_owner_after_edit_done_and_restart(tmp_path):
    now = datetime(2027, 1, 26, tzinfo=UTC)
    calendar = Calendar(tmp_path / "calendar.json")
    first, second = calendar.snapshot(now)["events"][:2]
    assert first["date"] == second["date"]
    assert first["calendar_key"] != second["calendar_key"]
    reminder = DatedItem(
        action="add", request_id="schedule", expected_version=0,
        calendar_key=first["calendar_key"], title="先核对原件", kind="review", due="2027-01-26",
    )
    root = tmp_path / "lab"
    with ResearchStore.create(root, "lab") as store:
        agenda = Agenda(store)
        receipt = agenda.submit("a", reminder)
        agenda.submit("a", Reschedule(
            action="move", item_id=1, request_id="move", expected_version=1, due="2027-01-28"
        ))
        agenda.submit("a", Change(action="done", item_id=1, request_id="done", expected_version=2))

    with ResearchStore.open(root, "lab") as store:
        agenda = Agenda(store)
        assert agenda.submit("a", reminder) == receipt
        duplicate = reminder.model_copy(update={"expected_version": 3, "request_id": "again"})
        with pytest.raises(Conflict, match="已加入待办"):
            agenda.submit("a", duplicate)
        (item,) = agenda.read("a")["items"]
        assert item["calendar_key"] == calendar.snapshot(now)["events"][0]["calendar_key"]
        assert item["done"] and item["due"] == "2027-01-28"
        other = duplicate.model_copy(update={"calendar_key": second["calendar_key"]})
        assert agenda.submit("a", other)["version"] == 4
        assert agenda.submit("b", reminder) == receipt


def test_unlinked_reminders_keep_original_receipts_and_can_share_dates(tmp_path):
    original = {
        "action": "add", "request_id": "manual", "expected_version": 0, "title": "复核", "kind": "review",
        "task_id": None, "due": "2027-01-26",
    }
    with ResearchStore.create(tmp_path / "lab", "lab") as store:
        agenda = Agenda(store)
        agenda.submit("a", DatedItem(**original))
        with store._access() as db:
            digest = db.execute("SELECT digest FROM g1_agenda").fetchone()[0]
        assert digest == fingerprint(original)
        assert "calendar_key" not in agenda.read("a")["items"][0]
        assert agenda.submit("a", DatedItem(**original, calendar_key=None))["version"] == 1
        other = original | {"request_id": "second", "expected_version": 1}
        assert agenda.submit("a", DatedItem(**other))["version"] == 2
