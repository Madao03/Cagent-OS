"""Two private seats. Reuse the main site's invitation and PIN stores in a new root."""

from __future__ import annotations

import fcntl
import os
import re
import secrets
import sqlite3
import threading
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from cagent_os.auth import (
    AuthError,
    InvitationCodeError,
    InvitationCodeStore,
    UserRecord,
    UserStore,
)
from cagent_os.auth.user_store import _hash_secret

from .store import Conflict, ResearchStore, access_check

MARKER = ".cagent-members-04d"
SEALED = ".backup-only"
ACCOUNTS = "members.sqlite"
SEATS = 2
_SESSION_LIFE = timedelta(hours=8)
_INVITE_LIFE = timedelta(days=7)
_SCHEMA = """
CREATE TABLE membership (
    owner TEXT PRIMARY KEY REFERENCES users(id),
    generation INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE private_space (workspace_id TEXT PRIMARY KEY);
CREATE TRIGGER membership_revocation AFTER UPDATE OF disabled ON users
WHEN NEW.disabled != OLD.disabled BEGIN
    UPDATE membership SET generation=generation+1 WHERE owner=NEW.id;
END;
CREATE TRIGGER invited_member AFTER INSERT ON users
WHEN NEW.created_via='invitation' AND EXISTS (
    SELECT 1 FROM invitation_codes WHERE code=NEW.invitation_code AND used_by=NEW.id
) BEGIN
    INSERT INTO membership(owner) VALUES(NEW.id);
END;
"""
_ENABLED = """SELECT m.owner, m.generation, u.username, u.display_name
    FROM membership m JOIN users u ON u.id=m.owner
    JOIN invitation_codes i ON i.code=u.invitation_code AND i.used_by=u.id
    WHERE u.disabled=0 AND u.created_via='invitation'"""


class MemberInactive(Conflict):
    def __init__(self):
        super().__init__("会话已失效，请重新登录。")


class Throttled(AuthError):
    pass


@dataclass(frozen=True, slots=True)
class Session:
    owner: str
    generation: int
    expires_at: datetime


def root_path(path):
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts or p.is_symlink():
        raise ValueError("请使用独立的双人内测目录")
    return p.parent.resolve(strict=True) / p.name


@contextmanager
def workspace_lock(root, *, exclusive=False):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict("工作台正在使用或备份，请稍后重试。") from exc
        yield
    finally:
        os.close(fd)


def _create(root, clock):
    # Publish only a fully initialized directory, never adopt an old user's DB.
    with TemporaryDirectory(dir=root.parent, prefix=".dual-new-") as folder:
        staged = Path(folder)
        identity = "dual-" + str(uuid4())
        file = staged / ACCOUNTS
        file.touch(mode=0o600, exist_ok=False)
        with ExitStack() as stack:
            users = UserStore(file)
            stack.callback(users.close)
            invitations = InvitationCodeStore(file)
            stack.callback(invitations.close)
            users._conn.executescript(_SCHEMA)
            with users._conn:
                users._conn.execute("INSERT INTO private_space VALUES(?)", (identity,))
            with invitations._conn as db:
                db.executemany(
                    "INSERT INTO invitation_codes (rowid,code,created_at,created_by) VALUES(?,?,?,?)",
                    [
                        (
                            slot,
                            secrets.token_urlsafe(18),
                            clock().astimezone(UTC).isoformat(),
                            "local-04d",
                        )
                        for slot in range(1, SEATS + 1)
                    ],
                )
        with ResearchStore.create(staged / "desk", identity):
            pass
        for name in ("news", "inputs"):
            (staged / name).mkdir(mode=0o700)
        (staged / MARKER).write_text(identity, encoding="ascii")
        if root.exists() or root.is_symlink():
            raise ValueError("双人内测目录已存在")
        staged.rename(root)


def inspect_root(root, *, snapshot=False):
    if (root / SEALED).exists() != snapshot or (root / SEALED).is_symlink():
        raise ValueError("备份不能直接作为内测工作区打开")
    marker = root / MARKER
    if (
        root.is_symlink()
        or not root.is_dir()
        or marker.is_symlink()
        or not marker.is_file()
        or marker.stat().st_size != 41
    ):
        raise ValueError("只能打开已初始化的双人内测目录")
    identity = marker.read_text(encoding="ascii")
    if not identity.startswith("dual-") or identity != "dual-" + str(
        UUID(identity[5:])
    ):
        raise ValueError("内测工作区标识不匹配")
    for path in (root / "desk", root / "news", root / "inputs"):
        if path.is_symlink() or not path.is_dir():
            raise ValueError("工作目录已变化")
    for path in (root / ACCOUNTS, root / "desk" / "research.db"):
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("请核对内测账号和研究库")
    for path in (
        root / ACCOUNTS,
        root / "desk" / "research.db",
        root / "public-bars.sqlite",
    ):
        for suffix in ("", "-wal", "-shm", "-journal"):
            if Path(str(path) + suffix).is_symlink():
                raise ValueError("不接受数据库链接")
    return identity


class Members:
    """Session state is local to one service lifetime. Grants survive restarts."""

    @classmethod
    def initialize(cls, path, *, clock=None):
        root = root_path(path)
        if not root.exists():
            _create(root, clock or (lambda: datetime.now(UTC)))
        return cls(root, clock=clock)

    def __init__(self, root, *, clock=None):
        self.root = root_path(root)
        self.identity = inspect_root(self.root)
        self.clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._credentials = threading.Lock()
        self._sessions = {}
        self._attempts = {}
        self._resources = ExitStack()
        file = self.root / ACCOUNTS
        with ExitStack() as stack:
            stack.enter_context(workspace_lock(self.root))
            self._identity = file.lstat()
            self._db = sqlite3.connect(
                file.as_uri() + "?mode=rw", uri=True, check_same_thread=False
            )
            stack.callback(self._db.close)
            if self._db.execute(
                "SELECT workspace_id FROM private_space"
            ).fetchall() != [(self.identity,)]:
                raise ValueError("内测身份库与工作区不匹配")
            self.users = UserStore(file)
            stack.callback(self.users.close)
            self.invites = InvitationCodeStore(file)
            stack.callback(self.invites.close)
            self._resources = stack.pop_all()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._lock:
            self._sessions.clear()
            self._resources.close()

    def owners(self):
        with self._lock:
            return tuple(
                row[0] for row in self._db.execute(_ENABLED + " ORDER BY m.owner")
            )

    def ready(self):
        """Readiness only. Do not return individual IDs or invitation counts."""
        with self._lock:
            if not os.path.samestat(self._identity, (self.root / ACCOUNTS).lstat()):
                return False
            self._db.execute(_ENABLED + " LIMIT 0")
            return self._db.execute(
                "SELECT workspace_id FROM private_space"
            ).fetchall() == [(self.identity,)]

    def _get(self, owner):
        with self._lock:
            if not os.path.samestat(self._identity, (self.root / ACCOUNTS).lstat()):
                raise MemberInactive()
            row = self._db.execute(_ENABLED + " AND m.owner=?", (owner,)).fetchone()
            if not row:
                raise MemberInactive()
            return row

    def active(self, owner):
        try:
            self._get(owner)
        except MemberInactive:
            return False
        return True

    def _pending(self):
        now = self.clock()
        # Slots retain their rowid on rotation. Consumed invitations continue
        # to bind the member; expiration only affects unclaimed invitations.
        return {
            int(slot): (code, expiry)
            for slot, code, created in self.invites._conn.execute(
                "SELECT rowid,code,created_at FROM invitation_codes "
                "WHERE used_by IS NULL AND rowid BETWEEN 1 AND ? ORDER BY rowid",
                (SEATS,),
            )
            if (issued := datetime.fromisoformat(created))
            <= now
            < (expiry := issued + _INVITE_LIFE)
        }

    def pending(self):
        with self._credentials:
            return self._pending()

    def available(self):
        return tuple(code for code, _ in self.pending().values())

    def manage_invite(self, action, slot):
        if (
            type(slot) is not int
            or not 1 <= slot <= SEATS
            or action not in {"issue", "reissue", "revoke"}
        ):
            raise ValueError("无效的邀请操作或名额")
        with self._credentials, self.invites._conn as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT used_by FROM invitation_codes WHERE rowid=?", (slot,)
            ).fetchone()
            if row and row[0] is not None:
                raise Conflict("该名额已注册，请使用账号恢复流程")
            if action == "issue" and slot in self._pending():
                raise Conflict("该名额已有有效邀请码")
            if action != "issue" and not row:
                raise Conflict("该名额没有可操作的邀请码")
            if row:
                db.execute(
                    "DELETE FROM invitation_codes WHERE rowid=? AND used_by IS NULL",
                    (slot,),
                )
            if action == "revoke":
                return None
            code = secrets.token_urlsafe(18)
            db.execute(
                "INSERT INTO invitation_codes (rowid,code,created_at,created_by) VALUES(?,?,?,?)",
                (slot, code, self.clock().astimezone(UTC).isoformat(), "local-04d"),
            )
            return code

    def reset_pin(self, username, pin):
        """Operator-only reset; preserve disablement and invalidate all old grants."""
        if not re.fullmatch(r"[0-9]{6}", pin):
            raise AuthError("请设置 6 位数字 PIN")
        digest = _hash_secret(pin)
        with self._credentials, self.users._conn as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT owner FROM membership JOIN users ON owner=users.id WHERE username=?",
                (username,),
            ).fetchone()
            if not row:
                raise Conflict("未找到成员")
            db.execute("UPDATE users SET pin_hash=? WHERE id=?", (digest, row[0]))
            db.execute(
                "UPDATE membership SET generation=generation+1 WHERE owner=?", (row[0],)
            )

    def set_disabled(self, username, disabled):
        with self._credentials:
            self.users.set_disabled(username, disabled)
        with self._lock:
            self._sessions = {
                k: v for k, v in self._sessions.items() if self.active(v.owner)
            }

    def provision(self, username, pin, code=None):
        """Operator setup or the register route. HTTP always requires a code."""
        if not re.fullmatch(r"[0-9]{6}", pin):
            raise AuthError("请设置 6 位数字 PIN")
        with self._credentials:
            codes = [c for c, _ in self._pending().values()]
            if code is None:
                if not codes:
                    raise InvitationCodeError("没有可用名额")
                code = codes[0]
            if code not in codes:
                raise InvitationCodeError("邀请码无效")
            user = self.users.register_with_invitation(
                username=username,
                pin=pin,
                invitation_code=code,
                invitation_store=self.invites,
            )
        return user

    def authenticate(self, username, pin):
        with self._credentials:
            return self.users.authenticate_by_pin(username, pin)

    def login(self, username, pin):
        # A PIN reset from another operator process can finish during bcrypt.
        with self._lock:
            initial = self._db.execute(
                _ENABLED + " AND u.username=?", (username,)
            ).fetchone()
        user = self.authenticate(username, pin)
        if not initial or initial[0] != user.id:
            raise MemberInactive()
        return self.issue(user, expected_generation=initial[1])

    def begin_attempt(self, name):
        with self._lock:
            now = monotonic()
            for k in list(self._attempts):
                queue = self._attempts[k]
                while queue and queue[0] <= now - 60:
                    queue.popleft()
                if not queue:
                    del self._attempts[k]
            if (
                len(self._attempts.get(name, ())) >= 5
                or sum(map(len, self._attempts.values())) >= 30
            ):
                raise Throttled()
            self._attempts.setdefault(name, deque()).append(now)

    def issue(self, user: UserRecord, *, expected_generation=None):
        with self._lock:
            generation = self._get(user.id)[1]
            if expected_generation is not None and generation != expected_generation:
                raise MemberInactive()
            now = self.clock()
            self._attempts.pop(user.username, None)
            self._sessions = {
                k: v for k, v in self._sessions.items() if v.expires_at > now
            }
            token = secrets.token_urlsafe(40)
            self._sessions[token] = Session(user.id, generation, now + _SESSION_LIFE)
            return token

    def session(self, token):
        with self._lock:
            item = self._sessions.get(token)
            if (
                not item
                or self.clock() >= item.expires_at
                or self._get(item.owner)[1] != item.generation
            ):
                self._sessions.pop(token, None)
                raise MemberInactive()
            return item

    def describe(self, token):
        item = self.session(token)
        owner, _, name, display = self._get(item.owner)
        return {
            "user": {"id": owner, "username": name, "display_name": display},
            "expires_at": item.expires_at.astimezone(UTC).isoformat(),
        }

    def logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    @contextmanager
    def guard(self, owner, token=None):
        generation = self._get(owner)[1]
        prior = access_check.get()

        def check():
            if prior is not None:
                prior()
            if token is not None and self.session(token).owner != owner:
                raise MemberInactive()
            if self._get(owner)[1] != generation:
                raise MemberInactive()

        check()
        current = access_check.set(check)
        try:
            yield
            check()
        finally:
            access_check.reset(current)
