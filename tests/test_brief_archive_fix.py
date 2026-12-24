"""Offline archive invariants. No network, issuer account or model required."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cagent_os.research.active_brief import BriefStore, Monitor, ResponseAction
from cagent_os.research.brief_archive import quarantine_summary
from cagent_os.research.store import ResearchStore

A = "NYSE:ALPHA.A"
B = "NYSE:ALPHA.B"
C = "NYSE:GAMMA"
FIRST = datetime(2025, 2, 1, tzinfo=UTC)
END = FIRST + timedelta(days=25)
OPEN = "FY2025Q1 非 GAAP 毛利率指引为 44% 至 46%。"
AMENDED = "FY2025Q1 非 GAAP 毛利率指引为 50% 至 52%。"


def _sec(seq, content=OPEN, *, symbol=A, cik=81, report=2):
    occurred = f"2025-02-{report:02d}"
    pub = FIRST + timedelta(days=seq)
    folder = f"{cik:010d}25{seq:06d}"
    return {
        "symbol": symbol,
        "source": "SEC EDGAR",
        "event_id": f"sec:{cik}:8-K:2.02:{occurred}:99.1",
        "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/filing.htm",
        "locator": f"SEC {cik:010d}-25-{seq:06d} · Item 2.02 · EX-99.1",
        "raw_sha256": sha256(content.encode()).hexdigest(),
        "title": "离线测试公告",
        "text": content,
        "occurred_at": occurred,
        "published_at": pub.isoformat(),
        "received_at": END.isoformat(),
    }


def _bind(brief, symbol=A, *, owner="alpha", threshold="50", tid="plan"):
    spec = {
        "kind": "manual",
        "instrument": symbol,
        "question": "指引是否变化？",
        "judgment": f"{owner} 私有判断",
        "lot": "演练",
    }
    brief.store.create_task(owner, tid, spec, "make-" + tid)
    brief.bind(
        owner,
        Monitor(
            task_id=tid,
            symbol=symbol,
            topic="guidance",
            threshold=threshold,
            fiscal_quarter="FY2025Q1",
        ),
        FIRST,
    )


def _collect(brief, *docs, symbol=A, cursor="seen"):
    page = {"events": list(docs), "cursor": cursor, "has_more": False}
    brief.check(symbol, lambda *_: page, clock=lambda: END)


def test_late_edgar_mixed_page_rollback_restart_and_exact_retention(tmp_path):
    folder = tmp_path / "synthetic"
    with ResearchStore.create(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _sec(2), _sec(8, AMENDED))
        current, original = brief.read("alpha", END)["items"]
        assert [current["status"], original["status"]] == ["quiet", "superseded"]
        late = _sec(5, "此前版本待核")
        following = _sec(14, "下一事件\n" + OPEN, report=13)
        invalid = _sec(16, report=15) | {"raw_sha256": "broken"}
        _collect(brief, late, following, invalid, cursor="rejected")
        assert brief.read("alpha", END)["feeds"][0]["status"] == "failed"
        assert brief.start(A, END) == "seen"
        with store._access() as db:
            assert quarantine_summary(db, A)["count"] == 0
            assert db.execute("SELECT count(*) FROM brief_docs").fetchone()[0] == 2
        _collect(brief, late, following, cursor="accepted")
        assert brief.read("alpha", END)["feeds"][0]["added"] == 1
    with ResearchStore.open(folder, "trial") as store:
        brief = BriefStore(store)
        assert brief.start(A, END) == "accepted"
        _collect(brief, late, following, cursor="again")
        day = brief.read("alpha", END)
        assert day["feeds"][0]["status"] == "quiet"
        assert day["items"][1:] == [current, original]
        assert len(day["documents"]) == 3 and len(day["items"]) == 3
        assert day["items"][0]["event_id"] == following["event_id"]
        with store._access() as db:
            summary = quarantine_summary(db, A)
            assert summary["count"] == 1 and "迟到" in summary["last_reason"]
            assert day["feeds"][0]["quarantine"] == summary
            assert "隔离" in day["feeds"][0]["reason"]
            assert quarantine_summary(db, B)["count"] == 0
            row = db.execute("SELECT * FROM brief_quarantine").fetchone()
            assert row["current_doc_id"] == current["doc_id"]
            assert json.loads(row["document"]) == late


def test_two_classes_one_issuer_cross_reindex_and_correction(tmp_path):
    folder = tmp_path / "synthetic"
    with ResearchStore.create(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _sec(3))
        _collect(brief, _sec(3, symbol=B), symbol=B)
        _collect(brief, _sec(3, symbol=C, cik=82), symbol=C)
        assert len(brief.read("alpha", END)["documents"]) == 2
    with ResearchStore.open(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief, B, owner="beta", threshold="40")
        _bind(brief, B, owner="third", threshold="54")
        brief.reindex("beta", "plan", END)
        brief.reindex("beta", "plan", END)
        assert not brief.read("third", END)["items"]
        (a,) = brief.read("alpha", END)["items"]
        (b,) = brief.read("beta", END)["items"]
        assert a["doc_id"] == b["doc_id"] and a["id"] != b["id"]
        assert a["status"] == "review" and b["status"] == "quiet"
        assert b["instrument"] == B and b["baseline"]["symbol"] == B
        assert "alpha 私有判断" not in json.dumps(b, ensure_ascii=False)
        _collect(brief, _sec(6, AMENDED, symbol=B), symbol=B)
        _collect(brief, _sec(3))
        for owner, symbol in (("alpha", A), ("beta", B)):
            new, old = brief.read(owner, END)["items"]
            assert [new["edition"], old["edition"]] == [2, 1]
            assert new["symbol"] == new["instrument"] == symbol
            assert new["baseline"]["symbol"] == symbol
            assert new["status"] == "quiet" and old["status"] == "superseded"
            assert brief.document(new["doc_id"])["symbol"] == B
        assert len(brief.read("alpha", END)["documents"]) == 3


def test_wrong_cik_cannot_link_and_separate_dates_stay_separate(tmp_path):
    with ResearchStore.create(tmp_path / "archive", "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _sec(3))
        bogus = _sec(3, symbol=B) | {"url": _sec(3, cik=141)["url"]}
        _collect(brief, bogus, symbol=B)
        assert brief.read("alpha", END)["feeds"][1]["status"] == "failed"
        _bind(brief, B, owner="beta")
        brief.reindex("beta", "plan", END)
        assert not brief.read("beta", END)["items"]
        _collect(brief, _sec(11, report=10))
        items = brief.read("alpha", END)["items"]
        assert len(items) == 2 and all(x["edition"] == 1 for x in items)
        assert not brief.read("beta", END)["items"]


def _copy(event, seq, text=OPEN, rev=1):
    return _sec(seq, text) | {
        "source": "fixture",
        "event_id": event,
        "url": f"https://example.invalid/{event}/{seq}",
        "locator": f"第 {seq} 个链接",
        "revision": rev,
    }


def test_syndication_withdrawal_survives_restart_then_explicit_reinstatement(tmp_path):
    folder = tmp_path / "synthetic"
    with ResearchStore.create(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _copy("a", 3), _copy("mirror", 4))
        (first,) = brief.read("alpha", END)["items"]
        assert first["status"] == "review"
    with ResearchStore.open(folder, "trial") as store:
        brief = BriefStore(store)
        _collect(brief, _copy("mirror", 5, "撤回此前消息", 2), _copy("a", 6, rev=2))
        latest, prior = brief.read("alpha", END)["items"]
        assert latest["status"] == "gap" and latest["rule"]["code"] == "copy_changed"
        assert prior["status"] == "superseded"
        assert brief.document(latest["doc_id"])["event_id"] == "mirror"
        assert brief.document(prior["doc_id"])["text"] == OPEN
        with store._access() as db:
            origins = db.execute(
                "SELECT DISTINCT event_id FROM brief_origins WHERE doc_id=? ORDER BY event_id",
                (prior["doc_id"],),
            )
            assert [r[0] for r in origins] == ["a", "mirror"]
        _bind(brief, owner="beta")
        brief.reindex("beta", "plan", END)
        (current,) = brief.read("beta", END)["items"]
        assert current["status"] == "gap" and current["doc_id"] == latest["doc_id"]
        _collect(brief, _copy("a", 7, rev=3))
        active = brief.read("alpha", END)["items"]
        assert [x["status"] for x in active] == ["review", "superseded", "superseded"]


def test_identical_withdrawal_words_apply_to_each_event(tmp_path):
    with ResearchStore.create(tmp_path / "synthetic", "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _copy("a", 3), _copy("b", 4, AMENDED))
        _collect(brief, _copy("a", 5, "撤回", 2), _copy("b", 6, "撤回", 2))
        items = brief.read("alpha", END)["items"]
        assert [(x["event_id"], x["status"]) for x in items] == [
            ("b", "gap"),
            ("a", "gap"),
            ("b", "superseded"),
            ("a", "superseded"),
        ]


def test_existing_archive_backfills_reference_without_replacing_review_ids(tmp_path):
    folder = tmp_path / "synthetic"
    with ResearchStore.create(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _sec(3))
        (old,) = brief.read("alpha", END)["items"]
        with store._access(write=True) as db:
            db.execute("DROP TABLE brief_origins")
            db.execute("DROP TABLE brief_quarantine")
    with ResearchStore.open(folder, "trial") as store:
        brief = BriefStore(store)
        _bind(brief, B, owner="beta")
        _collect(brief, _sec(3, symbol=B), symbol=B)
        assert brief.read("alpha", END)["items"] == [old]
        (item,) = brief.read("beta", END)["items"]
        assert item["doc_id"] == old["doc_id"]
        assert len(brief.read("alpha", END)["documents"]) == 1


def test_unexplained_issuer_switch_never_enters_a_bound_share_class(tmp_path):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        _bind(brief, B, owner="beta")
        _collect(brief, _sec(3))
        _collect(brief, _sec(3, symbol=B), symbol=B, cursor="before")
        _collect(
            brief, _sec(6, symbol=B, cik=82, report=6), symbol=B, cursor="different"
        )
        feed = next(
            row for row in brief.read("beta", END)["feeds"] if row["symbol"] == B
        )
        assert feed["status"] == "failed" and "发行人" in feed["reason"]
        assert brief.start(B, END) == "before"
        _collect(brief, _sec(8, symbol=A, report=8))
        brief.reindex("beta", "plan", END)
        day = brief.read("beta", END)
        assert len(day["items"]) == 2
        assert all(item["event_id"].startswith("sec:81:") for item in day["items"])


def test_first_observation_of_second_class_is_a_late_filing(tmp_path):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        _bind(brief, B, owner="beta")
        _collect(brief, _sec(11, AMENDED))
        assert not brief.read("beta", END)["items"]
        _collect(brief, _sec(6, symbol=B), symbol=B)
        brief.reindex("beta", "plan", END)
        state = brief.read("beta", END)
        assert len(state["documents"]) == 1
        (latest,) = state["items"]
        assert latest["status"] == "quiet" and latest["rule"]["value"] == "51"
        assert state["feeds"][1]["quarantine"]["count"] == 1


def test_missing_topic_in_newer_document_does_not_withdraw_earlier_wait(tmp_path):
    with ResearchStore.create(tmp_path / "trial", "trial") as store:
        brief = BriefStore(store)
        _bind(brief)
        _collect(brief, _sec(3))
        (original,) = brief.read("alpha", END)["items"]
        action = ResponseAction(
            request_id="followup",
            review_id=original["id"],
            version=0,
            action="snooze",
            until=END + timedelta(days=1),
            note="到期重新核对本期毛利率",
        )
        brief.act("alpha", action, END)
        _collect(brief, _sec(8, "FY2025Q2 公告\n撤回此前披露的发债计划。"))
        new, old = brief.read("alpha", END + timedelta(days=2))["items"]
        assert new["status"] == "gap" and new["rule"]["code"] == "missing_prior_claim"
        assert old["status"] == "due"
        _collect(
            brief,
            _sec(9, "撤回此前披露的发债计划。"),
            _sec(10, "公司并未撤回上述表格。"),
        )
        items = brief.read("alpha", END + timedelta(days=2))["items"]
        assert all(row["rule"]["code"] == "missing_prior_claim" for row in items[:2])
        assert items[-1]["status"] == "due"
