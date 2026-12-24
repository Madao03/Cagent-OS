"""Offline projections for independent desk actions, disclosure reviews and lot identity."""

import pytest
import test_brief_return as sample

from cagent_os.interfaces.http.routes_brief import project_brief
from cagent_os.research.active_brief import BriefStore
from cagent_os.research.daily import project_day
from cagent_os.research.portfolio import Capture
from cagent_os.research.service import ResearchSession
from cagent_os.research.store import ResearchStore
from cagent_os.research.workbench import Workbench

now = sample.now
OWNER = "alpha"
TASK = "financing"


@pytest.fixture
def brief(tmp_path, now):
    with ResearchStore.create(tmp_path / "projection", sample.WORKSPACE) as store:
        brief = BriefStore(store)
        sample.track(brief, OWNER, TASK, now())
        yield brief


def _project(brief, at, symbols=(sample.SYMBOL,)):
    board = Workbench(ResearchSession(brief.store, OWNER), brief.desk).read(now=at)
    specs = {
        t["task_id"]: t["spec"] for t in brief.store.list_tasks(OWNER, compact=True)
    }
    day = project_day(
        board,
        brief.portfolio.read(OWNER),
        {tid: brief.notebook.read(OWNER, tid) for tid in specs},
        {},
        brief.notebook.due(OWNER)["due"],
        specs,
    )
    project_brief(board, day, brief.read(OWNER, at), symbols)
    return board, day


def _local(brief, at, action, **kwargs):
    brief.desk.mutate(
        OWNER,
        dict(
            action=action,
            task_id=TASK,
            request_id=f"desk-{action}",
            expected_version=1,
            note="等待原件签字页",
            **kwargs,
        ),
        at,
    )


def test_two_snoozes_have_separate_clocks_even_after_an_empty_poll(brief, now):
    until = now(48).isoformat()
    _local(brief, now(1), "snooze", until=until)
    sample.collect(brief, now(2))
    board, day = _project(brief, now(3))
    assert board["items"][0]["queue"] == "snoozed"
    assert day["waiting"] == [TASK]
    doc = sample.release("loan", sample.FIRST, now(4))
    sample.collect(brief, now(5), doc, expected="c1", cursor="c2")
    board, day = _project(brief, now(6))
    (item,) = day["brief"]["items"]
    assert item["status"] == "review"
    assert day["waiting"] == [TASK]
    brief.act(OWNER, sample.response(item, "later", "snooze", until=now(24)), now(7))
    sample.collect(brief, now(8), expected="c2", cursor="c3")
    for hour, status in [(9, "waiting"), (25, "due")]:
        board, day = _project(brief, now(hour))
        assert day["brief"]["items"][0]["status"] == status
        assert day["waiting"] == [TASK]
        assert board["items"][0]["disposition"]["until"] == until
        assert board["counts"]["snoozed"] == 1
    board, day = _project(brief, now(49))
    assert day["waiting"] == [] and day["pending"] == [TASK]
    assert board["items"][0]["queue"] == "review"
    assert day["brief"]["items"][0]["status"] == "due"


def test_desk_gap_survives_disclosure_confirmation_until_local_decision(brief, now):
    _local(brief, now(1), "request_evidence")
    sample.collect(brief, now(2))
    board, day = _project(brief, now(3))
    assert day["gaps"] == [TASK] and board["counts"]["gap"] == 1
    doc = sample.release("loan", sample.FIRST, now(4))
    sample.collect(brief, now(5), doc, expected="c1")
    (item,) = brief.read(OWNER, now(6))["items"]
    brief.act(OWNER, sample.response(item, "confirmed", "confirm"), now(7))
    board, day = _project(brief, now(8))
    assert day["brief"]["items"][0]["status"] == "confirmed"
    assert day["gaps"] == [TASK]
    assert board["items"][0]["queue"] == "gap"
    assert board["counts"]["gaps"] == 1
    _local(brief, now(9), "reopen")
    board, day = _project(brief, now(10))
    assert day["gaps"] == [] and board["counts"]["gaps"] == 0
    assert day["pending"] == [TASK]


def test_default_review_deduplicates_and_reflects_public_scope(brief, now):
    sample.collect(brief, now(1))
    board, day = _project(brief, now(2))
    assert day["pending"] == [] and board["counts"]["quiet"] == 1
    assert day["positions"][0]["coverage"] == "checked"
    assert day["coverage"][0]["status"] == "checked"
    doc = sample.release("loan", sample.FIRST, now(3))
    sample.collect(brief, now(4), doc, expected="c1")
    board, day = _project(brief, now(5))
    assert day["pending"] == [] and board["counts"]["review"] == 1
    (item,) = day["brief"]["items"]
    brief.act(OWNER, sample.response(item, "wait", "snooze", until=now(30)), now(6))
    board, day = _project(brief, now(7))
    assert day["waiting"] == [] and day["brief"]["items"][0]["status"] == "waiting"
    assert board["items"][0]["queue"] == "snoozed"
    assert (
        board["items"][0]["disposition"]["until"]
        == day["brief"]["items"][0]["actions"][0]["until"]
    )


def test_alias_cannot_move_coverage_or_material_to_an_unchecked_lot(brief, now):
    sample.hold(brief, OWNER, "payment", now(1), "10")
    brief.portfolio.submit(
        OWNER,
        Capture(
            action="capture",
            request_id="document",
            expected_version=brief.portfolio.read(OWNER)["version"],
            task_ids=[TASK],
            title="融资原件",
            locator="测试文件 / 1",
            text="签字页尚缺，等待补证。",
        ),
    )
    brief.desk.mutate(
        OWNER,
        {
            "action": "label",
            "task_id": TASK,
            "request_id": "alias",
            "lot": sample.LOTS["payment"],
        },
        now(2),
    )
    sample.collect(brief, now(4), sample.release("loan", sample.FIRST, now(3)))
    board, day = _project(brief, now(5))
    original = next(p for p in day["positions"] if p["lot"] == sample.LOTS[TASK])
    other = next(p for p in day["positions"] if p["lot"] == sample.LOTS["payment"])
    assert original["coverage"] == "checked" and original["task_ids"] == [TASK]
    assert original["materials"] == [brief.portfolio.read(OWNER)["inbox"][0]["id"]]
    assert other["coverage"] == "unmonitored"
    assert not other["materials"] and not other["task_ids"]
    assert day["coverage"][0]["status"] == "incomplete"
    assert board["counts"]["unchecked"] == 1
    assert day["contexts"][TASK]["held"]
    sample.hold(brief, OWNER, TASK, now(6), "0")
    sample.hold(brief, OWNER, TASK, now(7), "3")
    _, day = _project(brief, now(8))
    assert not day["brief"]["plans"][0]["active"]
    assert all(p["coverage"] == "unmonitored" for p in day["positions"])
    assert not day["contexts"][TASK]["held"]


def test_disabled_or_failed_feed_cannot_reuse_last_success_for_a_position(brief, now):
    sample.collect(brief, now(1))
    _, day = _project(brief, now(2), symbols=())
    assert (
        day["coverage"][0]["status"] == day["positions"][0]["coverage"] == "unmonitored"
    )
    brief.fail(sample.SYMBOL, "模拟中断")
    _, day = _project(brief, now(3))
    assert (
        day["coverage"][0]["status"] == day["positions"][0]["coverage"] == "incomplete"
    )
