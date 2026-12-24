"""Exercise the combined workbench over in-process HTTP and disposable offline stores."""

from hashlib import sha256

import pytest
from test_g1_routes import API, NOW, daily, goal, post
from test_g3_financial import _document
from test_g3_memory import _release

from cagent_os.research.active_brief import PILOT_TASK

MEMORY = API + "/g3/memory"
READING = API + "/g3/reading"
INBOX = API + "/portfolio"
MU = "NASDAQ:MU"
SAVE = {
    "action": "save",
    "request_id": "view",
    "expected_version": 0,
    "instrument": MU,
    "report_id": "mu-fy27-q1-v1",
    "hypothesis": "个人初判",
    "disproof": "私人反证",
    "next_step": "私人待查",
    "due": "2027-02-21",
}
SHARE = {
    "action": "share",
    "request_id": "share",
    "expected_version": 1,
    "view_version": 1,
    "view": "对照摘要甲",
}
LATER = {
    "action": "later",
    "request_id": "later",
    "expected_version": 0,
    "kind": "inbox",
    "source_id": 1,
}
CAPTURE = {
    "action": "capture",
    "request_id": "capture",
    "expected_version": 0,
    "instruments": [MU],
    "title": "收件箱原件",
    "locator": "私人出处",
    "text": "私人引文第一版",
}


def test_g3_requires_principal_and_rejects_inconsistent_report_identity(tmp_path):
    with goal(tmp_path / "lab") as (client, a, b):
        for route, body in ((MEMORY, SAVE), (READING, LATER)):
            post(client, {}, route, body, 401)
            post(client, {"X-Principal-Id": "demo-a"}, route, body, 401)
            post(client, a, route, body | {"owner": "demo-b"}, 422)
            post(client, a, route + "?owner=demo-b", body, 422)
        for changes in (
            {"instrument": "NASDAQ:NVDA"},
            {"report_id": "mu-fy27-q1-v999"},
            {"report_id": SAVE["report_id"] + "-adjusted-adjusted"},
            {"report_id": "unfiled"},
            {"doc_id": 9999},
            {"instrument": "CASH:USD", "report_id": "unfiled"},
        ):
            post(client, a, MEMORY, SAVE | changes, 409)
        _release(client.app.state.brief, "同一公司但与所选财报无关的公告")
        post(client, a, MEMORY, SAVE | {"doc_id": 1}, 409)
        post(client, b, MEMORY, SAVE | {"task_id": "missing"}, 404)
        for actor in (a, b):
            study = daily(client, actor)["g3"]
            assert study["memory"] == {"version": 0, "items": [], "shared": []}
            assert study["reading"] == {"version": 0, "items": []}
            assert MU in study["coverage"] and MU in study["reports"]
            assert SAVE["report_id"] in {r["version"] for r in study["reports"][MU]}


@pytest.mark.parametrize(
    "other_key",
    [
        "mu-fy27-q1-v1",  # Same period, different accounting basis.
        "mu-fy26-q4-v1-adjusted",  # Same basis, different period.
    ],
)
def test_adjusted_view_requires_exact_period_and_basis_on_both_sides(
    tmp_path, other_key
):
    adjusted = SAVE["report_id"] + "-adjusted"
    with goal(tmp_path / "lab") as (client, a, b):
        before = daily(client, b)["snapshot"]
        post(client, a, MEMORY, SAVE | {"report_id": adjusted})
        post(client, a, MEMORY, SHARE)
        assert daily(client, b)["snapshot"] == before
        post(client, b, MEMORY, SAVE | {"report_id": other_key})
        post(client, b, MEMORY, SHARE | {"view": "不同口径或财季"})
        for actor in (a, b):
            assert not daily(client, actor)["g3"]["memory"]["shared"]

        post(
            client,
            b,
            MEMORY,
            SAVE
            | {
                "report_id": adjusted,
                "request_id": "second",
                "expected_version": 2,
                "hypothesis": "独立调整后判断",
            },
        )
        assert not daily(client, b)["g3"]["memory"]["shared"]
        post(
            client,
            b,
            MEMORY,
            SHARE
            | {
                "request_id": "same-basis",
                "expected_version": 3,
                "view_version": 3,
                "view": "同期同口径",
            },
        )
        own = daily(client, b)["g3"]["memory"]
        assert [v["report_id"] for v in own["items"]] == [adjusted, other_key]
        assert all(not v["history"] for v in own["items"])
        assert [s["view"] for s in own["shared"]] == [SHARE["view"]]
        peer = daily(client, a)
        assert "不同口径或财季" not in str(peer)
        assert "独立调整后判断" not in str(peer)
        (visible,) = peer["g3"]["memory"]["shared"]
        assert (visible["report_id"], visible["view"]) == (adjusted, "同期同口径")


def test_only_owned_context_can_anchor_an_unfiled_view(tmp_path):
    with goal(tmp_path / "lab") as (client, a, b):
        symbol = "NYSE:EXAMPLE"
        entry = SAVE | {"instrument": symbol, "report_id": "unfiled"}
        post(client, a, MEMORY, entry, 404)
        task = {
            "action": "create",
            "request_id": "new-task",
            "task_id": "note",
            "spec": {
                "kind": "manual",
                "instrument": symbol,
                "question": "待核？",
                "judgment": "待核",
            },
        }
        post(client, a, API + "/commands", task)
        post(client, b, MEMORY, entry, 404)
        post(client, a, MEMORY, SAVE | {"task_id": "note"}, 404)
        post(client, a, MEMORY, entry | {"task_id": "note"})
        (saved,) = daily(client, a)["g3"]["memory"]["items"]
        assert (saved["task_id"], saved["report_id"]) == ("note", "unfiled")
        assert not daily(client, b)["g3"]["memory"]["items"]


def test_forecast_requires_a_financial_period_and_matching_eps(tmp_path):
    with goal(tmp_path / "lab", seed=True) as (client, a, b):
        forecast = {"revenue": "17000", "margin": "25", "shares": "1000"}
        entry = SAVE | {"forecast": forecast, "eps": "4.250000", "pe": "12"}
        post(client, a, MEMORY, entry | {"eps": "4.250001"}, 422)
        post(
            client,
            a,
            MEMORY,
            entry | {"instrument": "NASDAQ:AMD", "report_id": "unfiled"},
            409,
        )
        post(client, a, MEMORY, entry)
        post(client, a, MEMORY, SHARE | {"include_trial": True})
        post(client, b, MEMORY, SAVE)
        post(client, b, MEMORY, SHARE)
        assert daily(client, a)["g3"]["memory"]["items"][0]["forecast"] == forecast
        (shared,) = daily(client, b)["g3"]["memory"]["shared"]
        assert (shared["eps"], shared["pe"]) == ("4.250000", "12")
        assert not {"forecast", "revenue", "margin", "shares"}.intersection(shared)


def test_valid_edition_is_pinned_and_a_later_correction_blocks_new_citations(tmp_path):
    with goal(tmp_path / "lab") as (client, a, b):
        brief = client.app.state.brief
        original = _document(MU)
        original.pop("id")
        original.pop("edition")
        original.update(
            received_at=NOW.isoformat(), locator="EX-99.1", title="季度业绩"
        )
        brief.start(MU, NOW)
        page = {"cursor": "first", "events": [original], "has_more": False}
        assert brief.commit(MU, page, NOW) == 1
        report = daily(client, a)["g3"]["reports"][MU][0]
        assert (report["version"], report["origin"], report["doc_id"]) == (
            SAVE["report_id"],
            "sec",
            1,
        )
        view = SAVE | {"doc_id": 1, "quotes": [{"doc_id": 1, "quote": "63,613"}]}
        post(client, a, MEMORY, view | {"report_id": "mu-fy26-q4-v1"}, 409)
        assert post(client, a, MEMORY, view) == {"version": 1}

        text = original["text"].replace("63,613", "63,614")
        corrected = original | {
            "text": text,
            "raw_sha256": sha256(text.encode()).hexdigest(),
            "published_at": "2026-12-17T22:00:00Z",
        }
        brief.start(MU, NOW)
        assert (
            brief.commit(MU, page | {"events": [corrected], "cursor": "second"}, NOW)
            == 1
        )
        study = daily(client, a)["g3"]
        assert study["reports"][MU][0]["doc_id"] is None and study["coverage"][MU]
        (pinned,) = study["memory"]["items"]
        assert pinned["doc_id"] == pinned["edition"] == 1
        assert pinned["quotes"][0]["quote"] == "63,613"
        assert post(client, a, MEMORY, view) == {"version": 1}
        post(client, b, MEMORY, view, 409)
        post(client, b, MEMORY, SAVE | {"doc_id": 2}, 409)
        post(
            client,
            a,
            MEMORY,
            view | {"request_id": "again", "expected_version": 1},
            409,
        )


def test_reading_and_citations_stay_on_the_original_after_both_corrections(tmp_path):
    root = tmp_path / "lab"
    with goal(root) as (client, a, b):
        post(client, a, INBOX, CAPTURE)
        post(client, b, READING, LATER, 404)
        assert post(client, a, READING, LATER) == {"version": 1}
        post(client, a, READING, LATER | {"action": "read"}, 409)
        quoted = SAVE | {"quotes": [{"inbox_id": 1, "quote": CAPTURE["text"]}]}
        post(client, b, MEMORY, quoted, 409)
        post(client, a, MEMORY, quoted)
        post(
            client,
            a,
            INBOX,
            CAPTURE
            | {
                "request_id": "correct",
                "expected_version": 1,
                "text": "新版本",
                "replaces_id": 1,
            },
        )
        post(
            client,
            a,
            MEMORY,
            quoted | {"request_id": "stale", "expected_version": 1},
            409,
        )
        _release(client.app.state.brief, "原始版本")
        sec = LATER | {"kind": "sec", "request_id": "sec", "expected_version": 1}
        post(client, a, READING, sec)
        _release(client.app.state.brief, "更正版本", day=2)
        _release(client.app.state.brief, "离线合成", source="fixture")
        post(client, b, READING, LATER | {"kind": "sec", "source_id": 3}, 404)
        post(client, a, READING, sec | {"request_id": "stale", "action": "read"}, 409)
        post(
            client,
            a,
            READING,
            sec | {"request_id": "now", "action": "read", "expected_version": 2},
        )
        state = daily(client, a)["g3"]
        marks = state["reading"]["items"]
        assert [(m["kind"], m["source_id"], m["action"]) for m in marks] == [
            ("sec", 1, "read"),
            ("inbox", 1, "later"),
        ]
        assert state["memory"]["items"][0]["quotes"][0]["quote"] == CAPTURE["text"]
        assert not daily(client, b)["g3"]["reading"]["items"]
    with goal(root) as (client, a, b):
        assert post(client, a, READING, LATER) == {"version": 1}
        assert post(client, a, MEMORY, quoted) == {"version": 1}
        assert daily(client, a)["g3"] == state
        remove = LATER | {
            "action": "remove",
            "expected_version": 3,
            "request_id": "remove",
        }
        post(client, a, READING, remove)
        assert daily(client, a)["g3"]["reading"]["items"] == marks[:1]
        assert CAPTURE["text"] not in str(daily(client, b))


def test_reciprocal_publication_and_revoke_do_not_change_plans_or_holdings(tmp_path):
    root = tmp_path / "lab"
    with goal(root, seed=True) as (client, a, b):
        initial = daily(client, a)
        assert initial["g1"]["plan"]["plans"] and initial["portfolio"]["positions"]
        entry = SAVE | {
            "hypothesis": "甲的保密假设",
            "disproof": "甲的反证",
            "task_id": PILOT_TASK,
            "eps": "3",
            "pe": "12",
            "divergence": "valuation",
            "divergence_note": "甲的私人参数",
        }
        post(client, a, MEMORY, entry)
        post(client, a, MEMORY, SHARE | {"recipient": "another"}, 422)
        post(client, a, MEMORY, SHARE)
        assert SHARE["view"] not in str(daily(client, b))
        post(client, b, MEMORY, SAVE | {"eps": "2.5", "pe": "16"})
        assert not daily(client, b)["g3"]["memory"]["shared"]
        post(client, b, MEMORY, SHARE | {"view": "对照摘要乙", "include_trial": True})
        board_a, board_b = daily(client, a), daily(client, b)
        for field in ("hypothesis", "disproof", "divergence_note"):
            assert entry[field] not in str(board_b)
        (summary,) = board_b["g3"]["memory"]["shared"]
        assert (
            summary["view"] == SHARE["view"] and summary["eps"] is summary["pe"] is None
        )
        (other,) = board_a["g3"]["memory"]["shared"]
        assert (other["view"], other["eps"], other["pe"]) == ("对照摘要乙", "2.5", "16")
        for key in ("plan", "book", "agenda"):
            assert board_a["g1"][key] == initial["g1"][key]
        assert board_a["portfolio"] == initial["portfolio"]
        independent = client.get(
            API + "/desk?independent=true", headers=a
        ).raise_for_status()
        assert "g3" not in independent.json() and SHARE["view"] not in independent.text
    with goal(root, seed=True) as (client, a, b):
        assert daily(client, a)["g3"] == board_a["g3"]
        assert daily(client, b)["g3"] == board_b["g3"]
        revoke = {
            "action": "revoke",
            "request_id": "stop",
            "expected_version": 2,
            "view_version": 1,
        }
        post(client, a, MEMORY, revoke)
        assert post(client, a, MEMORY, SHARE) == {"version": 2}
        assert SHARE["view"] not in str(daily(client, b))
        assert not daily(client, a)["g3"]["memory"]["shared"]
