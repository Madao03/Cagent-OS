"""Integrated return-to-work lab checks. All inputs are synthetic and owner-scoped."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.daily import project_day
from cagent_os.research.desk_demo import create_demo_app

ROOT = "/api/v2/research"


@pytest.fixture
def desk(tmp_path):
    app, key = create_demo_app(tmp_path / "desk", lab=True)
    with TestClient(app) as client:

        def login(actor):
            r = client.post(ROOT + "/demo/session", json={"actor": actor, "key": key})
            r.raise_for_status()
            return {"Authorization": "Bearer " + r.json()["token"]}

        yield client, login("a"), login("b")


def read(client, auth):
    r = client.get(ROOT + "/daily", headers=auth)
    r.raise_for_status()
    assert "no-store" in r.headers["cache-control"]
    return r.json()


def post(client, auth, endpoint, code=200, **fields):
    r = client.post(ROOT + endpoint, headers=auth, json=fields)
    assert r.status_code == code, r.text
    return r.json()


def send(client, auth, action, request_id, **fields):
    version = read(client, auth)["portfolio"]["version"]
    return post(
        client,
        auth,
        "/portfolio",
        action=action,
        expected_version=version,
        request_id=request_id,
        **fields,
    )


def test_personal_day_and_coverage(desk):
    client, a, b = desk
    assert client.get(ROOT + "/daily").status_code == 401
    assert client.get(ROOT + "/daily?owner=demo-b", headers=a).status_code == 422
    assert read(client, a)["day"]["feed"]["status"] == "unchecked"
    for symbol, cc in (("HKEX:100", "HKD"), ("OKX:XMINIMAXUSDT", "USDT")):
        send(
            client,
            a,
            "position",
            "position-" + cc,
            instrument=symbol,
            lot="底仓",
            label="同一家公司",
            currency=cc,
            quantity="1.2",
            as_of=datetime.now(UTC).isoformat(),
        )
    old = read(client, a)
    send(
        client,
        a,
        "capture",
        "different-market",
        title="仅港股",
        locator="模拟",
        text="仅观察港股",
        instruments=["hkex:100"],
    )
    d = read(client, a)
    lots = {p["instrument"]: p for p in d["day"]["positions"]}
    assert (
        lots["HKEX:100"]["materials"] == [3]
        and not lots["OKX:XMINIMAXUSDT"]["materials"]
    )
    assert all(p["coverage"] == "unmonitored" for p in lots.values())
    assert all(
        p["instrument"] in {c["instrument"] for c in d["day"]["coverage"]}
        for p in lots.values()
    )
    assert not read(client, b)["day"]["positions"]
    assert "仅观察港股" not in str(read(client, b))
    post(
        client,
        a,
        "/desk/actions",
        409,
        action="checkpoint",
        request_id="old",
        snapshot=old["snapshot"],
    )
    assert read(client, a)["day"]["unread"] == [3]
    post(
        client,
        a,
        "/desk/actions",
        action="checkpoint",
        request_id="new",
        snapshot=d["snapshot"],
    )
    after = read(client, a)["day"]
    assert not after["unread"] and not after["changed"]
    assert (
        after["priority"] == old["day"]["priority"]
        and after["gaps"] == old["day"]["gaps"]
    )


def test_material_to_original_judgment_and_revision(desk):
    client, a, b = desk
    send(
        client,
        a,
        "capture",
        "research",
        title="模拟原文",
        locator="版本化来源",
        text="非 GAAP 毛利率指引 56% 至 58%。",
    )
    assert read(client, a)["day"]["signals"] == []
    send(client, a, "link", "add", id=1, task_ids=["mu-next"])
    d = read(client, a)["day"]
    assert d["signals"] == [{"id": 1, "tasks": ["mu-next"]}]
    assert not d["contexts"]["mu-core"]["materials"]
    assert d["contexts"]["mu-next"]["materials"][0]["linked"]
    path = "/notebook/mu-next"
    found = post(client, a, path + "/lookup", question="guidance")
    assert found["citations"][0]["source_id"] == "inbox:1"
    assert post(client, b, path + "/lookup", question="guidance")["state"] == "gap"
    assert (
        post(client, a, "/notebook/mu-core/lookup", question="guidance")["state"]
        == "gap"
    )
    decision = {
        "action": "card",
        "request_id": "first",
        "expected_version": 0,
        "source_ids": [],
        "inbox_ids": [1],
        "due": datetime.now(UTC).date().isoformat(),
        "decision": "wait",
        "thesis": "原假设",
        "disproof": "原反证",
        "next_step": "等公告",
    }
    post(client, a, "/notebook/mu-core", 409, **decision)
    post(client, b, path, 409, **decision)
    card = post(client, a, path, **decision)
    assert card["cards"][0]["inbox_ids"] == [1]
    item = next(x for x in read(client, a)["items"] if x["task_id"] == "mu-next")
    post(
        client,
        a,
        "/desk/actions",
        action="opinion",
        task_id="mu-next",
        expected_version=item["version"],
        note="另一个意见",
        request_id="new-opinion",
    )
    ctx = read(client, a)["day"]["contexts"]["mu-next"]
    assert (
        ctx["judgment"] == "原假设"
        and ctx["disproof"] == "原反证"
        and ctx["later_note"] == "另一个意见"
    )
    send(
        client,
        a,
        "capture",
        "amend",
        title="模拟更正",
        locator="版本化来源",
        text="指引撤回。",
        replaces_id=1,
        task_ids=["mu-next"],
    )
    assert post(client, a, path + "/lookup", question="guidance")["state"] == "gap"
    assert post(client, a, path, **decision) == card
    post(
        client,
        a,
        path,
        409,
        **(decision | {"request_id": "unseen", "expected_version": 1}),
    )
    assert read(client, a)["day"]["contexts"]["mu-next"]["materials"][0]["id"] == 3


def test_removing_lot_does_not_alter_other_lots_or_backfill_fills(desk):
    client, a, _ = desk
    before = datetime.now(UTC) - timedelta(days=1)
    for lot in ("增量仓", "底仓"):
        send(
            client,
            a,
            "position",
            "add-" + str(len(lot)),
            instrument="NASDAQ:MU",
            lot=lot,
            label="美光",
            currency="USD",
            quantity="3",
            as_of=before.isoformat(),
        )
    d = read(client, a)
    assert d["day"]["contexts"]["mu-core"]["held"]
    send(
        client,
        a,
        "position",
        "close",
        instrument="NASDAQ:MU",
        lot="底仓",
        label="美光",
        currency="USD",
        quantity="0",
        as_of=datetime.now(UTC).isoformat(),
    )
    snap = read(client, a)["day"]
    assert (
        snap["contexts"]["mu-core"]["exited"]
        and not snap["contexts"]["mu-core"]["held"]
    )
    assert snap["contexts"]["mu-add"]["held"]
    assert len(snap["positions"]) == 1 and snap["positions"][0]["task_ids"] == [
        "mu-add"
    ]
    assert snap["positions"][0]["coverage"] == "incomplete"


def test_daily_priority_never_limits_urgent_or_gaps():
    def item(i, route):
        return {
            "task_id": str(i),
            "status": "completed",
            "queue": route,
            "active_alert": route == "review",
            "has_gap": route == "gap",
            "updated": True,
            "instrument": "NASDAQ:EX",
            "lot": str(i),
        }

    tasks = [
        item(i, "review" if i < 4 else "pending" if i < 9 else "gap") for i in range(10)
    ]
    day = project_day(
        {
            "items": tasks,
            "actions": [],
            "checkpoint": None,
            "as_of": "2026-01-01T00:00:00Z",
            "coverage": [],
        },
        {"positions": [], "inbox": []},
        {str(i): {"cards": []} for i in range(10)},
        {},
        [],
        {str(i): {} for i in range(10)},
    )
    assert day["priority"] == ["0", "1", "2", "3"]
    assert day["pending"] == ["4", "5", "6"] and day["remaining"] == ["7", "8"]
    assert day["gaps"] == ["9"]
