"""Only temporary workspaces and synthetic local RSS responses."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from cagent_os.research import g2_news_sources as sources
from cagent_os.research.active_brief import BriefStore, stamp
from cagent_os.research.g2_news import News
from cagent_os.research.g2_news_feed import parse
from cagent_os.research.inbox_source import poll_folder
from cagent_os.research.portfolio import Capture, Link, Portfolio
from cagent_os.research.store import NotFound, ResearchStore

AT = datetime(2026, 12, 2, 14, tzinfo=UTC)
LATER = AT + timedelta(hours=1)
A, B = "demo-a", "demo-b"
ROW = {
    "kind": "news", "source": "OpenNews", "locator": "news-17",
    "title": "美光交付进度", "published_at": "2026-12-02T13:00:00Z",
    "text": "<p>美光 公告</p><p>HBM 客户验收推迟</p><script>ignore()</script>",
}


@pytest.fixture
def news(tmp_path):
    with ResearchStore.create(tmp_path / "desk", "news") as store:
        yield News(store, tmp_path)


def put(news, name, owner=A, **fields):
    folder = news.root / "news" / owner
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ".json")
    path.write_text(json.dumps(ROW | fields), encoding="utf-8")
    return path


def status(news, source, at=AT):
    return next(s for s in news.snapshot(A, at)["sources"] if s["source"] == source)


def test_owner_scope_replay_origins_clustering_and_exact_passages(news):
    put(news, "a")
    put(news, "b", source="转载", text="美光 公告\n\nHBM 客户验收推迟")
    put(news, "c", source="客户", kind="call", text="Micron 交付仍待验收")
    put(news, "d", source="研报", kind="report", title="英伟达交付", text="NVIDIA 交付按期")
    put(news, "e", owner=B, source="私人投递", text="美光的秘密计划")
    news.sync(A, AT)
    news.sync(B, AT)
    assert not news.search(A, "秘密", AT)["hits"]
    result = news.snapshot(A, AT, limit=1)
    assert result["truncated"]
    assert result["counts"] == {"events": 2, "evidence": 3, "duplicates": 1, "revisions": 0}
    assert not news.search(A, "HBM", AT, instrument="NASDAQ:NVDA")["hits"]
    hit, partial = news.search(A, "HBM 客户验收", AT, instrument="NASDAQ:MU")["hits"]
    assert hit["score"] > partial["score"]
    assert hit["paragraph"] == 2 and hit["excerpt"] == "HBM 客户验收推迟"
    assert hit["inferred_instruments"] == ["NASDAQ:MU"]
    assert len(hit["duplicates"]) == 1
    doc = news.document(A, hit["id"], AT)
    copy = news.document(A, hit["duplicates"][0]["id"], AT)
    assert ROW["text"] in {doc["original"], copy["original"]}
    assert doc["text"].splitlines()[1] == hit["excerpt"]
    assert "ignore" not in doc["text"]
    assert not news.search(A, "HBM", AT - timedelta(seconds=1))["hits"]
    with pytest.raises(NotFound):
        news.document(B, hit["id"], AT)
    with pytest.raises(NotFound):
        news.document(A, hit["id"], AT - timedelta(seconds=1))
    news.sync(A, LATER)
    assert status(news, "本地授权材料", LATER)["new_count"] == 0
    assert news.snapshot(A, LATER)["counts"] == result["counts"]
    assert len(news.search(A, "交付", AT, limit=1)["hits"]) == 1
    assert news.search(A, "交付", AT, limit=1)["truncated"]


def test_conflict_retains_old_version_repair_reindexes_and_survives_reopen(news):
    put(news, "one")
    news.sync(A, AT)
    old, = news.search(A, "HBM", AT)["hits"]
    put(news, "one", text="新版")
    news.sync(A, LATER)
    check = status(news, "本地授权材料", LATER)
    assert check["status"] == "incomplete" and check["last_success_at"] == stamp(AT)
    assert news.document(A, old["id"], LATER)["is_latest"]
    put(news, "one", text="已完成客户验收", revision=2)
    news.sync(A, LATER)
    assert not news.search(A, "HBM", LATER)["hits"]
    assert news.search(A, "HBM", AT)["hits"] == [old]
    current, = news.search(A, "完成", LATER)["hits"]
    assert current["revision"] == 2 and current["replaces_id"] == old["id"]
    assert not news.document(A, old["id"], LATER)["is_latest"]
    news.store.close()
    with ResearchStore.open(news.root / "desk", "news") as store:
        reopened = News(store, news.root)
        assert reopened.snapshot(A, LATER)["counts"]["revisions"] == 1
        assert reopened.document(A, current["id"], LATER)["text"] == "已完成客户验收"


def test_offline_unchecked_empty_invalid_future_inputs_and_symlink(news, monkeypatch):
    monkeypatch.setattr(sources, "_read_feed", lambda key: pytest.fail("network"))
    news.refresh(AT)
    news.sync(A, AT)
    assert status(news, "本地授权材料")["status"] == "unchecked"
    folder = news.root / "news" / A
    folder.mkdir(parents=True)
    news.sync(A, AT)
    assert status(news, "本地授权材料")["status"] == "checked"
    with pytest.raises(ValueError):
        news.sync("../demo-b", AT)
    with pytest.raises(ValueError):
        news.snapshot("", AT)
    foreign = put(news, "secret", owner=B)
    (folder / "link.json").symlink_to(foreign)
    put(news, "future", published_at=LATER.isoformat())
    put(news, "nozone", published_at="2026-12-02T12:00:00")
    put(news, "wrong", kind="synthetic")
    put(news, "empty", text="<script>hidden()</script>")
    put(news, "owner_override", owner_field="demo-b")
    put(news, "reserved", kind="sec")
    news.sync(A, AT)
    assert status(news, "本地授权材料")["status"] == "incomplete"
    assert not news.snapshot(A, AT)["events"]
    news.sync(A, LATER)
    assert news.snapshot(A, LATER)["counts"]["evidence"] == 1


def test_legacy_manual_and_file_inbox_replay_links_and_revisions(news, tmp_path):
    book = Portfolio(news.store)
    record = {"title": "私人投递", "locator": "file:///never-follow", "text": "第一版原文"}
    book.submit(A, Capture(action="capture", expected_version=0, request_id="i1", **record))
    cutoff = datetime.now(UTC)
    book.submit(A, Link(action="link", expected_version=1, id=1,
                        request_id="link", instruments=["NASDAQ:AMD"]))
    linked = datetime.now(UTC)
    book.submit(A, Capture(action="capture", expected_version=2, request_id="i2",
                           replaces_id=1, **(record | {"text": "第二版原文"})))
    folder = tmp_path / "legacy"
    folder.mkdir()
    (folder / "file.json").write_text(json.dumps(record | {"locator": "news-12", "text": "英伟达新产品"}))
    poll_folder(book, A, folder)
    now = datetime.now(UTC)
    first, = news.search(A, "原文", cutoff)["hits"]
    assert first["url"] is None and first["published_at"] is None
    assert not first["instruments"]
    assert news.document(A, first["id"], linked)["instruments"] == ["NASDAQ:AMD"]
    news.sync(A, now)
    updated, = news.search(A, "原文", now)["hits"]
    assert updated["revision"] == 2 and updated["excerpt"] == "第二版原文"
    assert not news.snapshot(B, now)["events"]
    assert news.search(A, "NVDA", now)["hits"][0]["title"] == "私人投递"


def test_existing_public_archive_corrections_use_thread_not_url(news):
    brief = BriefStore(news.store)
    symbol = "NASDAQ:MU"
    for i, at in enumerate((AT, LATER), 1):
        doc = {
            "source": "SEC EDGAR", "symbol": symbol, "title": "财报", "text": f"收入版本{i}",
            "locator": f"Exhibit {i}", "event_id": "filing-7", "raw_sha256": str(i) * 64,
            "published_at": (at - timedelta(minutes=5)).isoformat(), "received_at": at.isoformat(),
            "url": f"https://www.sec.gov/Archives/edgar/data/1/{i}.htm",
        }
        brief.start(symbol, at)
        brief.commit(symbol, {"events": [doc], "cursor": str(i), "has_more": False}, at)
    assert not news.snapshot(B, AT - timedelta(seconds=1))["events"]
    item, = news.search(B, "收入", AT)["hits"]
    changed, = news.search(B, "收入", LATER)["hits"]
    assert item["kind"] == "sec" and changed["replaces_id"] == item["id"]
    assert changed["revision"] == 2 and changed["locator"] == "Exhibit 2"
    assert news.search(A, "收入", LATER)["hits"][0]["url"] == doc["url"]


def test_preview_uses_same_pipeline_without_mixing_private_documents(news):
    put(news, "owner")
    news.sync(A, AT)
    sample = ROW | {"kind": "synthetic", "text": "AMD 财报展望"}
    preview = news.preview(A, [sample, sample | {"source": "虚构转载"}], AT)
    assert preview["counts"]["duplicates"] == 1
    assert len(preview["documents"]) == 2
    event, = preview["events"]
    assert event["synthetic"] and event["evidence"][0]["source"].startswith("合成演练")
    assert not news.search(A, "AMD", AT)["hits"]
    with pytest.raises(NotFound):
        news.document(A, event["evidence"][0]["id"], AT)
    with pytest.raises(ValueError):
        news.preview(A, [ROW], AT)


RSS = b"""<rss version="2.0"><channel><item>
    <title>NVIDIA Results</title>
    <description><![CDATA[<p>Revenue rose</p>]]></description>
    <link>https://nvidianews.nvidia.com/news/results</link>
    <pubDate>Wed, 02 Dec 2026 10:00:00 GMT</pubDate>
    </item></channel></rss>"""


@pytest.mark.parametrize("rss", [
    b"<rss><channel/></rss>",
    b'<!DOCTYPE xml [ <!ENTITY example "foo"> ]>' + RSS,
    RSS.replace(b"https://nvidianews.nvidia.com", b"https://nvidianews.nvidia.com@other.invalid"),
    RSS.replace(b" GMT", b""),
])
def test_reject_empty_window_untrusted_link_dtd_or_naive_time(rss):
    with pytest.raises(ValueError):
        parse("nvidia", rss)


def test_subprocess_isolated_retry_after_failure_and_silent_poll(news, monkeypatch):
    def run(cmd, **kwargs):
        assert cmd[1:] == ["-IB", "-m", "cagent_os.research.g2_news_feed", "nvidia"]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["cwd"] == "/"
        assert set(kwargs["env"]) == {"LANG", "PATH", "PYTHON_DOTENV_DISABLED"}
        return SimpleNamespace(stdout=RSS)

    monkeypatch.setattr(subprocess, "run", run)
    rows, _ = sources._read_feed("nvidia")
    at, fail = AT, False

    def fake(key):
        if key == "fed" or fail:
            raise subprocess.TimeoutExpired("isolated", 12)
        return rows, stamp(at)

    monkeypatch.setattr(sources, "_read_feed", fake)
    news.public = True
    news.refresh(at)
    assert status(news, "NVIDIA Newsroom")["new_count"] == 1
    assert status(news, "Federal Reserve")["status"] == "incomplete"
    assert news.search(B, "revenue", at)["hits"][0]["excerpt"] == "Revenue rose"
    at, fail = LATER, True
    news.refresh(at)
    assert status(news, "NVIDIA Newsroom", at)["last_success_at"] == stamp(AT)
    assert status(news, "NVIDIA Newsroom", at)["status"] == "incomplete"
    fail = False
    news.refresh(at)
    check = status(news, "NVIDIA Newsroom", at)
    assert check["status"] == "checked" and check["new_count"] == 0
    rows[0]["text"] = "Corrected disclosure"
    news.refresh(at)
    changed, = news.search(B, "corrected", at)["hits"]
    assert changed["revision"] == 2
    at += timedelta(days=10)
    rows[0].update(locator="later", published_at=stamp(at - timedelta(days=1)))
    news.refresh(at)
    gap = status(news, "NVIDIA Newsroom", at)
    assert gap["status"] == "incomplete" and gap["last_success_at"] == stamp(LATER)
    assert "断档" in gap["reason"]


def test_a_repost_cannot_revive_a_superseded_edition(news):
    put(news, "original")
    put(news, "copy", source="社交转载", locator="share-1", published_at="2026-12-02T13:30:00Z")
    news.sync(A, AT)
    first, = news.search(A, "HBM", AT)["hits"]
    ids = [first["id"], first["duplicates"][0]["id"]]
    copied_id = next(i for i in ids if news.document(A, i, AT)["locator"] == "share-1")
    put(news, "original", revision=2, text="美光已完成交付")
    news.sync(A, LATER)
    assert not news.search(A, "HBM", LATER)["hits"]
    corrected, = news.search(A, "完成", LATER)["hits"]
    assert news.document(A, copied_id, LATER)["superseded_by"] == corrected["id"]


def test_only_explicit_links_belonging_to_owner_resolve_task_instruments(news):
    book = Portfolio(news.store)
    for owner, instrument in ((A, "NASDAQ:MU"), (B, "NASDAQ:AMD")):
        news.store.create_task(owner, "batch", {
            "kind": "manual", "instrument": instrument, "lot": "lot",
            "question": "何时核对", "judgment": "先核对批次",
        }, "task")
    book.submit(A, Capture(action="capture", request_id="i1", expected_version=0,
                           title="个人笔记", locator="memo 42", text="客户验收", task_ids=["batch"]))
    item, = news.search(A, "客户", datetime.now(UTC))["hits"]
    assert item["instruments"] == ["NASDAQ:MU"]
    assert item["task_ids"] == ["batch"]


def test_long_paragraph_offsets_and_anchored_ticker_matching(news):
    body = "community summary " * 300 + "订单已确认"
    put(news, "long", text=body, title="项目", published_at=None)
    news.sync(A, AT)
    hit, = news.search(A, "订单", AT)["hits"]
    assert not hit["instruments"] and not hit["published_at"]
    assert hit["excerpt_truncated"] and "订单" in hit["excerpt"]
    assert body[hit["offset"]:hit["offset"] + 220] == hit["excerpt"]


@pytest.mark.parametrize("headline,topic", [
    ("季度毛利率指引", "业绩与指引"),
    ("净利率同比改善", "业绩与指引"),
    ("净利润率预期", "业绩与指引"),
    ("利率决议", "利率与货币政策"),
    ("美联储下调基准利率", "利率与货币政策"),
])
def test_interest_rates_and_profit_margins_are_separate(news, headline, topic):
    sample = ROW | {"kind": "synthetic", "text": headline, "title": "季度展望"}
    event, = news.preview(A, [sample], AT)["events"]
    assert event["topic"] == topic


def test_host_ancestor_alias_but_no_symlinks_inside_workspace(news):
    real = news.root / "real"
    alias = news.root / "alias"
    alias.symlink_to(real, target_is_directory=True)
    root = real / "workspace"
    root.mkdir(parents=True)
    via_alias = News(news.store, alias / "workspace")
    via_alias.sync(A, AT)
    assert status(via_alias, "本地授权材料")["status"] == "unchecked"
    put(via_alias, "valid")
    via_alias.sync(A, AT)
    assert status(via_alias, "本地授权材料")["status"] == "checked"
    (root / "news" / B).symlink_to(root / "news" / A, target_is_directory=True)
    via_alias.sync(B, AT)
    assert not via_alias.snapshot(B, AT)["events"]
    with pytest.raises(ValueError):
        News(news.store, alias)


def test_rss_shared_intro_is_not_a_shared_event(news, monkeypatch):
    rows = parse("nvidia", RSS)
    rows[0].update(text="NVIDIA (NASDAQ: NVDA) today announced...", title="NVIDIA launches Alpha")
    second = "https://nvidianews.nvidia.com/news/beta"
    rows.append(rows[0] | {"title": "NVIDIA launches Beta", "locator": second, "url": second})

    def fake(key):
        if key == "fed":
            raise ValueError
        return rows, stamp(AT)

    monkeypatch.setattr(sources, "_read_feed", fake)
    news.public = True
    news.refresh(AT)
    counts = news.snapshot(A, AT)["counts"]
    assert counts["evidence"] == counts["events"] == 2 and not counts["duplicates"]


def test_minor_formatting_changes_do_not_fork_a_single_locator(news):
    first = "美光\nHBM 交付情况"
    put(news, "one", text=first)
    put(news, "two", text="美光  HBM  交付情况")
    news.sync(A, AT)
    assert status(news, "本地授权材料")["new_count"] == 1
    put(news, "one", text="<p>美光 HBM 交付情况</p>")
    news.sync(A, LATER)
    assert status(news, "本地授权材料", LATER)["status"] == "checked"
    hit, = news.search(A, "HBM", LATER)["hits"]
    assert news.document(A, hit["id"], LATER)["original"] == first
