"""Independent, offline return-after-two-days exercises.

All statements describe a fictional issuer. The collector fixture is the only
input substituted at the edge of the persistent review service. No UI reads
are needed before the first collection.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research import notebook, portfolio, store
from cagent_os.research.active_brief import BriefStore, Monitor, ResponseAction
from cagent_os.research.contracts import ManualPlan
from cagent_os.research.store import Conflict, NotFound, ResearchStore

SYMBOL = "NYSE:ALPQL"
WORKSPACE = "return-independent"
FIRST = "发行人完成面向仓储系统更新的定向融资，期限六年。"
SECOND = "发行人完成另一轮设备融资，本次新增三年的固定利率安排。"
THIRD = "仓储公司第三轮融资已完成，本次用于仓库扩建。"
LOTS = {"financing": "设备仓", "acceptance": "验收仓", "payment": "回款仓"}


@pytest.fixture
def now(monkeypatch):
    class Clock(datetime):
        instant = datetime(2025, 9, 12, 7, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    for module in (store, portfolio, notebook):
        monkeypatch.setattr(module, "datetime", Clock)

    def move(hours=0):
        Clock.instant = datetime(2025, 9, 12, 7, tzinfo=UTC) + timedelta(hours=hours)
        return Clock.instant

    return move


def hold(brief, owner, topic, at, quantity):
    brief.portfolio.submit(
        owner,
        portfolio.Position(
            action="position",
            request_id=f"position-{topic}-{quantity}",
            expected_version=brief.portfolio.read(owner)["version"],
            instrument=SYMBOL,
            lot=LOTS[topic],
            quantity=quantity,
            label="合成物流公司",
            currency="USD",
            as_of=at.isoformat(),
        ),
    )


def track(brief, owner, topic, at):
    hold(brief, owner, topic, at, "7")
    spec = ManualPlan(
        kind="manual",
        instrument=SYMBOL,
        question=f"{topic} 有没有发生？",
        lot=LOTS[topic],
        judgment=f"{owner} 事前基线 {topic}",
    )
    brief.store.create_task(owner, topic, spec.model_dump(), "task-" + topic)
    brief.bind(
        owner, Monitor(task_id=topic, symbol=SYMBOL, topic=topic, holding=True), at
    )


def write_card(brief, at, v, thesis):
    return brief.notebook.submit(
        "alpha",
        "financing",
        notebook.Card(
            action="card",
            request_id=f"card-{v}",
            expected_version=v,
            decision="wait",
            thesis=thesis,
            source_ids=[],
            disproof="未足额交割",
            next_step="核对债务期限",
            due=(at.date() + timedelta(days=3)).isoformat(),
        ),
    )


def release(name, statement, at, revision=1):
    return {
        "source": "fixture",
        "symbol": SYMBOL,
        "title": "合成公告 " + name,
        "url": "https://invalid.example/" + name,
        "event_id": name,
        "revision": revision,
        "locator": "模拟发行人公告 / 二、项目进展",
        "occurred_at": (at - timedelta(hours=1)).isoformat(),
        "published_at": at.isoformat(),
        "received_at": (at + timedelta(minutes=7)).isoformat(),
        "text": "合成公告\n二、项目进展\n" + statement,
    }


def collect(brief, at, *events, expected=None, cursor="c1"):
    seen = []

    def collector(symbol, old):
        seen.append((symbol, old))
        return {"events": list(events), "cursor": cursor, "has_more": False}

    brief.check(SYMBOL, collector, clock=lambda: at)
    assert seen == [(SYMBOL, expected)]


def response(item, key, action, **kwargs):
    return ResponseAction(
        review_id=item["id"],
        version=item["version"],
        request_id=key,
        action=action,
        **kwargs,
    )


def test_two_readers_three_lots_two_days_and_restart(tmp_path, now):
    path = tmp_path / "lab"
    with ResearchStore.create(path, WORKSPACE) as database:
        brief = BriefStore(database)
        for topic in LOTS:
            track(brief, "alpha", topic, now())
        track(brief, "beta", "financing", now())
        original = write_card(brief, now(1), 0, "alpha 原假设，净利息成本可能下降。")
        doc = release("lease", FIRST, now(8))
        # Later card was saved *before collection* but *after publication*.
        write_card(brief, now(10), 1, "alpha 后续修订，须跟踪再融资。")
        brief.desk.mutate(
            "alpha",
            {
                "action": "opinion",
                "task_id": "financing",
                "expected_version": 1,
                "request_id": "separate-opinion",
                "note": "alpha 另有不同意见",
            },
            now(11),
        )
        collect(brief, now(12), doc)
        collect(
            brief,
            now(22),
            doc,
            doc | {"title": "合成转载", "event_id": "copy"},
            expected="c1",
            cursor="c2",
        )

    with ResearchStore.open(path, WORKSPACE) as database:
        brief = BriefStore(database)
        collect(brief, now(47), expected="c2", cursor="c3")
        day = brief.read("alpha", now(48))
        other = brief.read("beta", now(48))
        assert day["feeds"][0]["status"] == "quiet"
        assert len(day["documents"]) == 1
        (first,) = day["items"]
        (peer,) = other["items"]
        assert "alpha" not in json.dumps(other, ensure_ascii=False)
        assert "beta" not in json.dumps(day, ensure_ascii=False)
        assert first["doc_id"] == peer["doc_id"]
        assert first["task_id"] == "financing" and first["lot"] == "设备仓"
        assert first["status"] == "review" and first["rule"]["route"] == "review"
        assert first["baseline"]["thesis"] == original["cards"][0]["thesis"]
        assert first["baseline"]["card_id"] == 1
        assert peer["baseline"]["thesis"] == "beta 事前基线 financing"
        assert first["rule"]["quote"] == FIRST and first["rule"]["line"] == 3
        assert brief.document(first["doc_id"])["text"].splitlines()[2] == FIRST
        assert first["ai"]["status"] == "pending"
        assert brief.desk.state("alpha")["actions"][0]["note"] == "alpha 另有不同意见"
        assert len(brief.notebook.read("alpha", "financing")["cards"]) == 2
        # A reading checkpoint covers only what was seen, never a disposition.
        seen, _ = brief.desk.read_boundary("alpha")
        brief.desk.mutate(
            "alpha",
            {"action": "checkpoint", "request_id": "seen", "snapshot": seen},
            now(48),
        )
        assert brief.read("alpha", now(48))["items"] == day["items"]
        wait = response(first, "wait", "snooze", note="等债务条款", until=now(60))
        with pytest.raises(NotFound):
            brief.act("beta", wait, now(48))
        receipt = brief.act("alpha", wait, now(48))
        assert brief.act("alpha", wait, now(49)) == receipt
        with pytest.raises(Conflict):
            brief.act("alpha", wait.model_copy(update={"note": "擅改条件"}), now(49))
        assert brief.read("beta", now(49))["items"][0]["status"] == "review"

    with ResearchStore.open(path, WORKSPACE) as database:
        brief = BriefStore(database)
        assert brief.act("alpha", wait, now(50)) == receipt
        assert brief.read("alpha", now(59))["items"][0]["status"] == "waiting"
        (due,) = brief.read("alpha", now(60))["items"]
        assert due["status"] == "due" and len(due["actions"]) == 1
        with pytest.raises(Conflict):
            brief.act("alpha", response(first, "stale", "confirm"), now(60))
        revised = "alpha 确认改判，等待偿债计划。"
        choice = response(due, "revise", "revise", note=revised)
        brief.act("alpha", choice, now(61))
        collect(
            brief,
            now(64),
            release("renewal", SECOND, now(63)),
            expected="c3",
            cursor="c4",
        )
        latest, old = brief.read("alpha", now(65))["items"]
        assert latest["status"] == "review" and latest["baseline"]["thesis"] == revised
        assert old["status"] == "revised" and old["baseline"] == first["baseline"]
        assert brief.read("beta", now(65))["items"][0]["baseline"] == peer["baseline"]
        assert (
            brief.notebook.read("alpha", "financing")["cards"][-1]
            == original["cards"][0]
        )
        hold(brief, "alpha", "financing", now(66), "0")
        collect(brief, now(68), release("warehouse", THIRD, now(67)), expected="c4")
        closed = brief.read("alpha", now(69))
        assert len(closed["items"]) == 2
        assert {r["status"] for r in closed["items"]} == {"closed"}
        assert {p["task_id"] for p in closed["plans"] if p["active"]} == {
            "payment",
            "acceptance",
        }
        assert len(brief.read("beta", now(69))["items"]) == 3
        with pytest.raises(Conflict):
            brief.act("alpha", response(latest, "after-exit", "confirm"), now(69))


def test_fresh_review_supersedes_previous_wait_even_after_confirmation(tmp_path, now):
    with ResearchStore.create(tmp_path / "lab", WORKSPACE) as database:
        brief = BriefStore(database)
        track(brief, "alpha", "financing", now())
        collect(brief, now(3), release("first", FIRST, now(2)))
        (original,) = brief.read("alpha", now(3))["items"]
        brief.act("alpha", response(original, "wait", "snooze", until=now(72)), now(4))
        collect(
            brief,
            now(48),
            release("second", SECOND, now(38)),
            expected="c1",
            cursor="c2",
        )
        fresh, old = brief.read("alpha", now(48))["items"]
        assert fresh["status"] == "review" and old["status"] == "superseded"
        brief.act("alpha", response(fresh, "handled", "confirm"), now(49))
        handled, old = brief.read("alpha", now(73))["items"]
        assert handled["status"] == "confirmed"
        assert old["status"] == "superseded"
        assert old["actions"][0]["action"] == "snooze"


def test_same_instant_cannot_be_backfilled_as_a_pre_release_card(tmp_path, now):
    with ResearchStore.create(tmp_path / "lab", WORKSPACE) as database:
        brief = BriefStore(database)
        track(brief, "alpha", "financing", now())
        same_second = now(6)
        write_card(brief, same_second, 0, "刚看到公告才写下的意见")
        collect(brief, now(7), release("same-second", FIRST, same_second))
        (item,) = brief.read("alpha", now(8))["items"]
        assert item["baseline"]["thesis"] == "alpha 事前基线 financing"
        assert item["status"] == "review"


def test_withdrawal_keeps_earlier_edition_and_reopens_for_evidence(tmp_path, now):
    with ResearchStore.create(tmp_path / "lab", WORKSPACE) as database:
        brief = BriefStore(database)
        track(brief, "alpha", "financing", now())
        collect(brief, now(3), release("public-a", FIRST, now(2)))
        (original,) = brief.read("alpha", now(3))["items"]
        brief.act("alpha", response(original, "reviewed", "confirm"), now(4))
        correction = release(
            "public-a", "更正。此前披露的条款已撤回，后续另行公告。", now(40), 2
        )
        collect(brief, now(48), correction, expected="c1")
        updated, old = brief.read("alpha", now(49))["items"]
        assert updated["status"] == "gap" and updated["rule"]["code"] == "withdrawn"
        assert (
            old["status"] == "superseded" and old["actions"][0]["action"] == "confirm"
        )
        assert brief.document(old["doc_id"])["text"].endswith(FIRST)
        assert brief.document(updated["doc_id"])["text"] == correction["text"]
