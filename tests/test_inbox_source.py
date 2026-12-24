"""A local feed reads only small plain files, under an explicitly scoped owner."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

from cagent_os.research.inbox_source import poll_folder
from cagent_os.research.portfolio import Capture, Portfolio
from cagent_os.research.store import ResearchStore

ITEM = {
    "locator": "https://example.invalid/never-fetch",
    "title": "模拟披露",
    "text": "\n收入 100\n",
    "instruments": ["HKEX:100"],
}


def write(path, /, **changes):
    path.write_text(json.dumps(ITEM | changes, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def desk(tmp_path):
    with ResearchStore.create(tmp_path / "db", "test-feed") as store:
        yield Portfolio(store)


def changes(desk):
    with desk.store._access() as db:
        return db.total_changes


def test_unconfigured_vs_checked_and_invalid_path(tmp_path, desk):
    folder = tmp_path / "inputs"
    before = changes(desk)
    absent = poll_folder(desk, "a", folder)
    assert absent["status"] == "unchecked" and absent["at"] is None
    assert not folder.exists()
    folder.mkdir()
    (folder / "not-json.txt").write_text("unrelated")
    checked = poll_folder(desk, "a", folder)
    assert checked["status"] == "checked" and checked["files"] == 0
    assert datetime.fromisoformat(checked["at"]) <= datetime.now(UTC)
    assert poll_folder(desk, "a", folder / "not-json.txt")["status"] == "incomplete"
    assert poll_folder(desk, "a", folder / "..")["status"] == "incomplete"
    assert changes(desk) == before


def test_replay_and_restart_keep_reposts_read_only(tmp_path):
    folder = tmp_path / "inputs"
    folder.mkdir()
    write(folder / "b.json", text="第二份材料", locator="B", instruments=[])
    write(folder / "a.json")
    write(folder / "c.json", title="同文转载", locator="C", text="收入\t 100")
    root = tmp_path / "db"
    with ResearchStore.create(root, "test-feed") as store:
        desk = Portfolio(store)
        first = poll_folder(desk, "a", folder)
        assert (first["status"], first["files"], first["failed"]) == ("checked", 3, 0)
        state = desk.read("a")
        assert state["version"] == 2
        assert [s["locator"] for s in state["inbox"]] == ["B", ITEM["locator"]]
        assert state["inbox"][1]["text"] == ITEM["text"]
        assert state["inbox"][1]["instruments"] == ["HKEX:100"]
        assert desk.read("b")["version"] == 0
        before = changes(desk)
        assert poll_folder(desk, "a", folder)["status"] == "checked"
        assert changes(desk) == before
    with ResearchStore.open(root, "test-feed") as store:
        desk = Portfolio(store)
        before = changes(desk)
        assert poll_folder(desk, "a", folder)["status"] == "checked"
        assert changes(desk) == before
        assert desk.read("a") == state


def test_ambiguous_or_changed_source_never_replaces_earlier_material(tmp_path, desk):
    folder = tmp_path / "inputs"
    folder.mkdir()
    write(folder / "a.json")
    write(folder / "b.json", text="更正")
    result = poll_folder(desk, "a", folder)
    assert (result["status"], result["failed"]) == ("incomplete", 2)
    assert desk.read("a")["version"] == 0
    (folder / "b.json").unlink()
    assert poll_folder(desk, "a", folder)["status"] == "checked"
    original = desk.read("a")
    write(folder / "a.json", text="更正")
    report = poll_folder(desk, "a", folder)
    assert report["status"] == "incomplete" and report["failed"] == 1
    assert desk.read("a") == original
    desk.submit(
        "a",
        Capture(
            **(ITEM | {"text": "更正"}),
            action="capture",
            request_id="manual",
            expected_version=1,
            replaces_id=1,
        ),
    )
    write(folder / "old.json")
    before = changes(desk)
    assert poll_folder(desk, "a", folder)["status"] == "checked"
    assert changes(desk) == before
    assert desk.read("a")["inbox"][0]["text"] == "更正"


def test_extra_fields_malformed_and_large_files_never_block_good_record(tmp_path, desk):
    folder = tmp_path / "inputs"
    folder.mkdir()
    write(folder / "ok.json")
    for key, value in [
        ("owner", "b"),
        ("task_ids", []),
        ("path", "../../private"),
        ("request_id", "fake"),
        ("instruments", ["bad code"]),
        ("title", " "),
    ]:
        write(folder / f"{key}.json", **{key: value})
    (folder / "blank.json").write_text("{")
    (folder / "dup.json").write_text(
        '{"title":"a","title":"b","locator":"here","text":"article"}'
    )
    (folder / "huge.json").write_text(" " * 65536 + "{}")
    (folder / "bad.json").write_bytes(b"\xff")
    report = poll_folder(desk, "a", folder)
    assert (report["status"], report["files"], report["failed"]) == (
        "incomplete",
        11,
        10,
    )
    assert "private" not in str(report) and str(tmp_path) not in str(report)
    assert desk.read("a")["version"] == 1
    assert desk.read("b")["version"] == 0


def test_symbolic_and_hard_links_devices_and_parent_aliases_refused(tmp_path, desk):
    folder = tmp_path / "inputs"
    folder.mkdir()
    outside = tmp_path / "outside.json"
    write(outside)
    (folder / "soft.json").symlink_to(outside)
    (folder / "hard.json").hardlink_to(outside)
    (folder / "dir.json").mkdir()
    os.mkfifo(folder / "pipe.json")
    link = tmp_path / "alias"
    link.symlink_to(folder, target_is_directory=True)
    for target in (link, link / "dir.json"):
        assert poll_folder(desk, "a", target)["status"] == "incomplete"
    result = poll_folder(desk, "a", folder)
    assert (result["status"], result["files"], result["failed"]) == ("incomplete", 4, 4)
    assert desk.read("a")["version"] == 0


def test_concurrent_polls_only_ingest_once(tmp_path, desk):
    folder = tmp_path / "inputs"
    folder.mkdir()
    write(folder / "x.json")
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = list(pool.map(lambda _: poll_folder(desk, "same", folder), range(3)))
    assert {s["status"] for s in reports} == {"checked"}
    assert desk.read("same")["version"] == 1
    with desk.store._access() as db:
        assert db.execute("SELECT COUNT(*) FROM portfolio_receipts").fetchone()[0] == 1


def test_lab_polls_before_opening_a_browser_and_links_only_the_right_owner(tmp_path):
    from fastapi.testclient import TestClient

    from cagent_os.research.desk_demo import create_demo_app

    root = tmp_path / "lab"
    app, key = create_demo_app(root, lab=True)
    folder = root / "inputs" / "a"
    folder.mkdir(parents=True, exist_ok=True)
    write(folder / "initial.json", instruments=["nasdaq:mu"])
    with TestClient(app) as client:
        assert app.state.portfolio.read("demo-a")["version"] == 1
        assert app.state.portfolio.read("demo-b")["version"] == 0
        for actor, expected in (("a", 1), ("b", 0)):
            token = client.post(
                "/api/v2/research/demo/session", json={"actor": actor, "key": key}
            ).json()["token"]
            result = client.get(
                "/api/v2/research/daily", headers={"Authorization": "Bearer " + token}
            )
            result.raise_for_status()
            daily = result.json()
            assert len(daily["portfolio"]["inbox"]) == expected
            assert daily["day"]["feed"]["files"] == expected
            assert len(daily["day"]["contexts"]["mu-next"]["materials"]) == expected
            assert not daily["day"]["contexts"]["btc-core"]["materials"]
