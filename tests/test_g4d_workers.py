"""Offline dual workbench integration. New identities, no demo seeds, real schedulers."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_brief_feed_boundary import document, page, plan
from test_g1_plans import FRIDAY, MONDAY, START, after, bar, create, task
from test_g1_routes import API, daily, no_provider, post, upload
from test_g4_acceptance import MU, open_decision
from test_g4_guidance import START as DISCLOSURE
from test_g4_guidance import filing

from cagent_os.interfaces.http import (
    routes_brief,
    routes_daily,
    routes_goal01,
    routes_goal02,
)
from cagent_os.research import g1_market
from cagent_os.research.dual import Members, create_dual_app
from cagent_os.research.store import Conflict

ALICE = "alice04d"
BOB = "bob04d"
PINS = {ALICE: "918273", BOB: "926145"}
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
T0 = datetime(2026, 12, 21, 22, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(g1_market, "_fetch", no_provider)
    monkeypatch.setattr(routes_brief, "fetch_public", no_provider)
    monkeypatch.setattr(routes_brief, "model_mailbox", no_provider)
    monkeypatch.setattr(routes_goal02, "POLL_SECONDS", 0.1)


@pytest.fixture
def members(tmp_path):
    root = tmp_path / "dual"
    with Members.initialize(root) as accounts:
        first, second = [accounts.provision(name, pin).id for name, pin in PINS.items()]
    return root, first, second


def login(client, name):
    res = client.post(LOGIN, json={"username": name, "pin": PINS[name]})
    res.raise_for_status()
    return {"Authorization": "Bearer " + res.json()["token"]}


def wait_for(probe):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.025)
    pytest.fail("Timed out awaiting local background progress")


def no_events(symbol, cursor):
    return page(cursor=cursor or "empty")


def test_first_login_primes_newly_invited_members_and_no_demo_jobs(tmp_path):
    app = create_dual_app(tmp_path / "dual", interval=3600)
    with TestClient(app) as client:
        state = app.state
        assert not state.members.owners()
        owner = state.members.provision(ALICE, PINS[ALICE]).id
        a = login(client, ALICE)
        view = daily(client, a)
        for kind in ("brief", "strategy"):
            assert view["g2"][kind]["edition"] == 1
        assert not view["g1"]["book"]["positions"]
        assert not view["g4"]["items"]
        assert client.get("/goal01/research").status_code == 404
        second = state.members.provision(BOB, PINS[BOB]).id

        def primed():
            result = state.g2.read(second)
            return all(
                result[kind] and result["jobs"].get(kind, {}).get("last_success")
                for kind in ("brief", "strategy")
            )

        wait_for(primed)
        with state.research_store._access() as db:
            actual = {
                (r[0], r[1]) for r in db.execute("SELECT owner,kind FROM g2_workers")
            }
        assert actual == {
            (u, k) for u in (owner, second) for k in ("brief", "strategy")
        }
        assert not (state.dual_root / "model-jobs").exists()


def test_local_input_uses_member_id_and_skips_disabled_readers(members):
    root, a, b = members
    for user in (a, b, "a", "b"):
        folder = root / "inputs" / user
        folder.mkdir()
        (folder / "note.json").write_text(
            json.dumps(
                {
                    "title": "独立材料",
                    "locator": "§1",
                    "text": f"personal-{user}",
                    "instruments": [MU],
                }
            )
        )
    app = create_dual_app(root, interval=3600)
    with TestClient(app):
        s = app.state
        assert set(s.source_status) == {a, b}
        for owner, other in ((a, b), (b, a)):
            (note,) = s.portfolio.read(owner)["inbox"]
            assert note["text"] == "personal-" + owner
            assert other not in str(s.portfolio.read(owner))
        (root / "inputs" / b / "broken.json").write_text("not a document")
        s.members.set_disabled(ALICE, True)
        (root / "inputs" / a / "second.json").write_text(
            json.dumps({"title": "停用时投递", "locator": "§2", "text": "冻结期间"})
        )
        routes_daily.check_local(app)
        assert set(s.source_status) == {b}
        assert s.source_status[b]["status"] == "incomplete"
        assert len(s.portfolio.read(a)["inbox"]) == 1
        s.members.set_disabled(ALICE, False)
        routes_daily.check_local(app)
        assert s.source_status[a]["status"] == "checked"
        assert len(s.portfolio.read(a)["inbox"]) == 2


def test_shared_filing_for_private_thresholds_is_idempotent_after_restart(members):
    root, a, b = members
    tick = [DISCLOSURE]
    app = create_dual_app(
        root, clock=lambda: tick[0], collector=no_events, interval=3600
    )
    doc = filing(3, "FY2027Q2 非 GAAP 毛利率指引为 58%–60%。")
    with TestClient(app) as client:
        state = app.state
        first, second = login(client, ALICE), login(client, BOB)
        for owner, actor, limit in ((a, first, "58"), (b, second, "59.5")):
            task(state.research_store, owner, tid="same-plan")
            post(
                client,
                actor,
                API + "/brief/monitor",
                {
                    "task_id": "same-plan",
                    "symbol": MU,
                    "topic": "guidance",
                    "fiscal_quarter": "FY2027Q2",
                    "threshold": limit,
                },
            )
            open_decision(
                client,
                actor,
                MU,
                {
                    "thesis": "等待披露",
                    "rule": {"quarter": "FY2027Q2", "threshold": limit},
                },
            )
        tick[0] += timedelta(hours=1)
        state.brief.check(MU, lambda *_: page(doc), state.dual_clock)
        state.brief.check(MU, lambda *_: page(doc), state.dual_clock)
        state.g4.poll()
        data = [daily(client, actor) for actor in (first, second)]
        assert [d["g4"]["items"][0]["state"] for d in data] == ["quiet", "review"]
        one, two = [d["day"]["brief"] for d in data]
        assert one["documents"] == two["documents"] and len(one["documents"]) == 1
        (quiet,), (alert,) = one["items"], two["items"]
        assert quiet["status"] == "quiet" and alert["status"] == "review"
        assert quiet["doc_id"] == alert["doc_id"] and quiet["rule"]["value"] == "59"
        confirm = {
            "request_id": "done",
            "review_id": alert["id"],
            "version": 0,
            "action": "confirm",
            "note": "乙的复核",
        }
        post(client, first, API + "/brief/act", confirm, 404)
        post(client, second, API + "/brief/act", confirm)
        assert daily(client, first)["day"]["brief"]["items"] == one["items"]
    again = create_dual_app(
        root, clock=lambda: tick[0], collector=no_events, interval=3600
    )
    with TestClient(again) as reopened:
        one, two = [daily(reopened, login(reopened, user)) for user in PINS]
        assert one["day"]["brief"]["items"] == [quiet]
        (done,) = two["day"]["brief"]["items"]
        assert done["status"] == "confirmed" and "乙的复核" not in str(one)
        for board in (one, two):
            events = board["g4"]["items"][0]["history"]
            assert sum(e["kind"] == "evidence" for e in events) == 1


def test_projection_failure_does_not_hold_public_progress_or_other_member(
    members, monkeypatch
):
    root, a, b = members
    now = datetime(2025, 3, 20, 9, tzinfo=UTC)

    def build():
        return create_dual_app(root, clock=lambda: now, interval=3600)

    app = build()
    with TestClient(app):
        brief = app.state.brief
        for owner in (a, b):
            plan(brief, owner, threshold="59.5")
        original = brief._index

        def fail_one(*args, only=None, **kwargs):
            original(*args, only=only, **kwargs)
            if only[0] == a:
                raise RuntimeError("private-failure")

        monkeypatch.setattr(brief, "_index", fail_one)
        brief.check(MU, lambda *_: page(document(), cursor="saved"), lambda: now)
        blocked, done = [brief.read(o, now) for o in (a, b)]
        assert blocked["feeds"][0]["status"] == "checking" and not blocked["items"]
        assert done["feeds"][0]["status"] == "updated" and len(done["items"]) == 1
        assert "private-failure" not in str(done)
        with brief.store._access() as db:
            assert (
                db.execute(
                    "SELECT cursor FROM brief_feeds WHERE symbol=?", (MU,)
                ).fetchone()[0]
                == "saved"
            )
    restarted = build()
    with TestClient(restarted):
        brief = restarted.state.brief
        for owner in (a, b):
            (receipt,) = brief.read(owner, now)["items"]
            assert receipt["status"] == "review"


def test_slow_digest_does_not_block_peer_and_disabled_results_do_not_return(
    members, monkeypatch
):
    root, a, b = members
    clock = [T0]
    app = create_dual_app(root, clock=lambda: clock[0], interval=3600)
    with TestClient(app):
        s = app.state
        service = s.g2
        ready, release, finished = Event(), Event(), Event()
        # Both initial digests must be published before injecting the next
        # slow cycle. The asynchronous startup budget is not a job barrier.
        wait_for(lambda: all("brief" in service.read(o)["jobs"] for o in (a, b)))
        before = service.read(a)["jobs"]["brief"]
        build = service._brief

        def slow(owner):
            if owner != a:
                return build(owner)
            ready.set()
            try:
                assert release.wait(timeout=12)
                return build(owner)
            finally:
                finished.set()

        monkeypatch.setattr(service, "_brief", slow)
        clock[0] += timedelta(hours=1)
        s.g1.last_cycle = clock[0].isoformat()
        try:
            assert ready.wait(timeout=5)
            wait_for(
                lambda: (
                    service.read(b)["jobs"]["brief"]["last_success"]
                    == clock[0].isoformat()
                )
            )
            s.members.set_disabled(ALICE, True)
            s.members.set_disabled(ALICE, False)
        finally:
            release.set()
        assert finished.wait(timeout=5)
        with service.locks[a, "brief"]:
            assert service.read(a)["jobs"]["brief"] == before


def test_failed_member_retry_deadline_and_disable_filter(members, monkeypatch):
    root, a, b = members
    clock = [T0]
    app = create_dual_app(root, clock=lambda: clock[0], interval=3600)
    with TestClient(app):
        s = app.state
        service = s.g2
        original = service._strategy

        def fail(owner, cmd):
            if owner == a:
                raise TimeoutError("do-not-log")
            return original(owner, cmd)

        monkeypatch.setattr(service, "_strategy", fail)
        with pytest.raises(Conflict):
            service.job(a, "strategy")
        assert service.read(a)["jobs"]["strategy"]["failures"] == 1
        assert service.job(b, "strategy")["edition"] == 1
        assert service.read(b)["jobs"]["strategy"]["failures"] == 0
        assert service.due() == []
        s.members.set_disabled(ALICE, True)
        clock[0] += timedelta(minutes=1)
        assert service.due() == []
        with pytest.raises(Conflict):
            service.job(a, "strategy", force=True)
        monkeypatch.setattr(service, "_strategy", original)
        s.members.set_disabled(ALICE, False)
        wait_for(lambda: service.read(a)["jobs"]["strategy"]["failures"] == 0)
        assert service.due() == []


class OfflineTape:
    def __init__(self, path):
        pass

    def close(self):
        pass

    def refresh(self, *args):
        pytest.fail("offline dual mode cannot start a provider")

    def snapshot(self, now):
        closing = {FRIDAY: 110, MONDAY: 90}
        return {
            MU: dict(
                g1_market._history(
                    MU,
                    [
                        bar(day, price)
                        for day, price in closing.items()
                        if after(day) <= now
                    ],
                ),
                status="ok",
            )
        }

    def daily_slice(self, *args):
        return {}


def test_closed_browser_two_days_and_idempotent_restart(members):
    root, a, _ = members
    clock = [START]

    def build():
        return create_dual_app(
            root, clock=lambda: clock[0], market_factory=OfflineTape, interval=0.12
        )

    app = build()
    with TestClient(app) as client:
        s = app.state
        for name, threshold in ((ALICE, "100"), (BOB, "125")):
            actor = login(client, name)
            post(
                client,
                actor,
                API + "/g1/portfolio",
                upload(
                    "manual",
                    {
                        "instrument": MU,
                        "quantity": "2",
                        "cost_price": "80",
                        "currency": "USD",
                        "as_of": START.isoformat(),
                    },
                ),
            )
            post(
                client,
                actor,
                API + "/g1/plan",
                create(create_topic=True, threshold=threshold).model_dump(mode="json"),
            )
            client.post(LOGOUT, headers=actor).raise_for_status()
        # No HTTP requests from Friday afternoon until Monday. The service
        # processes a private delivery and a close/reversal without a browser.
        folder = root / "news" / a
        folder.mkdir(exist_ok=True)
        incoming = {
            "kind": "call",
            "source": "手工投递",
            "locator": "演练 §4",
            "title": "验收安排",
            "instruments": [MU],
            "text": "甲专属验收延期",
            "published_at": after(FRIDAY).isoformat(),
        }
        (folder / "call.json").write_text(
            json.dumps(incoming, ensure_ascii=False), encoding="utf-8"
        )
        for tick in (after(FRIDAY), after(MONDAY)):
            clock[0] = tick
            wait_for(lambda tick=tick: s.g1.last_cycle == tick.isoformat())
            wait_for(
                lambda tick=tick: (
                    s.g2.read(a)["jobs"]["brief"]["last_success"] == tick.isoformat()
                )
            )
        results = [daily(client, login(client, name)) for name in (ALICE, BOB)]
        (trigger,) = results[0]["g1"]["plan"]["triggers"]
        assert trigger["value"] == 110 and not trigger["still_met"]
        assert results[1]["g1"]["plan"]["triggers"] == []
        assert incoming["text"] in str(results[0]["g2"]["brief"])
        assert incoming["text"] not in str(results[1])
        before = results[0]["g2"]["brief"]["edition"]
    restarted = build()
    with TestClient(restarted) as client:
        result = daily(client, login(client, ALICE))
        assert result["g2"]["brief"]["edition"] == before
        assert result["g1"]["plan"]["triggers"] == [trigger]


def test_two_days_disconnected_feed_timeout_then_repeated_delivery(members):
    root, a, b = members
    halfway = T0 + timedelta(days=1)
    end = T0 + timedelta(days=2)
    clock = [T0]
    received = []

    def collect(symbol, cursor):
        if symbol != MU:
            return no_events(symbol, cursor)
        at = clock[0]
        received.append((at, cursor))
        if at == T0:
            return page(cursor="before")
        if at == halfway:
            raise TimeoutError("local source interruption")
        copied = document(pub=halfway)
        return page(copied, copied, cursor="after")

    app = create_dual_app(
        root, clock=lambda: clock[0], collector=collect, interval=0.15
    )
    with TestClient(app) as client:
        s = app.state
        for owner, name, limit in ((a, ALICE, "58"), (b, BOB, "59.5")):
            actor = login(client, name)
            plan(s.brief, owner, at=T0, threshold=limit)
            client.post(LOGOUT, headers=actor).raise_for_status()

        # During the 48h off-screen interval neither browser requests data nor
        # invokes a worker. Observe only completed state on the isolated service.
        def feed():
            return next(
                f for f in s.brief.read(a, clock[0])["feeds"] if f["symbol"] == MU
            )

        wait_for(lambda: feed()["last_ok"] is not None)
        old = feed()["last_ok"]
        clock[0] = halfway
        wait_for(lambda: feed()["status"] == "failed")
        assert feed()["last_ok"] == old and not s.brief.read(b, halfway)["items"]
        clock[0] = end
        wait_for(lambda: (end, "after") in received)
        assert (end, "before") in received
        assert datetime.fromisoformat(feed()["last_ok"]) == end
        for name, expected in ((ALICE, "quiet"), (BOB, "review")):
            report = daily(client, login(client, name))["day"]["brief"]
            assert len(report["documents"]) == 1
            (item,) = report["items"]
            assert item["status"] == expected and item["rule"]["value"] == "59"


def test_disabled_member_skipped_across_close_and_decision_workers(
    members, monkeypatch
):
    root, a, b = members
    app = create_dual_app(root, interval=3600)
    with TestClient(app):
        state = app.state
        state.members.set_disabled(ALICE, True)
        closures, decisions = [], []
        evaluate = state.g1.plans.evaluate
        poll = state.g4._poll_owner

        def check(*args, **kwargs):
            owner = kwargs["only_owner"]
            closures.append(owner)
            if owner == a:
                raise TimeoutError("private")
            return evaluate(*args, **kwargs)

        def inspect(db, owner, at):
            decisions.append(owner)
            if owner == a:
                raise TimeoutError("private")
            return poll(db, owner, at)

        monkeypatch.setattr(state.g1.plans, "evaluate", check)
        monkeypatch.setattr(state.g4, "_poll_owner", inspect)
        state.g1.evaluate()
        state.g4.poll()
        assert set(closures) == set(decisions) == {b}
        state.members.set_disabled(ALICE, False)
        closures.clear()
        decisions.clear()
        state.g1.evaluate()
        state.g4.poll()
        assert set(closures) == set(decisions) == {a, b}
        assert state.g1.member_issues == state.g4.member_problems == {a}
        assert not state.g1.snapshot(b)["issue"]
        assert not state.g4.read(b, {"positions": []}, state.g1.clock())["problem"]
        monkeypatch.setattr(state.g1.plans, "evaluate", evaluate)
        monkeypatch.setattr(state.g4, "_poll_owner", poll)
        state.g1.evaluate()
        state.g4.poll()
        assert not state.g1.member_issues and not state.g4.member_problems


def test_manual_check_is_local_and_its_cooldown_is_personal(members):
    root, _, _ = members
    with TestClient(create_dual_app(root, interval=3600)) as client:
        post(client, login(client, ALICE), API + "/brief/poll", {}, 409)
    with TestClient(
        create_dual_app(root, interval=3600, collector=no_events)
    ) as client:
        first, second = login(client, ALICE), login(client, BOB)
        for actor in (first, second):
            assert post(client, actor, API + "/brief/poll", {}) == {"queued": True}
            post(client, actor, API + "/brief/poll", {}, 429)


def test_returning_member_login_reads_committed_results_without_waiting_for_worker_locks(
    members,
):
    root, a, _ = members
    app = create_dual_app(root, interval=3600)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        service = app.state.g2
        # Fresh fixtures only have members. Establish both committed results
        # before emulating a returning reader with both worker locks held.
        # Startup itself may now complete while these first jobs are running.
        wait_for(lambda: {"brief", "strategy"} <= service.read(a)["jobs"].keys())
        before = service.read(a)
        assert all(
            before["jobs"][kind]["last_success"] for kind in ("brief", "strategy")
        )
        # Simulate both background jobs running outside a DB transaction.
        # Keep the mutexes held until login and its first read both complete.
        with service.locks[a, "brief"], service.locks[a, "strategy"]:
            actor = pool.submit(login, client, ALICE).result(timeout=5)
            initial = pool.submit(daily, client, actor).result(timeout=5)["g2"]
            for kind in ("brief", "strategy"):
                assert initial[kind]["edition"] == before[kind]["edition"]


def test_first_member_failed_job_has_explicit_retry_and_no_false_edition(
    tmp_path, monkeypatch
):
    app = create_dual_app(tmp_path / "members", interval=3600)
    with TestClient(app) as client:
        s = app.state

        def timeout(owner):
            raise TimeoutError("must not escape")

        monkeypatch.setattr(s.g2, "_brief", timeout)
        s.members.provision(ALICE, PINS[ALICE])
        member = login(client, ALICE)
        first = daily(client, member)["g2"]
        assert first["brief"] is None
        assert first["jobs"]["brief"]["last_success"] is None
        assert first["jobs"]["brief"]["retry_at"]
        assert first["jobs"]["brief"]["failures"] == 1
        assert first["strategy"]["edition"] == 1
        assert "must not escape" not in str(first)


def test_reenter_same_application_restarts_each_worker_and_manual_wakeup(members):
    root, a, _ = members
    tick = [T0]
    public = []

    def collect(symbol, cursor):
        public.append((symbol, tick[0]))
        return no_events(symbol, cursor)

    app = create_dual_app(root, clock=lambda: tick[0], interval=3600, collector=collect)
    for when in (T0, T0 + timedelta(days=1)):
        tick[0] = when
        with TestClient(app) as client:
            state = app.state
            # No API request or login should be needed to revive a worker.
            wait_for(lambda when=when: app.state.g1.last_cycle == when.isoformat())
            wait_for(lambda when=when: (MU, when) in public)
            # The public collector and both personal jobs run independently.
            wait_for(
                lambda when=when, state=state: all(
                    state.g2.read(a)["jobs"].get(k, {}).get("checked_at")
                    == when.isoformat()
                    for k in ("brief", "strategy")
                )
            )
            jobs = state.g2.read(a)["jobs"]
            assert all(
                jobs[k]["last_success"] == when.isoformat()
                for k in ("brief", "strategy")
            )
            actor = login(client, ALICE)
            assert post(client, actor, API + "/brief/poll", {}) == {"queued": True}
            wait_for(lambda when=when: public.count((MU, when)) >= 2)
            post(client, actor, API + "/brief/poll", {}, 429)
        assert not hasattr(app.state, "g1_wake") and not hasattr(
            app.state, "brief_wake"
        )


def test_invited_scheduler_errors_report_types_without_disclosing_payloads(
    tmp_path, monkeypatch, caplog
):
    def fail_close(_):
        raise RuntimeError("private-close-payload")

    def fail_brief(*args):
        raise ValueError("private-filing-payload")

    monkeypatch.setattr(routes_goal01.GoalDesk, "evaluate", fail_close)
    monkeypatch.setattr(routes_brief.BriefStore, "check", fail_brief)
    app = create_dual_app(tmp_path / "members", interval=3600, collector=no_events)
    with TestClient(app):
        wait_for(
            lambda: app.state.g1.problem and "Public filing check failed" in caplog.text
        )
        assert "Close evaluation failed (RuntimeError)" in caplog.text
        assert "Public filing check failed (ValueError)" in caplog.text
        assert "private-close-payload" not in caplog.text
        assert "private-filing-payload" not in caplog.text
