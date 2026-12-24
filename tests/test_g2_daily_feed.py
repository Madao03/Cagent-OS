"""The daily reader uses disposable archives, simulated identities and a fixed clock."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.g1_demo import create_goal_app
from cagent_os.research.g2_daily_feed import FeedRead, FeedResearch
from cagent_os.research.g2_news import News
from cagent_os.research.portfolio import Capture
from cagent_os.research.store import Conflict, ResearchStore

NOW = datetime(2026, 12, 23, 22, tzinfo=UTC)
API = "/api/v2/research"
READ, ADD, SOCIAL = "/g2/feed/read", "/g2/feed/research", "/g2/feed/social"
MU, AMD, OTHER = "NASDAQ:MU", "NASDAQ:AMD", "NYSE:MU"


def put(root, name, actor="a", **changes):
    folder = root / "news" / f"demo-{actor}"
    folder.mkdir(exist_ok=True, parents=True)
    row = {
        "kind": "news", "title": "消息 " + name, "text": "正文 " + name,
        "source": "授权材料", "locator": name, "instruments": [MU, AMD, OTHER],
        "published_at": (NOW - timedelta(hours=2)).isoformat(),
    }
    (folder / f"{name}.json").write_text(json.dumps(row | changes), encoding="utf-8")


@pytest.fixture
def desk(tmp_path):
    root = tmp_path / "lab"
    clock = [NOW]
    app, key = create_goal_app(root, offline=True, clock=lambda: clock[0])
    with TestClient(app) as client:
        headers = {None: {}}
        for actor in ("a", "b"):
            result = client.post(API + "/demo/session", json={"key": key, "actor": actor})
            headers[actor] = {"Authorization": "Bearer " + result.json()["token"]}

        def call(path="/daily", payload=None, *, actor="a", status=200):
            if payload is None:
                res = client.get(API + path, headers=headers[actor])
            else:
                res = client.post(API + path, headers=headers[actor], json=payload)
            assert res.status_code == status, res.text
            if status == 200:
                assert "no-store" in res.headers["cache-control"]
            return res.json()

        yield root, clock, call


def test_personal_read_is_atomic_and_does_not_act_on_alerts_or_social(desk):
    root, clock, call = desk
    empty = call()["g2"]["feed"]
    assert empty["news"] == empty["social"] == []
    assert empty["last_read_at"] is None
    for actor in ("a", "b"):
        put(root, "notice", actor)
        put(root, "repost", actor, text="正文 notice")
        put(root, "post", actor, kind="social", text="正文 notice", instruments=[AMD])
        put(root, "macro", actor, instruments=[])
        call("/g2/check", {}, actor=actor)

    before = call()
    feed = before["g2"]["feed"]
    post, = feed["social"]
    assert post["kind"] == "social" and "read" not in post and post["watch"] == [AMD]
    assert len(feed["news"]) == 2 and all(not d["read"] for d in feed["news"])
    notice = next(d for d in feed["news"] if d["instruments"])
    assert notice["duplicate_count"] == 1 and notice["held"] == [MU]
    assert AMD in notice["watch"] and OTHER not in notice["watch"]
    ids = [d["id"] for d in feed["news"]]
    cmd = {"request_id": "seen", "edition": feed["edition"], "document_ids": ids}
    call(READ, cmd, actor=None, status=401)
    call(READ, cmd, actor="b", status=404)
    call(READ + "?owner=demo-b", cmd, status=422)
    for patch in ({"owner": "demo-b"}, {"document_ids": []}, {"edition": True}):
        call(READ, cmd | patch, status=422)
    call(READ, cmd | {"document_ids": ids + [post["id"]]}, status=404)
    assert call()["g2"]["feed"] == feed

    receipt = call(READ, cmd)
    assert receipt == {"edition": feed["edition"], "document_ids": ids}
    assert call(READ, cmd) == receipt
    call(READ, cmd | {"document_ids": ids[:1]}, status=409)
    after = call()
    assert datetime.fromisoformat(after["g2"]["feed"]["last_read_at"]) == NOW
    assert call(actor="b")["g2"]["feed"]["last_read_at"] is None
    assert all(d["read"] for d in after["g2"]["feed"]["news"])
    assert after["g2"]["feed"]["social"] == [post]
    assert after["g2"]["brief"] == before["g2"]["brief"]
    assert after["g2"]["links"] == []
    assert after["g1"]["agenda"] == before["g1"]["agenda"]
    assert after["g1"]["plan"] == before["g1"]["plan"]
    assert not any(d["read"] for d in call(actor="b")["g2"]["feed"]["news"])
    assert call("/g2/check", {})["edition"] == feed["edition"]
    clock[0] += timedelta(minutes=2)
    assert call(READ, cmd | {"request_id": "repeat"}) == receipt
    assert call()["g2"]["feed"]["last_read_at"] == after["g2"]["feed"]["last_read_at"]
    put(root, "additional")
    latest = call("/g2/check", {})["edition"]
    added, = [doc for doc in call()["g2"]["feed"]["news"] if not doc["read"]]
    call(READ, {"request_id": "more", "edition": latest, "document_ids": [added["id"]]})
    assert datetime.fromisoformat(call()["g2"]["feed"]["last_read_at"]) == clock[0]


def test_social_form_archives_only_personal_unverified_text_and_keeps_corrections(desk):
    root, _, call = desk
    form = {
        "request_id": "post-1", "source": "SEC EDGAR", "title": "转发摘录",
        "locator": "https://example.invalid/post/1", "instrument": "nasdaq:mu",
        "text": "  <p>一段 本人获准保留的内容</p>  ",
    }
    call(SOCIAL, form, actor=None, status=401)
    call(SOCIAL + "?owner=demo-b", form, status=422)
    for patch in (
        {"owner": "demo-b"}, {"kind": "sec"}, {"revision": 2},
        {"url": "https://example.invalid"}, {"published_at": NOW.isoformat()},
        {"source": " "}, {"source": "a" * 101}, {"title": "t" * 301},
        {"locator": "l" * 501}, {"text": "x" * 20001}, {"text": "<script>隐藏</script>"},
        {"instrument": "#"}, {"instruments": [AMD]},
    ):
        call(SOCIAL, form | patch, status=422)
    first = call(SOCIAL, form)
    assert not first["duplicate"] and call(SOCIAL, form) == first
    call(SOCIAL, form | {"locator": "different"}, status=409)
    call(SOCIAL, form | {"request_id": "change", "text": "不同正文"}, status=409)
    again = call(SOCIAL, form | {"request_id": "again", "text": "一段  本人获准保留的内容"})
    assert again == first | {"duplicate": True}
    path = "/g2/document/" + first["document_id"]
    doc = call(path)
    assert doc["original"] == form["text"] and doc["locator"] == form["locator"]
    assert doc["kind"] == "social" and doc["source"] == "本地 · SEC EDGAR"
    assert doc["instruments"] == [MU] and not doc["url"] and not doc["published_at"]
    call(path, actor="b", status=404)
    call("/g2/check", {})
    current = call()["g2"]
    assert not current["feed"]["news"] and not current["feed"]["last_read_at"]
    only, = current["feed"]["social"]
    assert only["id"] == first["document_id"] and not only["duplicate_count"]
    assert all(not row["checks"] for row in current["brief"]["rows"])
    assert not call(actor="b")["g2"]["feed"]["social"]
    assert call(SOCIAL, form, actor="b")["document_id"] != first["document_id"]

    put(root, "amendment", kind="social", source=form["source"], locator=form["locator"],
        title=form["title"], text="第二版社媒摘录", instruments=[MU], revision=2)
    call("/g2/check", {})
    newer, = call()["g2"]["feed"]["social"]
    assert newer["replaces_id"] == first["document_id"] and newer["revision"] == 2
    assert not call(path)["is_latest"]
    assert call(SOCIAL, form) == first
    call(SOCIAL, form | {"request_id": "late"}, status=409)


def test_research_uses_the_selected_revision_and_exact_instrument_once(desk):
    root, clock, call = desk
    for actor in ("a", "b"):
        put(root, "origin", actor)
        put(root, "post", actor, kind="social", text="本地帖子")
        call("/g2/check", {}, actor=actor)
    board = call()
    feed = board["g2"]["feed"]
    doc, = feed["news"]
    post, = feed["social"]
    edition = feed["edition"]
    archive = call(f"/g2/brief/versions/{edition}")
    cmd = {
        "request_id": "question", "edition": edition, "document_id": doc["id"],
        "instrument": MU,
    }
    call(ADD, cmd, actor=None, status=401)
    call(ADD, cmd, actor="b", status=404)
    call(ADD, cmd | {"owner": "demo-b"}, status=422)
    call(ADD, cmd | {"source": "demo"}, status=422)
    for symbol in (OTHER, "MU", "NASDAQ:NVDA"):
        call(ADD, cmd | {"instrument": symbol}, status=404)
    receipt = call(ADD, cmd)
    assert call(ADD, cmd) == call(ADD, cmd | {"request_id": "retry"}) == receipt
    call(ADD, cmd | {"instrument": AMD}, status=409)
    call(ADD, cmd | {"request_id": "changed", "note": "不能覆盖"}, status=409)
    second = call(ADD, cmd | {"request_id": "amd", "instrument": AMD})
    social = call(ADD, cmd | {
        "request_id": "social", "document_id": post["id"], "question": "帖子可否核实？",
    })
    tasks = {receipt["task_id"], second["task_id"], social["task_id"]}
    after = call()
    assert len(tasks) == 3 and len(after["items"]) == len(board["items"]) + 3
    assert {r["task_id"] for r in after["items"]}.issuperset(tasks)
    assert after["g2"]["brief"] == board["g2"]["brief"]
    assert after["g2"]["feed"]["news"][0]["tasks"] == {
        MU: receipt["task_id"], AMD: second["task_id"],
    }
    assert not after["g2"]["feed"]["news"][0]["read"]
    links = after["g2"]["links"]
    assert len(links) == 3
    for link in links:
        original = post if link["channel"] == "social" else doc
        assert link["document_id"] == original["id"]
        assert link["edition"] == edition and link["kind"] == "brief"
        assert link["source"] == original["source"] and link["title"] == original["title"]
        assert link["question"] and link["revision"] == 1
        assert call("/g2/document/" + link["document_id"])["text"] == original["excerpt"]
    assert not call(actor="b")["g2"]["links"]

    read = {"request_id": "read", "edition": edition, "document_ids": [doc["id"]]}
    seen = call(READ, read)
    clock[0] += timedelta(days=1)
    newer = call("/g2/check", {})["edition"]
    assert newer > edition
    refreshed = call()["g2"]["feed"]["news"][0]
    assert refreshed["read"] and refreshed["tasks"][MU] == receipt["task_id"]
    assert call(ADD, cmd | {"request_id": "same", "edition": newer}) == receipt
    put(root, "origin", revision=2, text="更正正文")
    latest = call("/g2/check", {})["edition"]
    revised, = call()["g2"]["feed"]["news"]
    assert revised["id"] != doc["id"] and revised["replaces_id"] == doc["id"]
    assert not revised["read"] and not revised["tasks"]
    assert not call("/g2/document/" + doc["id"])["is_latest"]
    assert call(f"/g2/brief/versions/{edition}") == archive
    assert call(ADD, cmd) == receipt and call(READ, read) == seen
    for path, params in ((READ, read), (ADD, cmd)):
        call(path, params | {"request_id": "late"}, status=409)
        call(path, params | {"request_id": "late", "edition": latest}, status=404)


def test_feed_has_independent_limits_before_event_truncation(tmp_path):
    with ResearchStore.create(tmp_path / "archive", "test") as store:
        news = News(store, tmp_path)
        put(tmp_path, "social", kind="social", title="讨论", text="本地讨论")
        news.sync("demo-a", NOW)
        for i in range(101):
            put(tmp_path, f"event-{i}")
        later = NOW + timedelta(minutes=10)
        news.sync("demo-a", later)
        snapshot = news.snapshot("demo-a", later, include_feed=True)
        feed = snapshot["feed"]
        assert len(snapshot["events"]) == 60
        assert len(feed["news"]) == 100 and len(feed["social"]) == 1
        assert feed["truncated"] and feed["news_truncated"] and not feed["social_truncated"]
        assert all("original" not in doc and "text" not in doc for doc in feed["news"])
        assert "feed" not in news.snapshot("demo-a", later)


def test_personal_state_survives_restart_and_read_requires_no_index_scan(tmp_path, monkeypatch):
    root, owner = tmp_path / "lab", "demo-a"
    app, _ = create_goal_app(root, offline=True, clock=lambda: NOW)
    put(root, "statement")
    with TestClient(app):
        svc = app.state.g2
        feed = svc.read(owner)["feed"]
        key = feed["news"][0]["id"]
        seen = FeedRead(request_id="s", edition=feed["edition"], document_ids=[key])
        add = FeedResearch(
            request_id="r", edition=feed["edition"], document_id=key, instrument=MU
        )
        receipt = svc.feed_action(owner, add)
        svc.feed_action(owner, seen)

    reopened, _ = create_goal_app(root, offline=True, clock=lambda: NOW)
    with TestClient(reopened):
        svc = reopened.state.g2
        monkeypatch.setattr(svc.news, "_materials", lambda *_: pytest.fail("rescanned"))
        entry, = svc.read(owner)["feed"]["news"]
        assert entry["read"] and entry["tasks"] == {MU: receipt["task_id"]}
        assert svc.feed_action(owner, add) == receipt
        assert not svc.read("demo-b")["links"]


def test_collector_corrections_win_before_brief_worker_publishes(tmp_path):
    root, owner = tmp_path / "lab", "demo-a"
    now = max(NOW, datetime.now(UTC) + timedelta(hours=1))
    app, _ = create_goal_app(root, offline=True, clock=lambda: now)
    with TestClient(app):
        svc = app.state.g2
        book, filings = app.state.portfolio, app.state.brief

        def publish(version, replaces=None):
            put(root, "local", text=f"本地版本 {version}", revision=version)
            svc.news.sync(owner, now)
            captured = book.submit(owner, Capture(
                action="capture", expected_version=book.read(owner)["version"],
                request_id=f"inbox-{version}", title="投递", locator="收件箱-1",
                text=f"投递版本 {version}", instruments=[MU], replaces_id=replaces,
            ))
            disclosure = {
                "source": "SEC EDGAR", "symbol": MU, "title": "业绩",
                "text": f"公告版本 {version}", "locator": f"Exhibit {version}",
                "event_id": "filing-7", "raw_sha256": str(version) * 64,
                "published_at": (now - timedelta(minutes=5)).isoformat(),
                "received_at": now.isoformat(),
                "url": f"https://www.sec.gov/Archives/edgar/data/1/{version}.htm",
            }
            filings.start(MU, now)
            filings.commit(MU, {"events": [disclosure], "cursor": str(version), "has_more": False}, now)
            return captured["inbox"][0]["id"]

        old = publish(1)
        svc.job(owner, "brief", force=True)
        feed = svc.read(owner)["feed"]
        assert {d["kind"] for d in feed["news"]} >= {"sec", "inbox", "news"}
        now += timedelta(minutes=1)
        publish(2, old)
        for doc in feed["news"]:
            if doc["title"] not in {"业绩", "投递", "消息 local"}:
                continue
            if doc["kind"] == "sec":
                assert doc["origin_id"]
            with pytest.raises(Conflict, match="原文已有更正"):
                svc.feed_action(owner, FeedRead(
                    request_id="s", edition=feed["edition"], document_ids=[doc["id"]],
                ))
            with pytest.raises(Conflict, match="原文已有更正"):
                svc.feed_action(owner, FeedResearch(
                    request_id="r", edition=feed["edition"], document_id=doc["id"], instrument=MU,
                ))
        assert not svc.read(owner)["links"]
