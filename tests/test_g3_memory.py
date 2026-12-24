"""Offline report memory, publication boundaries and immutable evidence references."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from cagent_os.research.active_brief import BriefStore
from cagent_os.research.contracts import fingerprint
from cagent_os.research.g3_memory import (
    Forecast,
    Memory,
    MemoryAction,
    Revoke,
    Save,
    Share,
)
from cagent_os.research.portfolio import Capture, Portfolio
from cagent_os.research.store import Conflict, NotFound, ResearchStore

A, B = "demo-a", "demo-b"
SYMBOL = "NASDAQ:MU"
REPORT = "mu-fy25-q2-v1"
NOW = datetime(2026, 12, 20, tzinfo=UTC)
FORECAST = {"revenue": "1", "margin": "100", "shares": "128"}


@pytest.fixture
def memory(tmp_path):
    with ResearchStore.create(tmp_path / "desk", "lab") as store:
        yield Memory(store)


def save(version=0, **overrides):
    return Save.model_validate(
        {
            "action": "save",
            "request_id": f"save-{version}",
            "expected_version": version,
            "instrument": SYMBOL,
            "report_id": REPORT,
            "hypothesis": "私人假设",
            "disproof": "私人反证",
            "next_step": "私人计划",
            "due": "2027-01-05",
            "divergence": "interpretation",
            "divergence_note": "私人分歧",
            **overrides,
        }
    )


def share(version=1, view_version=1, **overrides):
    return Share.model_validate(
        {
            "action": "share",
            "request_id": f"share-{version}",
            "expected_version": version,
            "view_version": view_version,
            "view": "摘录",
            **overrides,
        }
    )


def test_return_to_latest_view_in_each_report_after_restart(tmp_path):
    folder = tmp_path / "desk"
    with ResearchStore.create(folder, "lab") as store:
        memory = Memory(store)
        assert memory.submit(A, save(), now=NOW) == {"version": 1}
        memory.submit(A, save(1, report_id="mu-fy25-q1-v1"))
        memory.submit(A, save(2, hypothesis="二次判断"))
        memory.submit(A, save(3, hypothesis="三次判断", eps="3.75", pe="10"))
        memory.submit(A, save(4, instrument="NYSE:TEST", report_id="unfiled"))
        before = memory.read(A)
    with ResearchStore.open(folder, "lab") as store:
        memory = Memory(store)
        assert memory.read(A) == before
        assert memory.read(B) == {"version": 0, "items": [], "shared": []}
        assert memory.submit(A, save()) == {"version": 1}
        with pytest.raises(Conflict):
            memory.submit(A, save(report_id="another"))
        assert before["version"] == 5
        latest, current, older = before["items"]
        assert (latest["instrument"], older["report_id"]) == (
            "NYSE:TEST",
            "mu-fy25-q1-v1",
        )
        assert (current["version"], current["eps"], current["pe"]) == (4, "3.75", "10")
        assert current["hypothesis"] == "三次判断"
        second, first = current["history"]
        assert second["hypothesis"] == "二次判断"
        assert first["at"] == NOW.isoformat()
        assert first["divergence_note"] == "私人分歧"
        assert first["due"] == "2027-01-05"


def test_reciprocal_share_is_limited_to_selected_report_and_fields(memory):
    forecast = {"revenue": "17000", "margin": "25", "shares": "1000"}
    memory.submit(A, save(eps="4.25", pe="15", forecast=forecast))
    assert memory.read(A)["items"][0]["forecast"] == forecast
    summary = share(view="仅摘要甲", include_trial=True)
    memory.submit(A, summary, now=NOW)
    assert not memory.read(B)["shared"]
    memory.submit(B, save(report_id="mu-fy25-q1-v1"))
    memory.submit(B, share())
    assert not memory.read(B)["shared"]
    memory.submit(B, save(2, eps="8", pe="7"))
    assert not memory.read(B)["shared"]
    memory.submit(B, share(3, 3, view="仅摘要乙"), now=NOW)
    expected = {"instrument": SYMBOL, "report_id": REPORT, "at": NOW.isoformat()}
    assert memory.read(B)["shared"] == [
        dict(expected, view_version=1, view="仅摘要甲", eps="4.25", pe="15")
    ]
    assert memory.read(A)["shared"] == [
        dict(expected, view_version=3, view="仅摘要乙", eps=None, pe=None)
    ]
    assert memory.read(A)["items"][0]["shared"] == memory.read(B)["shared"][0]
    memory.submit("another", save())
    with pytest.raises(Conflict):
        memory.submit("another", share())
    assert not memory.read("another")["shared"]

    revoke = Revoke(
        action="revoke", view_version=1, expected_version=2, request_id="stop"
    )
    assert memory.submit(A, revoke) == {"version": 3}
    assert memory.submit(A, summary) == {"version": 2}
    assert memory.submit(A, revoke) == {"version": 3}
    assert not memory.read(A)["shared"]
    assert not memory.read(B)["shared"]
    assert memory.read(A)["items"][0]["shared"] is None
    assert memory.read(B)["items"][0]["shared"]["view"] == "仅摘要乙"


def test_forecast_rounds_at_the_end_and_replays_private_history(memory):
    # 1 / 128 = 0.0078125, a tie that would round down under half-even.
    first = save(forecast=FORECAST, eps="0.007813", pe="15")
    assert memory.submit(A, first) == {"version": 1}
    changed = dict(FORECAST, revenue="2", shares="256")
    with pytest.raises(Conflict):
        memory.submit(A, save(forecast=changed, eps="0.007813", pe="15"))
    maximum = "999999999999.999999"
    second = {"revenue": maximum, "shares": maximum, "margin": "100.000000"}
    memory.submit(A, save(1, forecast=second, eps="1.000000", pe="11"))
    assert memory.submit(A, first) == {"version": 1}
    row = memory.read(A)["items"][0]
    assert row["forecast"] == second
    assert row["history"][0]["forecast"] == FORECAST


def test_null_or_missing_forecast_preserves_old_receipt_digest(memory):
    original = save(eps="0.007813", pe="15")
    legacy = original.model_dump(mode="json", exclude={"forecast"})
    receipt = memory.submit(A, Save.model_validate(legacy))
    with memory.store._access() as db:
        digest = db.execute(
            "SELECT digest FROM g3_memory WHERE owner=?", (A,)
        ).fetchone()[0]
    assert digest == fingerprint(legacy)
    assert memory.submit(A, Save.model_validate(legacy | {"forecast": None})) == receipt
    with pytest.raises(Conflict):
        memory.submit(A, Save.model_validate(legacy | {"forecast": FORECAST}))


@pytest.mark.parametrize(
    "bad",
    [
        {"revenue": "0"},
        {"margin": "0.000000"},
        {"shares": "-2"},
        {"margin": "100.000001"},
        {"shares": "1000000000000"},
        {"revenue": "1.2345678"},
        {"revenue": 1},
        {"shares": "2e4"},
        {"margin": True},
        {"shares": None},
        {"eps": "1"},
    ],
)
def test_forecast_requires_positive_bounded_decimal_strings(bad):
    with pytest.raises(ValidationError):
        Forecast.model_validate(FORECAST | bad)


@pytest.mark.parametrize(
    "trial",
    [
        {},
        {"eps": "0.007813"},
        {"pe": "15"},
        {"eps": "0.007812", "pe": "15"},
        {"eps": "0.007814", "pe": "15"},
    ],
)
def test_forecast_requires_matching_eps_and_multiple(trial):
    with pytest.raises(ValidationError):
        save(forecast=FORECAST, **trial)


def test_new_decision_never_inherits_publication_or_reopens_stale_view(memory):
    with pytest.raises(NotFound):
        memory.submit(A, share(0))
    for owner in (A, B):
        memory.submit(owner, save())
        with pytest.raises(Conflict):
            memory.submit(owner, share(include_trial=True))
        memory.submit(owner, share())
    memory.submit(A, save(2, hypothesis="新判断仍私有"))
    assert not memory.read(B)["shared"]
    with pytest.raises(Conflict):
        memory.submit(A, share(3, 1))
    assert not memory.read(A)["shared"]
    memory.submit(A, share(3, 3, view="新摘要"))
    assert memory.read(B)["shared"][0]["view"] == "新摘要"


def test_comparison_and_revocation_survive_restart_for_exact_instrument(tmp_path):
    folder = tmp_path / "desk"
    with ResearchStore.create(folder, "lab") as store:
        memory = Memory(store)
        for owner, instrument in ((A, "NYSE:FIRST"), (B, "NYSE:SECOND")):
            memory.submit(owner, save(instrument=instrument, report_id="unfiled"))
            memory.submit(owner, share())
        assert not memory.read(A)["shared"]
        assert not memory.read(B)["shared"]
        memory.submit(B, save(2, instrument="NYSE:FIRST", report_id="unfiled"))
        memory.submit(B, share(3, 3, view="对照同一标的"))
    with ResearchStore.open(folder, "lab") as store:
        memory = Memory(store)
        assert [s["view"] for s in memory.read(A)["shared"]] == ["对照同一标的"]
        memory.submit(
            A,
            Revoke(
                action="revoke", view_version=1, expected_version=2, request_id="stop"
            ),
        )
    with ResearchStore.open(folder, "lab") as store:
        memory = Memory(store)
        assert not memory.read(A)["shared"]
        assert not memory.read(B)["shared"]


def test_concurrent_saves_have_one_winner_and_retries_are_stable(memory):
    def write(command):
        try:
            return memory.submit(A, command)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(write, [save()] * 4))
        assert replies == [{"version": 1}] * 4
        attempts = [save(1, hypothesis=k, request_id=k) for k in ("one", "two")]
        replies = list(pool.map(write, attempts))
        assert replies.count({"version": 2}) == replies.count(None) == 1
    result = memory.read(A)
    assert result["version"] == 2
    assert (
        result["items"][0]["hypothesis"]
        == attempts[replies.index({"version": 2})].hypothesis
    )


def test_new_report_check_does_not_invalidate_previous_receipt(memory):
    def no_longer_available(db, owner, command):
        assert db.in_transaction
        assert owner == A and command.report_id == REPORT
        raise Conflict("报告期已更正")

    memory.submit(A, save())
    assert memory.submit(A, save(), validate=no_longer_available) == {"version": 1}
    with pytest.raises(Conflict, match="已更正"):
        memory.submit(A, save(1), validate=no_longer_available)
    assert memory.read(A)["version"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"eps": "2"},
        {"pe": "1"},
        {"pe": "0", "eps": "3"},
        {"pe": "2", "eps": "-1"},
        {"eps": "Infinity", "pe": "2"},
        {"due": "2026-02-29"},
        {"hypothesis": "  "},
        {"owner": B},
        {"divergence": "automatic"},
        {"quotes": [{"quote": "text"}]},
        {"doc_id": 1, "quotes": [{"doc_id": 2, "quote": "text"}]},
        {"doc_id": 1, "quotes": [{"doc_id": 1, "inbox_id": 1, "quote": "text"}]},
    ],
)
def test_invalid_save(invalid):
    with pytest.raises(ValidationError):
        save(**invalid)


@pytest.mark.parametrize(
    "invalid",
    [
        {"recipient": "another"},
        {"include_trial": "true"},
        {"view": "  "},
        {"eps": "2"},
        {"next_step": "private"},
        {"forecast": FORECAST},
        {"lot": "private"},
        {"task_id": "private"},
    ],
)
def test_cannot_select_a_third_party_or_add_private_fields(invalid):
    with pytest.raises(ValidationError):
        TypeAdapter(MemoryAction).validate_python(share().model_dump() | invalid)


def test_task_and_inbox_are_narrowed_to_the_owner_and_lot(memory):
    store = memory.store
    for owner, task, instrument in (
        (A, "one", SYMBOL),
        (A, "two", SYMBOL),
        (B, "theirs", SYMBOL),
        (A, "other", "NYSE:OTHER"),
        (A, "closed", SYMBOL),
    ):
        store.create_task(
            owner, task, {"kind": "manual", "instrument": instrument}, task
        )
    store.cancel(A, "closed", "cancel", 1)
    for key in ("theirs", "other", "closed", "unknown"):
        with pytest.raises(NotFound):
            memory.submit(A, save(task_id=key))

    portfolio = Portfolio(store)
    capture = Capture(
        action="capture",
        request_id="capture",
        expected_version=0,
        instruments=[SYMBOL],
        task_ids=["one"],
        title="私人核对",
        locator="本地",
        text="第一行\n  第二行  \n第三行",
    )
    portfolio.submit(A, capture)
    quotes = [{"inbox_id": 1, "quote": "\n  第二行  \n"}]
    for owner, key in ((A, None), (A, "two"), (B, "theirs")):
        with pytest.raises(Conflict):
            memory.submit(owner, save(task_id=key, quotes=quotes))
    with pytest.raises(Conflict):
        memory.submit(
            A, save(task_id="one", quotes=[{"inbox_id": 1, "quote": "第三行!"}])
        )
    command = save(task_id="one", quotes=quotes)
    memory.submit(A, command)
    portfolio.submit(
        A,
        capture.model_copy(
            update={
                "request_id": "correct",
                "expected_version": 1,
                "replaces_id": 1,
                "text": "更正后",
            }
        ),
    )
    assert memory.submit(A, command) == {"version": 1}
    with pytest.raises(Conflict):
        memory.submit(A, save(1, task_id="one", quotes=quotes))
    current = memory.read(A)["items"][0]
    assert current["task_id"] == "one"
    assert current["quotes"][0]["quote"] == quotes[0]["quote"]
    assert current["quotes"][0]["inbox_id"] == 1


def _release(brief, text, *, source="SEC EDGAR", day=1):
    doc = {
        "symbol": SYMBOL,
        "source": source,
        "event_id": "offline-release",
        "title": "离线公告",
        "url": f"https://www.sec.gov/Archives/edgar/data/1/example-{day}.htm",
        "raw_sha256": "a" * 64,
        "text": text,
        "locator": f"EX-99.1 · v{day}",
        "published_at": NOW.replace(day=day).isoformat(),
        "received_at": NOW.isoformat(),
    }
    brief.start(SYMBOL, NOW)
    page = {"events": [doc], "cursor": str(day), "has_more": False}
    assert brief.commit(SYMBOL, page, NOW) == 1


def test_quotes_stay_on_the_selected_sec_edition_after_correction(memory):
    with pytest.raises(NotFound):
        memory.submit(A, save(doc_id=1))
    brief = BriefStore(memory.store)
    _release(brief, "英文字母 ABC\n两行引文")
    _release(brief, "合成演练", source="fixture")
    with pytest.raises(NotFound):
        memory.submit(A, save(instrument="NYSE:OTHER", doc_id=1))
    with pytest.raises(NotFound):
        memory.submit(A, save(doc_id=2))
    with pytest.raises(Conflict):
        memory.submit(A, save(doc_id=1, quotes=[{"doc_id": 1, "quote": "abc"}]))
    memory.submit(A, save(doc_id=1, quotes=[{"doc_id": 1, "quote": "ABC\n两行"}]))
    _release(brief, "更正正文 DEF", day=3)
    with pytest.raises(Conflict):
        memory.submit(A, save(1, doc_id=3, quotes=[{"doc_id": 3, "quote": "ABC"}]))
    memory.submit(A, save(1, doc_id=3, quotes=[{"doc_id": 3, "quote": "DEF"}]))
    current = memory.read(A)["items"][0]
    original = current["history"][0]
    assert (current["doc_id"], current["edition"]) == (3, 2)
    assert (original["doc_id"], original["edition"]) == (1, 1)
    assert original["quotes"][0]["quote"] == "ABC\n两行"
