"""Goal 01 HTTP paths against temporary workspaces and synthetic market data."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from cagent_os.research import g1_market
from cagent_os.research.g1_demo import create_goal_app

API = "/api/v2/research"
DAILY = API + "/daily"
BOOK = API + "/g1/portfolio"
AGENDA = API + "/g1/agenda"
NOW = datetime(2026, 12, 23, 22, tzinfo=UTC)
ADD = {
    "action": "add",
    "kind": "review",
    "title": "甲的库存复核",
    "request_id": "review",
    "expected_version": 0,
    "due": "2027-01-10",
}
MU = {
    "instrument": "NASDAQ:MU",
    "quantity": "10",
    "cost_price": "90",
    "currency": "USD",
    "label": "甲的模拟仓",
    "as_of": "2024-10-01T10:00:00Z",
}


def no_provider(*args):
    pytest.fail("Offline workspaces must not launch a public provider")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(g1_market, "_fetch", no_provider)


@contextmanager
def goal(root, *, seed=False):
    app, key = create_goal_app(
        root, offline=True, seed=seed, collector=no_provider, clock=lambda: NOW
    )
    with TestClient(app) as client:

        def login(actor):
            reply = client.post(API + "/demo/session", json={"actor": actor, "key": key})
            reply.raise_for_status()
            return {"Authorization": "Bearer " + reply.json()["token"]}

        yield client, login("a"), login("b")


@pytest.fixture
def lab(tmp_path):
    with goal(tmp_path / "goal") as actors:
        yield actors


def daily(client, actor):
    reply = client.get(DAILY, headers=actor)
    reply.raise_for_status()
    assert "no-store" in reply.headers["cache-control"]
    board = reply.json()
    assert board["g1"]["offline"] and not board["g1"]["updating"]
    return board


def post(client, actor, route, body, expected=200):
    reply = client.post(route, headers=actor, json=body)
    assert reply.status_code == expected, reply.text
    if expected == 200:
        assert "no-store" in reply.headers["cache-control"]
    return reply.json()


def upload(fmt, data, version=0, key="positions"):
    return {
        "format": fmt,
        "content": data if isinstance(data, str) else json.dumps(data),
        "request_id": key,
        "expected_version": version,
    }


def test_daily_uses_the_same_market_clock_for_quote_freshness(lab):
    client, a, b = lab
    for actor in (a, b):
        assert datetime.fromisoformat(daily(client, actor)["as_of"]) == NOW


def test_requires_auth_no_owner_override_and_no_online_refresh(lab):
    client, a, b = lab
    assert client.get(DAILY).status_code == 401
    assert client.get(DAILY + "?owner=demo-b", headers=a).status_code == 422
    for route, body in ((BOOK, upload("manual", MU)), (AGENDA, ADD)):
        post(client, {}, route, body, 401)
        post(client, {"X-Principal-Id": "demo-b"}, route, body, 401)
        post(client, {"Authorization": "Bearer invalid"}, route, body, 401)
        post(client, a, route, body | {"owner": "demo-b"}, 422)
        post(client, a, route + "?owner=demo-b", body, 422)
    post(client, a, API + "/g1/check", {}, 409)
    for actor in (a, b):
        desk = daily(client, actor)["g1"]
        assert desk["book"]["version"] == desk["agenda"]["version"] == 0
        assert desk["last_cycle"] is None


def test_manual_entry_csv_and_valuation_through_daily(lab, monkeypatch):
    client, a, b = lab
    original = upload("manual", MU)
    receipt = post(client, a, BOOK, original)
    assert receipt == {"version": 1, "count": 1, "duplicate": False}
    assert post(client, a, BOOK, original) == receipt | {"duplicate": True}
    csv = "instrument,quantity,currency\nCASH:USD,500,USD\n"
    post(client, a, BOOK, upload("csv", csv, 0, "cash"), 409)
    post(client, a, BOOK, upload("csv", csv, 1, "cash"))
    unpriced = daily(client, a)["g1"]["book"]["totals"][0]
    assert unpriced["cash"] == 500 and unpriced["market_value"] is None

    # The only provider boundary is replaced before refreshing the real archive.
    rows = [["2026-12-22", 100, 102, 98, 100, 10], ["2026-12-23", 101, 112, 99, 110, 20]]
    monkeypatch.setattr(g1_market, "_fetch", lambda *_: rows)
    monkeypatch.setattr(g1_market, "_now", lambda: NOW)
    desk = client.app.state.g1
    assert desk.market.refresh("NASDAQ:MU", NOW) == 2
    desk.evaluate()
    board = daily(client, a)
    book = board["g1"]["book"]
    assert book["version"] == board["portfolio"]["version"] == 2
    stock = next(row for row in book["positions"] if not row["is_cash"])
    assert stock["lot_id"] == 1 and stock["market_value"] == 1100
    assert stock["weight_pct"] == pytest.approx(68.75)
    assert stock["contribution_pct"] == pytest.approx(100 / 15)
    (totals,) = book["totals"]
    assert totals["market_value"] == 1600 and totals["unrealized_pnl"] == 200
    assert totals["daily_pnl"] == 100 and book["history"][0]["totals"] == [totals]
    other = daily(client, b)
    assert other["g1"]["quotes"]["NASDAQ:MU"]["price"] == 110
    assert other["g1"]["book"]["history"] == [] and MU["label"] not in str(other)
    assert not other["portfolio"]["positions"]
    # The same request ID and lot in another actor's scope are independent.
    post(client, b, BOOK, upload("manual", MU | {"quantity": "1", "label": "乙"}))
    assert daily(client, b)["g1"]["book"]["totals"][0]["market_value"] == 110
    assert daily(client, a)["g1"]["book"] == book


def test_broker_fixture_imports_keep_balances_distinct_and_discard_unrelated_fields(lab):
    client, a, b = lab
    okx = {
        "code": "0",
        "data": [
            {
                "details": [
                    {"ccy": "BTC", "cashBal": "0.05", "openAvgPx": "65000", "spotBal": "1"},
                    {"ccy": "USDT", "cashBal": "300"},
                ]
            }
        ],
    }
    usmart = {
        "code": 0,
        "data": {
            "assetSingleInfoRespVOS": [
                {
                    "multiAssetBusinessType": 21,
                    "moneyType": 1,
                    "cashBalance": "500",
                    "fundAccount": "ignored-fixture-id",
                    "holdInfos": [
                        {"code": "MU", "curHoldNum": "2", "costPrice": "90", "marketValue": "9999"},
                    ],
                },
                {
                    "multiAssetBusinessType": 11,
                    "moneyType": 2,
                    "holdInfos": [
                        {"code": "00700", "curHoldNum": "100", "costPrice": "300"},
                    ],
                },
            ]
        },
    }
    assert post(client, a, BOOK, upload("okx", okx))["version"] == 2
    assert post(client, a, BOOK, upload("usmart", usmart, 2, "stocks"))["count"] == 3
    board = daily(client, a)
    assert "ignored-fixture-id" not in str(board)
    book = board["g1"]["book"]
    assert board["portfolio"]["version"] == book["version"] == 5
    rows = {row["instrument"]: row for row in book["positions"]}
    assert rows["OKX:BTC-USDT"]["quantity"] == "0.05"
    assert rows["OKX:BTC-USDT"]["cost_price"] is None
    assert rows["CASH:USDT"]["market_value"] == 300
    assert rows["CASH:USD"]["market_value"] == 500
    assert rows["NASDAQ:MU"]["cost_value"] == 180
    assert rows["HKEX:00700"]["cost_value"] == 30000
    assert all(t["market_value"] is None for t in book["totals"])
    assert not daily(client, b)["g1"]["book"]["positions"]


def test_invalid_portfolio_batches_reject_without_partial_writes(lab):
    client, a, _ = lab
    for cmd in (
        upload("json", [MU, MU | {"lot": "2", "quantity": "-1"}]),
        upload("csv", "instrument,quantity,currency\nCASH:USD,5,USD\nBAD,,HKD"),
        upload("manual", MU | {"as_of": "2024-02-31T12:00:00Z"}),
        upload("manual", MU | {"owner": "demo-b"}),
        upload("okx", {"code": "1", "data": []}),
        upload("usmart", {"apiKey": "simulated", "holdInfos": []}),
        upload("order", MU),
    ):
        post(client, a, BOOK, cmd, 422)
    assert daily(client, a)["g1"]["book"]["version"] == 0
    post(client, a, BOOK, upload("json", [MU]))
    post(client, a, BOOK, upload("json", [MU | {"quantity": "12"}], 1, "same-time"), 409)
    assert daily(client, a)["g1"]["book"]["positions"][0]["quantity"] == "10"


def test_agenda_private_task_replay_done_reopen_and_reschedule_survive_restart(tmp_path):
    root = tmp_path / "goal"
    task = {
        "action": "create",
        "request_id": "create-task",
        "task_id": "inventory",
        "spec": {
            "kind": "manual",
            "instrument": "NASDAQ:MU",
            "question": "库存如何变化？",
            "judgment": "待核对",
        },
    }
    add = ADD | {"task_id": task["task_id"]}
    done = {"action": "done", "item_id": 1, "request_id": "done", "expected_version": 1}
    move = {**done, "request_id": "move", "action": "move", "due": "2027-01-15"}
    with goal(root) as (client, a, b):
        post(client, a, API + "/commands", task)
        task_url = API + "/tasks/inventory"
        initial = client.get(task_url, headers=a)
        initial.raise_for_status()
        post(client, b, AGENDA, add, 404)
        receipt = post(client, a, AGENDA, add)
        assert receipt == {"version": 1, "item_id": 1}
        post(client, b, AGENDA, done | {"expected_version": 0}, 404)
        post(client, a, AGENDA, add | {"title": "修改请求内容"}, 409)
        assert post(client, a, AGENDA, done) == {"version": 2, "item_id": 1}
        assert daily(client, a)["g1"]["agenda"]["items"][0]["done"] is True
        assert client.get(task_url, headers=a).json() == initial.json()
        post(client, a, AGENDA, move, 409)
        post(client, a, AGENDA, move | {"expected_version": 2}, 409)
        post(client, a, AGENDA, done | {"request_id": "done-again", "expected_version": 2}, 409)
        reopen = {**done, "action": "reopen", "request_id": "reopen", "expected_version": 2}
        assert post(client, a, AGENDA, reopen)["version"] == 3
        assert post(client, a, AGENDA, move | {"expected_version": 3})["version"] == 4
        assert post(client, a, AGENDA, add) == receipt
        result = daily(client, a)["g1"]["agenda"]
        (item,) = result["items"]
        assert result["version"] == 4 and item["done"] is False and item["due"] == move["due"]
        assert item["task_id"] == "inventory" and item["title"] == ADD["title"]
        assert [event["action"] for event in item["history"]] == ["add", "done", "reopen", "move"]
        assert [event["due"] for event in item["history"]] == [ADD["due"]] * 3 + [move["due"]]
        assert all(event["at"] == NOW.isoformat() for event in item["history"])
        assert ADD["title"] not in str(daily(client, b))
    with goal(root) as (client, a, b):
        assert post(client, a, AGENDA, done)["version"] == 2
        assert daily(client, a)["g1"]["agenda"] == result
        assert daily(client, b)["g1"]["agenda"] == {"version": 0, "items": []}


def test_bad_dates_and_changes_preserve_agenda(lab):
    client, a, _ = lab
    for fields in (
        {"due": "2027-02-29"},
        {"due": 1735689600},
        {"due": "2027-01-10T12:00:00Z"},
        {"title": " "},
        {"kind": "order"},
        {"expected_version": False},
    ):
        post(client, a, AGENDA, ADD | fields, 422)
    post(client, a, AGENDA, ADD)
    before = daily(client, a)["g1"]["agenda"]
    change = {"action": "move", "request_id": "move", "item_id": 1, "expected_version": 1}
    for date in ("2027-04-31", "not-a-date", 1735689600, None):
        post(client, a, AGENDA, change | {"due": date}, 422)
    post(client, a, AGENDA, change | {"action": "reopen"}, 409)
    post(client, a, AGENDA, change | {"action": "done", "item_id": True}, 422)
    post(client, a, AGENDA, change | {"action": "done", "item_id": 100}, 404)
    assert daily(client, a)["g1"]["agenda"] == before


def test_public_calendar_is_distinct_from_private_earnings_reminders(lab):
    client, a, b = lab
    calendar = daily(client, a)["g1"]["calendar"]
    assert datetime.fromisoformat(calendar["checked_at"]) <= NOW
    assert "快照" in calendar["status"]
    first = [event for event in calendar["events"] if event["date"] == "2027-01-27"]
    assert {event["kind"] for event in first} == {"earnings", "macro"}
    assert {event["timezone"] for event in first} == {"Europe/Amsterdam", "America/New_York"}
    assert all(
        event["source"] and event["status"] and event["url"].startswith("https://")
        for event in first
    )
    assert {event["instrument"] for event in calendar["events"]} == {None, "NASDAQ:ASML"}
    post(client, a, AGENDA, ADD | {"kind": "earnings", "due": "2027-01-27"})
    current, other = daily(client, a)["g1"], daily(client, b)["g1"]
    assert current["calendar"] == other["calendar"] == calendar
    assert current["agenda"]["items"][0]["kind"] == "earnings"
    assert not other["agenda"]["items"]


def test_seed_has_private_quantities_matching_lots_and_no_duplicate_initialization(tmp_path):
    root = tmp_path / "goal"
    with goal(root, seed=True) as (client, a, b):
        for actor, mu, cash in ((a, "10", 5800), (b, "5", 2400)):
            board = daily(client, actor)
            g1 = board["g1"]
            book = g1["book"]
            rows = {p["instrument"]: p for p in book["positions"]}
            assert set(rows) == {"NASDAQ:MU", "NASDAQ:NVDA", "CASH:USD", "OKX:BTC-USDT"}
            assert rows["NASDAQ:MU"]["quantity"] == mu
            assert rows["CASH:USD"]["market_value"] == cash
            assert rows["NASDAQ:MU"]["cost_price"] == 210
            assert rows["NASDAQ:MU"]["price"] is None
            assert book["version"] == board["portfolio"]["version"] == 5
            assert len(g1["plan"]["plans"]) == 2
            for plan in g1["plan"]["plans"]:
                assert plan["lot_id"] == rows[plan["instrument"]]["lot_id"]
            assert len(g1["agenda"]["items"]) == 2
            assert {item["kind"] for item in g1["agenda"]["items"]} == {"todo", "review"}
        post(client, a, AGENDA, ADD | {"expected_version": 2})
    with goal(root, seed=True) as (client, a, b):
        first, other = daily(client, a)["g1"], daily(client, b)["g1"]
        assert first["book"]["version"] == other["book"]["version"] == 5
        assert first["agenda"]["version"] == 3 and other["agenda"]["version"] == 2
        assert len(first["plan"]["plans"]) == len(other["plan"]["plans"]) == 2
