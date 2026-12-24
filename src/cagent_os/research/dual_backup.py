"""Offline, all-or-nothing snapshots of the private two-seat workspace."""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .dual_members import (
    ACCOUNTS,
    MARKER,
    SEALED,
    inspect_root,
    root_path,
    workspace_lock,
)
from .store import Conflict, StoreError

MANIFEST = "snapshot.json"
_FORMAT = "cagent-04d-backup-1"
_DBS = (ACCOUNTS, "desk/research.db", "public-bars.sqlite", "hourly.sqlite")
_FILES = (MARKER, "calendar.json", "sample_membership.json")
_FOLDERS = ("news", "inputs")


def _filelist(root):
    files = []
    for name in (*_FILES, *_DBS):
        path = root / name
        if path.exists() or path.is_symlink():
            files.append(path)
    for name in _FOLDERS:
        for path in (root / name).rglob("*"):
            if path.is_symlink():
                raise StoreError("备份范围内不允许链接")
            if not path.is_dir():
                files.append(path)
    for path in files:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise StoreError("备份文件类型不支持")
    return sorted(path.relative_to(root).as_posix() for path in files)


def _digest(root):
    result = {}
    for name in _filelist(root):
        with (root / name).open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _validate(root):
    identity = inspect_root(root)
    for name in _DBS:
        path = root / name
        if not path.exists():
            continue
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise StoreError("备份数据库校验失败")
            if name in (ACCOUNTS, "desk/research.db"):
                table = "private_space" if name == ACCOUNTS else "workspace"
                if db.execute(f"SELECT workspace_id FROM {table}").fetchall() != [
                    (identity,)
                ]:
                    raise StoreError("账号与研究工作区不匹配")
    return identity


def _target(source, dest):
    new = root_path(dest)
    if new.exists() or new.is_symlink() or new.is_relative_to(source):
        raise Conflict("请使用工作区之外全新的目标目录")
    return new


def _copy(source, target, names, *, backup):
    for name in ("desk", *_FOLDERS):
        (target / name).mkdir(mode=0o700)
    for name in names:
        src = source / name
        dst = target / name
        dst.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
        dst.touch(mode=0o600, exist_ok=False)
        if backup and name in _DBS:
            with (
                closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as db,
                closing(sqlite3.connect(dst)) as out,
            ):
                db.backup(out)
        else:
            with src.open("rb") as reader, dst.open("wb") as writer:
                shutil.copyfileobj(reader, writer)
    return _validate(target)


def backup_workspace(root: Path, destination: Path):
    root = root_path(root)
    target = _target(root, destination)
    inspect_root(root)
    with (
        workspace_lock(root, exclusive=True),
        TemporaryDirectory(dir=target.parent, prefix=".04d-copy-") as tmp,
    ):
        folder = Path(tmp)
        data = folder / "data"
        data.mkdir(mode=0o700)
        before = _digest(root)
        identity = _copy(root, data, before, backup=True)
        copied = _digest(data)
        if before != _digest(root) or any(
            copied[k] != v for k, v in before.items() if k not in _DBS
        ):
            raise Conflict("备份期间原件发生变化，请暂停投递后重试")
        manifest = {"format": _FORMAT, "workspace": identity, "files": copied}
        (data / SEALED).touch(mode=0o600, exist_ok=False)
        (folder / MANIFEST).write_text(
            json.dumps(manifest, sort_keys=True), encoding="utf8"
        )
        if target.exists():
            raise Conflict("目标目录已存在")
        folder.rename(target)
    return target


def restore_workspace(snapshot: Path, destination: Path):
    snapshot = root_path(snapshot)
    target = _target(snapshot, destination)
    meta = snapshot / MANIFEST
    data = snapshot / "data"
    if meta.is_symlink() or not meta.is_file() or data.is_symlink():
        raise StoreError("快照目录无效")
    manifest = json.loads(meta.read_text(encoding="utf8"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != _FORMAT
        or manifest.get("workspace") != inspect_root(data, snapshot=True)
    ):
        raise StoreError("工作区版本不匹配")
    files = _digest(data)
    if files != manifest.get("files"):
        raise StoreError("快照文件不完整或已变更")
    with TemporaryDirectory(dir=target.parent, prefix=".04d-restore-") as tmp:
        ready = Path(tmp)
        _copy(data, ready, files, backup=False)
        if _digest(ready) != files:
            raise StoreError("恢复文件校验失败")
        # A backup predates possible revocations. Require a fresh operator
        # decision for every seat. Do not revive an old unclaimed invitation.
        with closing(sqlite3.connect(ready / ACCOUNTS)) as db, db:
            db.execute("UPDATE users SET disabled=1")
            for (code,) in db.execute(
                "SELECT code FROM invitation_codes WHERE used_by IS NULL"
            ).fetchall():
                db.execute(
                    "UPDATE invitation_codes SET code=? WHERE code=?",
                    (secrets.token_urlsafe(18), code),
                )
        _validate(ready)
        if target.exists():
            raise Conflict("目标目录已存在")
        ready.rename(target)
    return target
