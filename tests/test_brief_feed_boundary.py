"""Independent return-after-two-days scenarios through the public BriefStore API.

Only synthetic announcements and a private temporary workspace. The fixed
clock controls publication, receipt, cursor positions and individual decisions.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.active_brief import BriefStore, Monitor, ResponseAction
from cagent_os.research.store import NotFound, ResearchStore

T0 = datetime(2025, 3, 18, 9, tzinfo=UTC)
PUB = T0 + timedelta(days=1)
NOW = T0 + timedelta(days=2)
MU = "NASDAQ:MU"
OTHER = "NYSE:ORIGIN"
QUOTE = "FY2025Q3 非 GAAP 毛利率指引为 58% 至 60%。"
BODY = "管理层展望\n" + QUOTE
A, B = "reader-amber", "reader-blue"


def plan(
    brief, owner, *, tid="quarter", symbol=MU, threshold="58", at=T0, topic="guidance"
):
    brief.store.create_task(
        owner,
        tid,
        {
            "kind": "manual",
            "instrument": symbol,
            "question": "公告是否影响我的假设？",
            "judgment": f"{owner} 的私有事前判断",
            "lot": "测试批次",
        },
        "create-" + tid,
    )
    config = Monitor(
        task_id=tid,
        symbol=symbol,
        topic=topic,
        threshold=threshold,
        fiscal_quarter="FY2025Q3",
    )
    brief.bind(owner, config, at)


def document(
    text=BODY, *, pub=PUB, received=None, event="q3", location="original", symbol=MU
):
    return {
        "event_id": event,
        "symbol": symbol,
        "source": "fixture",
        "title": "模拟公告 · " + symbol,
        "text": text,
        "url": "https://example.invalid/" + location,
        "locator": location,
        "occurred_at": pub.date().isoformat(),
        "published_at": pub.isoformat(),
        "received_at": (received or pub + timedelta(minutes=10)).isoformat(),
    }


def page(*docs, cursor="page-1", more=False):
    return {
        "events": list(docs),
        "cursor": cursor,
        "has_more": more,
        "source": "fixture",
    }


def ingest(brief, batch, symbol=MU, at=NOW):
    brief.check(symbol, lambda *_: batch, clock=lambda: at)


def state(brief):
    (feed,) = brief.read(A, NOW)["feeds"]
    return feed


@pytest.fixture
def desk(tmp_path):
    with ResearchStore.create(tmp_path / "workspace", "synthetic-cross-check") as db:
        yield BriefStore(db)


def test_shared_source_private_thresholds_and_independent_decisions(desk):
    plan(desk, A)
    plan(desk, B, threshold="59.5")
    desk.register(MU)
    assert state(desk)["status"] == "unchecked"
    assert desk.start(MU, NOW) is None
    assert state(desk)["status"] == "checking"
    assert desk.commit(MU, page(document()), NOW) == 1
    a, b = (desk.read(name, NOW) for name in (A, B))
    assert len(a["documents"]) == 1 and b["documents"] == a["documents"]
    (quiet,) = a["items"]
    (review,) = b["items"]
    assert quiet["doc_id"] == review["doc_id"] == a["documents"][0]["id"]
    assert quiet["status"] == "quiet" and review["status"] == "review"
    for result, owner, other, threshold in ((a, A, B, "58"), (b, B, A, "59.5")):
        item = result["items"][0]
        assert other not in json.dumps(result, ensure_ascii=False)
        assert owner in item["baseline"]["thesis"]
        assert item["baseline"]["threshold"] == threshold
        assert item["rule"]["value"] == "59"
        assert item["rule"]["line"] == 2 and item["rule"]["quote"] == QUOTE
        assert item["ai"]["status"] == "pending"
    assert "59.5" not in json.dumps(a)
    public = desk.document(review["doc_id"])
    assert public["text"] == BODY and public["locator"] == "original"
    assert "私有" not in json.dumps(public, ensure_ascii=False)
    action = ResponseAction(
        request_id="human",
        action="confirm",
        review_id=review["id"],
        version=0,
        note="乙确认",
    )
    with pytest.raises(NotFound):
        desk.act(A, action, NOW)
    desk.act(B, action, NOW)
    assert desk.read(B, NOW)["items"][0]["status"] == "confirmed"
    assert desk.read(A, NOW)["items"] == [quiet]
    assert "乙确认" not in json.dumps(desk.read(A, NOW), ensure_ascii=False)


def test_reposts_retry_and_catchup_are_idempotent(desk):
    plan(desk, B, threshold="59.5")
    ingest(desk, page(document()))
    original = desk.read(B, NOW)
    assert state(desk)["added"] == 1
    copies = [
        document(
            BODY.replace("\n", "  "),
            event=f"repost-{i}",
            location=f"media-{i}",
            pub=PUB + timedelta(hours=i),
        )
        | {"title": f"独立转载标题 {i}"}
        for i in (1, 2, 3)
    ]
    ingest(desk, page(document(), *copies, cursor="retried"))
    assert state(desk)["status"] == "quiet" and state(desk)["added"] == 0
    after = desk.read(B, NOW)
    assert (
        after["items"] == original["items"]
        and after["documents"] == original["documents"]
    )
    assert desk.document(after["items"][0]["doc_id"])["url"].endswith("/original")
    assert desk.start(MU, NOW) == "retried"


def test_two_days_with_timeout_mid_page_restart_and_recovery(tmp_path):
    folder = tmp_path / "closed"
    with ResearchStore.create(folder, "restart") as db:
        first = BriefStore(db)
        plan(first, A)
        first.register(MU)
        ingest(first, page(cursor="empty"), at=T0)
        previous = state(first)["last_ok"]
        assert state(first)["status"] == "quiet"
        calls = []

        def interrupted(symbol, cursor):
            calls.append((symbol, cursor))
            if cursor == "empty":
                return page(document(), cursor="part-one", more=True)
            raise TimeoutError("private URL or token must never reach the page")

        first.check(MU, interrupted, clock=lambda: NOW)
        failure = state(first)
        assert calls == [(MU, "empty"), (MU, "part-one")]
        assert failure["status"] == "failed" and failure["last_ok"] == previous
        assert failure["start_at"] == previous and "private" not in failure["reason"]
        assert len(first.read(A, NOW)["documents"]) == 1
    with ResearchStore.open(folder, "restart") as db:
        second = BriefStore(db)
        assert (
            state(second)["status"] == "failed" and second.start(MU, NOW) == "part-one"
        )
        assert state(second)["status"] == "checking"
        second.fail(MU, "上游暂不可用")
        assert state(second)["last_ok"] == previous
        fixed = document(
            "FY2025Q3 非 GAAP 毛利率指引为 52% 至 56%。",
            pub=PUB + timedelta(hours=1),
            location="amended",
        )
        calls = []

        def recovered(symbol, cursor):
            calls.append((symbol, cursor))
            return page(fixed, cursor="finish")

        second.check(MU, recovered, clock=lambda: NOW)
        assert calls == [(MU, "part-one")]
        assert state(second)["status"] == "updated" and state(second)["added"] == 1
        assert datetime.fromisoformat(state(second)["last_ok"]) == NOW
        current, old = second.read(A, NOW)["items"]
        assert (current["status"], current["edition"], current["rule"]["value"]) == (
            "review",
            2,
            "54",
        )
        assert (old["status"], old["edition"], old["rule"]["value"]) == (
            "superseded",
            1,
            "59",
        )
        assert second.document(old["doc_id"])["text"] == BODY
        assert second.document(current["doc_id"])["text"] == fixed["text"]
        ingest(second, page(cursor="finish"))
        assert state(second)["status"] == "quiet"
        assert second.read(A, NOW)["items"] == [current, old]


@pytest.mark.parametrize(
    "invalid",
    [
        {"published_at": (NOW + timedelta(days=1)).isoformat()},
        {"published_at": "2025-03-19T09:00:00"},
        {"received_at": T0.isoformat()},
        {"received_at": (NOW + timedelta(seconds=1)).isoformat()},
        {"occurred_at": "2026-03-19"},
        {"symbol": OTHER},
    ],
)
def test_invalid_page_cannot_advance_or_partially_publish(desk, invalid):
    plan(desk, B, threshold="59.5")
    ingest(desk, page(cursor="safe"), at=T0)
    last = state(desk)["last_ok"]
    ingest(
        desk,
        page(
            document(),
            document("独立的第二份公告", event="other") | invalid,
            cursor="broken",
        ),
    )
    assert state(desk)["status"] == "failed"
    assert state(desk)["last_ok"] == last
    assert desk.read(B, NOW)["documents"] == desk.read(B, NOW)["items"] == []
    assert desk.start(MU, NOW) == "safe"


@pytest.mark.parametrize(
    "wrong",
    [
        "FY2025Q3 GAAP 毛利率实际为 58% 至 60%。",
        "FY2025Q4 非 GAAP 毛利率指引为 58% 至 60%。",
        "非 GAAP 毛利率指引为 58% 至 60%。",
    ],
)
def test_plan_cannot_supply_missing_or_wrong_scope(desk, wrong):
    plan(desk, B, threshold="59.5")
    ingest(desk, page(document(wrong)))
    (item,) = desk.read(B, NOW)["items"]
    assert item["status"] == "gap"
    assert item["rule"]["value"] is None and item["rule"]["formula"] is None
    assert desk.document(item["doc_id"])["text"] == wrong


def test_other_company_archived_once_before_any_baseline(desk):
    plan(desk, A)
    ingest(desk, page(document(symbol=OTHER)), symbol=OTHER)
    result = desk.read(A, NOW)
    assert not result["items"] and len(result["documents"]) == 1
    plan(desk, A, tid="late", symbol=OTHER, threshold="59.5", at=NOW)
    desk.reindex(A, "late", NOW)
    desk.reindex(A, "late", NOW)
    (item,) = desk.read(A, NOW)["items"]
    assert item["task_id"] == "late" and item["symbol"] == OTHER
    assert item["status"] == "gap" and item["rule"]["code"] == "missing_baseline"
    assert item["rule"]["value"] is None
    assert not desk.read(B, NOW)["items"]


def test_replaying_known_old_edition_after_correction_is_a_noop(desk):
    plan(desk, B, threshold="59.5")
    old = document()
    amended = document(
        "FY2025Q3 非 GAAP 毛利率指引为 61% 至 63%。",
        pub=PUB + timedelta(hours=1),
        location="new",
    )
    ingest(desk, page(old, amended))
    before = desk.read(B, NOW)
    ingest(desk, page(old, cursor="replayed"))
    assert state(desk)["status"] == "quiet" and state(desk)["added"] == 0
    assert desk.read(B, NOW)["items"] == before["items"]
    assert desk.start(MU, NOW) == "replayed"
    # A distinct, previously unseen earlier edition must not overwrite v2.
    ingest(desk, page(old | {"text": "另一份未知的旧公告"}, cursor="unseen"))
    assert state(desk)["status"] == "failed" and desk.start(MU, NOW) == "replayed"
    assert desk.read(B, NOW)["items"] == before["items"]


def test_explicit_reinstatement_after_correction_preserves_all_editions(desk):
    plan(desk, B, threshold="59.5")
    first = document() | {"revision": 1}
    changed = document(
        "FY2025Q3 非 GAAP 毛利率指引为 61% 至 63%。",
        pub=PUB + timedelta(hours=1),
        location="amendment",
    ) | {"revision": 2}
    restored = document(pub=PUB + timedelta(hours=2), location="restatement") | {
        "revision": 3
    }
    for i, item in enumerate((first, changed, restored)):
        ingest(desk, page(item, cursor=f"page-{i}"))
    current = desk.read(B, NOW)
    assert len(current["documents"]) == 3 and len(current["items"]) == 3
    assert [x["edition"] for x in current["items"]] == [3, 2, 1]
    assert [x["status"] for x in current["items"]] == [
        "review",
        "superseded",
        "superseded",
    ]
    assert [desk.document(x["doc_id"])["locator"] for x in current["items"]] == [
        "restatement",
        "amendment",
        "original",
    ]
    ingest(desk, page(restored, cursor="duplicate-v3"))
    assert state(desk)["status"] == "quiet"
    assert desk.read(B, NOW)["items"] == current["items"]


@pytest.mark.parametrize("identity", ["revision", "locator"])
def test_restore_only_on_explicit_change_after_intervening_edition(desk, identity):
    plan(desk, A)
    first = document() | {"revision": 1}
    second = document(
        "FY2025Q3 非 GAAP 毛利率指引为 50% 至 52%。", pub=PUB + timedelta(hours=1)
    ) | {"revision": 2}
    third = document(pub=PUB + timedelta(hours=2)) | {
        "revision": 3 if identity == "revision" else 2
    }
    if identity == "locator":
        third.update(locator="恢复版", url="https://example.invalid/reinstated")
    ingest(desk, page(first, second, third))
    rows = desk.read(A, NOW)["items"]
    assert [row["edition"] for row in rows] == [3, 2, 1]
    assert [row["rule"]["value"] for row in rows] == ["59", "51", "59"]
    assert [row["status"] for row in rows] == ["quiet", "superseded", "superseded"]


def test_withdrawn_edition_retains_original_decision_and_requires_evidence(desk):
    plan(desk, B, threshold="59.5")
    ingest(desk, page(document()), at=PUB + timedelta(hours=1))
    (original,) = desk.read(B, NOW)["items"]
    revise = ResponseAction(
        request_id="revision",
        review_id=original["id"],
        version=0,
        action="revise",
        note="改判后的私人假设",
    )
    desk.act(B, revise, PUB + timedelta(hours=1, minutes=5))
    withdrawal = document(
        "本次撤回上述表格，替代方案另行发布。",
        pub=PUB + timedelta(hours=2),
        location="withdrawal",
    )
    ingest(desk, page(withdrawal, cursor="revision-2"))
    current, first = desk.read(B, NOW)["items"]
    assert current["status"] == "gap" and current["rule"]["code"] == "withdrawn"
    assert current["baseline"]["thesis"] == revise.note
    assert not current["actions"]
    assert (
        first["status"] == "superseded" and first["actions"][0]["note"] == revise.note
    )
    assert first["baseline"] == original["baseline"]
    assert revise.note not in json.dumps(desk.read(A, NOW), ensure_ascii=False)


def test_cross_company_holdout_only_financing_plan_qualifies(desk):
    # A second issuer and a sentence not used in the parser's positive examples.
    for subject in ("financing", "acceptance", "payment"):
        plan(desk, A, symbol=OTHER, tid=subject, topic=subject)
    plan(desk, B, symbol=MU, tid="financing", topic="financing")
    sentence = "The issuer secured a multi-year revolving credit facility on Friday."
    release = document("Board update\n" + sentence, symbol=OTHER)
    ingest(desk, page(release), symbol=OTHER)
    (result,) = desk.read(A, NOW)["items"]
    assert result["task_id"] == "financing" and result["status"] == "review"
    assert result["rule"]["quote"] == sentence and result["rule"]["line"] == 2
    assert not desk.read(B, NOW)["items"]
    ingest(desk, page(document(release["text"])))
    assert len(desk.read(A, NOW)["documents"]) == 2
    assert len(desk.read(A, NOW)["items"]) == 1
    assert desk.read(B, NOW)["items"][0]["symbol"] == MU


@pytest.mark.parametrize("unusable", ["", None, "stalled"])
def test_bad_or_stalled_cursor_leaves_no_invisible_commit(desk, unusable):
    plan(desk, A)
    ingest(desk, page(cursor="stalled"), at=T0)
    ingest(desk, page(document(), cursor=unusable, more=True))
    assert state(desk)["status"] == "failed"
    assert not desk.read(A, NOW)["documents"] and not desk.read(A, NOW)["items"]
    assert desk.start(MU, NOW) == "stalled"


def test_reposting_an_explicitly_older_revision_does_not_reinstate_it(desk):
    plan(desk, B)
    first = document() | {"revision": 1}
    second = document(
        "FY2025Q3 非 GAAP 毛利率指引为 62% 至 64%。",
        pub=PUB + timedelta(hours=1),
        location="new",
    ) | {"revision": 2}
    repost = document(pub=PUB + timedelta(hours=3), location="syndication") | {
        "revision": 1
    }
    ingest(desk, page(first, second, repost))
    rows = desk.read(B, NOW)["items"]
    assert len(rows) == 2 and rows[0]["rule"]["value"] == "63"
    assert rows[0]["status"] == "quiet" and rows[1]["status"] == "superseded"
