"""Goal 04A through authenticated local HTTP, with two owners and disposable workspaces."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_g1_routes import API, daily, post
from test_g4_guidance import BASE, HIT, filing

from cagent_os.research.g1_demo import create_goal_app

DECIDE = API + "/g4/decisions"
MEMORY = API + "/g3/memory"
MU = "NASDAQ:MU"
QUESTION = "甲的增量仓要补哪一行非 GAAP 调节表？"


@contextmanager
def workbench(root, *, exercise=True, clock=None):
    app, key = create_goal_app(root, decision_demo=exercise, offline=True, clock=clock)
    with TestClient(app) as client:

        def login(actor):
            token = post(
                client, {}, API + "/demo/session", {"key": key, "actor": actor}
            )
            return {"Authorization": "Bearer " + token["token"]}

        yield client, login("a"), login("b")


def pair(board):
    assert board["g4"]["exercise"]
    items = [p for p in board["g4"]["items"] if p["instrument"] == MU]
    (core,) = [p for p in items if not p["active"]["terms"]["rule"]]
    (extra,) = [p for p in items if p["active"]["terms"]["rule"]]
    assert core["lot_id"] != extra["lot_id"]
    assert extra["active"]["terms"]["rule"]["threshold"] == "58"
    positions = {p["lot_id"]: p for p in board["g1"]["book"]["positions"]}
    for p in (core, extra):
        lot = positions[p["lot_id"]]
        assert lot["instrument"] == MU and lot["lot"] == p["lot"]
    return core, extra


def command(plan, action, **fields):
    return {
        "request_id": f"test-{action}-{plan['id']}-{plan['version']}",
        "expected_version": plan["version"],
        "plan": plan["id"],
        "action": action,
        **fields,
    }


@pytest.mark.parametrize(
    "case,state,value",
    [
        ("hit", "review", "57"),
        ("gap", "gap", None),
        ("clear", "quiet", "59"),
    ],
)
def test_one_lot_one_owner_one_disclosure_even_after_restart(
    tmp_path, case, state, value
):
    path = tmp_path / "exercise"
    with workbench(path) as (client, a, b):
        before = daily(client, a)
        other = daily(client, b)["g4"]
        core, extra = pair(before)
        assert "客户验收" in str(core["active"]["terms"])
        assert core["fact"] is None and extra["fact"]["value"] == "60"
        assert extra["state"] == "quiet" and extra["revision"] == 1
        post(client, a, DECIDE, command(core, "exercise", case=case), 409)
        send = command(extra, "exercise", case=case)
        receipt = post(client, a, DECIDE, send)
        assert post(client, a, DECIDE, send) == receipt
        post(client, a, DECIDE, send | {"case": "base"}, 409)
        after = daily(client, a)
        unchanged, changed = pair(after)
        assert unchanged == core and changed["active"] == extra["active"]
        assert changed["version"] == extra["version"] + 1
        assert changed["state"] == state
        fact = changed["fact"]
        assert fact["value"] == value and fact["simulated"]
        if case == "hit":
            assert fact["previous_value"] == "60" and fact["delta_pp"] == "-3"
            post(client, a, DECIDE, command(changed, "exercise", case="gap"), 409)
        if case == "gap":
            assert fact["formula"] is None and "GAAP" in fact["quote"]
        assert after["g1"]["book"]["positions"] == before["g1"]["book"]["positions"]
        assert daily(client, b)["g4"] == other

    with workbench(path) as (client, a, b):
        assert post(client, a, DECIDE, send) == receipt
        # A fresh request ID for an already archived edition must also do nothing.
        post(client, a, DECIDE, command(changed, "exercise", case=case))
        assert daily(client, a)["g4"] == after["g4"]
        assert daily(client, b)["g4"] == other


def test_research_returns_to_the_originating_lot_only_after_confirmation(tmp_path):
    path = tmp_path / "exercise"
    with workbench(path) as (client, a, b):
        before = daily(client, a)
        other = daily(client, b)["g4"]
        core, extra = pair(before)
        v1 = extra["active"]
        post(client, a, DECIDE, command(extra, "exercise", case="gap"))
        _, gap = pair(daily(client, a))
        ask = command(gap, "ask", question=QUESTION)
        receipt = post(client, a, DECIDE, ask)
        assert post(client, a, DECIDE, ask) == receipt
        tid = receipt["task_id"]
        board = daily(client, a)
        _, pending = pair(board)
        (task,) = [t for t in board["items"] if t["task_id"] == tid]
        assert task["target"]["question"] == QUESTION and task["instrument"] == MU
        assert task["lot"] == extra["lot"]
        assert pending["state"] == "pending" and pending["active"] == v1
        assert pending["request"]["task_id"] == tid
        assert client.get(API + "/tasks/" + tid, headers=b).status_code == 404

        update = {
            "choice": "wait",
            "terms": v1["terms"] | {"thesis": "甲只等增量仓的同季成本拆分"},
            "reason": "调节表显示差异，先核对成本时点。",
            "book_version": board["g1"]["book"]["version"],
        }
        post(client, a, DECIDE, command(pending, "confirm", **update), 409)
        supply = command(
            pending,
            "supply",
            task_id=tid,
            locator="模拟调节表第 4 行",
            observation="仅凭 GAAP 数字无法比较",
            proposed="补充非 GAAP 成本拆分",
        )
        post(client, a, DECIDE, supply | {"task_id": "unrelated"}, 409)
        tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
        post(client, a, DECIDE, supply | {"published_at": tomorrow}, 409)
        post(client, b, DECIDE, supply, 409)
        post(
            client,
            a,
            DECIDE,
            supply
            | {
                "plan": core["id"],
                "expected_version": core["version"],
            },
            409,
        )
        assert pair(daily(client, a)) == (core, pending)

        save = {
            "action": "save",
            "request_id": "link-view",
            "instrument": MU,
            "expected_version": board["g3"]["memory"]["version"],
            "report_id": board["g3"]["reports"][MU][0]["version"],
            "task_id": tid,
            "hypothesis": "甲保留成本变化的解释",
            "disproof": "成本不会回落",
            "next_step": "核对成本拆分",
            "due": tomorrow,
        }
        post(client, b, MEMORY, save, 404)
        memory_version = post(client, a, MEMORY, save)["version"]
        returned = supply | {"memory_version": memory_version}
        received = post(client, a, DECIDE, returned)
        assert post(client, a, DECIDE, returned) == received
        _, ready = pair(daily(client, a))
        assert ready["state"] == "ready" and ready["active"] == v1
        proposal = ready["proposal"]
        memory = proposal["memory"]
        assert (
            memory["version"] == memory_version
            and memory["thesis"] == save["hypothesis"]
        )
        assert memory["bound_lot_id"] == extra["lot_id"]
        assert memory["parent_plan"] == extra["id"] and memory["parent_revision"] == 1
        assert memory["task_id"] == tid and memory["owner"] == "demo-a"
        confirm = command(ready, "confirm", **update)
        post(client, a, DECIDE, confirm, 409)
        post(client, a, DECIDE, confirm | {"proposal": proposal["seq"] - 1}, 409)
        confirm["proposal"] = proposal["seq"]
        post(client, a, DECIDE, confirm | {"reason": ""}, 409)
        post(client, a, DECIDE, confirm | {"expected_version": pending["version"]}, 409)
        assert pair(daily(client, a)) == (core, ready)
        accepted = post(client, a, DECIDE, confirm)
        after = daily(client, a)
        unchanged, revised = pair(after)
        assert unchanged == core and revised["revision"] == 2
        assert revised["initial"] == extra["initial"]
        assert revised["active"]["proposal"] == proposal
        assert revised["active"]["evidence"] == gap["fact"]
        assert revised["active"]["terms"] == update["terms"]
        assert revised["active"]["reason"] == update["reason"]
        assert revised["request"] is revised["proposal"] is None
        assert [e["data"] for e in revised["history"] if e["kind"] == "confirm"] == [
            v1,
            revised["active"],
        ]
        assert after["g1"]["book"]["positions"] == before["g1"]["book"]["positions"]
        assert daily(client, b)["g4"] == other and QUESTION not in str(daily(client, b))

    with workbench(path) as (client, a, b):
        assert post(client, a, DECIDE, ask) == receipt
        assert post(client, a, DECIDE, returned) == received
        assert post(client, a, DECIDE, confirm) == accepted
        assert daily(client, a)["g4"] == after["g4"]
        assert daily(client, b)["g4"] == other


def test_no_client_selected_owner_lot_or_evidence(tmp_path):
    with workbench(tmp_path / "exercise") as (client, a, b):
        before = daily(client, a)
        other = daily(client, b)["g4"]
        core, extra = pair(before)
        body = command(extra, "exercise", case="hit")
        post(client, {}, DECIDE, body, 401)
        post(client, {"X-Principal-Id": "demo-a"}, DECIDE, body, 401)
        post(client, a, DECIDE + "?owner=demo-b", body, 422)
        for changes in (
            {"owner": "demo-b"},
            {"lot_id": core["lot_id"]},
            {"instrument": "NYSE:MU"},
            {"evidence": extra["fact"]},
            {"threshold": "99"},
            {"plan": True},
            {"case": "trade"},
        ):
            post(client, a, DECIDE, body | changes, 422)
        assert daily(client, a)["g4"] == before["g4"]
        assert daily(client, b)["g4"] == other


def open_decision(client, actor, instrument, terms, lot_id=None, intent="wait"):
    version = daily(client, actor)["g1"]["book"]["version"]
    opened = post(
        client,
        actor,
        DECIDE,
        {
            "action": "start",
            "request_id": "ordinary-plan",
            "expected_version": 0,
            "instrument": instrument,
            "lot_id": lot_id,
            "words": terms["thesis"],
            "book_version": version,
            "intent": intent,
            "terms": terms,
        },
    )

    def latest():
        return next(
            p for p in daily(client, actor)["g4"]["items"] if p["id"] == opened["plan"]
        )

    draft = latest()
    assert draft["state"] == "initial" and draft["active"] is None
    assert draft["initial"]["words"] == terms["thesis"]
    post(
        client,
        actor,
        DECIDE,
        command(
            draft,
            "confirm",
            choice=intent,
            terms=terms,
            book_version=version,
        ),
    )
    return latest()


def test_ordinary_workspace_rejects_simulated_disclosures_for_an_active_rule(tmp_path):
    with workbench(tmp_path / "ordinary", exercise=False) as (client, a, b):
        for owner, threshold in ((a, "58"), (b, "57")):
            board = daily(client, owner)
            assert not board["g4"]["exercise"]
            book = board["g1"]["book"]
            lot = next(p for p in book["positions"] if p["instrument"] == MU)
            terms = {
                "thesis": "等原公告",
                "rule": {"quarter": "FY2027Q2", "threshold": threshold},
            }
            active = open_decision(client, owner, MU, terms, lot["lot_id"])
            assert active["state"] == "watching" and active["fact"] is None
        before = daily(client, a)["g4"]
        post(
            client, a, DECIDE, command(before["items"][0], "exercise", case="hit"), 409
        )
        assert daily(client, a)["g4"] == before

        # Only the offline archive fixture can supply a release to the ordinary worker.
        state = client.app.state
        report_date = datetime.now(UTC).date().isoformat()
        state.brief.register(MU)
        for edition, text in enumerate((HIT, BASE), 1):
            at = datetime.now(UTC)
            doc = filing(
                edition,
                text,
                report=report_date,
                published_at=at.isoformat(),
                received_at=at.isoformat(),
            )
            page = {"events": [doc], "cursor": str(edition), "has_more": False}
            assert state.brief.commit(MU, page, at) == 1
            state.g4.poll()
            state.g4.poll()
            first, second = [daily(client, actor)["g4"]["items"][0] for actor in (a, b)]
            assert first["state"] == ("review" if edition == 1 else "quiet")
            assert second["state"] == "quiet"
            assert first["fact"]["evidence_key"] == second["fact"]["evidence_key"]
            for item in first, second:
                assert (
                    item["fact"]["version"] == edition and item["fact"]["quote"] == text
                )
                events = [e["data"] for e in item["history"] if e["kind"] == "evidence"]
                assert len(events) == edition and events[0]["value"] == "57"


def test_empty_watch_and_price_only_shortcut_leave_the_book_unchanged(tmp_path):
    with workbench(tmp_path / "exercise") as (client, a, b):
        before = daily(client, a)
        positions = before["g1"]["book"]["positions"]
        symbol = "NASDAQ:AMD"
        assert not any(p["instrument"] == symbol for p in positions)
        terms = {"thesis": "等下季客户验收"}
        watch = open_decision(client, a, symbol, terms, intent="watch")
        assert watch["lot_id"] is None and watch["state"] == "record"
        assert watch["active"]["terms"]["scenario"]["target"] is None
        assert watch["active"]["terms"]["rule"] is None
        post(
            client,
            a,
            DECIDE,
            command(
                watch,
                "confirm",
                choice="abandon",
                terms=terms,
                reason="不再跟踪本次验收",
                book_version=before["g1"]["book"]["version"],
            ),
        )
        after = daily(client, a)
        assert (
            next(p for p in after["g4"]["items"] if p["id"] == watch["id"])["state"]
            == "abandon"
        )
        price = {
            "request_id": "only-price",
            "action": "create",
            "create_topic": True,
            "task_id": "price-only",
            "expected_version": after["g1"]["plan"]["version"],
            "instrument": symbol,
            "threshold": "100",
            "relation": "close_above",
            "period": "1d",
            "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
            "thesis": "只提醒价格",
            "invalidation": "逾期停止",
            "next_question": "是否复核？",
        }
        post(client, a, API + "/g1/plan", price)
        end = daily(client, a)
        assert end["g4"] == after["g4"] and end["g1"]["book"]["positions"] == positions
        assert any(p["task_id"] == "price-only" for p in end["g1"]["plan"]["plans"])
        assert "price-only" not in str(daily(client, b))


@pytest.mark.parametrize("exercise", [False, True])
def test_workspace_cannot_be_reopened_in_the_other_mode(tmp_path, exercise):
    path = tmp_path / "original"
    with workbench(path, exercise=exercise) as (client, a, _):
        saved = daily(client, a)["g4"]
    with pytest.raises(ValueError):
        create_goal_app(path, decision_demo=not exercise, offline=True)
    with workbench(path, exercise=exercise) as (client, a, _):
        assert daily(client, a)["g4"] == saved


def deliver(state, version, text, published, received):
    doc = filing(
        version,
        text,
        report=published.date().isoformat(),
        published_at=published.isoformat(),
        received_at=received.isoformat(),
    )
    state.brief.register(MU)
    page = {"events": [doc], "cursor": str(version), "has_more": False}
    assert state.brief.commit(MU, page, received) == 1
    state.g4.poll()


def test_poll_cannot_write_to_an_exited_lot_or_follow_a_reused_label(tmp_path):
    with workbench(tmp_path / "ordinary", exercise=False) as (client, a, _):
        book = daily(client, a)["g1"]["book"]
        lot = next(p for p in book["positions"] if p["instrument"] == MU)
        terms = {
            "thesis": "仅跟踪原批次",
            "rule": {"quarter": "FY2027Q2", "threshold": "58"},
        }
        active = open_decision(client, a, MU, terms, lot["lot_id"])
        snapshots = []
        for version, (quantity, text) in enumerate((("0", HIT), ("3", BASE)), 1):
            post(
                client,
                a,
                API + "/portfolio",
                {
                    "request_id": f"quantity-{version}",
                    "action": "position",
                    "expected_version": book["version"],
                    "instrument": MU,
                    "label": "美光",
                    "lot": lot["lot"],
                    "quantity": quantity,
                    "currency": "USD",
                    "as_of": datetime.now(UTC).isoformat(),
                },
            )
            at = datetime.now(UTC)
            deliver(client.app.state, version, text, at, at)
            board = daily(client, a)
            book = board["g1"]["book"]
            snapshots.append(
                next(p for p in board["g4"]["items"] if p["id"] == active["id"])
            )
        reopened = next(p for p in book["positions"] if p["instrument"] == MU)
        assert reopened["lot"] == lot["lot"] and reopened["lot_id"] != lot["lot_id"]
        assert [p["state"] for p in snapshots] == ["exited", "exited"]
        assert [p["version"] for p in snapshots] == [active["version"]] * 2
        assert all(p["history"] == active["history"] for p in snapshots)


def test_disclosure_received_at_horizon_cannot_backfill_the_original_decision(tmp_path):
    start = datetime.now(UTC)
    clock = [start]
    with workbench(tmp_path / "ordinary", exercise=False, clock=lambda: clock[0]) as (
        client,
        a,
        _,
    ):
        horizon = (start + timedelta(days=2)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        terms = {
            "thesis": "仅在约定期限内监测",
            "horizon": horizon.date().isoformat(),
            "rule": {"quarter": "FY2027Q2", "threshold": "58"},
        }
        plan = open_decision(client, a, MU, terms, intent="watch")
        assert plan["state"] == "watching"
        clock[0] = horizon
        due = daily(client, a)["g4"]
        assert due["items"][0]["state"] == "due"
        # Public before the deadline, but not in this workspace until it was due.
        deliver(client.app.state, 1, HIT, horizon - timedelta(hours=1), horizon)
        after = daily(client, a)["g4"]
        assert after["items"][0]["state"] == "due"
        assert after == due


def test_before_cutoff_document_checked_later_keeps_actual_check_time(tmp_path):
    start = datetime.now(UTC)
    clock = [start]
    deadline = (start + timedelta(days=2)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    with workbench(tmp_path / "late-check", exercise=False, clock=lambda: clock[0]) as (
        client,
        a,
        _,
    ):
        open_decision(
            client,
            a,
            MU,
            {
                "thesis": "只使用到期之前已取得的信息",
                "rule": {"quarter": "FY2027Q2", "threshold": "58"},
                "horizon": deadline.date().isoformat(),
            },
        )
        clock[0] = deadline + timedelta(hours=1)
        delivered = deadline - timedelta(minutes=10)
        deliver(client.app.state, 1, HIT, deadline - timedelta(hours=1), delivered)
        (plan,) = daily(client, a)["g4"]["items"]
        assert plan["fact"]["value"] == "57"
        assert datetime.fromisoformat(plan["fact"]["available_at"]) < deadline
        assert datetime.fromisoformat(plan["history"][-1]["at"]) == clock[0]


def test_daily_worker_records_change_without_browser_or_new_requests(
    tmp_path, monkeypatch
):
    import time

    from cagent_os.interfaces.http import routes_goal04

    monkeypatch.setattr(routes_goal04, "POLL_SECONDS", 0.1)
    with workbench(tmp_path / "automatic", exercise=False) as (client, a, _):
        terms = {
            "thesis": "等待同季公告",
            "rule": {"quarter": "FY2027Q2", "threshold": "58"},
        }
        rule = open_decision(client, a, MU, terms)
        state = client.app.state
        state.brief.register(MU)
        now = datetime.now(UTC)
        doc = filing(
            1,
            HIT,
            report=now.date().isoformat(),
            published_at=now.isoformat(),
            received_at=now.isoformat(),
        )
        state.brief.commit(MU, {"events": [doc], "cursor": "1", "has_more": False}, now)
        stop = time.monotonic() + 5
        while time.monotonic() < stop:
            with state.research_store._access() as db:
                got = db.execute(
                    "SELECT seq FROM g4_events WHERE kind='evidence' AND owner='demo-a'"
                ).fetchone()
            if got:
                break
            time.sleep(0.05)
        assert got is not None
        assert got["seq"] == rule["version"] + 1
        (decision,) = daily(client, a)["g4"]["items"]
        assert decision["state"] == "review" and decision["fact"]["value"] == "57"
