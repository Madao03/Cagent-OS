"""Invitation-only candidate tests. Never load a site's users or network providers."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cagent_os.auth import AuthError, InvitationCodeStore, UserDisabledError, UserStore
from cagent_os.research.dual import Members, create_dual_app
from cagent_os.research.dual_members import MemberInactive
from cagent_os.research.store import Conflict

API = "/api/v2/research"
AUTH = "/api/v1/auth"
START = datetime(2026, 12, 23, 8, tzinfo=UTC)
PIN = "039241"


def _login(client, name):
    response = client.post(AUTH + "/login", json={"username": name, "pin": PIN})
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    return {"Authorization": "Bearer " + response.json()["token"]}


def _register(client, code, name):
    return client.post(
        AUTH + "/register", json={"username": name, "pin": PIN, "invitation_code": code}
    )


def test_application_entry_and_default_closed_surface(tmp_path, monkeypatch):
    from cagent_os.interfaces.http.app import create_app

    root = tmp_path / "members"
    monkeypatch.setenv("CAGENT_DUAL_ROOT", str(root))
    monkeypatch.setenv("CAGENT_RESEARCH_ONLY", "1")
    with TestClient(create_app()) as client:
        assert client.app.state.dual_root == root
        page = client.get("/workbench")
        assert page.status_code == 200 and "data-member-desk" in page.text
        assert "frame-src 'none'" in page.headers["content-security-policy"]
        assert "/workbench/assets/members.js" in page.text
        assert "/workbench/assets/members.css" in page.text
        assert client.post(API + "/demo/session", json={}).status_code == 404
        for url in [
            "/openapi.json",
            "/goal01/research",
            "/goal01/map",
            "/api/v1/auth/invitations",
            "/knowledge/",
            "/api/v1/runs",
        ]:
            assert client.get(url).status_code == 404
        for path in (
            "/daily",
            "/desk",
            "/tasks",
            "/portfolio",
            "/notebook/due",
            "/alerts",
            "/context",
            "/g2/validation/1",
        ):
            response = client.get(API + path)
            assert (
                response.status_code == 401
                and "no-store" in response.headers["cache-control"]
            )
        assert not client.app.state.members.owners()


def test_two_seats_empty_spaces_uninvited_and_repeated_code(tmp_path, caplog):
    root = tmp_path / "users"
    with TestClient(create_dual_app(root)) as client:
        m = client.app.state.members
        first, second = m.available()
        invalid = _register(client, "not-an-invitation", "unapproved")
        assert invalid.status_code == 403
        # An existing credential in the main user schema without a claimed
        # workbench seat must not be sufficient for membership.
        uninvited = m.users.register_with_invitation(
            username="outside", pin=PIN, invitation_code="unclaimed"
        )
        reject = client.post(AUTH + "/login", json={"username": "outside", "pin": PIN})
        assert reject.status_code == 401 and not m.active(uninvited.id)
        assert not m.owners()
        a = _register(client, first, "first")
        assert a.status_code == 200
        assert _register(client, first, "second").status_code == 403
        assert _register(client, second, "first").status_code == 409
        assert m.available() == (second,)
        b = _register(client, second, "second")
        assert b.status_code == 200 and len(m.owners()) == 2
        assert not m.available()
        assert {a.json()["user"]["id"], b.json()["user"]["id"]} == set(m.owners())
        for account in [a, b]:
            headers = {"Authorization": "Bearer " + account.json()["token"]}
            data = client.get(API + "/daily", headers=headers).json()
            assert not data["watchlist"] and not data["items"]
            assert not data["g1"]["book"]["positions"] and not data["g4"]["items"]
            assert not data["g4b"]["streams"]
            assert not any(
                text in account.text or text in caplog.text
                for text in [first, second, "not-an-invitation"]
            )
            assert account.json()["token"] not in caplog.text
            me = client.get(AUTH + "/me", headers=headers).json()
            assert set(me) == {"user", "expires_at"}
            assert set(me["user"]) == {"id", "username", "display_name"}


def test_single_invite_concurrent_registration_and_failure_rollback(tmp_path):
    root = tmp_path / "dual"
    with Members.initialize(root) as m, Members(root) as second:
        code, other = m.available()
        barrier = threading.Barrier(2)

        def register(member, name):
            barrier.wait(timeout=5)
            try:
                return member.provision(name, PIN, code).id
            except AuthError:
                return None

        with ThreadPoolExecutor(2) as pool:
            jobs = [
                pool.submit(register, m, "north"),
                pool.submit(register, second, "south"),
            ]
            got = [j.result(timeout=10) for j in jobs]
        assert got.count(None) == 1 and m.owners() == tuple(v for v in got if v)
        # A failure after invitation claim must roll back the claim too.
        m.users._conn.execute("""CREATE TEMP TRIGGER account_error BEFORE INSERT ON users
             BEGIN SELECT RAISE(ABORT, 'simulated transaction failure'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            m.provision("newone", PIN, other)
        assert m.available() == (other,) and len(m.owners()) == 1
        m.users._conn.execute("DROP TRIGGER account_error")
        assert m.active(m.provision("newone", PIN, other).id)


def test_logout_expiry_and_disable_revoke_without_affecting_another_user(tmp_path):
    root = tmp_path / "accounts"
    now = [START]
    with Members.initialize(root) as m:
        for who in ("alpha", "bravo"):
            m.provision(who, PIN)

    def build():
        return create_dual_app(root, clock=lambda: now[0])

    with TestClient(build()) as client:
        alice = _login(client, "alpha")
        another = _login(client, "alpha")
        bob = _login(client, "bravo")
        assert alice != another
        assert client.post(AUTH + "/logout", json={}, headers=alice).status_code == 200
        for path in (AUTH + "/me", API + "/daily"):
            assert client.get(path, headers=alice).status_code == 401
            assert client.get(path, headers=another).is_success
        with Members(root) as operator:
            operator.set_disabled("alpha", True)
            assert client.get(API + "/daily", headers=another).status_code == 401
            assert client.get(API + "/daily", headers=bob).is_success
            operator.set_disabled("alpha", False)
            assert client.get(AUTH + "/me", headers=another).status_code == 401
        alice = _login(client, "alpha")
        now[0] = START + timedelta(hours=8)
        assert client.get(API + "/daily", headers=alice).status_code == 401
        bob = _login(client, "bravo")
    with TestClient(build()) as client:
        assert client.get(AUTH + "/me", headers=bob).status_code == 401
        assert client.get(API + "/daily", headers=_login(client, "bravo")).is_success


def test_private_transaction_dropped_after_logout_or_reactivation(tmp_path):
    root = tmp_path / "workspace"
    with TestClient(create_dual_app(root)) as client:
        m = client.app.state.members
        u = m.provision("private", PIN)
        headers = _login(client, "private")
        store = client.app.state.research_store
        for action in ("logout", "disable"):
            ticket = headers["Authorization"].split()[1] if action == "logout" else None
            with (
                pytest.raises(MemberInactive),
                m.guard(u.id, ticket),
                m.guard(u.id),
                store._access(write=True) as db,
            ):
                db.execute(
                    "INSERT INTO g4b_receipts VALUES (?,?,?,?)",
                    (u.id, action, "temporary", "{}"),
                )
                if action == "logout":
                    m.logout(ticket)
                else:
                    m.set_disabled("private", True)
                    m.set_disabled("private", False)
            with store._access() as db:
                assert not db.execute(
                    "SELECT 1 FROM g4b_receipts WHERE owner=?", (u.id,)
                ).fetchone()


def test_credential_failure_redaction_rate_and_separate_subjects(tmp_path, caplog):
    with TestClient(create_dual_app(tmp_path / "work")) as client:
        m = client.app.state.members
        m.provision("alpha", PIN)
        m.provision("bravo", PIN)
        invalid = client.post(
            AUTH + "/login", json={"username": "alpha", "pin": "do-not-repeat"}
        )
        assert invalid.status_code == 422
        assert "do-not-repeat" not in invalid.text + caplog.text
        for _ in range(5):
            assert (
                client.post(
                    AUTH + "/login", json={"username": "alpha", "pin": "878211"}
                ).status_code
                == 401
            )
        assert (
            client.post(
                AUTH + "/login", json={"username": "alpha", "pin": PIN}
            ).status_code
            == 429
        )
        assert client.get(API + "/daily", headers=_login(client, "bravo")).is_success


def test_membership_only_in_prepared_workspace(tmp_path):
    old = tmp_path / "legacy"
    old.mkdir()
    old_file = old / "keep.txt"
    old_file.write_text("unchanged")
    with pytest.raises(ValueError):
        create_dual_app(old)
    assert list(old.iterdir()) == [old_file] and old_file.read_text() == "unchanged"
    directory = tmp_path / "isolated"
    with Members.initialize(directory):
        pass
    other = tmp_path / "other"
    other.symlink_to(directory, target_is_directory=True)
    with pytest.raises(ValueError):
        create_dual_app(other)
    with (
        TestClient(create_dual_app(directory)),
        pytest.raises(Conflict),
        TestClient(create_dual_app(directory)),
    ):
        pytest.fail("Only one process can manage the workspace")


def test_shared_auth_records_only_return_public_fields(tmp_path):
    users = UserStore(tmp_path / "site.db")
    codes = InvitationCodeStore(tmp_path / "invites.db")
    try:
        codes.add(code="test-join")
        pin_user = users.register_with_invitation(
            username="invitee",
            pin=PIN,
            invitation_code="test-join",
            invitation_store=codes,
        )
        assert users.get_by_id(pin_user.id) == pin_user
        assert not codes.validate("test-join")
        mail = users.register(
            email="someone@example.invalid", password="local-secret", display_name="Sam"
        )
        current = users.authenticate(email=mail.email, password="local-secret")
        assert current.to_dict() == mail.to_dict() and current.display_name == "Sam"
        users.set_disabled(mail.username, True)
        assert users.get_by_id(mail.id).disabled
        with pytest.raises(UserDisabledError):
            users.authenticate(email=mail.email, password="local-secret")
    finally:
        codes.close()
        users.close()
