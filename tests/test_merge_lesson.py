"""Two invited members try a fixed lesson in disposable, offline workspaces."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import pytest
from test_g4d_isolation import API, session

from cagent_os.research import strategy_lesson
from cagent_os.research.g2_strategy_data import AMD, NVDA

LESSON = "/g2/lesson"
TRIAL = LESSON + "/trial"
DECISION = LESSON + "/decision"
FEEDBACK = LESSON + "/feedback"


def _daily(person):
    end = monotonic() + 10
    while monotonic() < end:
        report = person.read("/daily")
        if report["g2"]["strategy"]:
            return report
        sleep(0.02)
    pytest.fail("The member's first personal strategy did not finish")


def _private(report):
    return {
        "positions": report["g1"]["book"]["positions"],
        "watch": report["watchlist"],
        "agenda": report["g1"]["agenda"],
        "plans": report["g1"]["plan"],
        "triggers": report["g2"]["strategy_alerts"],
        "decisions": report["g4"]["items"],
        "streams": report["g4b"]["streams"],
    }


def _attempt(example):
    return {
        "example": example,
        "wait_days": 3,
        "expected_version": 0,
        "request_id": "trial",
    }


def _choose(person, example, *, action="keep", version=1):
    return {
        "example": example,
        "trial": 1,
        "action": action,
        "expected_version": version,
        "reason": person.marker + " · 审查本人的规则试验",
        "request_id": "choice",
    }


def _comment(person, example):
    return {
        "example": example,
        "trial": 1,
        "expected_version": 1,
        "note": person.marker + " · 期满后下一周五是否重新锁定？",
        "request_id": "feedback",
    }


def _verify_paths(trial):
    assert (trial["start"], trial["end"], trial["sessions"]) == (
        "2026-10-22",
        "2026-12-17",
        40,
    )
    old, new = trial["old"], trial["new"]
    assert (old["wait_days"], new["wait_days"]) == (10, 3)
    assert (old["score"]["trades"], new["score"]["trades"]) == (4, 2)
    assert trial["change_pp"] == pytest.approx(
        new["score"]["return_pct"] - old["score"]["return_pct"]
    )

    def hit(leg, symbol):
        return [
            item
            for item in leg["signals"]
            if item["instrument"] == symbol and item["state"] == "triggered"
        ]

    assert hit(old, AMD)[0]["date"] == "2026-10-29"
    assert not hit(new, AMD)
    (original,) = hit(old, NVDA)
    (relocked,) = hit(new, NVDA)
    assert original["date"] == relocked["date"] == "2026-11-02"
    assert (original["signal_date"], original["age"]) == ("2026-10-23", 6)
    assert (relocked["signal_date"], relocked["age"]) == ("2026-10-30", 1)
    assert original["candidate_id"] != relocked["candidate_id"]
    assert any(
        s["instrument"] == NVDA
        and s["signal_date"] == "2026-10-23"
        and s["state"] == "expired"
        for s in new["signals"]
    )


def test_identical_public_input_two_private_trial_histories_survive_restart(tmp_path):
    path = tmp_path / "lesson"
    # Same request IDs are valid for different owners, but never create two
    # trials for one owner, even with simultaneous clicks.
    with session(path) as pair:
        a, b = pair
        before = [_daily(p) for p in pair]
        for report in before:
            current = report["g2"]["strategy"]
            assert (
                current["edition"],
                current["sessions"],
                current["config"]["wait_days"],
            ) == (1, 40, 10)
            assert not report["g1"]["book"]["positions"]
        original = a.read(LESSON)
        assert original == b.read(LESSON)
        assert (
            original["synthetic"]
            and len(original["days"]) == 70
            and not original["trials"]
        )
        assert original["config"]["wait_days"] == 10 and not original["history"]
        assert (
            next(row for row in original["rows"] if row["instrument"] == NVDA)["human"]
            == "veto"
        )
        example = original["example"]
        attempt = _attempt(example)
        with ThreadPoolExecutor(2) as executor:
            acknowledgments = list(
                executor.map(lambda _: a.read(TRIAL, attempt), range(2))
            )
        assert acknowledgments == [{"number": 1}] * 2
        assert b.read(LESSON) == original
        b.read(DECISION, _choose(b, example), 404)
        b.read(TRIAL, attempt)
        histories = []
        for person, prior in zip(pair, before, strict=True):
            trial = person.read(LESSON)["trials"][0]
            _verify_paths(trial)
            vote = _choose(person, example)
            note = _comment(person, example)
            person.read(FEEDBACK, note, 409)
            assert (
                person.read(DECISION, vote)
                == person.read(DECISION, vote)
                == {"kept": True}
            )
            assert (
                person.read(FEEDBACK, note)
                == person.read(FEEDBACK, note)
                == {"revision": 2}
            )
            repeated = person.read(LESSON)
            assert repeated | {"trials": []} == original
            (private,) = repeated["trials"]
            assert private["action"] == "keep" and private["reason"] == vote["reason"]
            assert [r["note"] for r in private["feedback"]] == [note["note"]]
            current = _daily(person)
            assert current["g2"]["strategy"] == prior["g2"]["strategy"]
            assert _private(current) == _private(prior)
            histories.append(private)
    with session(path, first=False) as pair:
        for person, prior, history in zip(pair, before, histories, strict=True):
            assert person.read(TRIAL, attempt) == {"number": 1}
            assert person.read(LESSON)["trials"] == [history]
            assert _daily(person)["g2"]["strategy"] == prior["g2"]["strategy"]


def test_adoption_requires_explicit_current_edition_and_only_changes_wait(tmp_path):
    with session(tmp_path / "lesson") as (a, b):
        a.position(12)
        b.position(23)
        baseline = _daily(a)
        other = _daily(b)
        example = a.read(LESSON)["example"]
        a.read(TRIAL, _attempt(example))
        custom = baseline["g2"]["strategy"]["config"] | {
            "cost_bps": 25,
            "touch_pct": 1.8,
        }
        a.read(
            "/g2/run",
            {
                "source": "demo",
                "sessions": 53,
                "expected_version": 1,
                "request_id": "custom",
                "config": custom,
            },
        )
        current = _daily(a)["g2"]["strategy"]
        assert current["edition"] == 2 and current["sessions"] == 53
        stale = _choose(a, example, action="adopt")
        a.read(DECISION, stale, 409)
        request = stale | {"expected_version": 2}
        assert a.read(DECISION, request) == a.read(DECISION, request) == {"edition": 3}
        a.read(DECISION, request | {"request_id": "repeat", "expected_version": 3}, 409)
        adopted = _daily(a)
        new = adopted["g2"]["strategy"]
        assert (
            new["edition"] == 3
            and new["sessions"] == 53
            and new["source"] == current["source"]
        )
        assert new["config"] == custom | {"wait_days": 3}
        assert a.read("/g2/strategy/versions/2")["config"] == custom
        assert _private(adopted) == _private(baseline)
        assert _daily(b)["g2"]["strategy"] == other["g2"]["strategy"]
        assert _private(_daily(b)) == _private(other)
        assert b.read(LESSON)["trials"] == []
        report = a.read(LESSON)
        assert report["config"]["wait_days"] == 10 and report["example"] == example
        assert report["trials"][0]["result"] == 3


def test_bad_or_changed_inputs_do_not_consume_receipts_or_mutate_example(tmp_path):
    with session(tmp_path / "lesson") as (a, b):
        current = _daily(a)
        assert a.client.get(API + LESSON).status_code == 401
        a.read(LESSON + "?owner=" + b.owner, status=422)
        fixed = a.read(LESSON)
        example = fixed["example"]
        invalid = a.read(LESSON + "/missing")
        assert invalid["example"] == example and invalid["missing"]
        assert invalid["comparison"]["groups"][3]["return_pct"] is None
        assert a.read(LESSON) == fixed
        command = _attempt(example)
        for edit in (
            {"owner": b.owner},
            {"cost_bps": 0},
            {"source": "sample"},
            {"wait_days": False},
        ):
            a.read(TRIAL, command | edit, 422)
        for edit in ({"example": "stale"}, {"wait_days": 10}, {"expected_version": 1}):
            a.read(TRIAL, command | edit, 409)
        assert a.read(LESSON) == fixed
        assert a.read(TRIAL, command) == {"number": 1}
        a.read(TRIAL, command | {"wait_days": 5}, 409)
        a.read(DECISION, _choose(a, "stale"), 409)
        a.read(DECISION, _choose(a, example))
        note = _comment(a, example)
        a.read(FEEDBACK, note | {"expected_version": 0}, 409)
        a.read(FEEDBACK, note)
        a.read(FEEDBACK, note | {"request_id": "older"}, 409)
        assert len(a.read(LESSON)["trials"][0]["feedback"]) == 1
        assert _private(_daily(a)) == _private(current)
        assert b.read(LESSON) == fixed


def test_interrupted_adoption_rolls_back_strategy_and_lesson_as_one(
    tmp_path, monkeypatch
):
    with session(tmp_path / "lesson") as (a, _):
        current = _daily(a)
        example = a.read(LESSON)["example"]
        a.read(TRIAL, _attempt(example))
        previous = a.read(LESSON)
        original = strategy_lesson.commit_adoption

        def fault(*args):
            original(*args)
            raise sqlite3.OperationalError("disposable-lesson-error")

        request = _choose(a, example, action="adopt")
        with monkeypatch.context() as patch:
            patch.setattr(strategy_lesson, "commit_adoption", fault)
            assert "disposable-lesson-error" not in str(a.read(DECISION, request, 503))
        assert _daily(a)["g2"]["strategy"] == current["g2"]["strategy"]
        assert a.read(LESSON) == previous
        a.read("/g2/strategy/versions/2", status=404)
        assert a.read(DECISION, request) == {"edition": 2}
