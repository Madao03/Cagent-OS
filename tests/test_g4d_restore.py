"""Restore two private workspaces in a fresh directory and reopen the untouched original."""

import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest
from fastapi.testclient import TestClient
from test_g1_routes import upload
from test_g4_acceptance import open_decision
from test_g4d_isolation import API, MU, PEOPLE, TASK, Reader

from cagent_os.auth import InvitationCodeError
from cagent_os.research import dual_backup
from cagent_os.research.dual import Members, create_dual_app
from cagent_os.research.dual_backup import MANIFEST, backup_workspace, restore_workspace
from cagent_os.research.dual_members import ACCOUNTS, SEALED
from cagent_os.research.store import Conflict, StoreError

LOGIN = "/api/v1/auth/login"
SCOPE = {"account": "paper", "venue": "NASDAQ", "plan": 1, "revision": 1}


def _login(client, index, *, enabled=True):
    name, pin, marker = PEOPLE[index]
    reply = client.post(LOGIN, json={"username": name, "pin": pin})
    if not enabled:
        assert reply.status_code == 401 and "token" not in reply.json()
        return None
    assert reply.status_code == 200
    data = reply.json()
    return Reader(
        client,
        {"Authorization": "Bearer " + data["token"]},
        data["user"]["id"],
        marker,
        PEOPLE[1 - index][2],
    )


def _setup(root):
    paths = {}
    ids = []
    with Members.initialize(root) as users:
        for name, pin, marker in PEOPLE:
            owner = users.provision(name, pin).id
            ids.append(owner)
            for folder, data in [
                (
                    "inputs",
                    {
                        "title": marker + " 纪要",
                        "locator": "纪要第 1 页",
                        "text": marker + " 订单确认",
                    },
                ),
                (
                    "news",
                    {
                        "kind": "report",
                        "source": "本人材料",
                        "title": marker + " 研报",
                        "locator": "研报第 2 页",
                        "text": marker + " 库存变化",
                    },
                ),
            ]:
                path = Path(folder) / owner / "note.json"
                paths[path] = json.dumps(
                    data | {"instruments": [MU]}, ensure_ascii=False
                ).encode()
                (root / path).parent.mkdir()
                (root / path).write_bytes(paths[path])
    return ids, paths


def _prepare(reader, index):
    reader.task()
    board = reader.own("/daily")
    assert board["portfolio"]["version"] == 1
    assert board["portfolio"]["inbox"][0]["id"] == 1
    quote = reader.marker + " 订单确认"
    reader.read(
        "/g3/memory",
        {
            "action": "save",
            "request_id": "remember",
            "expected_version": 0,
            "task_id": TASK,
            "instrument": MU,
            "report_id": "mu-fy27-q1-v1",
            "hypothesis": "等待验收 " + reader.marker,
            "disproof": "下游订单流失",
            "next_step": "查验收",
            "due": "2029-03-01",
            "quotes": [{"inbox_id": 1, "quote": quote}],
        },
    )
    qty = 10 + index
    position = upload(
        "manual",
        {
            "instrument": MU,
            "currency": "USD",
            "lot": "增量仓",
            "label": reader.marker,
            "quantity": str(qty),
            "cost_price": str(90 + index),
        },
        version=1,
    )
    assert reader.read("/g1/portfolio", position)["version"] == 2
    terms = {
        "thesis": reader.marker + " 核对指引",
        "rule": {"quarter": "FY2027Q2", "threshold": "58" if index == 0 else "59.5"},
    }
    plan = open_decision(
        reader.client, reader.headers, MU, terms, lot_id=2, intent="reduce"
    )
    assert plan["id"] == 1 and plan["revision"] == 1
    now = datetime.now(UTC).isoformat()
    reports = SCOPE | {
        "expected_version": 0,
        "request_id": "same-batch",
        "format": "json",
        "content": json.dumps(
            [
                {
                    "kind": "order",
                    "event_id": "O1",
                    "at": now,
                    "side": "sell",
                    "qty": "3",
                },
                {
                    "kind": "fill",
                    "event_id": "F1",
                    "order_id": "O1",
                    "at": now,
                    "qty": "2",
                    "price": "114",
                    "fee": "0",
                    "note": reader.marker,
                },
                {"kind": "cancel", "event_id": "C1", "order_id": "O1", "at": now},
            ]
        ),
    }
    receipt = reader.read("/g4b/reports", reports)
    assert receipt == {"added": 3, "duplicates": 0, "version": 3}
    prior = board["g2"]["strategy"]["edition"]
    edition = reader.read(
        "/g2/run",
        {
            "request_id": "strategy",
            "expected_version": prior,
            "source": "demo",
            "sessions": 40,
            "config": {"wait_days": 7 + index},
        },
    )["edition"]
    reader.read("/g2/check", {})
    feed = reader.own("/daily")["g2"]["feed"]
    assert len(feed["news"]) == 2
    news = next(doc for doc in feed["news"] if doc["kind"] == "report")
    reader.read(
        "/g2/feed/read",
        {
            "request_id": "read",
            "edition": feed["edition"],
            "document_ids": [news["id"]],
        },
    )
    checkpoint = reader.read(
        "/desk/actions",
        {
            "action": "checkpoint",
            "request_id": "seen",
            "snapshot": reader.read("/daily")["snapshot"],
        },
    )
    return {
        "position": position,
        "reports": reports,
        "receipt": receipt,
        "edition": edition,
        "news_id": news["id"],
        "brief": feed["edition"],
        "checkpoint": checkpoint["checkpoint"],
        "terms": terms,
        "qty": qty,
        "quote": quote,
    }


def _verify(reader, index, saved):
    # Exact request and event retries after restore must retain the first receipt.
    assert reader.read("/g1/portfolio", saved["position"])["duplicate"]
    assert reader.read("/g4b/reports", saved["reports"]) == saved["receipt"]
    replay = reader.own("/g4b/replay", SCOPE)
    assert len(replay["execution"]["fills"]) == 1
    assert replay["execution"]["position"] == str(saved["qty"] - 2)
    assert replay["version"] == 3
    board = reader.own("/daily")
    assert board["checkpoint"] == saved["checkpoint"]
    assert board["portfolio"]["version"] == 2 and len(board["items"]) == 1
    (position,) = board["g1"]["book"]["positions"]
    assert position["lot_id"] == 2 and position["quantity"] == str(saved["qty"])
    assert position["cost_price"] == 90 + index
    (view,) = board["g3"]["memory"]["items"]
    assert not board["g3"]["memory"]["shared"]
    assert view["quotes"] == [{"doc_id": None, "inbox_id": 1, "quote": saved["quote"]}]
    (citation,) = reader.lookup(reader.marker)["citations"]
    assert citation["quote"] == saved["quote"] and citation["source_id"] == "inbox:1"
    assert board["g4"]["items"][0]["active"]["terms"]["rule"] == saved["terms"]["rule"]
    (row,) = reader.own(f"/g2/brief/versions/{saved['brief']}")["rows"]
    assert row["held"] and row["instrument"] == MU
    receipt = reader.read(f"/g2/validation/{saved['edition']}")
    assert receipt["config"]["wait_days"] == 7 + index
    assert receipt["comparison"]["groups"][2]["complete"]
    assert (
        reader.own("/g2/document/" + saved["news_id"])["text"]
        == reader.marker + " 库存变化"
    )
    assert not reader.search(reader.other)["hits"]
    assert len(reader.search(reader.marker)["hits"]) == 2
    assert [d["id"] for d in board["g2"]["feed"]["news"] if d["read"]] == [
        saved["news_id"]
    ]


def test_restore_disabled_first_then_each_reader_and_rollback(tmp_path):
    root = tmp_path / "working"
    snapshot = tmp_path / "backup"
    target = tmp_path / "restored"
    owners, originals = _setup(root)
    with TestClient(create_dual_app(root)) as client:
        users = [_login(client, i) for i in range(2)]
        assert [u.owner for u in users] == owners
        saved = [_prepare(u, i) for i, u in enumerate(users)]
        with pytest.raises(Conflict):
            backup_workspace(root, snapshot)
        assert not snapshot.exists()
        client.app.state.members.set_disabled(PEOPLE[1][0], True)
        users[1].read("/daily", status=401)
        users[0].own("/daily")

    started = perf_counter()
    assert backup_workspace(root, snapshot) == snapshot
    backup_ms = (perf_counter() - started) * 1000
    metadata = (snapshot / MANIFEST).read_bytes()
    assert (snapshot / "data" / SEALED).is_file()
    started = perf_counter()
    assert restore_workspace(snapshot, target) == target
    restore_ms = (perf_counter() - started) * 1000
    size = sum(f.stat().st_size for f in snapshot.rglob("*") if f.is_file())
    print(
        f"04D snapshot {size} bytes · backup {backup_ms:.1f} ms · restore {restore_ms:.1f} ms"
    )
    assert not (target / SEALED).exists()
    for name, body in originals.items():
        assert (target / name).read_bytes() == body == (root / name).read_bytes()

    with Members(target) as current:
        assert not current.owners()
        for owner in owners:
            assert current.users.get_by_id(owner).disabled
    with TestClient(create_dual_app(target)) as client:
        for i, prior in enumerate(users):
            _login(client, i, enabled=False)
            assert client.get(API + "/daily", headers=prior.headers).status_code == 401
        assert not client.app.state.source_status
        client.app.state.members.set_disabled(PEOPLE[0][0], False)
        a = _login(client, 0)
        assert a.owner == owners[0]
        _verify(a, 0, saved[0])
        repeat = saved[0]["reports"] | {
            "expected_version": 3,
            "request_id": "re-import",
        }
        assert a.read("/g4b/reports", repeat) == {
            "added": 0,
            "duplicates": 3,
            "version": 3,
        }
        assert a.read("/g4b/replay", SCOPE)["duplicates"] == 3
        _login(client, 1, enabled=False)
        assert client.get(API + "/daily", headers=users[0].headers).status_code == 401
        assert a.read(
            "/desk/actions",
            {
                "action": "watch",
                "request_id": "after-restore",
                "instrument": "NASDAQ:AMD",
                "label": "恢复后的标的",
            },
        )
    with Members(target) as current:
        current.set_disabled(PEOPLE[1][0], False)
    with TestClient(create_dual_app(target)) as client:
        assert client.get(API + "/daily", headers=a.headers).status_code == 401
        for i in range(2):
            assert (
                client.get(API + "/daily", headers=users[i].headers).status_code == 401
            )
            reader = _login(client, i)
            assert reader.owner == owners[i]
            _verify(reader, i, saved[i])
            assert reader.read("/g4b/replay", SCOPE)["duplicates"] == (
                3 if i == 0 else 0
            )
            assert bool(reader.read("/daily")["watchlist"]) == (i == 0)
            reader.read("/g2/document/" + saved[1 - i]["news_id"], status=404)
    # Roll back by reopening the unchanged original. New work stays on the restored copy.
    with TestClient(create_dual_app(root)) as client:
        original = _login(client, 0)
        assert original.owner == owners[0] and not original.read("/daily")["watchlist"]
        _verify(original, 0, saved[0])
        assert original.read("/g4b/replay", SCOPE)["duplicates"] == 0
        _login(client, 1, enabled=False)
    assert (snapshot / MANIFEST).read_bytes() == metadata


def test_no_reuse_of_an_old_unclaimed_invitation_or_operator_test_file(tmp_path):
    source = tmp_path / "working"
    with Members.initialize(source) as accounts:
        first = accounts.provision(*PEOPLE[0][:2])
        (old,) = accounts.available()
    (source / "test-pins.json").write_text("do not archive", encoding="utf-8")
    backup = backup_workspace(source, tmp_path / "backup")
    assert not (backup / "data" / "test-pins.json").exists()
    restored = restore_workspace(backup, tmp_path / "fresh")
    assert not (restored / "test-pins.json").exists()
    with Members(restored) as accounts:
        assert not accounts.active(first.id)
        (fresh,) = accounts.available()
        assert old != fresh
        with pytest.raises(InvitationCodeError):
            accounts.provision(*PEOPLE[1][:2], old)
        second = accounts.provision(*PEOPLE[1][:2], fresh)
        assert accounts.owners() == (second.id,)
    with Members(source) as accounts:
        assert accounts.active(first.id) and accounts.available() == (old,)


def test_refuse_existing_target_and_direct_use_of_snapshot_data(tmp_path):
    source = tmp_path / "working"
    with Members.initialize(source), pytest.raises(Conflict):
        backup_workspace(source, tmp_path / "busy")
    assert not (tmp_path / "busy").exists()
    snapshot = backup_workspace(source, tmp_path / "snapshot")
    existing = tmp_path / "existing"
    existing.mkdir()
    note = existing / "keep"
    note.write_text("preserve")
    for operation, root in ((backup_workspace, source), (restore_workspace, snapshot)):
        for destination in (root, existing, root / "nested"):
            with pytest.raises(Conflict):
                operation(root, destination)
        assert not (root / "nested").exists()
        assert note.read_text() == "preserve"
    for operation in (Members, create_dual_app):
        with pytest.raises((StoreError, ValueError)):
            operation(snapshot / "data")
    with pytest.raises((StoreError, ValueError)):
        backup_workspace(snapshot / "data", tmp_path / "unsealed")
    assert not (tmp_path / "unsealed").exists()


@pytest.mark.parametrize(
    "damage",
    ["identity", "file", "missing", "extra", "database", "manifest", "symlink"],
)
def test_incomplete_or_changed_backup_never_appears_as_a_workspace(tmp_path, damage):
    source = tmp_path / "working"
    with Members.initialize(source):
        pass
    original = source / "news" / "notes.json"
    original.write_text("untouched")
    backup = backup_workspace(source, tmp_path / "snapshot")
    data = backup / "data"
    copy = data / "news" / "notes.json"
    if damage == "identity":
        (data / dual_backup.MARKER).write_text("invalid workspace")
    elif damage == "file":
        copy.write_text("wrong")
    elif damage == "missing":
        copy.unlink()
    elif damage == "extra":
        (data / "inputs" / "new.json").write_text("unexpected")
    elif damage == "database":
        (data / "desk" / "research.db").write_bytes(b"damaged")
    elif damage == "manifest":
        (backup / MANIFEST).write_text("invalid manifest")
    else:
        copy.unlink()
        copy.symlink_to(original)
    target = tmp_path / "restored"
    with pytest.raises((StoreError, ValueError)):
        restore_workspace(backup, target)
    assert not target.exists() and original.read_text() == "untouched"
    assert not list(tmp_path.glob(".04d-restore-*"))


def test_mixed_databases_cannot_be_backed_up(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    for path in (one, two):
        with Members.initialize(path):
            pass
    (two / ACCOUNTS).write_bytes((one / ACCOUNTS).read_bytes())
    out = tmp_path / "mixed"
    with pytest.raises(StoreError):
        backup_workspace(two, out)
    assert not out.exists() and not list(tmp_path.glob(".04d-copy-*"))


def test_late_input_aborts_snapshot_and_retains_new_contents(tmp_path, monkeypatch):
    source = tmp_path / "working"
    with Members.initialize(source):
        pass
    original = source / "news" / "entry.json"
    original.write_text("before")
    snapshot = tmp_path / "backup"
    copy = dual_backup._copy

    def changed(*args, **kwargs):
        identity = copy(*args, **kwargs)
        original.write_text("updated while copying")
        return identity

    with monkeypatch.context() as patch:
        patch.setattr(dual_backup, "_copy", changed)
        with pytest.raises(Conflict):
            backup_workspace(source, snapshot)
    assert not snapshot.exists() and not list(tmp_path.glob(".04d-copy-*"))
    backup_workspace(source, snapshot)
    assert (
        (snapshot / "data" / "news" / "entry.json").read_text()
        == original.read_text()
        == "updated while copying"
    )


def test_interrupted_restore_never_publishes_an_active_working_copy(
    tmp_path, monkeypatch
):
    source = tmp_path / "working"
    with Members.initialize(source):
        pass
    snapshot = backup_workspace(source, tmp_path / "snapshot")
    target = tmp_path / "restored"
    original_copy = dual_backup._copy

    def interrupted(*args, **kwargs):
        original_copy(*args, **kwargs)
        raise OSError("simulated local write interruption")

    with monkeypatch.context() as patch:
        patch.setattr(dual_backup, "_copy", interrupted)
        with pytest.raises(OSError):
            restore_workspace(snapshot, target)
    assert not target.exists() and not list(tmp_path.glob(".04d-restore-*"))
    assert restore_workspace(snapshot, target) == target
