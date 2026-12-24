"""Independent 04C HTTP acceptance against disposable, offline workspaces."""

import json
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_g1_routes import API, NOW, daily, no_provider, post
from test_g4_acceptance import DECIDE, MU

from cagent_os.research import g1_market
from cagent_os.research.g1_demo import create_goal_app
from cagent_os.research.g2_strategy import P2bConfig

BASE = API + "/g2/validation"
TRIAL = BASE + "/trial"
DECISION = BASE + "/decision"
ACT = API + "/g2/act"
RUN = API + "/g2/run"
TRY = {"request_id": "parallel", "expected_version": 1, "wait_days": 3}
ADOPT = {
    "request_id": "confirm",
    "expected_version": 1,
    "trial": 1,
    "action": "adopt",
    "reason": "甲的模拟观察期修订",
}
KEEP = ADOPT | {"action": "keep", "reason": "证据覆盖不足，保留十天"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(g1_market, "_fetch", no_provider)


@contextmanager
def exercise(root):
    app, key = create_goal_app(root, validation_demo=True, clock=lambda: NOW)
    with TestClient(app) as client:

        def login(actor):
            result = post(
                client, {}, API + "/demo/session", {"actor": actor, "key": key}
            )
            return {"Authorization": "Bearer " + result["token"]}

        yield client, login("a"), login("b")


@pytest.fixture
def lab(tmp_path):
    with exercise(tmp_path / "book") as users:
        yield users


def report(client, actor, edition=1, *, missing=False, expected=200):
    path = f"{BASE}/{edition}" + ("/missing" if missing else "")
    r = client.get(path, headers=actor)
    assert r.status_code == expected, r.text[:300]
    if expected == 200:
        assert "no-store" in r.headers["cache-control"]
    return r.json()


def groups(record):
    return {g["key"]: g for g in record["comparison"]["groups"]}


def test_authentication_and_no_actor_or_rule_injection(lab):
    client, a, _ = lab
    for suffix in ("/1", "/1/missing"):
        assert client.get(BASE + suffix + "?owner=demo-b", headers=a).status_code == 422
        for headers in (
            {},
            {"X-Principal-Id": "demo-a"},
            {"Authorization": "Bearer forged"},
        ):
            assert client.get(BASE + suffix, headers=headers).status_code == 401
    for endpoint, body in ((TRIAL, TRY), (DECISION, ADOPT)):
        post(client, {}, endpoint, body, 401)
        post(client, a, endpoint + "?owner=demo-b", body, 422)
        for extra in (
            {"owner": "demo-b"},
            {"cost_bps": 0},
            {"at": NOW.isoformat()},
            {"source": "sample"},
        ):
            post(client, a, endpoint, body | extra, 422)
    for invalid in (0, 2**63, "unknown"):
        report(client, a, invalid, expected=422)
    report(client, a, 2, expected=404)
    for wrong in (0, 31, True, "3", None):
        post(client, a, TRIAL, TRY | {"wait_days": wrong}, 422)
    post(client, a, TRIAL, TRY | {"wait_days": 10}, 409)
    post(client, a, DECISION, ADOPT | {"reason": " "}, 422)
    post(client, a, DECISION, ADOPT, 404)
    assert not report(client, a)["trials"]


def test_five_groups_and_negative_control_do_not_mutate_the_real_run(lab):
    client, a, _ = lab
    snapshot = daily(client, a)
    current = snapshot["g2"]["strategy"]
    data = report(client, a)
    assert data["synthetic"] and not data["missing"]
    assert current["edition"] == data["edition"] == 1
    assert current["sessions"] == len(data["days"]) == 70
    assert data["validation"]["test_sessions"] == 40
    assert data["validation"]["test_start"] == data["days"][-40]["date"]
    assert data["version"] == current["version"] == P2bConfig().version
    assert data["history"][0]["reviews"] == current["reviews"]
    assert all(review["locked"] for review in current["reviews"].values())
    by_symbol = {r["instrument"]: r for r in data["rows"]}
    assert (by_symbol["NASDAQ:AMD"]["ai"], by_symbol["NASDAQ:AMD"]["human"]) == (
        "PASS",
        "skip",
    )
    assert (by_symbol["NASDAQ:NVDA"]["ai"], by_symbol["NASDAQ:NVDA"]["human"]) == (
        "WARN",
        "veto",
    )
    for symbol in ("NASDAQ:AMD", "NASDAQ:NVDA"):
        row = by_symbol[symbol]
        assert row["eligible"] and row["source"] == "fixture"
        assert row["quote"] and row["locator"] and row["reason"]
        assert (
            row["available_at"]
            <= row["close_time"]
            < row["initial_at"]
            < row["ai_at"]
            < row["human_at"]
            < row["next_open"]
        )
    assert not by_symbol[MU]["eligible"]
    assert by_symbol[MU]["ai"] is by_symbol[MU]["human"] is None
    assert by_symbol[MU]["gaps"] and not by_symbol[MU]["quote"]
    scores = groups(data)
    assert list(scores) == list("ABCDE")
    assert all(v["complete"] for v in scores.values())
    assert scores["C"]["return_pct"] == pytest.approx(current["summary"]["return_pct"])
    assert scores["D"]["total"] == scores["E"]["covered"] == 2
    assert scores["E"]["entries"] == 0
    assert scores["E"]["return_pct"] == 0
    assert sum(scores[k]["delta_pp"] for k in "BCDE") == pytest.approx(
        scores["E"]["return_pct"] - scores["A"]["return_pct"]
    )
    counter = report(client, a, missing=True)
    assert counter["missing"] and counter["days"] == data["days"]
    for key in "ABC":
        assert groups(counter)[key] == scores[key]
    for key in "DE":
        blocked = groups(counter)[key]
        assert blocked["gaps"] and blocked["covered"] == 1 and blocked["total"] == 2
        assert blocked["coverage_pct"] == 50
        assert blocked["return_pct"] is blocked["delta_pp"] is None
    assert counter["comparison"]["difference_pp"] is None
    assert report(client, a) == data
    assert daily(client, a)["g1"]["book"] == snapshot["g1"]["book"]


def test_only_one_rule_changes_adoption_is_atomic_private_and_restart_safe(tmp_path):
    root = tmp_path / "restart"
    with exercise(root) as (client, a, b):
        before = report(client, a)
        book = daily(client, a)["g1"]["book"]
        receipt = post(client, a, TRIAL, TRY)
        assert receipt == {"number": 1, "edition": 1}
        assert post(client, a, TRIAL, TRY) == receipt
        post(client, a, TRIAL, TRY | {"wait_days": 4}, 409)
        assert not report(client, b)["trials"]
        post(client, b, DECISION, ADOPT, 404)
        after = report(client, a)
        (trial,) = after["trials"]
        assert trial["old"]["version"] == before["version"]
        assert trial["new"]["version"] == P2bConfig(wait_days=3).version
        assert trial["archive"] == before["validation"]["archive"]
        assert trial["sessions"] == 40 and trial["start"] == before["days"][-40]["date"]
        assert trial["end"] == before["days"][-1]["date"]
        assert trial["action"] is trial["reason"] is trial["result"] is None
        assert trial["change_pp"] == pytest.approx(
            trial["new"]["score"]["return_pct"] - trial["old"]["score"]["return_pct"]
        )
        assert all(
            s["signal_date"] >= trial["start"]
            for leg in ("old", "new")
            for s in trial[leg]["signals"]
        )
        assert daily(client, a)["g2"]["strategy"]["edition"] == 1
        result = post(client, a, DECISION, ADOPT)
        assert result == {"edition": 2}
        assert post(client, a, DECISION, ADOPT) == result
        post(client, a, DECISION, KEEP, 409)
        post(client, a, TRIAL, TRY | {"request_id": "stale"}, 409)
        old, new = report(client, a), report(client, a, 2)
        assert new["config"] == before["config"] | {"wait_days": 3}
        assert old["config"] == before["config"] and old["days"] == before["days"]
        assert old["comparison"] == before["comparison"]
        assert old["trials"][0]["reason"] == ADOPT["reason"]
        assert old["trials"][0]["result"] == 2
        assert not new["trials"]
        assert daily(client, a)["g1"]["book"] == book
        assert not daily(client, a)["g4b"]["streams"]
        report(client, b, 2, expected=404)
        assert ADOPT["reason"] not in str(report(client, b))
    with exercise(root) as (client, a, b):
        assert report(client, a) == old and report(client, a, 2) == new
        assert post(client, a, TRIAL, TRY) == receipt
        assert post(client, a, DECISION, ADOPT) == result
        assert [item["edition"] for item in report(client, a, 2)["editions"]] == [2, 1]
        assert daily(client, a)["g1"]["book"] == book
        assert post(client, b, TRIAL, TRY) == receipt
        assert post(client, b, DECISION, KEEP) == {"edition": 1}
        assert report(client, b)["trials"][0]["action"] == "keep"
        assert report(client, a)["trials"][0]["action"] == "adopt"
        post(client, b, DECISION, ADOPT | {"request_id": "overwrite"}, 409)


def test_decision_from_signal_opens_exact_review_without_rewriting_fixture(lab):
    client, a, b = lab
    view = report(client, a)
    book = daily(client, a)["g1"]["book"]
    terms = {"thesis": "甲个人判断，只看交付验收。"}
    start = {
        "action": "start",
        "request_id": "origin",
        "expected_version": 0,
        "book_version": book["version"],
        "instrument": MU,
        "origin": {"kind": "strategy", "version": 1},
        "intent": "wait",
        "words": "甲的原始独立判断",
        "terms": terms,
    }
    plan = post(client, a, DECIDE, start)["plan"]
    reason = "甲等待订单验收，维持原判断。"
    confirm = {
        "action": "confirm",
        "request_id": "confirm",
        "expected_version": 1,
        "plan": plan,
        "book_version": book["version"],
        "choice": "wait",
        "terms": terms,
        "reason": reason,
    }
    post(client, a, DECIDE, confirm)
    visible = report(client, a)
    (history,) = visible["history"]
    assert history["reviews"][MU]["model"] and history["reviews"][MU]["checks"]
    assert all(
        review.get("locked") for sym, review in history["reviews"].items() if sym != MU
    )
    assert [
        (note["plan"], note["action"], note["note"]) for note in history["notes"]
    ] == [(plan, "start", start["words"]), (plan, "confirm", reason)]
    assert (
        visible["comparison"] == view["comparison"] and visible["rows"] == view["rows"]
    )
    assert daily(client, a)["g1"]["book"] == book
    private = report(client, b)
    assert private["history"][0]["reviews"][MU]["locked"]
    assert not private["history"][0]["notes"] and reason not in str(private)


def test_personal_skip_does_not_backdate_a_review_or_change_contribution(lab):
    client, a, b = lab
    before = report(client, a)
    command = {
        "kind": "strategy",
        "instrument": MU,
        "edition": 1,
        "expected_version": 0,
        "request_id": "final",
        "action": "confirm",
        "choice": "skip",
        "note": "暂不纳入模拟考察。",
    }
    post(client, a, ACT, command, 409)
    initial = command | {
        "request_id": "initial",
        "action": "initial",
        "choice": "include",
        "note": "仅甲可读的初判",
    }
    post(client, a, ACT, initial)
    final = command | {"expected_version": 1}
    post(client, a, ACT, final)
    assert post(client, a, ACT, final) == {"version": 2, "task_id": None}
    actual = report(client, a)
    assert [note["choice"] for note in actual["history"][0]["notes"]] == [
        "include",
        "skip",
    ]
    assert actual["comparison"] == before["comparison"]
    assert actual["rows"] == before["rows"]
    assert initial["note"] not in str(report(client, b))
    run = {
        "request_id": "resize",
        "expected_version": 1,
        "source": "demo",
        "sessions": 40,
        "config": before["config"],
    }
    edition = post(client, a, RUN, run)["edition"]
    history = report(client, a, edition)["history"]
    assert history[0]["reviews"][MU]["locked"] and not history[0]["notes"]
    assert history[1]["notes"] == actual["history"][0]["notes"]


def test_insufficient_history_blocks_trial_or_adoption(lab):
    client, a, _ = lab
    run = {
        "request_id": "short",
        "expected_version": 1,
        "source": "demo",
        "sessions": 10,
        "config": {},
    }
    post(client, a, RUN, run)
    assert not report(client, a, 2)["validation"]["test_start"]
    post(client, a, TRIAL, TRY | {"expected_version": 2}, 409)
    post(
        client,
        a,
        RUN,
        run
        | {
            "request_id": "empty",
            "source": "local",
            "sessions": 70,
            "expected_version": 2,
        },
    )
    missing = report(client, a, 3)
    assert not missing["synthetic"] and not missing["rows"]
    assert all(v["return_pct"] is None for v in groups(missing).values())
    report(client, a, 3, missing=True, expected=409)
    trial = post(client, a, TRIAL, TRY | {"expected_version": 3})
    (experiment,) = report(client, a, 3)["trials"]
    assert trial["number"] == experiment["number"]
    assert experiment["change_pp"] is None
    post(client, a, DECISION, ADOPT | {"expected_version": 3}, 409)
    assert post(client, a, DECISION, KEEP | {"expected_version": 3}) == {"edition": 3}


def test_archive_damage_fails_closed_and_does_not_affect_second_owner(lab):
    client, a, b = lab
    original = report(client, b)
    store = client.app.state.research_store
    with store._access(write=True) as db:
        blob = db.execute(
            "SELECT payload FROM g4c_archives WHERE owner='demo-a' AND edition=1"
        ).fetchone()[0]
        archive = json.loads(zlib.decompress(blob))
        archive["data"][-1]["as_of"] = "2028-12-21T00:00:00Z"
        db.execute(
            "UPDATE g4c_archives SET payload=? WHERE owner='demo-a' AND edition=1",
            (zlib.compress(json.dumps(archive).encode()),),
        )
    report(client, a, expected=409)
    post(client, a, TRIAL, TRY, 409)
    assert report(client, b) == original


def test_failed_adoption_does_not_commit_archive_choice_or_receipt(lab, monkeypatch):
    client, a, _ = lab
    post(client, a, TRIAL, TRY)
    prior = report(client, a)
    store = client.app.state.research_store
    access = store._access

    @contextmanager
    def fail_before_commit(*, write=False):
        with access(write=write) as db:
            initial = db.total_changes
            yield db
            if write and db.total_changes > initial:
                raise sqlite3.OperationalError("private-test-fault")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_access", fail_before_commit)
        result = post(client, a, DECISION, ADOPT, 503)
        assert "private-test-fault" not in str(result)
    assert report(client, a) == prior
    assert daily(client, a)["g2"]["strategy"]["edition"] == 1
    report(client, a, 2, expected=404)
    assert post(client, a, DECISION, ADOPT) == {"edition": 2}


def test_rollback_cannot_backdate_personal_opinion_or_experiment(lab, monkeypatch):
    client, a, _ = lab
    service = client.app.state.g2
    before = report(client, a)
    initial = {
        "request_id": "first",
        "kind": "strategy",
        "edition": 1,
        "instrument": MU,
        "expected_version": 0,
        "action": "initial",
        "choice": "include",
        "note": "我的事前意见",
    }
    final = initial | {
        "request_id": "final",
        "expected_version": 1,
        "action": "confirm",
        "choice": "skip",
        "note": "待核对验收",
    }
    tick = timedelta(seconds=1)
    monkeypatch.setattr(service, "now", lambda: NOW - tick)
    post(client, a, TRIAL, TRY, 409)
    post(client, a, ACT, initial, 409)
    assert report(client, a) == before
    monkeypatch.setattr(service, "now", lambda: NOW + 2 * tick)
    post(client, a, TRIAL, TRY)
    post(client, a, ACT, initial)
    pending = report(client, a)
    monkeypatch.setattr(service, "now", lambda: NOW + tick)
    post(client, a, ACT, final, 409)
    post(client, a, DECISION, KEEP, 409)
    assert report(client, a) == pending
    monkeypatch.setattr(service, "now", lambda: NOW + 3 * tick)
    post(client, a, ACT, final)
    post(client, a, DECISION, KEEP)
    current = report(client, a)
    assert [note["choice"] for note in current["history"][0]["notes"]] == [
        "include",
        "skip",
    ]
    (trial,) = current["trials"]
    assert trial["action"] == "keep" and trial["at"] < trial["decided"]


def test_clock_rollback_during_adoption_cannot_create_an_earlier_edition(
    lab, monkeypatch
):
    client, a, _ = lab
    service = client.app.state.g2
    tick = timedelta(minutes=1)
    monkeypatch.setattr(service, "now", lambda: NOW + 2 * tick)
    post(client, a, TRIAL, TRY)
    saved = report(client, a)
    # The initial gate is valid, but the clock then moves back before the trial.
    sequence = iter([NOW + 3 * tick])
    monkeypatch.setattr(service, "now", lambda: next(sequence, NOW + tick))
    post(client, a, DECISION, ADOPT, 409)
    assert report(client, a) == saved
    report(client, a, 2, expected=404)
    monkeypatch.setattr(service, "now", lambda: NOW + 4 * tick)
    assert post(client, a, DECISION, ADOPT) == {"edition": 2}
    (trial,) = report(client, a)["trials"]
    assert trial["at"] < trial["decided"] == report(client, a, 2)["at"]


def test_new_run_invalidates_both_open_choices_even_if_rule_is_unchanged(lab):
    client, a, _ = lab
    post(client, a, TRIAL, TRY)
    before = report(client, a)
    # A shorter observation window produces a different archive with the same rule ID.
    command = {
        "request_id": "roll",
        "expected_version": 1,
        "source": "demo",
        "sessions": 40,
        "config": before["config"],
    }
    assert post(client, a, RUN, command) == {"edition": 2}
    current = report(client, a, 2)
    assert current["version"] == before["version"]
    assert current["validation"]["archive"] != before["validation"]["archive"]
    for choice in (KEEP, ADOPT):
        post(client, a, DECISION, choice, 409)
        post(client, a, DECISION, choice | {"expected_version": 2}, 404)
    assert report(client, a)["trials"] == before["trials"]
    assert report(client, a, 2) == current
    assert not current["trials"]


def test_g4_initial_permits_only_the_same_owners_signal_choice(lab):
    client, a, b = lab
    start = {
        "action": "start",
        "request_id": "portfolio-opinion",
        "expected_version": 0,
        "book_version": daily(client, a)["g1"]["book"]["version"],
        "instrument": MU,
        "origin": {"kind": "strategy", "version": 1},
        "intent": "wait",
        "words": "本人先记录订单交付假设",
        "terms": {"thesis": "核实订单"},
    }
    post(client, a, DECIDE, start)
    vote = {
        "kind": "strategy",
        "instrument": MU,
        "edition": 1,
        "request_id": "vote",
        "expected_version": 0,
        "action": "confirm",
        "choice": "skip",
        "note": "仍缺验收记录，先跳过",
    }
    post(client, b, ACT, vote, 409)
    post(client, a, ACT, vote)
    assert {v["action"] for v in report(client, a)["history"][0]["notes"]} == {
        "start",
        "confirm",
    }
    assert not report(client, b)["history"][0]["notes"]


def test_no_trades_in_reserved_window_cannot_enable_a_rule(lab):
    client, a, _ = lab
    post(
        client,
        a,
        RUN,
        {
            "request_id": "shorter",
            "expected_version": 1,
            "source": "demo",
            "sessions": 40,
            "config": {},
        },
    )
    attempt = post(client, a, TRIAL, TRY | {"expected_version": 2})
    item = report(client, a, 2)["trials"][0]
    assert all(not item[k]["score"]["trades"] for k in ("old", "new"))
    target = {"expected_version": 2, "trial": attempt["number"]}
    post(client, a, DECISION, ADOPT | target, 409)
    assert post(client, a, DECISION, KEEP | target) == {"edition": 2}
