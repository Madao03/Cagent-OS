"""Exercise simulated reports through authenticated HTTP and disposable databases."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from test_g1_routes import API, BOOK, daily, post, upload

from cagent_os.research import g1_portfolio
from cagent_os.research.g1_demo import create_goal_app

REPORTS = API + "/g4b/reports"
REPLAY = API + "/g4b/replay"
REVIEWS = API + "/g4b/reviews"
END = datetime(2026, 12, 23, tzinfo=UTC)
NOW = END + timedelta(hours=12)
SCOPE = {"plan": 2, "revision": 1, "account": "paper", "venue": "OKX"}


@contextmanager
def exercise(root):
    app, key = create_goal_app(
        root, execution_demo=True, offline=True, clock=lambda: NOW
    )
    with TestClient(app) as client:

        def login(actor):
            token = post(
                client, {}, API + "/demo/session", {"key": key, "actor": actor}
            )
            return {"Authorization": "Bearer " + token["token"]}

        yield client, login("a"), login("b")


@pytest.fixture
def lab(tmp_path):
    with exercise(tmp_path / "lab") as actors:
        yield actors


def replay(client, actor, **changes):
    return post(client, actor, REPLAY, SCOPE | changes)


def stamp(minutes):
    return (NOW + timedelta(minutes=minutes)).isoformat()


def balance(ref="B6", qty="6", note=""):
    return {
        "kind": "balance",
        "event_id": ref,
        "qty": qty,
        "at": stamp(-1),
        "note": note,
    }


def batch(version, key, data, **scope):
    fmt = {str: "csv", list: "json", dict: "manual"}[type(data)]
    return {
        **SCOPE,
        **scope,
        "request_id": key,
        "expected_version": version,
        "format": fmt,
        "content": data if fmt == "csv" else json.dumps(data, ensure_ascii=False),
    }


def test_no_anonymous_access_owner_override_or_receipt_metadata(lab):
    client, a, b = lab
    before, other = replay(client, a), replay(client, b)
    version = before["version"]
    write = batch(version, "unauthorized", balance())
    for endpoint, body in ((REPLAY, SCOPE), (REPORTS, write)):
        post(client, {}, endpoint, body, 401)
        post(client, {"X-Principal-Id": "demo-b"}, endpoint, body, 401)
        post(client, {"Authorization": "Bearer invalid"}, endpoint, body, 401)
        post(client, a, endpoint + "?owner=demo-b", body, 422)
        post(client, a, endpoint, body | {"owner": "demo-b"}, 422)
        post(client, a, endpoint, body | {"ingested_at": stamp(-1)}, 422)
    for field in ("at", "known_at"):
        for invalid in (
            "2026-12-23T11:59:59",
            "0001-01-01T00:00:00+08:00",
            "9999-12-31T23:59:59-04:00",
            stamp(1),
        ):
            post(client, a, REPLAY, SCOPE | {field: invalid}, 422)
        post(client, a, REPLAY, SCOPE | {field: stamp(-121)}, 404)
    post(client, a, REPLAY, SCOPE | {"revision": 2}, 404)
    for minutes in (-121, 1):
        invalid = balance() | {"at": stamp(minutes)}
        post(client, a, REPORTS, batch(version, "invalid-time", invalid), 422)
    for field in ("owner", "account", "venue", "lot_id", "ingested_at", "known_at"):
        data = [balance(), balance("forged") | {field: stamp(-1)}]
        post(client, a, REPORTS, batch(version, "forged", data), 422)
    assert replay(client, a) == before
    assert replay(client, b) == other


def test_same_order_and_fill_ids_on_different_accounts_and_venues(lab):
    client, actor, other = lab
    source = replay(client, actor)
    other_streams = daily(client, other)["g4b"]["streams"]
    scopes = ({"account": "paper-two"}, {"venue": "demo"})
    for i, scope in enumerate(scopes, 1):
        empty = replay(client, actor, **scope)
        assert empty["version"] == 0 and not empty["events"]
        assert empty["execution"]["position"] == "10"
        order = {
            "kind": "order",
            "event_id": "O6",
            "at": stamp(-20),
            "side": "sell",
            "qty": str(i),
        }
        fill = {
            "kind": "fill",
            "event_id": "F1",
            "at": stamp(-19),
            "order_id": "O6",
            "qty": str(i),
            "price": "118",
            "fee": "0",
        }
        command = batch(0, f"independent-{i}", [order, fill], **scope)
        receipt = post(client, actor, REPORTS, command)
        assert receipt["added"] == 2 and receipt["duplicates"] == 0
    assert replay(client, actor) == source
    streams = daily(client, actor)["g4b"]["streams"]
    assert daily(client, other)["g4b"]["streams"] == other_streams
    for i, scope in enumerate(scopes, 1):
        selected = SCOPE | scope
        assert selected in streams and selected not in other_streams
        state = replay(client, actor, **scope)["execution"]
        assert state["sold"] == str(i) and state["position"] == str(10 - i)

    # A different plan under the same account and venue cannot claim F1.
    claim = replay(client, actor, plan=1)
    stolen = batch(claim["version"], "other-lot", balance("F1"), plan=1)
    post(client, actor, REPORTS, stolen, 409)
    assert replay(client, actor, plan=1) == claim


def test_self_report_stays_pending_until_both_fill_and_current_balance_arrive(lab):
    client, actor, _ = lab
    before = replay(client, actor, plan=1)
    assert before["execution"]["pending"] and not before["execution"]["fills"]
    assert before["execution"]["position"] == "10"
    # The execution predates the owner's claim, but reaches the app afterwards.
    order = {
        "kind": "order",
        "event_id": "O5",
        "at": stamp(-10),
        "side": "sell",
        "qty": "4",
    }
    fill = {
        "kind": "fill",
        "event_id": "F5",
        "at": stamp(-8),
        "order_id": "O5",
        "qty": "4",
        "price": "117.5",
    }
    stale = balance("old", qty="10") | {"at": stamp(-9)}
    rows = batch(before["version"], "external-reply", [order, fill, stale], plan=1)
    receipt = post(client, actor, REPORTS, rows)
    partial = replay(client, actor, plan=1)["execution"]
    assert partial["sold"] == "4" and partial["position"] == "6"
    assert partial["pending"] and not partial["reconciled"]
    check = batch(receipt["version"], "verify", balance("current"), plan=1)
    post(client, actor, REPORTS, check)
    settled = replay(client, actor, plan=1)["execution"]
    assert settled["reconciled"] and not settled["pending"]
    assert settled["position"] == settled["balance"] == "6"
    earlier = replay(client, actor, plan=1, known_at=stamp(-1))
    assert earlier["execution"] == before["execution"]


def test_repeated_fill_and_absolute_snapshot_never_apply_the_sale_twice(
    lab, monkeypatch
):
    client, actor, _ = lab
    original = replay(client, actor)
    (fill,) = original["execution"]["fills"]
    fields = ("kind", "event_id", "order_id", "note")
    duplicate = {key: fill[key] for key in fields}
    local = datetime.fromisoformat(fill["at"]).astimezone(timezone(timedelta(hours=8)))
    duplicate.update(at=local.isoformat(), qty="4.00", price=fill["price"] + ".0")
    cmd = batch(original["version"], "duplicate-fill", duplicate)
    receipt = post(client, actor, REPORTS, cmd)
    assert receipt["duplicates"] == 1 and receipt["added"] == 0
    assert post(client, actor, REPORTS, cmd) == receipt
    repeated = replay(client, actor)
    assert repeated["execution"] == original["execution"]
    assert repeated["duplicates"] == original["duplicates"] + 1

    # The older portfolio importer reads its clock directly. Align it with this
    # disposable session so the snapshot arrives strictly after F1.
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(g1_portfolio, "datetime", Clock)
    book = daily(client, actor)["g1"]["book"]
    absolute = {
        "instrument": original["instrument"],
        "lot": original["lot"],
        "quantity": "6",
        "currency": "USDT",
        "as_of": stamp(-1),
    }
    post(client, actor, BOOK, upload("manual", absolute, book["version"], "snapshot"))
    refreshed = replay(client, actor)
    assert refreshed["anchor"]["quantity"] == refreshed["anchor"]["position"] == "6"
    assert refreshed["execution"]["sold"] == "4"
    historical = replay(client, actor, at=stamp(0), known_at=stamp(-1))
    assert historical["anchor"]["quantity"] == "10"
    assert historical["anchor"]["position"] == "6"
    rows = daily(client, actor)["g1"]["book"]["positions"]
    assert next(p["quantity"] for p in rows if p["lot"] == "底仓") == "20"


def test_invalid_tail_and_same_id_conflict_discard_all_rows_and_receipt(lab):
    client, actor, _ = lab
    before = replay(client, actor)
    version = before["version"]
    prefix = f"kind,event_id,at,qty\nbalance,B6,{stamp(-1)},6\n"
    invalid = prefix + f"balance,B7,{stamp(-1)},1e-3\n"
    post(client, actor, REPORTS, batch(version, "atomic", invalid), 422)
    assert replay(client, actor) == before
    for clash in (balance(qty="5"), balance("F1")):
        conflict = batch(version, "atomic", [balance(), clash])
        post(client, actor, REPORTS, conflict, 409)
        assert replay(client, actor) == before
    # All rows are well formed, but O6 has already been cancelled.
    late = {
        "kind": "fill",
        "event_id": "F2",
        "at": stamp(-1),
        "order_id": "O6",
        "qty": "1",
        "price": "101",
    }
    post(client, actor, REPORTS, batch(version, "atomic", [balance(), late]), 422)
    assert replay(client, actor) == before

    # Reuse both the request and event IDs. A failed import cannot reserve either.
    command = batch(version, "atomic", prefix)
    receipt = post(client, actor, REPORTS, command)
    assert receipt["added"] == 1 and receipt["duplicates"] == 0
    assert post(client, actor, REPORTS, command) == receipt
    saved = replay(client, actor)
    assert saved["version"] == receipt["version"] > version
    assert saved["execution"]["reconciled"] and saved["execution"]["position"] == "6"
    post(client, actor, REPORTS, batch(version, "stale", balance("B7")), 409)
    post(client, actor, REPORTS, batch(saved["version"], "atomic", balance("B7")), 409)
    post(client, actor, REPORTS, batch(saved["version"], "bad", balance(qty="5")), 409)
    assert replay(client, actor) == saved


def test_failed_commit_is_atomic_and_retryable(lab, monkeypatch):
    client, actor, _ = lab
    before = replay(client, actor)
    command = batch(before["version"], "retry", [balance(), balance("B7")])
    store = client.app.state.research_store
    access = store._access

    @contextmanager
    def fail_before_commit(*, write=False):
        with access(write=write) as db:
            initial = db.total_changes
            yield db
            if write and db.total_changes > initial:
                raise sqlite3.OperationalError("private-fault-marker")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_access", fail_before_commit)
        error = post(client, actor, REPORTS, command, 503)
        assert "private-fault-marker" not in str(error)
    assert replay(client, actor) == before
    receipt = post(client, actor, REPORTS, command)
    assert receipt["added"] == 2 and receipt["duplicates"] == 0
    assert post(client, actor, REPORTS, command) == receipt


def test_same_request_and_event_ids_are_private_and_survive_restart(tmp_path):
    root = tmp_path / "lab"
    with exercise(root) as (client, a, b):
        book = daily(client, a)["g1"]["book"]
        first, other = replay(client, a), replay(client, b)
        state = first["execution"]
        assert first["duplicates"] == 1 and state["sold"] == "4"
        assert state["orders"][0]["cancelled"] == "6" and state["position"] == "6"
        own = balance(note="仅甲可见")
        cmd = batch(first["version"], "shared", [own, own])
        receipt = post(client, a, REPORTS, cmd)
        assert receipt["added"] == receipt["duplicates"] == 1
        assert replay(client, b) == other

        # Same report as the file, via manual input and a fresh transport ID.
        repeated = batch(receipt["version"], "retry-as-manual", own)
        duplicate = post(client, a, REPORTS, repeated)
        assert duplicate["added"] == 0 and duplicate["duplicates"] == 1
        private = replay(client, a)
        assert private["execution"]["reconciled"]
        assert sum(e["event_id"] == "B6" for e in private["events"]) == 1
        second = batch(other["version"], "shared", balance(qty="5", note="仅乙可见"))
        post(client, b, REPORTS, second)
        theirs = replay(client, b)
        assert theirs["execution"]["difference"] == "-1"
        assert "仅乙可见" not in str(private) and "仅甲可见" not in str(theirs)
        assert replay(client, a) == private
        assert daily(client, a)["g1"]["book"] == book

    with exercise(root) as (client, a, b):
        assert post(client, a, REPORTS, cmd) == receipt
        assert post(client, a, REPORTS, repeated) == duplicate
        assert replay(client, a) == private and replay(client, b) == theirs
        assert daily(client, a)["g1"]["book"] == book


def test_correction_does_not_rewrite_what_was_known_at_the_time(lab):
    client, a, b = lab
    current, other = replay(client, a), replay(client, b)
    cutoff = {"at": stamp(-2), "known_at": stamp(-1)}
    original = replay(client, a, **cutoff)
    (old,) = original["execution"]["fills"]
    assert old["event_id"] == "F1" and old.get("fee") is None
    correction = {
        "kind": "fill",
        "event_id": "F1-v2",
        "replaces": "F1",
        "order_id": "O6",
        "at": old["at"],
        "price": "121",
        "qty": "4",
        "fee": "0.5",
        "note": "只在补回报后可见",
    }
    command = batch(current["version"], "correct", correction)
    receipt = post(client, a, REPORTS, command)
    assert post(client, a, REPORTS, command) == receipt
    previous = replay(client, a, **cutoff)
    assert previous == original
    assert correction["note"] not in str(previous)
    corrected = replay(client, a, at=cutoff["at"], known_at=stamp(0))
    execution = corrected["execution"]
    (replacement,) = execution["fills"]
    assert replacement["event_id"] == correction["event_id"]
    historical = {event["event_id"]: event for event in corrected["history"]}
    assert historical["F1"]["replaced_by"] == replacement["event_id"]
    assert historical["F1"]["price"] == old["price"]
    assert all(event["event_id"] != "F1" for event in corrected["events"])
    assert datetime.fromisoformat(replacement["ingested_at"]) == NOW
    assert (
        execution["fees"] == "0.5" and execution["orders"][0]["average_price"] == "121"
    )
    assert execution["sold"] == "4" and execution["position"] == "6"
    assert replay(client, b) == other
    for change in (
        {"replaces": "F1"},
        {"replaces": "O6"},
        {"replaces": "missing"},
        {"at": stamp(-3)},
        {"order_id": "wrong"},
    ):
        conflicting = correction | {"event_id": "F1-v3", "replaces": "F1-v2"} | change
        post(client, a, REPORTS, batch(receipt["version"], "branch", conflicting), 409)
    assert replay(client, a, at=cutoff["at"], known_at=stamp(0)) == corrected


def test_effective_time_and_knowledge_time_have_independent_boundaries(lab):
    client, actor, _ = lab
    assert replay(client, actor) == replay(
        client, actor, at=stamp(0), known_at=stamp(0)
    )
    at = END.isoformat()
    waiting = replay(client, actor, plan=3, at=at, known_at=at)
    assert replay(client, actor, plan=3, at=at) == waiting
    assert waiting["outcome"]["end_price"] is None
    end = replay(client, actor, plan=3, at=at, known_at=stamp(0))
    assert end["outcome"]["category"] == "unfilled"
    assert end["outcome"]["cash_result"] == "0" and end["outcome"]["end_price"] == "119"
    assert end["outcome"]["benchmark_start"] is end["outcome"]["actual_pct"] is None
    off_boundary = {
        "kind": "outcome",
        "event_id": "wrong-time",
        "price": "120",
        "at": (END + timedelta(seconds=1)).isoformat(),
    }
    post(
        client,
        actor,
        REPORTS,
        batch(end["version"], "wrong-date", off_boundary, plan=3),
        422,
    )

    before = replay(client, actor, plan=4, at=at, known_at=at)
    assert before["execution"]["difference"] == "-4"
    assert before["outcome"]["actual_pct"] is None
    arrived = END + timedelta(minutes=8)
    earlier = (arrived - timedelta(microseconds=1)).isoformat()
    assert not replay(client, actor, plan=4, at=at, known_at=earlier)["execution"][
        "fills"
    ]
    corrected = replay(client, actor, plan=4, at=at, known_at=arrived.isoformat())
    assert corrected["execution"]["reconciled"]
    assert corrected["outcome"]["actual_pct"] is not None
    before_trade = (END - timedelta(days=2, seconds=1)).isoformat()
    earlier_view = replay(client, actor, plan=4, at=before_trade, known_at=stamp(0))
    assert not earlier_view["execution"]["fills"]
    assert replay(client, actor, plan=4, at=at, known_at=at) == before


def test_private_reviews_pin_three_judgments_and_the_original_evidence(lab):
    client, actor, other = lab
    initial = replay(client, actor, plan=3)
    other_view = replay(client, other, plan=3)
    judgments = {
        "research": "supported",
        "planning": "adjust",
        "execution": "none",
        "reason": "方向有依据，等待价过低，实际没有成交。",
        "follow_up": "下次确认回踩幅度的依据。",
    }
    command = {
        **SCOPE,
        **judgments,
        "plan": 3,
        "request_id": "review",
        "expected_version": initial["version"],
        "review_version": 0,
    }
    post(client, {}, REVIEWS, command, 401)
    post(client, actor, REVIEWS + "?owner=demo-b", command, 422)
    post(client, actor, REVIEWS, command | {"owner": "demo-b"}, 422)
    post(client, actor, REVIEWS, command | {"basis": {}}, 422)
    receipt = post(client, actor, REVIEWS, command)
    assert receipt["number"] == 1
    assert post(client, actor, REVIEWS, command) == receipt
    stale = command | {"request_id": "revise"}
    post(client, actor, REVIEWS, stale, 409)
    (first,) = replay(client, actor, plan=3)["reviews"]
    assert {k: first[k] for k in judgments} == judgments
    assert first["basis"]["outcome"] == initial["outcome"]

    original = next(e for e in initial["events"] if e["kind"] == "outcome")
    correction = {
        "kind": "outcome",
        "at": original["at"],
        "event_id": "new-end",
        "replaces": original["event_id"],
        "low": "102",
        "price": "122",
    }
    update = batch(initial["version"], "update-end", correction, plan=3)
    new_version = post(client, actor, REPORTS, update)["version"]
    next_review = stale | {"review_version": 1, "reason": "已核对更正后的期末价格。"}
    post(client, actor, REVIEWS, next_review, 409)
    receipt = post(
        client, actor, REVIEWS, next_review | {"expected_version": new_version}
    )
    assert receipt["number"] == 2
    latest, earlier = replay(client, actor, plan=3)["reviews"]
    assert latest["basis"]["outcome"]["end_price"] == "122"
    assert earlier == first and earlier["basis"]["outcome"]["end_price"] == "119"
    previous = replay(client, actor, plan=3, known_at=stamp(-1))
    assert not previous["reviews"] and previous["outcome"]["end_price"] == "119"
    assert replay(client, other, plan=3) == other_view
