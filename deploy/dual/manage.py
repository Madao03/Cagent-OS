"""Offline administration and dedicated loopback service for the two-seat pilot."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import logging
import os
import socket
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FORMAT = "cagent-dual-preview-1"
VERSION = 1  # Operational layout, distinct from SQLite user_version.
STAMP = "dual-release.json"
PORT = 18431

# Every table created by an empty v2.1 application is part of its persistent
# contract. CREATE IF NOT EXISTS must not hide lost history on a restart.
REQUIRED = frozenset(
    [
        "alerts",
        "brief_decisions",
        "brief_deliveries",
        "brief_docs",
        "brief_feeds",
        "brief_lots",
        "brief_origins",
        "brief_plans",
        "brief_progress",
        "brief_quarantine",
        "brief_rechecks",
        "brief_reviews",
        "brief_wait_marks",
        "deliveries",
        "desk_changes",
        "desk_lots",
        "desk_read_marks",
        "desk_readers",
        "desk_watchlist",
        "g1_agenda",
        "g1_plan_checks",
        "g1_plan_events",
        "g1_plan_receipts",
        "g1_portfolio_days",
        "g1_position_details",
        "g2_actions",
        "g2_annotations",
        "g2_editions",
        "g2_feed_reads",
        "g2_news_checks",
        "g2_news_materials",
        "g2_receipts",
        "g2_workers",
        "g3_memory",
        "g3_reading",
        "g4_events",
        "g4_receipts",
        "g4_strategy_days",
        "g4b_events",
        "g4b_receipts",
        "g4b_repeats",
        "g4b_reviews",
        "g4c_archives",
        "g4c_choices",
        "g4c_trials",
        "notebook_events",
        "notebook_receipts",
        "paper_events",
        "paper_receipts",
        "portfolio_events",
        "portfolio_receipts",
        "runs",
        "strategy_alerts",
        "task_events",
        "tasks",
        "workspace",
    ]
)
LESSON = {"p2b_lessons", "p2b_lesson_events"}


def event(action, **fields):
    # Only pass fixed event codes, count/status values and exception class names.
    print(
        json.dumps({"at": datetime.now(UTC).isoformat(), "event": action, **fields}),
        flush=True,
    )


def require(ok):
    if not ok:
        raise ValueError("invalid private workspace or incompatible version")


def location(value):
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts and not path.is_symlink())
    path = path.parent.resolve(strict=True) / path.name
    require(not path.is_relative_to(REPO) and path.name not in {"", ".", ".."})
    return path


def identify(base, kind):
    file = base / STAMP
    require(
        base.is_dir()
        and base.stat().st_uid == os.geteuid()
        and not base.stat().st_mode & 0o077
    )
    require(file.is_file() and not file.is_symlink() and file.stat().st_size < 1024)
    meta = json.loads(file.read_bytes())
    require(
        meta["format"] == FORMAT and meta["version"] == VERSION and meta["kind"] == kind
    )
    return meta


def objects(db, kind):
    return {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type=?", (kind,))
    }


def read_only(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def ready_db(root, identity, *, fresh=False, legacy=False):
    from cagent_os.research.dual_members import ACCOUNTS, inspect_root
    from cagent_os.research.store import _validate

    require(inspect_root(root) == identity)
    with read_only(root / ACCOUNTS) as db:
        require(db.execute("PRAGMA user_version").fetchone() == (0,))
        require(
            {"users", "invitation_codes", "membership", "private_space"}
            <= objects(db, "table")
        )
        require({"invited_member", "membership_revocation"} <= objects(db, "trigger"))
        require(
            db.execute("SELECT workspace_id FROM private_space").fetchall()
            == [(identity,)]
        )
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
    with read_only(root / "desk" / "research.db") as db:
        # Reuse the research store's version, identity and integrity checks
        # without opening a writer or marking interrupted tasks.
        _validate(db, identity)
        if fresh:
            return
        tables = objects(db, "table")
        require(REQUIRED <= tables)
        if legacy and not (LESSON & tables):
            return
        require(LESSON <= tables)
        for table, fields in (
            ("p2b_lessons", "owner example number created comparison"),
            ("p2b_lesson_events", "owner example number seq at action reason result"),
        ):
            columns = [
                r[1] for r in db.execute("SELECT * FROM pragma_table_info(?)", (table,))
            ]
            require(columns == fields.split())


def workspace(base):
    identity = identify(base, "active")["workspace"]
    root = base / "workspace"
    ready_db(root, identity)
    return root


async def migrate(root, identity, *, fresh, legacy):
    from cagent_os.research.dual import create_dual_app

    # Apply the application's own additive module initializers. Only run against
    # a new workspace or a newly restored, still-disabled staging copy.
    ready_db(root, identity, fresh=fresh, legacy=legacy)
    app = create_dual_app(root)
    async with app.router.lifespan_context(app):
        require(app.state.members.ready())
    ready_db(root, identity)


def publish(target, action, origin=None):
    from cagent_os.research.dual_backup import backup_workspace, restore_workspace
    from cagent_os.research.dual_members import Members, inspect_root

    require(not target.exists())
    if origin is not None:
        require(not target.is_relative_to(origin))
    # Failed initialization, migration or restore leaves no published target.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".dual-preview-") as tmp:
        stage = Path(tmp)
        kind = "active"
        root = stage / "workspace"
        if action == "backup":
            src = workspace(origin)
            identity = inspect_root(src)
            backup_workspace(src, stage / "snapshot")
            kind = "snapshot"
        else:
            legacy = False
            if action == "init":
                with Members.initialize(root):
                    pass  # Never print pending codes in the service journal.
                identity = inspect_root(root)
            else:
                info = identify(origin, "snapshot")
                identity = info["workspace"]
                # Only older backup envelopes predate this schema marker.
                legacy = "research_schema" not in info
                require(legacy or info["research_schema"] == "2.1")
                restore_workspace(origin / "snapshot", root)
            asyncio.run(migrate(root, identity, fresh=action == "init", legacy=legacy))
        (stage / STAMP).write_text(
            json.dumps(
                {
                    "format": FORMAT,
                    "version": VERSION,
                    "kind": kind,
                    "workspace": identity,
                    **({"research_schema": "2.1"} if kind == "snapshot" else {}),
                }
            ),
            encoding="utf-8",
        )
        require(not target.exists() and not target.is_symlink())
        stage.rename(target)
    event(action, layout=VERSION)


def serve(root, port):
    import uvicorn

    from cagent_os.research.dual import create_dual_app
    from cagent_os.research.dual_members import MARKER

    with (root / MARKER).open("rb") as marker, socket.socket() as listener:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        listener.bind(("127.0.0.1", port))
        app = create_dual_app(root)

        @app.middleware("http")
        async def record_failures(request, call_next):
            response = await call_next(request)
            if response.status_code >= 500:
                event("unavailable", status=response.status_code)
            return response

        server = uvicorn.Server(
            uvicorn.Config(
                app,
                workers=1,
                proxy_headers=False,
                access_log=False,
                log_config=None,
                server_header=False,
                lifespan="on",
            )
        )
        event("binding", port=listener.getsockname()[1], layout=VERSION)
        asyncio.run(server.serve(sockets=[listener]))
        require(server.started)
        event("stopped")


def main():
    parser = argparse.ArgumentParser(description="CagentOS dedicated dual preview")
    parser.add_argument(
        "--state",
        type=location,
        required=True,
        help="private absolute directory outside checkout",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    commands.add_parser("serve").add_argument("--port", type=int, default=PORT)
    commands.add_parser("backup").add_argument("destination", type=location)
    commands.add_parser("restore").add_argument("snapshot", type=location)
    commands.add_parser("check")
    args = parser.parse_args()
    require(sys.flags.isolated and sys.flags.dont_write_bytecode)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="dual-runtime-") as temp:
        os.chdir(temp)
        os.environ.clear()
        os.environ.update(
            HOME=temp, PYTHON_DOTENV_DISABLED="1", LANG="C.UTF-8", PATH=os.defpath
        )
        sys.path.insert(0, str(REPO / "src"))
        # Suppress raw framework exception text and access logs.
        logging.disable(logging.CRITICAL)
        from cagent_os.research.desk_demo import _local_sockets_only

        sys.addaudithook(_local_sockets_only)
        if args.command == "init":
            publish(args.state, "init")
        elif args.command == "backup":
            publish(args.destination, "backup", args.state)
        elif args.command == "restore":
            publish(args.state, "restore", args.snapshot)
        elif args.command == "check":
            workspace(args.state)
            event("layout_ok", layout=VERSION)
        else:
            require(0 <= args.port <= 65535)
            serve(workspace(args.state), args.port)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        event("stopped")
    except Exception as exc:  # noqa: BLE001 - never expose exception text in service logs
        event("failed", reason=type(exc).__name__)
        raise SystemExit(1) from None
