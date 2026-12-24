"""Read-only notebook routes against synthetic, private lab workspaces."""

import pytest
from fastapi.testclient import TestClient

from cagent_os.research.desk_demo import create_demo_app

ROOT = "/api/v2/research"
BASE = ROOT + "/notebook/"
TASK = BASE + "mu-core"
DRAFT = {
    "title": "美光季度指引摘要",
    "locator": "模拟公告 · 第 2 页",
    "text": "本季度非 GAAP 毛利率指引为 56% 至 58%。\n主要风险是下游需求恢复慢于预期。",
}


def login(client, key, actor):
    session = client.post(ROOT + "/demo/session", json={"actor": actor, "key": key})
    session.raise_for_status()
    return {"Authorization": "Bearer " + session.json()["token"]}


@pytest.fixture
def lab(tmp_path):
    app, key = create_demo_app(tmp_path / "lab", lab=True)
    with TestClient(app) as client:
        yield client, login(client, key, "a"), login(client, key, "b")


def save(client, headers, version=0, **patch):
    body = DRAFT | {
        "action": "source", "request_id": "src-" + str(version), "expected_version": version,
        "grade": "B", "impact": "quiet", "reason": "人工备注不当作原文",
    } | patch
    response = client.post(TASK, headers=headers, json=body)
    response.raise_for_status()
    return response.json()["version"]


def ask(client, headers, question, task=TASK, **kwargs):
    response = client.post(task + "/lookup", headers=headers, json={"question": question, **kwargs})
    response.raise_for_status()
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def total_changes(client):
    with client.app.state.research_store._access() as db:
        return db.total_changes


def test_read_only_happy_path_and_no_synthetic_actual(lab):
    client, a, _ = lab
    writes = total_changes(client)
    proposal = client.post(TASK + "/triage", headers=a, json=DRAFT)
    assert "no-store" in proposal.headers["cache-control"]
    assert proposal.json()["grade"] == "A" and proposal.json()["impact"] == "review"
    assert "本人确认" in proposal.json()["reason"]
    assert ask(client, a, "guidance")["state"] == "gap"
    assert total_changes(client) == writes
    assert save(client, a) == 1
    writes = total_changes(client)
    for i, question in enumerate(("guidance", "risk"), 1):
        result = ask(client, a, question)
        assert result["state"] == "found"
        assert result["citations"] == [{
            "source_id": 1, "revision": 1, "title": DRAFT["title"], "locator": DRAFT["locator"],
            "line": i, "quote": DRAFT["text"].splitlines()[i - 1],
        }]
    actual = ask(client, a, "actual")
    assert actual["state"] == "gap" and not actual["citations"] and "实际毛利率" in actual["reason"]
    assert total_changes(client) == writes


def test_latest_per_locator_even_if_revision_retracts_only_matching_line(lab):
    client, a, _ = lab
    save(client, a)
    save(client, a, 1, text="原文已撤回，尚未提供更正表。")
    assert ask(client, a, "risk")["citations"] == []
    assert ask(client, a, "search", query="56%")["state"] == "gap"
    save(client, a, 2, text="非 GAAP 毛利率指引为 52% 至 54%。")
    save(client, a, 3, locator="另一份文件", text="Non-GAAP gross margin guidance: 64% to 65%.")
    response = ask(client, a, "guidance")
    assert "分歧" in response["reason"]
    assert [(c["source_id"], c["revision"]) for c in response["citations"]] == [(4, 1), (3, 3)]
    assert "56%" not in str(response)


def test_mixed_basis_and_forecasts_are_not_actual(lab):
    client, a, _ = lab
    text = (
        "GAAP 毛利率指引为 59%。\n"
        "预计实际毛利率为 57%。\n"
        "非 GAAP 毛利率指引 60%，实际毛利率 58%。\n"
        "实际毛利率尚未披露。\n"
        "本季实际毛利率为 51.5%。\n"
        "Reported gross margin was 52%."
    )
    save(client, a, text=text)
    assert ask(client, a, "guidance")["state"] == "gap"
    assert [c["line"] for c in ask(client, a, "actual")["citations"]] == [5, 6]


def test_no_cross_metric_percentage_or_basis_borrowing(lab):
    client, a, _ = lab
    text = (
        "非 GAAP 每股收益 1.24 元，GAAP 毛利率指引 55%。\n"
        "非 GAAP 毛利率指引待补，收入增幅 12%。\n"
        "实际营收增长 25%，毛利率稍后公布。\n"
        "Non-GAAP EPS growth was 12%. GAAP gross margin guidance was 50%.\n"
        "Non-GAAP gross margin guidance was 55%.\n"
        "毛利率（非 GAAP）指引为 57％。"
    )
    save(client, a, text=text)
    assert ask(client, a, "actual")["state"] == "gap"
    assert [c["line"] for c in ask(client, a, "guidance")["citations"]] == [5, 6]


def test_literal_body_search_preserves_lines_and_is_bounded(lab):
    client, a, _ = lab
    quote = "    <b>Mu [.*]</b>  "
    save(client, a, text="一行\r\n\r\n" + quote + "\n" + ("MU\n" * 10))
    result = ask(client, a, "search", query="[.*]")
    assert [(c["line"], c["quote"]) for c in result["citations"]] == [(3, quote)]
    matches = ask(client, a, "search", query="mu")
    assert len(matches["citations"]) == 8 and "8" in matches["reason"]
    for term in [DRAFT["title"], DRAFT["locator"], "人工备注", "(a+)+"]:
        assert ask(client, a, "search", query=term)["state"] == "gap"


def test_owner_and_task_boundary_for_both_routes(lab, tmp_path):
    client, a, b = lab
    save(client, a)
    save(client, b, text="乙的材料")
    for headers, task in [(b, TASK), (a, BASE + "mu-add"), (a, BASE + "btc-core")]:
        assert ask(client, headers, "guidance", task)["citations"] == []
    assert ask(client, a, "search", query="乙的材料")["citations"] == []
    assert ask(client, b, "search", query="乙的材料")["state"] == "found"
    regular, key = create_demo_app(tmp_path / "regular")
    with TestClient(regular) as other:
        token = login(other, key, "a")
        for suffix, payload in [("/lookup", {"question": "risk"}), ("/triage", DRAFT)]:
            path = TASK + suffix
            assert other.post(path, headers=token, json=payload).status_code == 404
            assert client.post(path, headers={"X-Principal-Id": "demo-a"}, json=payload).status_code == 401
            assert client.post(path, headers=a, json=payload | {"owner": "demo-b"}).status_code == 422
            assert client.post(path + "?owner=demo-b", headers=a, json=payload).status_code == 422
            assert client.post(BASE + "absent" + suffix, headers=a, json=payload).status_code == 404


def test_invalid_body_and_cross_question_parameters(lab):
    client, a, _ = lab
    for payload in [
        {"question": "buy"}, {"question": "search"}, {"question": "actual", "query": "风险"},
        {"question": "search", "query": "   "}, {"question": "search", "query": "a\nb"},
        {"question": "search", "query": "a" * 161}, {"question": "risk", "source_id": 1},
    ]:
        assert client.post(TASK + "/lookup", headers=a, json=payload).status_code == 422
    for patch in [{"text": " "}, {"title": "a" * 161}, {"text": "a" * 20001}, {"impact": "quiet"}]:
        assert client.post(TASK + "/triage", headers=a, json=DRAFT | patch).status_code == 422


def test_triage_is_task_specific_and_does_not_fetch_locators(lab):
    client, a, _ = lab
    writes = total_changes(client)
    for task, title, body, grade, impact in [
        ("btc-core", "美光季度指引摘要", DRAFT["text"], "B", "quiet"),
        ("mu-core", "美光财报", "GAAP 毛利率指引 58%", "B", "gap"),
        ("mu-core", "美光动态", "供货风险增加", "B", "review"),
        ("mu-core", "Music", "周末听歌", "C", "quiet"),
        ("btc-core", "比特币", "永续合约周收盘 105", "B", "gap"),
        ("btc-core", "BTC", "现货周收盘 101", "A", "review"),
    ]:
        payload = {"title": title, "text": body, "locator": "https://example.invalid/never-fetch"}
        response = client.post(BASE + task + "/triage", headers=a, json=payload)
        result = response.json()
        assert (result["grade"], result["impact"]) == (grade, impact)
        assert set(result) == {"grade", "impact", "reason"}
        assert "本人确认" in result["reason"]
    assert total_changes(client) == writes
