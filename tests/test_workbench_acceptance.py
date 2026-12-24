"""Phase 2A black-box acceptance through the mounted API and a temporary workspace."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from test_research_e2e import API, BTC, MU, client, get, login, run, send

from cagent_os.research.store import ResearchStore


def act(http, user, action, request_id, *, expected=200, **fields):
    response = http.post(
        API + "/desk/actions",
        headers=user,
        json=dict(action=action, request_id=request_id, **fields),
    )
    assert response.status_code == expected, response.text
    return response.json()


def decide(http, user, task, action, key, note, **extra):
    return act(
        http,
        user,
        action,
        key,
        task_id=task["task_id"],
        expected_version=task["version"],
        note=note,
        **extra,
    )


def by_id(http, user):
    board = get(http, user, "/desk")
    tasks = {item["task_id"]: item for item in board["items"]}
    assert len(tasks) == len(board["items"])
    return tasks


@pytest.fixture
def http(tmp_path):
    with ResearchStore.create(tmp_path / "workspace", "acceptance") as store, client(store) as app:
        yield app


def test_personal_desk_resume_and_watchlist_survive_reopen(tmp_path):
    root = tmp_path / "workspace"
    actor, other = login("alice"), login("bob")
    watch = {"instrument": "NASDAQ:MU", "label": "美光", "group_name": "存储"}
    with ResearchStore.create(root, "acceptance") as store, client(store) as h:
        get(h, {}, "/desk", 401)
        act(h, {}, "watch", "unauth", expected=401, **watch)
        act(h, actor, "watch", "foreign", owner="bob", expected=422, **watch)
        for _ in range(2):
            act(h, actor, "watch", "watch", **watch)
        act(h, actor, "watch", "watch", expected=409, **dict(watch, label="另一个名字"))
        send(h, actor, "create", "mu", "create", spec=MU["plan_a"])
        act(h, actor, "resume", "read", task_id="mu")
        assert get(h, actor, "/desk")["checkpoint"] is None
        act(h, actor, "checkpoint", "ack")
        point = get(h, actor, "/desk")["checkpoint"]
        assert point and datetime.fromisoformat(point).tzinfo is not None
        get(h, other, "/desk/mu", 404)
        get(h, other, "/desk/mu?independent=true", 404)
        act(h, other, "resume", "read", task_id="mu", expected=404)
        act(h, other, "label", "tag", task_id="mu", lot="增量", expected=404)

    with ResearchStore.open(root, "acceptance") as store, client(store) as h:
        board = get(h, login("alice"), "/desk")
        assert board["cursor"] == "mu" and board["checkpoint"] == point
        assert board["items"][0]["queue"] == "pending"
        (record,) = board["watchlist"]
        assert watch.items() <= record.items()
        theirs = get(h, other, "/desk")
        assert not theirs["items"] and not theirs["watchlist"] and not theirs["actions"]
        assert theirs["checkpoint"] is None and theirs["cursor"] is None
        act(h, actor, "unwatch", "remove", instrument=watch["instrument"])
        assert get(h, actor, "/desk")["watchlist"] == []
        assert set(by_id(h, actor)) == {"mu"}


def test_same_rule_two_lots_and_two_researchers_have_independent_dispositions(http):
    a, b = login("alice"), login("bob")
    for who, key, label in ((a, "base", "原仓"), (a, "extra", "增量仓"), (b, "base", "另一人")):
        task = send(http, who, "create", key, "create-" + key, spec=MU["plan_b"])
        act(http, who, "label", "lot-" + key, task_id=key, lot=label)
        run(http, who, task, MU["table"], key)
    desk = by_id(http, a)
    assert {key: value["lot"] for key, value in desk.items()} == {"base": "原仓", "extra": "增量仓"}
    assert all(item["queue"] == "review" for item in desk.values())
    choice = get(http, a, "/context?instrument=NASDAQ:MU")
    assert choice["state"] == "choose" and {t["task_id"] for t in choice["options"]} == set(desk)

    for _ in range(2):
        decide(http, a, desk["extra"], "confirm", "accepted", "增量仓维持判断")
    detail = get(http, a, "/desk/extra")
    assert detail["queue"] == "confirmed"
    assert len([item for item in detail["actions"] if item["action"] == "confirm"]) == 1
    assert by_id(http, a)["base"]["queue"] == "review"
    assert [alert["task_id"] for alert in get(http, a, "/alerts")] == ["base"]
    assert get(http, b, "/desk/base")["lot"] == "另一人"
    assert by_id(http, b)["base"]["queue"] == "review"
    assert "增量仓维持判断" not in json.dumps(get(http, b, "/desk"), ensure_ascii=False)
    decide(http, a, detail, "reopen", "again", "重新复核成本")
    assert by_id(http, a)["extra"]["queue"] == "review"
    assert {alert["task_id"] for alert in get(http, a, "/alerts")} == {"base", "extra"}


def test_independent_view_withholds_judgment_threshold_and_disposition(http):
    a = login("alice")
    created = send(http, a, "create", "mu", "create", spec=MU["plan_b"])
    run(http, a, created, MU["table"], "verify")
    item = get(http, a, "/desk/mu")
    decide(http, a, item, "opinion", "personal", "尚未比较同行成本")
    detail = get(http, a, "/desk/mu")
    assert detail["spec"]["judgment"] == MU["plan_b"]["judgment"]
    assert any(x.get("note") == "尚未比较同行成本" for x in detail["actions"])
    assert detail["queue"] == "review"
    decide(http, a, detail, "confirm", "confirm", "私人仓位维持")
    independent = get(http, a, "/desk/mu?independent=true")
    board = get(http, a, "/desk?independent=true")
    assert board["items"] == [independent]
    assert independent["instrument"] == "NASDAQ:MU"
    assert independent["last_verified"]["outcome"]["value"] == "59"
    raw = json.dumps(board, ensure_ascii=False)
    for secret in (
        MU["plan_b"]["judgment"],
        "59.5",
        "尚未比较同行成本",
        "私人仓位维持",
        '"threshold"',
        '"route"',
        '"judgment"',
        '"confirmed"',
        '"triggered"',
    ):
        assert secret not in raw


def test_real_gap_survives_reading_then_correct_table_changes_only_matching_users(http):
    a, b = login("alice"), login("bob")
    for who, spec, expected in ((a, MU["plan_a"], "quiet"), (b, MU["plan_b"], "review")):
        created = send(http, who, "create", "mu", "create", spec=spec)
        run(http, who, created, MU["gaap"], "wrong")
        missing = get(http, who, "/desk/mu")
        assert missing["queue"] == "gap" and missing["last_verified"] is None
        decide(http, who, missing, "request_evidence", "ask", "需要非 GAAP 原表")
        act(http, who, "checkpoint", "read")
        gap = by_id(http, who)["mu"]
        assert gap["queue"] == "gap"
        run(http, who, gap, MU["table"], "fixed")
        resolved = get(http, who, "/desk/mu")
        assert resolved["queue"] == expected and resolved["last_verified"]["outcome"]["value"] == "59"
        decide(http, who, gap, "confirm", "obsolete", "不能确认旧版本", expected=409)
        pointer = resolved["delivery_version"]
        prior = get(http, who, f"/tasks/mu/replay?version={pointer}")
        assert prior["reproduced"] and prior["outcome"]["route"] == expected
    assert by_id(http, a)["mu"]["queue"] == "quiet"
    assert by_id(http, b)["mu"]["queue"] == "review"


def test_weekly_trigger_latest_price_and_coverage_gap_are_separate(http):
    a = login("alice")
    task = send(http, a, "create", "week", "create", spec=BTC["plan"])
    active = run(http, a, task, BTC["intraday"], "early")
    assert by_id(http, a)["week"]["queue"] == "waiting"
    closed = run(http, a, active, BTC["spot"], "closed")
    missing = dict(
        BTC["perp"],
        revision=4,
        published_at="2025-01-14T02:02:00Z",
        received_at="2025-01-14T02:03:00Z",
        available_at="2025-01-14T02:04:00Z",
    )
    run(http, a, closed, missing, "wrong")
    act(http, a, "checkpoint", "read")
    for item in (by_id(http, a)["week"], get(http, a, "/desk/week")):
        assert item["queue"] == "review" and item["has_gap"]
        assert item["latest_attempt"]["outcome"]["route"] == "gap"
        assert item["last_verified"]["outcome"]["value"] == "101"
        assert item["latest_observation"]["value"] == "97"
        assert item["latest_observation"]["still_above"] is False


@pytest.mark.parametrize("action,queue", [("confirm", "confirmed"), ("snooze", "snoozed")])
def test_new_quote_preserves_disposition_but_corrected_close_reopens(http, action, queue):
    a = login("alice")
    task = send(http, a, "create", "week", "create", spec=BTC["plan"])
    closed = run(http, a, task, BTC["spot"], "closed")
    extra = {"until": (datetime.now(UTC) + timedelta(days=1)).isoformat()} if action == "snooze" else {}
    if action == "snooze":
        decide(http, a, closed, action, "expired", "过期", until="2000-01-01T00:00:00Z", expected=409)
        assert by_id(http, a)["week"]["queue"] == "review"
    decide(http, a, closed, action, "mine", "等待新依据", **extra)
    saved = by_id(http, a)["week"]
    assert saved["queue"] == queue
    assert get(http, a, "/alerts") == []
    quote = dict(
        BTC["spot"],
        revision=4,
        last="102",
        observed_at="2025-01-14T02:03:00Z",
        published_at="2025-01-14T02:04:00Z",
        received_at="2025-01-14T02:05:00Z",
        available_at="2025-01-14T02:06:00Z",
    )
    run(http, a, saved, quote, "quote")
    latest = get(http, a, "/desk/week")
    assert latest["queue"] == queue and latest["latest_observation"]["value"] == "102"
    corrected = dict(
        quote,
        revision=5,
        close="103",
        published_at="2025-01-14T02:07:00Z",
        received_at="2025-01-14T02:08:00Z",
        available_at="2025-01-14T02:09:00Z",
    )
    run(http, a, latest, corrected, "corrected")
    assert get(http, a, "/desk/week")["queue"] == "review"
    assert by_id(http, a)["week"]["last_verified"]["outcome"]["value"] == "103"


def test_duplicate_delivery_replay_and_cancel_preserve_history(http):
    user = login("alice")
    task = send(http, user, "create", "mu", "create", spec=MU["plan_b"])
    delivered = run(http, user, task, MU["table"], "first")
    run(http, user, delivered, MU["table"], "repeat")
    item = get(http, user, "/desk/mu")
    assert item["version"] > item["delivery_version"] == delivered["version"]
    assert item["latest_attempt"]["kind"] == "duplicate"
    assert len(get(http, user, "/alerts")) == 1
    send(http, user, "cancel", "mu", "cancel", expected_version=item["version"])
    assert by_id(http, user)["mu"]["queue"] == "cancelled"
    assert not get(http, user, "/alerts")
    assert get(http, user, f"/tasks/mu/replay?version={item['delivery_version']}")["reproduced"]


def test_same_observation_time_different_prices_stays_unknown_until_new_quote(http):
    user = login("alice")
    task = send(http, user, "create", "week", "create", spec=BTC["plan"])
    closed = run(http, user, task, BTC["spot"], "first")
    conflicting = dict(
        BTC["spot"],
        revision=4,
        last="102",
        published_at="2025-01-14T02:04:00Z",
        received_at="2025-01-14T02:05:00Z",
        available_at="2025-01-14T02:06:00Z",
    )
    run(http, user, closed, conflicting, "conflict")
    detail = get(http, user, "/desk/week")
    assert detail["queue"] == "review" and detail["has_gap"]
    assert detail["latest_observation"]["value"] is None
    assert detail["latest_observation"]["conflict"] is True
    assert detail["last_verified"]["outcome"]["value"] == "101"
    newer = dict(conflicting, revision=5, observed_at="2025-01-14T02:03:00Z")
    run(http, user, detail, newer, "newer")
    fresh = by_id(http, user)["week"]
    assert fresh["latest_observation"]["value"] == "102" and not fresh["has_gap"]
    assert len(get(http, user, "/alerts")) == 1


def test_blank_opinion_rejected_without_consuming_request_id(http):
    actor = login("alice")
    task = send(http, actor, "create", "mu", "init", spec=MU["plan_a"])
    decide(http, actor, task, "opinion", "note", " 　 ", expected=422)
    assert not get(http, actor, "/desk/mu")["actions"]
    decide(http, actor, task, "opinion", "note", "先查看存货变化")
    (entry,) = get(http, actor, "/desk/mu")["actions"]
    assert entry["note"] == "先查看存货变化"


def test_independent_list_and_detail_do_not_reveal_custom_lot(http):
    actor = login("alice")
    send(http, actor, "create", "mu", "init", spec=MU["plan_b"])
    private_label = "私人风控账户 · 加仓批次"
    act(http, actor, "label", "private", task_id="mu", lot=private_label)
    assert get(http, actor, "/desk/mu")["lot"] == private_label
    for path in ("/desk", "/desk/mu"):
        independent = get(http, actor, path + "?independent=true")
        assert private_label not in json.dumps(independent, ensure_ascii=False)
