"""Offline, owner-bound inbox feed. The host chooses each folder, never the request."""

from __future__ import annotations

import json
import os
import stat
from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field

from .contracts import Record, Text, fingerprint
from .notebook import RawText
from .portfolio import Capture, Instrument, Portfolio, canonical_body
from .store import Conflict, StoreError

_MAX_BYTES = 64 * 1024


class _Input(Record):
    title: str = Field(min_length=1, max_length=160)
    locator: Text
    text: RawText
    instruments: list[Instrument] = Field(default_factory=list, max_length=32)


@contextmanager
def _directory(folder: Path):
    """Open each path component relative to its parent without following links."""
    if not folder.is_absolute() or ".." in folder.parts:
        raise ValueError("投递目录需要绝对路径")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(folder.anchor, flags)
    try:
        for part in folder.parts[1:]:
            previous, fd = fd, os.open(part, flags, dir_fd=fd)
            os.close(previous)
        yield fd
    finally:
        os.close(fd)


def _unique_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("重复的输入字段")
    return record


def _load(folder_fd: int, name: str) -> _Input:
    before = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_size > _MAX_BYTES
    ):
        raise ValueError("需要独立的普通 JSON 文件")
    raw_fd = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd
    )
    with os.fdopen(raw_fd, "rb") as stream:
        if not os.path.samestat(before, os.fstat(raw_fd)):
            raise ValueError("文件已被替换")
        raw = stream.read(_MAX_BYTES + 1)
        after = os.fstat(raw_fd)
        if (
            len(raw) != before.st_size
            or after.st_size != before.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or after.st_nlink != 1
        ):
            raise ValueError("文件正在写入")
    return _Input.model_validate(
        json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    )


def _existing(portfolio, owner):
    state = portfolio.read(owner)
    by_source = defaultdict(set)
    all_texts = set()
    for item in state["inbox"]:
        text = canonical_body(item["text"])
        by_source[item["locator"]].add(text)
        all_texts.add(text)
    return state["version"], by_source, all_texts


def poll_folder(portfolio: Portfolio, owner: str, folder: Path) -> dict:
    """Check only local files in the provided folder. No account, link or path from file content."""

    def summary(status, reason, files=0, failed=0):
        return {
            "status": status,
            "at": None if status == "unchecked" else datetime.now(UTC).isoformat(),
            "files": files,
            "failed": failed,
            "reason": reason,
        }

    if not owner or not owner.strip():
        raise ValueError("缺少已确认的本机身份")
    items = []
    versions = defaultdict(set)
    errors = conflicts = 0
    try:
        with _directory(folder) as fd:
            names = sorted(name for name in os.listdir(fd) if name.endswith(".json"))
            for name in names:
                try:
                    item = _load(fd, name)
                except (OSError, ValueError, RecursionError):
                    errors += 1
                    continue
                items.append(item)
                versions[item.locator].add(canonical_body(item.text))
    except FileNotFoundError:
        return summary("unchecked", "尚未设置本地投递目录")
    except (OSError, ValueError):
        return summary("incomplete", "本地投递目录不可用，请检查目录类型和读取权限")

    # Index the existing archive once per poll. Replaying an unchanged folder
    # costs one projection and never produces new receipts or duplicate links.
    if items:
        try:
            version, by_source, all_texts = _existing(portfolio, owner)
        except StoreError:
            return summary("incomplete", "本人收件箱暂不可用", len(names), len(names))
    for item in items:
        text = canonical_body(item.text)
        locator = item.locator
        for attempt in range(2):
            if text in by_source[locator]:
                break
            if by_source[locator] or len(versions[locator]) > 1:
                conflicts += 1
                break
            if text in all_texts:
                break
            values = item.model_dump()
            command = Capture(
                action="capture",
                request_id="local-" + fingerprint(values),
                expected_version=version,
                **values,
            )
            try:
                version = portfolio.submit(owner, command)["version"]
            except Conflict:
                # A person may have submitted a newer edition between reads.
                if attempt == 0:
                    try:
                        version, by_source, all_texts = _existing(portfolio, owner)
                    except StoreError:
                        errors += 1
                        break
                    continue
                errors += 1
            except (StoreError, ValueError):
                errors += 1
            else:
                by_source[locator].add(text)
                all_texts.add(text)
            break
    if errors or conflicts:
        notes = []
        if errors:
            notes.append(f"{errors} 份材料未能读取或保存，请核对文件及字段")
        if conflicts:
            notes.append(f"{conflicts} 份同出处正文有冲突，需手动核对版本")
        return summary("incomplete", "。".join(notes), len(names), errors + conflicts)
    return summary("checked", "已检查本地投递目录，未查询外部新闻", len(names))
