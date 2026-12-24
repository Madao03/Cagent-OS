"""Version compatibility tests against the real, isolated two-member service."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest
from test_g4d_isolation import API, session
from test_merge_lesson import (
    DECISION,
    FEEDBACK,
    LESSON,
    TRIAL,
    _attempt,
    _choose,
    _comment,
    _daily,
)

from cagent_os.research import g2_strategy, strategy_lesson

HISTORY = LESSON + "/history"


def test_independent_rule_components_and_replay_identity(monkeypatch):
    cfg = g2_strategy.P2bConfig()
    fee = g2_strategy.P2bConfig(cost_bps=15)
    assert cfg.version == "P2b-1-5d950dc1bc39"
    assert cfg.algorithm_version == fee.algorithm_version
    assert cfg.parameter_version != fee.parameter_version
    assert cfg.version != fee.version
    assert "algorithm_version" not in cfg.model_dump()
    now = datetime(2026, 12, 18, 5, tzinfo=UTC)
    before = g2_strategy.run_strategy(cfg, now=now)
    monkeypatch.setattr(g2_strategy, "P2B_ALGORITHM_VERSION", "P2b-2")
    after = g2_strategy.run_strategy(cfg, now=now)
    assert before["algorithm_version"] != after["algorithm_version"]
    assert before["parameter_version"] == after["parameter_version"]
    assert before["version"] != after["version"]
    assert before["days"] == after["days"]


def _record(reader, example):
    reader.read(TRIAL, _attempt(example))
    reader.read(DECISION, _choose(reader, example))
    reader.read(FEEDBACK, _comment(reader, example))
    return reader.read(LESSON)["trials"][0]


def _strip_rc1(path):
    """Recreate the RC1 persisted JSON, with no explicit versions or costs."""
    with sqlite3.connect(path / "desk" / "research.db") as db:
        rows = db.execute(
            "SELECT owner,example,number,comparison FROM p2b_lessons"
        ).fetchall()
        for owner, example, number, raw in rows:
            data = json.loads(raw)
            for leg in ("old", "new"):
                for field in ("algorithm_version", "parameter_version", "cost_bps"):
                    data[leg].pop(field)
            db.execute(
                "UPDATE p2b_lessons SET comparison=? WHERE owner=? AND example=? AND number=?",
                (json.dumps(data), owner, example, number),
            )
    db.close()


def test_rc1_upgrade_then_new_fee_private_archive_read_only(tmp_path, monkeypatch):
    root = tmp_path / "fee"
    with session(root) as (a, b):
        original = a.read(LESSON)
        old_id = original["example"]
        assert (
            old_id == "5f431e6fb7a9e6c468b6c23145c10934e1747cd4a00d1889adac19701ace9531"
        )
        assert original["archived_examples"] == 0
        old = [_record(person, old_id) for person in (a, b)]
        assert a.read(HISTORY) == b.read(HISTORY) == {"examples": []}
    _strip_rc1(root)
    with session(root, first=False) as (a, b):
        for reader, expected in zip((a, b), old, strict=True):
            assert reader.read(LESSON)["trials"] == [expected]
    monkeypatch.setattr(
        strategy_lesson, "P2bConfig", lambda: g2_strategy.P2bConfig(cost_bps=15)
    )
    with session(root, first=False) as (a, b):
        current = a.read(LESSON)
        assert current["config"]["cost_bps"] == 15
        assert current["algorithm_version"] == original["algorithm_version"]
        assert current["parameter_version"] != original["parameter_version"]
        assert current["example"] != old_id
        assert current["archived_examples"] == 1 and current["trials"] == []
        assert a.client.get(API + HISTORY).status_code == 401
        a.read(HISTORY + "?owner=" + b.owner, status=422)
        for reader, expected in zip((a, b), old, strict=True):
            (entry,) = reader.own(HISTORY)["examples"]
            assert entry["example"] == old_id and entry["read_only"] is True
            assert entry["trials"] == [expected]
            assert entry["cost_bps"] == 10 and entry["version"] == original["version"]
            assert entry["algorithm_version"] == original["algorithm_version"]
            assert entry["parameter_version"] == original["parameter_version"]
            before = _daily(reader)["g2"]["strategy"]
            for route, payload in (
                (TRIAL, _attempt(old_id) | {"expected_version": 1}),
                (DECISION, _choose(reader, old_id, action="adopt")),
                (FEEDBACK, _comment(reader, old_id) | {"expected_version": 2}),
            ):
                reader.read(route, payload | {"request_id": "old-write"}, 409)
            assert reader.own(HISTORY)["examples"] == [entry]
            assert _daily(reader)["g2"]["strategy"] == before
        a.read(TRIAL, _attempt(current["example"]) | {"request_id": "new-trial"})
        assert a.read(LESSON)["trials"][0]["old"]["cost_bps"] == 15
        assert not b.read(LESSON)["trials"]
    with session(root, first=False) as (a, b):
        assert a.own(HISTORY)["examples"][0]["trials"] == [old[0]]
        assert b.own(HISTORY)["examples"][0]["trials"] == [old[1]]
        assert a.read(LESSON)["trials"][0]["number"] == 1


def test_algorithm_upgrade_same_parameters_new_edition_and_private_archive(
    tmp_path, monkeypatch
):
    root = tmp_path / "algorithm"
    with session(root) as (a, b):
        latest = _daily(a)["g2"]["strategy"]
        original = a.read(LESSON)
        record = _record(a, original["example"])
        monkeypatch.setattr(g2_strategy, "P2B_ALGORITHM_VERSION", "P2b-2")
        changed = a.read(LESSON)
        assert changed["example"] != original["example"] and changed["trials"] == []
        assert changed["parameter_version"] == original["parameter_version"]
        assert changed["algorithm_version"] == "P2b-2"
        assert a.own(HISTORY)["examples"][0]["trials"] == [record]
        assert b.read(HISTORY)["examples"] == []
        assert b.read(LESSON)["archived_examples"] == 0
        request = {
            "request_id": "new-algorithm",
            "expected_version": latest["edition"],
            "source": latest["source"],
            "config": latest["config"],
            "sessions": latest["sessions"],
        }
        a.read(
            "/g2/run",
            request | {"config": {**request["config"], "algorithm_version": "P2b-3"}},
            422,
        )
        receipt = a.read("/g2/run", request)
        assert receipt["edition"] == latest["edition"] + 1
        new = _daily(a)["g2"]["strategy"]
        assert new["version"] != latest["version"]
        assert new["algorithm_version"] == "P2b-2"
        assert new["parameter_version"] == latest["parameter_version"]
        old = a.read(f"/g2/strategy/versions/{latest['edition']}")
        assert old["algorithm_version"] == latest["algorithm_version"] == "P2b-1"
        assert old["version"] == latest["version"]
        assert new["config"] == old["config"]


@pytest.mark.parametrize("value", ["undocumented-build", "P2b-2-unknown"])
def test_unknown_legacy_rule_is_never_labelled_with_current_versions(value):
    assert g2_strategy.version_fields(value) == {
        "algorithm_version": None,
        "parameter_version": None,
    }
