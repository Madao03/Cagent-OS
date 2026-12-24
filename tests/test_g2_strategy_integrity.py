"""Idempotent replay and historical algorithm identity in the dual workbench."""

from test_g4d_isolation import API, session
from test_merge_lesson import _daily

from cagent_os.research import g2_desk, g2_strategy, g4c_validation


def test_retrying_a_run_after_failure_preserves_pending_recovery(tmp_path, monkeypatch):
    with session(tmp_path / "retry") as (reader, _):
        latest = _daily(reader)["g2"]["strategy"]
        command = {
            "request_id": "original-run",
            "expected_version": latest["edition"],
            "source": latest["source"],
            "config": latest["config"],
            "sessions": latest["sessions"],
        }
        receipt = reader.read("/g2/run", command)
        calls = []

        def unavailable(*args, **kwargs):
            calls.append(True)
            raise RuntimeError("simulated source interruption")

        monkeypatch.setattr(g2_desk, "run_strategy", unavailable)
        reader.read(
            "/g2/run",
            command
            | {"request_id": "later-run", "expected_version": receipt["edition"]},
            status=409,
        )
        failed = reader.read("/daily")["g2"]["jobs"]["strategy"]
        assert failed["failures"] == 1 and failed["retry_at"]
        assert reader.read("/g2/run", command) == receipt
        assert len(calls) == 1
        assert reader.read("/daily")["g2"]["jobs"]["strategy"] == failed


def test_old_validation_must_not_score_an_edition_under_a_different_algorithm(
    tmp_path, monkeypatch
):
    with session(tmp_path / "old-validation") as (reader, _):
        latest = _daily(reader)["g2"]["strategy"]
        edition = latest["edition"]
        route = f"/g2/validation/{edition}"
        reader.read(
            "/g2/validation/trial",
            {"request_id": "trial", "expected_version": edition, "wait_days": 3},
        )
        old = reader.read(route)
        assert len(old["trials"]) == 1
        original = g4c_validation.compare
        calls = []

        def changed_scoring(*args, **kwargs):
            result = original(*args, **kwargs)
            calls.append(True)
            result["groups"][2]["return_pct"] = 321.0
            return result

        monkeypatch.setattr(g2_strategy, "P2B_ALGORITHM_VERSION", "P2b-2")
        monkeypatch.setattr(g4c_validation, "compare", changed_scoring)
        result = reader.client.get(API + route, headers=reader.headers)
        assert result.status_code == 200
        body = result.json()
        assert body["version"] == old["version"]
        assert body["trials"] == old["trials"]
        assert body["read_only"] and body["gap"] and body["comparison"] == {}
        reader.read(
            "/g2/validation/decision",
            {
                "request_id": "keep-old",
                "expected_version": edition,
                "trial": 1,
                "action": "keep",
                "reason": "保留旧结果",
            },
            status=409,
        )
        assert reader.read(route)["trials"] == old["trials"]
        assert not calls, (
            "A new comparison implementation was called on a historical edition"
        )
