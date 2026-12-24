"""Offline tests of the exact records available when a decision was opened."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from cagent_os.research.active_brief import PILOT_TASK, BriefStore
from cagent_os.research.brief_demo import seed_active
from cagent_os.research.g1_plans import Plans
from cagent_os.research.g1_portfolio import G1Portfolio
from cagent_os.research.g2_daily_feed import FeedResearch, FeedSocial
from cagent_os.research.g2_desk import Intelligence, Response, Run, _save_version
from cagent_os.research.g3_memory import Memory, Save, Share
from cagent_os.research.g4_decisions import (
    Ask,
    Confirm,
    Decisions,
    Start,
    Supply,
    Terms,
)
from cagent_os.research.g4_origins import Origin, ensure_schema, freeze, record_day
from cagent_os.research.notebook import Card, Notebook, Source
from cagent_os.research.portfolio import Capture, Link, Portfolio
from cagent_os.research.store import Conflict, NotFound, ResearchStore

A, B = "demo-a", "demo-b"
MU = "NASDAQ:MU"
DAY = timedelta(days=1)


@pytest.fixture
def store(tmp_path):
    with ResearchStore.create(tmp_path / "lab", "origins") as research:
        yield research


def resolve(store, origin, owner=A, instrument=MU, at=None):
    with store._access(write=True) as db:
        writes = db.total_changes
        result = freeze(db, owner, instrument, origin, at or datetime.now(UTC))
        assert db.total_changes == writes
        return json.loads(json.dumps(result, allow_nan=False))


def judgment(**changes):
    return Save.model_validate(
        {
            "request_id": "save",
            "expected_version": 0,
            "action": "save",
            "instrument": MU,
            "report_id": "mu-fy25-q2-v1",
            "hypothesis": "本人等待客户验收",
            "disproof": "订单取消",
            "next_step": "核对交付",
            "due": "2027-03-31",
            "eps": "2.40",
            "pe": "10",
            **changes,
        }
    )


def test_origin_cannot_supply_an_owner_review_quote_or_unrelated_task():
    origin = {"kind": "memory", "version": 1}
    for bad in (
        {"version": True},
        {"version": 0},
        {"kind": "task"},
        {"task_id": "other"},
        {"notebook_version": 1},
        {"kind": "strategy", "task_id": "other"},
        {"references": []},
        {"review": {}},
        {"available_at": "2026-01-01"},
        {"owner": B},
    ):
        with pytest.raises(ValidationError):
            Origin.model_validate(origin | bad)


def test_private_judgment_uses_save_version_and_verbatim_inbox_quote(store):
    portfolio = Portfolio(store)
    capture = Capture(
        action="capture",
        request_id="original",
        expected_version=0,
        title="原问答",
        text="问答\n  客户验收推迟  \n下一条",
        locator="第 4 行",
        instruments=[MU],
    )
    record = portfolio.submit(A, capture)["inbox"][0]
    quote = "\n  客户验收推迟  \n"
    save = judgment(quotes=[{"inbox_id": 1, "quote": quote}])
    memory = Memory(store)
    memory.submit(A, save)
    memory.submit(
        A,
        Share(
            action="share",
            request_id="share",
            expected_version=1,
            view_version=1,
            view="对外摘要",
        ),
    )
    store.create_task(A, "another", {"kind": "manual", "instrument": MU}, "another")
    portfolio.submit(
        A,
        Link(
            request_id="narrow",
            expected_version=1,
            action="link",
            id=1,
            task_ids=["another"],
        ),
    )
    portfolio.submit(
        A,
        capture.model_copy(
            update={
                "request_id": "correct",
                "expected_version": 2,
                "replaces_id": 1,
                "text": "已验收",
            }
        ),
    )
    origin = Origin(kind="memory", version=1)
    current = resolve(store, origin)
    assert current["thesis"] == save.hypothesis and current["counter"] == save.disproof
    assert current["eps"] == "2.40" and current["pe"] == "10"
    (ref,) = current["references"]
    assert (ref["id"], ref["revision"], ref["quote"]) == (1, 1, quote)
    assert ref["available_at"] == record["at"]
    assert current["review"]["source"] and "已验收" not in str(current)
    for kwargs in ({"owner": B}, {"instrument": "NYSE:MU"}):
        with pytest.raises(NotFound):
            resolve(store, origin, **kwargs)
    with pytest.raises(NotFound):
        resolve(store, Origin(kind="memory", version=2))
    with pytest.raises(Conflict):
        resolve(store, origin, at=datetime.fromisoformat(record["at"]) - DAY)
    memory.submit(A, judgment(request_id="change", expected_version=2))
    with pytest.raises(Conflict):
        resolve(store, origin)


def test_sec_requires_publication_and_receipt_by_author_confirmation(store):
    brief = BriefStore(store)
    receipt = datetime.now(UTC) - DAY
    doc = {
        "symbol": MU,
        "source": "SEC EDGAR",
        "event_id": "offline",
        "title": "模拟归档",
        "url": "https://www.sec.gov/Archives/edgar/data/1/test.htm",
        "raw_sha256": "e" * 64,
        "locator": "EX-99.1",
        "text": "订单交付延迟",
        "published_at": (receipt - DAY).isoformat(),
        "received_at": receipt.isoformat(),
    }
    brief.start(MU, receipt)
    brief.commit(MU, {"events": [doc], "cursor": "1", "has_more": False}, receipt)
    memory = Memory(store)
    save = judgment(doc_id=1, quotes=[{"doc_id": 1, "quote": "交付延迟"}])
    memory.submit(A, save, now=receipt - timedelta(hours=1))
    with pytest.raises(Conflict):
        resolve(store, Origin(kind="memory", version=1))
    memory.submit(
        A, save.model_copy(update={"request_id": "now", "expected_version": 1})
    )
    (ref,) = resolve(store, Origin(kind="memory", version=2))["references"]
    assert ref["available_at"] == ref["received_at"] == receipt.isoformat()
    assert (ref["revision"], ref["quote"], ref["event_id"]) == (
        1,
        "交付延迟",
        "offline",
    )


def test_task_preserves_original_card_and_lot_binding_across_source_corrections(store):
    seed_active(store)
    book = Notebook(store)
    origin = Origin(kind="task", version=1, task_id=PILOT_TASK)
    original = resolve(store, origin)
    assert original["lot_required"] and original["bound_lot_id"] == 1
    assert original["review"]["grade"] == "待补证"
    assert not original["references"] and original["card_id"] is None
    source = Source(
        action="source",
        request_id="source",
        expected_version=0,
        title="验收时间",
        locator="第 3 行",
        text="订单交付推迟",
        grade="B",
        impact="gap",
        reason="未确认验收",
    )
    book.submit(A, PILOT_TASK, source)
    assert resolve(store, origin)["references"][0]["quote"] == source.text
    Portfolio(store).submit(
        A,
        Capture(
            action="capture",
            request_id="inbox",
            expected_version=1,
            task_ids=[PILOT_TASK],
            title="材料",
            locator="问答 1",
            text="仍需核对",
            instruments=[MU],
        ),
    )
    assert [r["kind"] for r in resolve(store, origin)["references"]] == [
        "notebook",
        "inbox",
    ]
    card = Card(
        action="card",
        request_id="card",
        expected_version=1,
        decision="wait",
        thesis="补证后仍等待",
        disproof="失去客户",
        next_step="核对指引",
        due=(datetime.now(UTC) + DAY).date().isoformat(),
        source_ids=[1],
        inbox_ids=[2],
    )
    book.submit(A, PILOT_TASK, card)
    book.submit(
        A,
        PILOT_TASK,
        source.model_copy(
            update={
                "request_id": "correct",
                "expected_version": 2,
                "replaces_id": 1,
                "text": "订单交付提前",
            }
        ),
    )
    current = resolve(store, origin)
    assert current["original"] == original["thesis"]
    assert current["card_id"] == 2 and current["notebook_version"] == 3
    assert current["thesis"] == card.thesis and current["counter"] == card.disproof
    assert [r["quote"] for r in current["references"]] == [source.text, "仍需核对"]
    assert resolve(store, origin, B)["references"] == []
    for change in ({"version": 2}, {"notebook_version": 2}):
        with pytest.raises(Conflict):
            resolve(store, origin.model_copy(update=change))
    store.cancel(A, PILOT_TASK, "stop", 1)
    with pytest.raises(NotFound):
        resolve(store, origin)


def test_requested_research_returns_to_original_g1_lot_in_exercise(store):
    seed_active(store)
    desk = SimpleNamespace(
        clock=lambda: datetime.now(UTC),
        quotes=lambda at: {},
        book=G1Portfolio(store),
        plans=Plans(store),
    )
    decisions = Decisions(store, desk, exercise=True)
    terms = Terms(thesis="等客户验收")
    start = Start(
        action="start",
        request_id="start",
        expected_version=0,
        instrument=MU,
        lot_id=1,
        book_version=1,
        words="再核对",
        intent="wait",
        terms=terms,
    )
    pid = decisions.submit(A, start)["plan"]
    decisions.submit(
        A,
        Confirm(
            action="confirm",
            request_id="confirm",
            plan=pid,
            expected_version=1,
            choice="wait",
            terms=terms,
            book_version=1,
        ),
    )
    tid = decisions.submit(
        A,
        Ask(
            action="ask",
            request_id="ask",
            plan=pid,
            expected_version=2,
            question="验收完成了吗？",
        ),
    )["task_id"]
    Memory(store).submit(A, judgment(task_id=tid))
    origin = Origin(kind="memory", version=1)
    data = resolve(store, origin)
    assert data["lot_required"] and data["bound_lot_id"] == 1 and not data["synthetic"]
    assert data["parent_plan"] == pid and data["parent_revision"] == 1
    decisions.submit(
        A,
        Supply(
            action="supply",
            request_id="supply",
            plan=pid,
            expected_version=3,
            task_id=tid,
            locator="客户验收单",
            observation="次季待核",
            proposed="延后复核",
            memory_version=1,
        ),
    )
    with pytest.raises(Conflict):
        decisions.submit(
            A,
            start.model_copy(
                update={"origin": origin, "lot_id": None, "request_id": "wrong-lot"}
            ),
        )


@pytest.fixture
def service(store, tmp_path):
    now = max(datetime.now(UTC), datetime(2026, 12, 23, tzinfo=UTC)) + DAY
    desk = SimpleNamespace(offline=True, market=None, universe=None, clock=lambda: now)
    return Intelligence(store, tmp_path, desk, None)


def test_signal_uses_this_edition_only_and_keeps_simulation_provenance(store, service):
    run = service.job(A, "strategy")
    origin = Origin(kind="strategy", version=run["edition"])
    now = service.now()
    frozen = resolve(store, origin, at=now)
    assert frozen["synthetic"] and frozen["strategy"]["rule"] == run["version"]
    assert frozen["strategy"]["daily"] == run["latest"]
    assert "成交额" in frozen["thesis"]
    assert frozen["review"]["checks"] == run["reviews"][MU]["checks"]
    assert frozen["review"]["at"] == run["at"]
    assert frozen["review"]["cutoff"] == run["latest"]["close_time"]
    cutoff = datetime.fromisoformat(frozen["review"]["cutoff"])
    assert frozen["references"]
    assert all(
        datetime.fromisoformat(ref["available_at"]) <= cutoff
        for ref in frozen["references"]
    )
    with pytest.raises(Conflict):
        resolve(store, origin, at=now - DAY)
    for kwargs in ({"owner": B}, {"instrument": "NYSE:IPO"}):
        with pytest.raises(NotFound):
            resolve(store, origin, at=now, **kwargs)
    receipt = service.act(
        A,
        Response(
            kind="strategy",
            action="research",
            edition=origin.version,
            request_id="study",
            instrument=MU,
            expected_version=0,
            note="个人演练初判",
            question="核对交付日",
        ),
    )
    service.job(
        A,
        "strategy",
        manual=Run(
            request_id="rerun",
            expected_version=origin.version,
            source="demo",
            sessions=20,
            config={"cost_bps": 25},
        ),
    )
    with pytest.raises(Conflict):
        resolve(store, origin, at=now)
    task_id = receipt["task_id"]
    task = resolve(store, Origin(kind="task", task_id=task_id, version=1), at=now)
    assert task["thesis"] == "个人演练初判" and task["synthetic"]
    assert task["upstream"]["version"] == origin.version
    assert task["upstream"]["review"] == frozen["review"]
    Memory(store).submit(A, judgment(task_id=task_id), now=now)
    memory = resolve(store, Origin(kind="memory", version=1), at=now)
    assert memory["synthetic"] and memory["references"] == []


def test_daily_log_deduplicates_each_owner_and_does_not_backfill(store, service):
    run = service.job(A, "strategy")
    now = service.now()
    full = service.edition(A, "strategy", run["edition"])
    with store._access(write=True) as db:
        assert db.execute("SELECT count(*) FROM g4_strategy_days").fetchone()[0] == 1
        ensure_schema(db)
        record_day(db, A, run, now)
        record_day(db, A, run, now)
        record_day(db, B, run, now)
        (row,) = db.execute("SELECT * FROM g4_strategy_days")
        assert row["owner"] == A and row["edition"] == run["edition"]
        assert row["session_date"] == run["latest"]["date"] and row["at"] == run["at"]
        payload = json.loads(row["payload"])
        assert payload["latest"] == run["latest"] and "days" not in payload
        assert payload["reviews"] == run["reviews"] and payload["source"] == "demo"
        # A pre-upgrade version lacks a contemporaneous G4 entry.
        history = {k: v for k, v in full.items() if k not in ("edition", "at")}
        prior = _save_version(db, B, "strategy", history, now - DAY)
        ensure_schema(db)
        record_day(db, B, prior, now)
        empty = _save_version(db, B, "strategy", dict(history, reviews={}), now)
        record_day(db, B, empty, now)
        assert db.execute("SELECT count(*) FROM g4_strategy_days").fetchone()[0] == 1
    missing = resolve(
        store, Origin(kind="strategy", version=empty["edition"]), owner=B, at=now
    )
    assert not missing["references"] and not missing["review"]["checks"]
    assert missing["review"]["at"] is None and missing["review"]["source"] is None


def test_restart_keeps_one_original_daily_review_per_person(tmp_path):
    root = tmp_path / "desk"
    now = datetime(2026, 12, 23, 22, tzinfo=UTC)
    desk = SimpleNamespace(offline=True, market=None, universe=None, clock=lambda: now)
    with ResearchStore.create(root, "daily") as store:
        service = Intelligence(store, tmp_path, desk, None)
        runs = {owner: service.job(owner, "strategy") for owner in (A, B)}
    now += DAY
    with ResearchStore.open(root, "daily") as store:
        service = Intelligence(store, tmp_path, desk, None)
        for owner in (A, B):
            service.job(owner, "strategy")
        with store._access() as db:
            rows = list(db.execute("SELECT * FROM g4_strategy_days ORDER BY owner"))
            assert [r["owner"] for r in rows] == [A, B]
            for row in rows:
                run = runs[row["owner"]]
                assert row["at"] == run["at"]
                assert json.loads(row["payload"])["reviews"] == run["reviews"]


def test_news_task_cites_only_selected_archived_post(store, service):
    now = service.now()
    for key in ("one", "two"):
        service.feed_action(
            A,
            FeedSocial(
                request_id=key,
                instrument=MU,
                source="模拟",
                locator=key,
                title="交付进度",
                text=f"待验收 {key}",
            ),
        )
    feed = service.news.snapshot(A, now, include_feed=True)["feed"]
    brief = {
        "sources": [],
        "events": [],
        "feed": feed,
        "rows": [{"instrument": MU, "held": True}],
    }
    with store._access(write=True) as db:
        run = _save_version(db, A, "brief", brief, now)
    first = feed["social"][0]
    task = service.feed_action(
        A,
        FeedResearch(
            request_id="study",
            edition=run["edition"],
            document_id=first["id"],
            instrument=MU,
            note="留待验证",
        ),
    )
    origin = Origin(kind="task", task_id=task["task_id"], version=1)
    data = resolve(store, origin, at=now)
    (ref,) = data["references"]
    assert (
        data["thesis"] == "留待验证" and data["upstream"]["version"] == run["edition"]
    )
    assert ref["id"] == first["id"] and ref["quote"] == first["excerpt"]
