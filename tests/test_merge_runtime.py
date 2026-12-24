"""04D merge A. Fresh stores and clocks only. All worker delays are controlled."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from cagent_os.auth import AuthError, InvalidCredentialsError, InvitationCodeError
from cagent_os.research.dual import Members, create_dual_app
from cagent_os.research.g2_desk import Intelligence
from cagent_os.research.store import Conflict

T0 = datetime(2026, 12, 23, 9, tzinfo=UTC)
AUTH = "/api/v1/auth"
DAILY = "/api/v2/research/daily"
PIN = "127045"


def _login(web, name, pin=PIN):
    reply = web.post(AUTH + "/login", json={"username": name, "pin": pin})
    assert reply.status_code == 200
    return {"Authorization": "Bearer " + reply.json()["token"]}


def _wait(condition):
    end = monotonic() + 8
    while not condition():
        if monotonic() >= end:
            pytest.fail("personal worker did not make progress")
        sleep(0.025)


def test_health_closed_and_ready_probes_reveal_no_identity(tmp_path, monkeypatch):
    root = tmp_path / "health"
    app = create_dual_app(root)
    with TestClient(app) as web:
        assert web.get("/workbench").status_code == 200
        probe = web.get("/health")
        assert probe.status_code == 200
        expected = {
            "live": True,
            "ready": True,
            "members": "ok",
            "research": "ok",
            "sources": "not_connected",
        }
        assert probe.json() == expected
        assert "no-store" in probe.headers["cache-control"]
        m = app.state.members
        user = m.provision("reader.private", PIN)
        assert web.get("/health/ready").json() == expected
        assert web.get("/health/live").json() == {"live": True}
        assert user.id not in probe.text and user.username not in probe.text
        monkeypatch.setattr(m, "ready", lambda: False)
        error = web.get("/health")
        assert error.status_code == 503
        assert error.json() == expected | {"members": "unavailable", "ready": False}
        assert web.get("/health/ready").status_code == 503
        assert web.get("/health/live").status_code == 200
    assert not hasattr(app.state, "members")


def test_public_feed_failed_or_quiet_does_not_change_database_readiness(tmp_path):
    failing = [True]

    def collect(symbol, cursor):
        if failing[0]:
            raise TimeoutError("test-internal-text")
        return {
            "cursor": "synced",
            "events": [],
            "has_more": False,
            "source": "fixture",
        }

    app = create_dual_app(tmp_path / "members", collector=collect, interval=0.25)
    with TestClient(app) as web:

        def source():
            result = web.get("/health")
            assert result.status_code == 200 and result.json()["ready"]
            assert "test-internal-text" not in result.text
            return result.json()["sources"]

        _wait(lambda: source() == "failed")
        failing[0] = False
        _wait(lambda: source() == "quiet")


@pytest.mark.parametrize("kind", ["brief", "strategy"])
def test_new_registration_not_blocked_by_first_job(tmp_path, monkeypatch, kind):
    ready, release = Event(), Event()
    app = create_dual_app(tmp_path / "fresh")
    with TestClient(app) as web, ThreadPoolExecutor(max_workers=1) as executor:
        original = getattr(app.state.g2, "_" + kind)

        def slow(owner, *args):
            ready.set()
            if not release.wait(10):
                raise RuntimeError("slow worker was not released")
            return original(owner, *args)

        monkeypatch.setattr(app.state.g2, "_" + kind, slow)
        first = app.state.members.available()[0]
        future = executor.submit(
            web.post,
            AUTH + "/register",
            json={"username": "alice", "pin": PIN, "invitation_code": first},
        )
        try:
            assert ready.wait(6)
            auth = future.result(timeout=1.2)
            assert auth.status_code == 200
            headers = {"Authorization": "Bearer " + auth.json()["token"]}
            data = (
                executor.submit(web.get, DAILY, headers=headers)
                .result(timeout=1.4)
                .json()
            )
            assert data["g2"][kind] is None
            state = data["g2"]["runtime"][kind]
            assert (
                state["status"] == "preparing"
                and not state["available"]
                and state["running"]
            )
            assert data["g2"]["runtime"]["sources"]["public"] == "not_connected"
        finally:
            release.set()
        _wait(lambda: web.get(DAILY, headers=headers).json()["g2"][kind] is not None)


def test_restart_keeps_prior_results_while_peer_is_slow(tmp_path, monkeypatch):
    root = tmp_path / "restart"
    with Members.initialize(root) as members:
        a = members.provision("alice", PIN).id
        members.provision("bob", PIN)
    with TestClient(create_dual_app(root)) as web:
        old = web.get(DAILY, headers=_login(web, "alice")).json()["g2"]["brief"][
            "edition"
        ]
    ready, release = Event(), Event()
    original = Intelligence._brief

    def slow(service, owner):
        if owner == a:
            ready.set()
            if not release.wait(10):
                raise RuntimeError("slow worker was not released")
        return original(service, owner)

    monkeypatch.setattr(Intelligence, "_brief", slow)
    app = create_dual_app(root)

    def restart():
        with TestClient(app) as web:
            assert web.get("/health").status_code == 200
            first = web.get(DAILY, headers=_login(web, "alice")).json()["g2"]
            second = web.get(DAILY, headers=_login(web, "bob")).json()["g2"]
            assert first["brief"]["edition"] == old
            assert (
                first["runtime"]["brief"]["available"]
                and first["runtime"]["brief"]["running"]
            )
            assert second["brief"] and not second["runtime"]["brief"]["running"]
            done.set()
            release.wait(8)

    done = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(restart)
        try:
            assert ready.wait(5)
            assert done.wait(2.5), "startup and login waited on a blocked job"
        finally:
            release.set()
            job.result(timeout=4)


def test_private_failure_advertises_retry_not_false_quiet(tmp_path, monkeypatch):
    app = create_dual_app(tmp_path / "bad")
    with TestClient(app) as web:
        app.state.members.provision("test.user", PIN)

        def fail(owner):
            raise TimeoutError("test-private-message")

        monkeypatch.setattr(app.state.g2, "_brief", fail)
        headers = _login(web, "test.user")
        response = web.get(DAILY, headers=headers)
        status = response.json()["g2"]["runtime"]
        assert status["brief"]["status"] == "failed"
        assert status["brief"]["retry_at"] and not status["brief"]["available"]
        assert "test-private-message" not in response.text


def test_slot_rotation_revoke_and_expiration_survive_restart(tmp_path):
    root = tmp_path / "membership"
    clock = [T0]
    with Members.initialize(root, clock=lambda: clock[0]) as m:
        first, second = m.available()
        replacement = m.manage_invite("reissue", 1)
        assert replacement not in (first, second)
        assert first not in m.available() and second in m.available()
        with pytest.raises(InvitationCodeError):
            m.provision("expired", PIN, first)
        assert m.manage_invite("revoke", 1) is None
        with pytest.raises(InvitationCodeError):
            m.provision("expired", PIN, replacement)
        assert len(m.available()) == 1
        later = m.manage_invite("issue", 1)
        assert len(m.available()) == 2
        user = m.provision("bob", PIN, second)
        with pytest.raises(Conflict):
            m.manage_invite("reissue", 2)
        with pytest.raises(Conflict):
            m.manage_invite("revoke", 2)
        with pytest.raises(Conflict):
            m.manage_invite("issue", 2)
    clock[0] += timedelta(days=7)
    with Members(root, clock=lambda: clock[0]) as m:
        assert not m.available()
        assert m.active(user.id)
        with pytest.raises(InvitationCodeError):
            m.provision("alice", PIN, later)
        final = m.manage_invite("issue", 1)
        m.provision("alice", PIN, final)
        assert len(m.owners()) == 2 and not m.available()


def test_reset_pin_invalidates_sessions_and_prior_grant_without_enabling(tmp_path):
    root = tmp_path / "accounts"
    with Members.initialize(root) as m:
        owner = m.provision("alice", PIN).id
        bob = m.provision("bob", PIN).id
    with TestClient(create_dual_app(root)) as web, Members(root) as operator:
        old = _login(web, "alice")
        peer = _login(web, "bob")
        with pytest.raises(AuthError):
            operator.reset_pin("alice", "123")
        assert web.get(AUTH + "/me", headers=old).is_success
        with pytest.raises(Conflict), web.app.state.members.guard(owner):
            operator.reset_pin("alice", "172635")
        assert web.get(AUTH + "/me", headers=old).status_code == 401
        with pytest.raises(InvalidCredentialsError):
            operator.authenticate("alice", PIN)
        assert web.get(AUTH + "/me", headers=peer).json()["user"]["id"] == bob
        assert (
            web.get(AUTH + "/me", headers=_login(web, "alice", "172635")).json()[
                "user"
            ]["id"]
            == owner
        )
        operator.set_disabled("alice", True)
        operator.reset_pin("alice", "872190")
        assert not operator.active(owner)


def test_maintenance_always_requires_explicit_isolated_directory(tmp_path):
    root = tmp_path / "fresh"
    app = Path(__file__).resolve().parents[1] / "scripts" / "try_dual.command"
    if not app.exists():
        # The checkout's isolated runner copies src and tests but no scripts.
        import sys

        args = [sys.executable, "-IB", "-m", "cagent_os.research.dual"]
    else:
        args = [str(app)]
    env = {"PATH": os.defpath, "HOME": str(tmp_path), "PYTHON_DOTENV_DISABLED": "1"}

    def call(*extra):
        return subprocess.run(
            [*args, *extra],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )

    rejected = call("--codes")
    assert rejected.returncode and b"--root" in rejected.stderr
    assert not call("--root", str(root), "--init").returncode
    result = call("--root", str(root), "--codes")
    assert result.returncode == 0
    assert (
        len(
            [
                line
                for line in result.stdout.decode().splitlines()
                if line.startswith("本机一次性邀请码 ")
            ]
        )
        == 2
    )
    with sqlite3.connect(root / "members.sqlite") as db:
        assert db.execute("SELECT count(*) FROM users").fetchone() == (0,)
    assert call("--root", str(root), "--reset-pin", "alice").returncode
    assert not call("--root", str(root), "--revoke", "1").returncode
    assert not call("--root", str(root), "--issue", "1").returncode
    assert not call("--root", str(root), "--reissue", "2").returncode


def test_pin_recovery_during_login_never_opens_old_generation(tmp_path, monkeypatch):
    root = tmp_path / "race"
    with Members.initialize(root) as service, Members(root) as terminal:
        owner = service.provision("alice", PIN)
        before = service.authenticate

        def in_flight(username, pin):
            verified = before(username, pin)
            terminal.reset_pin(username, "209301")
            return verified

        with monkeypatch.context() as edit:
            edit.setattr(service, "authenticate", in_flight)
            with pytest.raises(Conflict):
                service.login("alice", PIN)
        token = service.login("alice", "209301")
        assert service.session(token).owner == owner.id


def test_health_separates_availability_from_private_worker_failures(tmp_path):
    app = create_dual_app(tmp_path / "private")
    with TestClient(app) as web:
        m = app.state.members
        m.provision("alice", PIN)
        m.provision("bob", PIN)
        a = _login(web, "alice")
        b = _login(web, "bob")
        _wait(
            lambda: all(
                web.get(DAILY, headers=x).json()["g2"]["runtime"]["brief"]["available"]
                for x in (a, b)
            )
        )
        owner = web.get(AUTH + "/me", headers=a).json()["user"]["id"]
        base = web.get("/health").json()
        with app.state.research_store._access(write=True) as db:
            db.execute(
                "UPDATE g2_workers SET failures=1 WHERE owner=? AND kind='brief'",
                (owner,),
            )
        first = web.get(DAILY, headers=a).json()["g2"]["runtime"]["brief"]
        assert (
            first["status"] == "failed" and first["last_success"] and first["available"]
        )
        assert (
            web.get(DAILY, headers=b).json()["g2"]["runtime"]["brief"]["status"]
            == "not_connected"
        )
        assert web.get("/health").json() == base
