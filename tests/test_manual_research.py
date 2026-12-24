"""A watchlist question can be followed up without an automatic signal."""

from datetime import UTC, datetime, timedelta

from test_research_e2e import client, get, login, send
from test_workbench_acceptance import act

from cagent_os.research.store import ResearchStore


def test_personal_question_can_be_scheduled_without_changing_numerical_rules(tmp_path):
    a, b = login("alice"), login("bob")
    root = tmp_path / "workbench"
    spec = {
        "kind": "manual",
        "instrument": "NASDAQ:CRWV",
        "question": "新增机房是否按时验收？",
        "judgment": "需要客户签字，融资不是验收。",
        "lot": "后加批次",
    }
    with ResearchStore.create(root, "personal") as store, client(store) as h:
        for _ in range(2):
            send(h, a, "create", "power", "create", spec=spec)
        send(h, a, "start", "power", "start", expected_version=1, expected=409)
        item = get(h, a, "/desk/power")
        assert item["lot"] == spec["lot"] and item["queue"] == "review"
        assert item["target"]["question"] == spec["question"]
        get(h, b, "/desk/power", 404)
        assert not get(h, a, "/alerts")
        act(h, a, "resume", "open", task_id="power")
        act(h, a, "request_evidence", "gap", task_id="power", expected_version=1, note="待取回验收文件")
        assert get(h, a, "/desk/power")["has_gap"]
        future = datetime.now(UTC) + timedelta(days=2)
        act(h, a, "snooze", "delay", task_id="power", expected_version=1, until=future.isoformat())
    with ResearchStore.open(root, "personal") as store, client(store) as h:
        d = get(h, a, "/desk")
        assert len(d["items"]) == 1 and d["cursor"] == "power"
        assert d["items"][0]["queue"] == "snoozed"
        assert d["items"][0]["has_gap"]
        assert not get(h, a, "/alerts")
        safe = str(get(h, a, "/desk?independent=true"))
        for key in ("question", "judgment", "lot"):
            assert spec[key] not in safe
