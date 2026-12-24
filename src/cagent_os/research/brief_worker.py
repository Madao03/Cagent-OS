"""Separate the read-only source process from the loopback-only workbench."""

from __future__ import annotations

import json
import os
import subprocess
import sys


def fetch_public(symbol, cursor, *, since=None, until=None):
    # Deliberately no environment inheritance or user-supplied command, host or URL.
    try:
        result = subprocess.run(
            [sys.executable, "-IB", "-m", "cagent_os.research.public_feed"],
            input=json.dumps(
                {"symbol": symbol, "cursor": cursor, "since": since, "until": until}
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd="/",
            env={
                "LANG": "en_US.UTF-8",
                "PATH": os.defpath,
                "PYTHON_DOTENV_DISABLED": "1",
            },
            timeout=50,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        raise TimeoutError("SEC 取证进程超时或未能启动") from None
    page = json.loads(result.stdout)
    if result.returncode or "error" in page:
        raise ConnectionError(page.get("error", "SEC 读取失败"))
    return page


def model_mailbox(store):
    """Local opt-in handoff for the synthetic case only; no model tokens or requests over HTTP.

    The private operator directory is a trusted input like a local model backend.
    Response binding verifies the reviewed input, not the identity of a file's author.
    """
    import stat

    root = store.store.root.parent.parent
    path = root / "model-jobs"
    path.mkdir(mode=0o700, exist_ok=True)
    if (
        path.is_symlink()
        or path.stat().st_uid != os.getuid()
        or path.stat().st_mode & 0o077
    ):
        return
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        for envelope in store.pending_jobs():
            key = envelope["binding"]
            try:
                handle = os.open(
                    key + ".request.json",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=fd,
                )
            except FileExistsError:
                pass
            else:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(envelope, stream, ensure_ascii=False, indent=2)
            try:
                handle = os.open(
                    key + ".response.json",
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=fd,
                )
                with os.fdopen(handle, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_size > 16384
                        or info.st_uid != os.getuid()
                        or info.st_nlink != 1
                    ):
                        continue
                    candidate = json.loads(stream.read(16385))
                if isinstance(candidate, dict) and candidate.get("binding") == key:
                    store.receipts[key] = candidate
                    store.apply_receipts()
            except (OSError, ValueError, RecursionError):
                continue
    finally:
        os.close(fd)
