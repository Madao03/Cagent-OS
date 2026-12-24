"""Manual transcriptions can support arithmetic but can never certify an original."""

from copy import deepcopy
from datetime import datetime

import pytest
from pydantic import ValidationError
from test_research_e2e import BTC, MU, client, get, login, run, send

from cagent_os.research.contracts import Candidate, evidence_schema, plan_schema
from cagent_os.research.store import ResearchStore
from cagent_os.research.verify import snapshot, verify


def _entered(source, **fields):
    return {
        "instrument": source["instrument"],
        "locator": source["locator"],
        "source_type": "manual",
        "source_id": "personal-entry",
        "revision": 1,
        "published_at": source["published_at"],
        "received_at": source["received_at"],
        "available_at": source["available_at"],
        **fields,
    }


GUIDANCE = _entered(MU["table"], kind="manual_guidance", low="56", high="58")
CLOSE = _entered(
    BTC["spot"],
    kind="manual_weekly",
    close="110",
    last="120",
    observed_at=BTC["spot"]["observed_at"],
)


def _manual(result, value):
    assert result["status"] == "gap"
    out = result["outcome"]
    assert out["verification_status"] == "needs_evidence" and out["route"] == "gap"
    assert out["code"] == "manual_unverified" and out["value"] == value
    assert out["manual_input"] and not out["source_checked"]
    assert "本人录入" in out["reason"] and "未对照原件" in out["reason"]
    assert not {"signal_id", "fact_id", "current"}.intersection(out)
    assert all("fact_id" not in field for field in out["inputs"])


@pytest.mark.parametrize(
    "plan,typed,value",
    [(MU["plan_b"], GUIDANCE, "57"), (BTC["plan"], CLOSE, "110")],
)
def test_both_manual_forms_keep_the_entered_fields_only_and_replay(
    tmp_path, plan, typed, value
):
    actor = login("a")
    root = tmp_path / "desk"
    with ResearchStore.create(root, "lab") as store, client(store) as h:
        task = send(h, actor, "create", "case", "create", spec=plan)
        result = run(h, actor, task, typed, "input")
        _manual(result, value)
        assert not get(h, actor, "/alerts")
        item = get(h, actor, "/desk/case")
        assert item["queue"] == "gap" and item["has_gap"]
        assert item["last_verified"] is None and item["latest_observation"] is None
        independent = get(h, actor, "/desk/case?independent=true")
        assert (
            independent["last_verified"] is None
            and independent["latest_observation"] is None
        )
        assert get(h, actor, "/tasks/case")["verification_status"] == "needs_evidence"

    with ResearchStore.open(root, "lab") as store, client(store) as h:
        replay = get(h, actor, "/tasks/case/replay")
        assert replay["reproduced"] and replay["recomputed"] == result["outcome"]
        assert replay["evidence"]["source_type"] == "manual"
        assert replay["evidence"]["kind"] == typed["kind"]
        assert not {"period", "statement", "venue", "basis_id", "closed"}.intersection(
            replay["evidence"]
        )
        get(h, login("b"), "/tasks/case/replay", 404)
        if typed["kind"] == "manual_guidance":
            assert "指引中点 57%" in replay["outcome"]["reason"]
            assert replay["outcome"]["formula"] == "(low + high) / 2"
        else:
            assert replay["evidence"]["last"] == "120"


@pytest.mark.parametrize(
    "locator", ["FY2019Q1 GAAP actuals / line 2", "模拟指引表 1 / v2"]
)
def test_legacy_manual_id_cannot_turn_plan_defaults_or_locator_text_into_a_disclosure(
    tmp_path, locator
):
    legacy = deepcopy(MU["table"])
    legacy.update(
        source_id="manual-mu",
        locator=locator,
        rows=[legacy["rows"][1] | {"row": locator}],
    )
    actor = login("a")
    with ResearchStore.create(tmp_path / "desk", "lab") as store, client(store) as h:
        task = send(h, actor, "create", "mu", "create", spec=MU["plan_b"])
        result = run(h, actor, task, legacy, "old")
        _manual(result, "59")
        assert get(h, actor, "/alerts") == []
        assert get(h, actor, "/tasks/mu/replay")["reproduced"]
        # A manual entry cannot consume or fence off an official revision number.
        official = run(h, actor, result, MU["table"], "official")
        assert official["outcome"]["verification_status"] == "verified"
        assert len(get(h, actor, "/alerts")) == 1
        assert get(h, actor, "/tasks/mu/replay?version=3")["outcome"]["manual_input"]


@pytest.mark.parametrize(
    "plan,original,update,value",
    [
        (MU["plan_b"], MU["table"], GUIDANCE | {"low": "61", "high": "65"}, "63"),
        (BTC["plan"], BTC["spot"], CLOSE, "110"),
        (
            BTC["plan"],
            BTC["spot"],
            dict(BTC["spot"], source_id="manual-btc", close="92", last="110"),
            "92",
        ),
    ],
)
def test_even_matching_ai_candidate_cannot_publish_a_transcription(
    tmp_path, plan, original, update, value
):
    actor = login("a")
    with ResearchStore.create(tmp_path / "desk", "lab") as store, client(store) as h:
        task = send(h, actor, "create", "case", "create", spec=plan)
        result = run(h, actor, task, original, "official")
        before = get(h, actor, "/desk/case")
        source = evidence_schema.validate_python(update)
        candidate = Candidate(
            execution_status="completed",
            value=value,
            evidence_id=snapshot(source)["evidence_id"],
        )
        manual = run(
            h, actor, result, update, "new", candidate=candidate.model_dump(mode="json")
        )
        _manual(manual, value)
        after = get(h, actor, "/desk/case")
        assert after["last_verified"] == before["last_verified"]
        assert after["latest_observation"] == before["latest_observation"]
        assert after["has_gap"] and after["active_alert"]
        (alert,) = get(h, actor, "/alerts")
        assert alert["version"] == result["version"]
        assert get(h, actor, "/tasks/case/replay")["reproduced"]


@pytest.mark.parametrize(
    "raw",
    [
        GUIDANCE | {"source_type": "issuer"},
        GUIDANCE | {"period": MU["table"]["period"]},
        CLOSE | {"source_type": "venue"},
        CLOSE | {"closed": True},
        CLOSE | {"last": None},
    ],
)
def test_transcriptions_cannot_claim_source_fields(raw):
    with pytest.raises(ValidationError):
        evidence_schema.validate_python(raw)


@pytest.mark.parametrize(
    "plan,raw,code",
    [
        (MU["plan_a"], GUIDANCE | {"low": "75"}, "invalid_range"),
        (BTC["plan"], CLOSE | {"close": "-1"}, "invalid_close"),
        (
            BTC["plan"],
            CLOSE | {"published_at": BTC["intraday"]["published_at"]},
            "no_close",
        ),
    ],
)
def test_invalid_manual_values_never_get_a_result(plan, raw, code):
    source = evidence_schema.validate_python(raw)
    outcome = verify(
        plan_schema.validate_python(plan),
        source,
        as_of=datetime.fromisoformat(raw["available_at"]),
    )
    assert outcome["route"] == "gap" and outcome["code"] == code
    assert "value" not in outcome and not outcome["source_checked"]


def test_old_saved_manual_result_is_not_a_verified_agent_context(tmp_path):
    """Replay keeps the historic receipt while the current rule flags the gap."""
    actor = login("a")
    with ResearchStore.create(tmp_path / "desk", "lab") as store, client(store) as h:
        task = send(h, actor, "create", "mu", "create", spec=MU["plan_b"])
        active = send(
            h, actor, "start", "mu", "start", expected_version=task["version"]
        )
        source = evidence_schema.validate_python(
            MU["table"] | {"source_id": "manual-mu"}
        )
        saved = snapshot(source)
        store.finish(
            "a",
            "mu",
            active["run_id"],
            "old-result",
            active["version"],
            saved,
            {
                "evidence_id": saved["evidence_id"],
                "as_of": source.available_at.isoformat(),
                "execution_status": "completed",
                "verification_status": "verified",
                "route": "review",
                "reason": "未经对照的历史结论",
                "value": "59",
            },
        )
        original = store.history("a", "mu")
        for view in (
            get(h, actor, "/tasks/mu"),
            get(h, actor, "/tasks")[0],
            get(h, actor, "/context?task_id=mu")["context"],
        ):
            assert view["status"] == view["route"] == "gap"
            assert view["verification_status"] == "needs_evidence"
            assert "未对照原件" in view["next_step"]
        assert not get(h, actor, "/alerts")
        replay = get(h, actor, "/tasks/mu/replay")
        assert replay["outcome"] == original[-1]["outcome"]
        assert not replay["reproduced"] and replay["recomputed"]["manual_input"]
        assert replay["recomputed"]["verification_status"] == "needs_evidence"
        assert store.history("a", "mu") == original
