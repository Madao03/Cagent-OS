"""04D private data boundaries with invited members, real HTTP handlers and no providers."""

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.research import g2_local_model
from cagent_os.research.dual import Members, create_dual_app

API = "/api/v2/research"
MU = "NASDAQ:MU"
TASK = "same-quarter"
PEOPLE = (("alice04d", "918273", "amberorchid"), ("bob04d", "623841", "bluejasper"))


@dataclass(frozen=True)
class Reader:
    client: TestClient
    headers: dict = field(repr=False)
    owner: str
    marker: str
    other: str

    def read(self, path, body=None, status=200):
        if body is None:
            response = self.client.get(API + path, headers=self.headers)
        else:
            response = self.client.post(API + path, headers=self.headers, json=body)
        assert response.status_code == status, (path, response.status_code)
        assert "no-store" in response.headers["cache-control"]
        assert self.other not in response.text.casefold(), path
        return response.json()

    def own(self, path, body=None):
        data = self.read(path, body)
        assert self.marker in str(data), path
        return data

    def search(self, query):
        return self.read("/g2/search", {"query": query, "instrument": MU})

    def lookup(self, word, task=TASK):
        return self.read(
            f"/notebook/{task}/lookup", {"question": "search", "query": word}
        )

    def task(self, key=TASK):
        return self.read(
            "/commands",
            {
                "action": "create",
                "task_id": key,
                "request_id": f"create-{key}-{self.marker}",
                "spec": {
                    "kind": "manual",
                    "instrument": MU,
                    "question": f"{self.marker} 下一季的交付如何？",
                    "judgment": f"{self.marker} 订单仍待交付。",
                    "lot": "同名批次",
                },
            },
        )

    def capture(self, *, revision=1, text=None):
        body = {
            "action": "capture",
            "request_id": f"inbox-{revision}",
            "expected_version": revision - 1,
            "title": f"标题 {self.marker}",
            "text": text or f"MU 研究记录\n第 {revision} 版订单风险 {self.marker}",
            "locator": "同一份问答 · 第三段",
            "task_ids": [TASK],
            "instruments": [MU],
        }
        if revision > 1:
            body["replaces_id"] = revision - 1
        return self.own("/portfolio", body)

    def position(self, qty, version=0):
        return self.read(
            "/portfolio",
            {
                "action": "position",
                "instrument": MU,
                "lot": "同名批次",
                "quantity": str(qty),
                "label": f"{self.marker} 的模拟仓",
                "currency": "USD",
                "as_of": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
                "expected_version": version,
                "request_id": "position",
            },
        )

    def check(self):
        edition = self.read("/g2/check", {})["edition"]
        return self.own(f"/g2/brief/versions/{edition}")


@contextmanager
def session(path, *, first=True):
    if first:
        with Members.initialize(path) as members:
            for name, pin, _ in PEOPLE:
                members.provision(name, pin)
    app = create_dual_app(path, interval=3600)
    with TestClient(app) as web:
        pair = []
        for i, (name, pin, marker) in enumerate(PEOPLE):
            reply = web.post("/api/v1/auth/login", json={"username": name, "pin": pin})
            assert reply.status_code == 200
            headers = {"Authorization": "Bearer " + reply.json()["token"]}
            me = web.get("/api/v1/auth/me", headers=headers)
            assert me.status_code == 200
            uid = me.json()["user"]["id"]
            assert uid not in ("demo-a", "demo-b")
            pair.append(Reader(web, headers, uid, marker, PEOPLE[1 - i][2]))
        assert pair[0].owner != pair[1].owner
        yield pair


@pytest.fixture
def readers(tmp_path):
    with session(tmp_path / "new") as pair:
        yield pair


def test_matching_ids_never_merge_private_documents_search_or_derived_results(tmp_path):
    root = tmp_path / "new"
    docs, editions = {}, {}
    with session(root) as readers:
        for r in readers:
            r.task()
            r.task("another-lot")
            inbox = r.capture()
            assert inbox["inbox"][0]["id"] == 1
            r.position(3, version=1)
            notebook = r.own(
                f"/notebook/{TASK}",
                {
                    "action": "source",
                    "request_id": "same-source",
                    "expected_version": 0,
                    "title": r.marker + " 交付",
                    "text": r.marker + " 存货上行",
                    "locator": "私有纪要",
                    "grade": "B",
                    "impact": "review",
                    "reason": r.marker + " 初判",
                },
            )
            assert notebook["sources"][0]["id"] == 1
            r.own(
                f"/notebook/{TASK}",
                {
                    "action": "card",
                    "request_id": "own-card",
                    "expected_version": 1,
                    "decision": "wait",
                    "thesis": r.marker + " 的假设",
                    "disproof": "库存变化",
                    "next_step": "查原表",
                    "due": (datetime.now(UTC).date() + timedelta(days=4)).isoformat(),
                    "source_ids": [1],
                    "inbox_ids": [1],
                },
            )
            (doc,) = r.search(r.marker)["hits"]
            docs[r.owner] = doc["id"]
            assert r.marker in doc["title"] and r.marker in doc["excerpt"]
            assert doc["origin_id"] == 1 and doc["task_ids"] == [TASK]
            assert len(r.lookup(r.marker)["citations"]) == 2
            assert r.lookup(r.marker, "another-lot")["citations"] == []
            report = r.check()
            editions[r.owner] = report["edition"]
            assert report["counts"]["evidence"] == 1
            assert report["counts"]["duplicates"] == 0
            (row,) = report["rows"]
            assert row["held"] and row["instrument"] == MU
            assert r.marker in str(row["memory"]) and r.marker in str(row["evidence"])
        assert len(set(docs.values())) == 2
        for r, peer in (readers, readers[::-1]):
            for route in (
                "/daily",
                "/desk",
                f"/desk/{TASK}",
                "/portfolio",
                "/tasks",
                f"/tasks/{TASK}",
                f"/tasks/{TASK}/events",
                f"/notebook/{TASK}",
                f"/context?task_id={TASK}",
            ):
                r.own(route)
            r.own("/g2/document/" + docs[r.owner])
            r.read("/g2/document/" + docs[peer.owner], status=404)
            r.own("/g2/brief/versions/" + str(editions[r.owner]))
            independent = r.read(f"/context?task_id={TASK}&independent=true")
            assert independent["state"] == "ready"
            assert r.marker not in str(independent)
            assert r.lookup(peer.marker)["citations"] == []
            result = r.search(peer.marker)
            assert result["hits"] == [] and not result["truncated"]
            assert r.read("/daily")["g2"]["brief"]["counts"]["evidence"] == 1
        a, b = readers
        a.read(
            "/g2/feed/read",
            {
                "request_id": "mark",
                "edition": editions[a.owner],
                "document_ids": [docs[a.owner]],
            },
        )
        assert a.read("/daily")["g2"]["feed"]["news"][0]["read"]
        assert not b.read("/daily")["g2"]["feed"]["news"][0]["read"]
    with session(root, first=False) as readers:
        for r, peer in (readers, readers[::-1]):
            assert r.own("/daily")["g2"]["feed"]["news"][0]["id"] == docs[r.owner]
            r.read("/g2/document/" + docs[peer.owner], status=404)
            r.own(f"/g2/brief/versions/{editions[r.owner]}")
            assert r.search(peer.marker)["hits"] == []


def test_private_revision_preserves_receipts_and_never_supersedes_another_owner(
    readers,
):
    a, b = readers
    shared = "MU 两名研究者都导入这句完全相同的订单记录。"
    for r in readers:
        r.task()
        r.capture(text=shared)
        r.read("/g2/check", {})
    first, second = [r.search("订单记录")["hits"][0] for r in readers]
    assert first["id"] != second["id"]
    assert first["fingerprint"] == second["fingerprint"]
    a.capture(revision=2, text="MU 更正版库存充足 " + a.marker)
    a.read("/g2/check", {})
    assert not a.read("/g2/document/" + first["id"])["is_latest"]
    assert b.read("/g2/document/" + second["id"])["is_latest"]
    assert a.search("订单记录")["hits"] == []
    assert len(b.search("订单记录")["hits"]) == 1
    assert a.lookup("订单记录")["state"] == "gap"
    assert b.lookup("订单记录")["state"] == "found"
    assert not b.search(a.marker)["hits"]
    b.read("/g2/document/" + first["id"], status=404)
    b.read(
        "/g3/reading",
        {
            "action": "later",
            "request_id": "read",
            "expected_version": 0,
            "kind": "inbox",
            "source_id": 2,
        },
        404,
    )


def test_private_judgment_citations_and_sharing_boundary(readers):
    for r in readers:
        r.task()
        r.capture()
        memory = {
            "action": "save",
            "request_id": "same-memory",
            "expected_version": 0,
            "instrument": MU,
            "report_id": "mu-fy27-q1-v1",
            "task_id": TASK,
            "hypothesis": r.marker + " 的个人判断",
            "disproof": "验收不及预期",
            "next_step": "核实收入确认",
            "due": "2029-03-01",
            "eps": "4.5",
            "pe": "12",
            "quotes": [{"inbox_id": 1, "quote": r.marker}],
        }
        assert r.read("/g3/memory", memory) == {"version": 1}
        r.read(
            "/g3/memory",
            {
                "action": "share",
                "request_id": "share",
                "expected_version": 1,
                "view_version": 1,
                "view": "只用于隔离验收",
                "include_trial": True,
            },
            409,
        )
    for r in readers:
        r.read(
            "/g3/memory",
            memory
            | {
                "request_id": "citation-two",
                "expected_version": 1,
                "hypothesis": "独立假设",
                "quotes": [{"inbox_id": 1, "quote": r.other}],
            },
            409,
        )
        actual = r.own("/daily")["g3"]["memory"]
        assert actual["version"] == 1 and actual["shared"] == []
        assert actual["items"][0]["quotes"][0]["quote"] == r.marker


def test_private_files_and_document_counts_are_scoped_before_ranking(readers, tmp_path):
    # Reader B alone has more documents than the 12-row search window.
    sizes = [1, 14]
    for r, count in zip(readers, sizes, strict=True):
        folder = tmp_path / "new" / "news" / r.owner
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(count):
            entry = {
                "kind": "report",
                "source": "团队外部研究",
                "locator": f"本机-{n}",
                "title": r.marker + " 财报",
                "text": f"第{n}份 {r.marker} 订单记录",
                "instruments": [MU],
            }
            (folder / f"memo-{n}.json").write_text(json.dumps(entry), encoding="utf-8")
        r.read("/g2/check", {})
    for r, count in zip(readers, sizes, strict=True):
        docs = r.search("订单记录")
        assert len(docs["hits"]) == min(count, 12)
        assert docs["truncated"] is (count > 12)
        assert all(v["title"].startswith(r.marker) for v in docs["hits"])
        assert r.search(r.other)["hits"] == []
        assert len(r.read("/daily")["g2"]["feed"]["news"]) == count
        source = next(s for s in docs["sources"] if s["source"] == "本地授权材料")
        assert source["new_count"] == count


def test_strategy_validation_actions_and_versions_are_per_member(readers):
    a, b = readers
    for index, r in enumerate(readers):
        run = r.read("/daily")["g2"]["strategy"]
        assert run["source"] == "demo"
        edition = run["edition"]
        assert run["reviews"][MU]["locked"]
        action = {
            "kind": "strategy",
            "instrument": MU,
            "edition": edition,
            "request_id": "initial",
            "action": "initial",
            "choice": "include",
            "note": r.marker + " 初判",
            "expected_version": 0,
        }
        r.read("/g2/act", action)
        r.read(
            "/g2/act",
            action
            | {
                "request_id": "final",
                "expected_version": 1,
                "action": "confirm",
                "choice": "skip" if index == 0 else "veto",
                "note": r.marker + " 终判",
            },
        )
        visible = r.own(f"/g2/validation/{edition}")["history"][0]
        assert [n["choice"] for n in visible["notes"]] == [
            "include",
            "skip" if index == 0 else "veto",
        ]
        if index == 0:
            other = b.read(f"/g2/validation/{edition}")["history"][0]
            assert not other["notes"] and other["reviews"][MU]["locked"]
    base = b.read("/daily")["g2"]["strategy"]
    new = a.read(
        "/g2/run",
        {
            "source": "demo",
            "request_id": "change-wait",
            "sessions": 40,
            "config": base["config"] | {"wait_days": 3},
            "expected_version": base["edition"],
        },
    )
    assert new["edition"] > base["edition"]
    assert a.read("/daily")["g2"]["strategy"]["config"]["wait_days"] == 3
    assert not a.read(f"/g2/validation/{new['edition']}")["history"][0]["notes"]
    b.read(f"/g2/validation/{new['edition']}", status=404)
    assert b.read("/daily")["g2"]["strategy"] == base


def test_same_lot_plan_account_and_receipt_ids_replay_different_fills(readers):
    scope = {"plan": 1, "revision": 1, "account": "paper", "venue": "NASDAQ"}
    for i, r in enumerate(readers):
        r.position(10)
        terms = {"thesis": r.marker + " 观察一批"}
        start = r.read(
            "/g4/decisions",
            {
                "action": "start",
                "request_id": "same-decision",
                "instrument": MU,
                "lot_id": 1,
                "book_version": 1,
                "expected_version": 0,
                "words": terms["thesis"],
                "intent": "reduce",
                "terms": terms,
            },
        )
        assert start["plan"] == 1
        confirmed = r.read(
            "/g4/decisions",
            {
                "action": "confirm",
                "request_id": "same-confirm",
                "plan": 1,
                "book_version": 1,
                "expected_version": 1,
                "choice": "reduce",
                "reason": r.marker + " 本人选择",
                "terms": terms,
            },
        )
        assert confirmed["revision"] == 1
        at = datetime.now(UTC).isoformat()
        reports = [
            {"kind": "order", "event_id": "O1", "at": at, "side": "sell", "qty": "10"},
            {
                "kind": "fill",
                "event_id": "F1",
                "at": at,
                "order_id": "O1",
                "qty": str(i + 2),
                "price": "100",
                "fee": "1",
                "note": r.marker + " 成交记录",
            },
            {"kind": "cancel", "event_id": "C1", "at": at, "order_id": "O1"},
        ]
        batch = scope | {
            "request_id": "same-batch",
            "expected_version": 0,
            "format": "json",
            "content": json.dumps(reports),
        }
        assert r.read("/g4b/reports", batch)["added"] == 3
        assert r.read("/g4b/reports", batch)["added"] == 3
        r.read(
            "/g4b/reviews",
            scope
            | {
                "request_id": "same-review",
                "expected_version": 3,
                "review_version": 0,
                "research": "unclear",
                "planning": "fit",
                "execution": "deviated",
                "reason": r.marker + " 复盘理由",
                "follow_up": r.marker + " 复查到期",
            },
        )
        if not i:
            readers[1].read("/g4b/replay", scope, 404)
            assert not readers[1].read("/daily")["g4b"]["streams"]
    for i, r in enumerate(readers):
        result = r.own("/g4b/replay", scope)
        assert result["execution"]["position"] == str(8 - i)
        assert result["execution"]["fills"][0]["event_id"] == "F1"
        assert result["reviews"][0]["reason"] == r.marker + " 复盘理由"
        assert r.own("/daily")["g1"]["book"]["positions"][0]["quantity"] == "10"


PUBLIC_EXCERPT = "Customer acceptance remains pending."
PUBLIC_URL = "https://www.sec.gov/Archives/edgar/data/123/000000000000000123/public.htm"


def _public_filing(service):
    # This fixture goes through the same projection as a public original. No URL is fetched.
    now = datetime.now(UTC)
    record = {
        "symbol": MU,
        "source": "SEC EDGAR",
        "event_id": "delivery",
        "title": "公开交付信息（合成）",
        "url": PUBLIC_URL,
        "raw_sha256": "f" * 64,
        "text": PUBLIC_EXCERPT,
        "locator": "EX-99.1",
        "published_at": (now - timedelta(hours=1)).isoformat(),
        "received_at": now.isoformat(),
    }
    service.start(MU, now)
    assert (
        service.commit(
            MU, {"events": [record], "cursor": "delivery", "has_more": False}, now
        )
        == 1
    )


def _model_hook(readers, monkeypatch, calls, *, on_call=None):
    service = readers[0].client.app.state.g2
    assert not service.apple_ai

    def fake(data):
        calls.append(data)
        if on_call:
            on_call()
        return {
            "model": "offline-test",
            "status": "draft",
            "quote": data["excerpt"],
            "reason": "核对原文",
            "next_step": "查交付",
        }

    monkeypatch.setattr(g2_local_model, "analyze", fake)
    return service


def test_model_double_receives_only_public_extract_and_results_do_not_cross_members(
    readers, monkeypatch
):
    a, b = readers
    calls = []
    service = _model_hook(readers, monkeypatch, calls)
    for r in readers:
        r.task()
        r.capture()
        r.position(10, version=1)
        r.check()
        service.annotate_next(r.owner)
    assert not calls
    # Test the private path under an opt-in test double too. No real model is initialized.
    monkeypatch.setattr(service, "apple_ai", True)
    for r in readers:
        service.annotate_next(r.owner)
    assert not calls
    _public_filing(a.client.app.state.brief)
    for r in readers:
        value = r.check()
        assert any(
            doc["excerpt"] == PUBLIC_EXCERPT for doc in value["rows"][0]["evidence"]
        )
        assert r.marker in str(value["rows"][0]["memory"])
    service.annotate_next(a.owner)
    assert calls == [
        {
            "kind": "sec",
            "source": "SEC EDGAR",
            "synthetic": False,
            "is_latest": True,
            "url": PUBLIC_URL,
            "excerpt": PUBLIC_EXCERPT,
        }
    ]
    assert (
        a.own("/daily")["g2"]["brief"]["rows"][0]["assistant"]["quote"]
        == PUBLIC_EXCERPT
    )
    assert "assistant" not in b.own("/daily")["g2"]["brief"]["rows"][0]
    service.annotate_next(b.owner)
    assert calls[0] == calls[1] and len(calls) == 2


@pytest.mark.parametrize("reenable", [False, True])
def test_disabled_during_inference_discards_result_before_it_can_be_seen_again(
    readers, monkeypatch, reenable
):
    from cagent_os.research.store import Conflict

    a, b = readers
    state = a.client.app.state
    a.task()
    a.capture()
    a.position(5, version=1)
    _public_filing(state.brief)
    a.check()
    calls = []

    def change_membership():
        state.members.set_disabled(PEOPLE[0][0], True)
        if reenable:
            state.members.set_disabled(PEOPLE[0][0], False)

    service = _model_hook(readers, monkeypatch, calls, on_call=change_membership)
    monkeypatch.setattr(service, "apple_ai", True)
    with pytest.raises(Conflict):
        service.annotate_next(a.owner)
    assert len(calls) == 1 and state.members.active(a.owner) is reenable
    a.read("/daily", status=401)
    with state.research_store._access() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM g2_annotations WHERE owner=?", (a.owner,)
            ).fetchone()[0]
            == 0
        )
    assert b.read("/daily")["g2"]["brief"]["rows"] == []


def test_public_original_does_not_share_private_repost_or_research_state(readers):
    a, b = readers
    _public_filing(a.client.app.state.brief)
    for r in readers:
        r.position(5)
    form = {
        "source": "私人摘录",
        "locator": "自留位置 " + a.marker,
        "title": "本人剪报 " + a.marker,
        "text": PUBLIC_EXCERPT,
        "instrument": MU,
        "request_id": "social",
    }
    post = a.read("/g2/feed/social", form)
    assert not post["duplicate"]
    for r in readers:
        r.read("/g2/check", {})
    af, bf = (r.read("/daily")["g2"]["feed"] for r in readers)
    assert len(af["news"]) == len(bf["news"]) == 1
    assert af["news"][0]["excerpt"] == bf["news"][0]["excerpt"] == PUBLIC_EXCERPT
    assert af["social"][0]["id"] == post["document_id"] and not bf["social"]
    link = {"document_id": post["document_id"], "instrument": MU, "request_id": "link"}
    b.read("/g2/feed/research", link | {"edition": bf["edition"]}, 404)
    own = a.read(
        "/g2/feed/research",
        link | {"edition": af["edition"], "question": "核对 " + a.marker},
    )
    a.own("/desk/" + own["task_id"])
    b.read("/desk/" + own["task_id"], status=404)
    b.read("/g2/document/" + post["document_id"], status=404)
    assert not b.read("/daily")["g2"]["links"]
    assert not b.read("/g2/document/" + bf["news"][0]["id"])["duplicates"]


def test_invalid_private_material_is_neither_logged_nor_reflected(readers, caplog):
    a, b = readers
    body = {
        "action": "capture",
        "request_id": "same",
        "expected_version": 0,
        "locator": "只属于甲 " + a.marker,
        "title": "私人标题 " + a.marker,
        "text": "   ",
    }
    response = a.read("/portfolio", body, 422)
    assert a.marker not in str(response)
    assert a.marker not in caplog.text
    assert not a.read("/daily")["portfolio"]["inbox"]
    assert not b.read("/daily")["portfolio"]["inbox"]
