"""Both public G2 projections must wait for this owner's exact initial decision."""

from test_g1_routes import API, daily, post
from test_g4_acceptance import DECIDE, MEMORY, MU, workbench

G2 = API + "/g2"


def archive(client, actor, version):
    result = client.get(f"{G2}/strategy/versions/{version}", headers=actor)
    result.raise_for_status()
    assert "no-store" in result.headers["cache-control"]
    return result.json()


def check_review(client, actor, visible=False):
    current = daily(client, actor)["g2"]["strategy"]
    frozen = archive(client, actor, current["edition"])
    assert current["reviews"] == frozen["reviews"]
    assert MU in current["reviews"]
    for instrument, review in current["reviews"].items():
        if instrument == MU and visible:
            assert review["synthetic"] and review["model"] and review["grade"]
            assert review["cutoff"] == current["latest"]["close_time"]
            assert any(c["evidence"] for c in review["checks"])
        else:
            assert review == {"locked": True, "checks": []}
    return current


def test_initial_only_opens_one_person_symbol_and_edition_even_for_same_signal(
    tmp_path,
):
    with workbench(tmp_path / "versions", exercise=False) as (client, a, b):
        first = check_review(client, a)
        assert len(first["reviews"]) > 1
        version = first["edition"]
        assert check_review(client, b)["edition"] == version
        path = f"{G2}/strategy/versions/{version}"
        assert client.get(path).status_code == 401
        assert client.get(path + "?owner=demo-a", headers=b).status_code == 422
        initial = {
            "kind": "strategy",
            "edition": version,
            "instrument": MU,
            "action": "initial",
            "expected_version": 0,
            "request_id": "first",
            "note": "仅甲的个人初判",
        }
        receipt = post(client, a, G2 + "/act", initial)
        reviewed = check_review(client, a, visible=True)
        assert "仅甲的个人初判" not in str(check_review(client, b))

        # Vary only the replay window. A locked candidate can share a G2 action
        # trail across editions, but tomorrow's evidence still needs its own gate.
        run = {
            "request_id": "shorter",
            "expected_version": version,
            "config": first["config"],
            "source": "demo",
            "sessions": 22,
        }
        second = post(client, a, G2 + "/run", run)["edition"]
        latest = check_review(client, a)
        assert latest["edition"] == second == version + 1
        assert latest["version"] == first["version"]
        signal = next(r for r in latest["latest"]["signals"] if r["instrument"] == MU)
        assert signal["responses"][0]["edition"] == version
        assert archive(client, a, version)["reviews"] == reviewed["reviews"]
        assert post(client, a, G2 + "/act", initial) == receipt
        post(client, a, G2 + "/act", initial | {"request_id": "stale"}, 409)
        check_review(client, a)
        post(
            client,
            a,
            G2 + "/act",
            initial
            | {
                "request_id": "second",
                "edition": second,
                "expected_version": 1,
            },
        )
        check_review(client, a, visible=True)
        assert archive(client, b, version)["reviews"] == first["reviews"]
        # An independently created study entry cannot reveal this person's
        # screening notes, nor can it block a subsequent real initial view.
        research = initial | {
            "action": "research",
            "question": "乙独立核对交付日",
            "note": "待补证",
            "request_id": "research",
        }
        post(client, b, G2 + "/act", research)
        check_review(client, b)
        post(
            client,
            b,
            G2 + "/act",
            initial | {"expected_version": 1, "note": "乙的初判"},
        )
        check_review(client, b, visible=True)


def test_only_committed_g4_initial_reveals_review_and_demo_research_stays_out_of_brief(
    tmp_path,
):
    with workbench(tmp_path / "indirect", exercise=False) as (client, a, b):
        board = daily(client, a)
        run = check_review(client, a)
        book = board["g1"]["book"]
        lot = next(p for p in book["positions"] if p["instrument"] == MU)
        terms = {"thesis": "合成回踩独有假设"}
        start = {
            "action": "start",
            "request_id": "signal",
            "expected_version": 0,
            "book_version": book["version"],
            "instrument": MU,
            "origin": {"kind": "strategy", "version": run["edition"]},
            "intent": "wait",
            "words": "独立初判",
            "terms": terms,
        }
        post(client, a, DECIDE, start | {"lot_id": lot["lot_id"]}, 409)
        check_review(client, a)
        receipt = post(client, a, DECIDE, start)
        assert post(client, a, DECIDE, start) == receipt
        visible = check_review(client, a, visible=True)
        check_review(client, b)
        (draft,) = daily(client, a)["g4"]["items"]
        assert draft["initial"]["review"]["checks"] == visible["reviews"][MU]["checks"]
        assert draft["active"] is None
        pid = receipt["plan"]
        post(
            client,
            a,
            DECIDE,
            {
                "action": "confirm",
                "request_id": "confirm",
                "plan": pid,
                "expected_version": 1,
                "book_version": book["version"],
                "choice": "wait",
                "terms": terms,
            },
        )
        question = "合成回踩产生的补证问题"
        task = post(
            client,
            a,
            DECIDE,
            {
                "action": "ask",
                "request_id": "ask",
                "plan": pid,
                "expected_version": 2,
                "question": question,
            },
        )["task_id"]
        private = "仅属于合成练习的研究判断"
        post(
            client,
            a,
            MEMORY,
            {
                "action": "save",
                "request_id": "link",
                "instrument": MU,
                "expected_version": board["g3"]["memory"]["version"],
                "task_id": task,
                "report_id": board["g3"]["reports"][MU][0]["version"],
                "hypothesis": private,
                "disproof": "练习反证",
                "next_step": "练习下一步",
                "due": "2027-03-31",
            },
        )
        version = post(client, a, G2 + "/check", {})["edition"]
        updated = daily(client, a)
        assert private in str(updated["g3"]["memory"]) and question in str(
            updated["items"]
        )
        assert private not in str(daily(client, b))
        assert updated["g1"]["book"]["positions"] == book["positions"]
        assert updated["watchlist"] == board["watchlist"]
        brief = client.get(f"{G2}/brief/versions/{version}", headers=a).json()
        for report in (brief, updated["g2"]["brief"]):
            row = next(r for r in report["rows"] if r["instrument"] == MU)
            assert row["held"] and row["memory"]
            assert all(v.get("task_id") != task for v in row["memory"])
            for marker in (private, question, terms["thesis"]):
                assert marker not in str(report)
