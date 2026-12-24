"""Local-only candidate of the invitation workbench. No demo identity endpoint."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import getpass
import os
import sqlite3
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from cagent_os.auth import AuthError
from cagent_os.interfaces.http.routes_brief import enable_brief
from cagent_os.interfaces.http.routes_daily import router as daily_router
from cagent_os.interfaces.http.routes_goal01 import enable_goal
from cagent_os.interfaces.http.routes_lookup import router as lookup_router
from cagent_os.interfaces.http.routes_members import enable_members
from cagent_os.interfaces.http.routes_notebook import router as notebook_router
from cagent_os.interfaces.http.routes_paper import router as paper_router
from cagent_os.interfaces.http.routes_portfolio import router as portfolio_router
from cagent_os.interfaces.http.routes_research import mount_research

from .dual_health import enable_health
from .dual_members import MARKER, SEATS, Members, inspect_root, root_path
from .store import Conflict, StoreError

DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "temp" / "goal04d"


def create_dual_app(
    root: Path, *, clock=None, interval=1800, market_factory=None, collector=None
):
    clock = clock or (lambda: datetime.now(UTC))
    root = root_path(root)
    if not root.exists():
        with Members.initialize(root, clock=clock):
            pass
    identity = inspect_root(root)

    @asynccontextmanager
    async def lifespan(app):
        with Members(root, clock=clock) as members:
            app.state.members = members
            try:
                yield
            finally:
                del app.state.members

    app = FastAPI(
        title="CagentOS · 双人内测",
        version="2.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.dual_root = root
    app.state.dual_clock = clock
    app.state.decision_demo = False
    app.state.execution_demo = False
    app.state.validation_demo = False
    app.state.g2_apple_ai = False

    @app.get("/")
    def home():
        return RedirectResponse("/workbench")

    enable_members(app)
    enable_health(app)
    mount_research(app, workspace=(root / "desk", identity))
    for router in (
        notebook_router,
        paper_router,
        lookup_router,
        portfolio_router,
        daily_router,
    ):
        app.include_router(router)
    enable_brief(
        app,
        symbols=("NASDAQ:MU", "NASDAQ:AMD") if collector else (),
        collector=collector,
        interval=interval,
        receipts=[],
    )
    enable_goal(app, root, market_factory, interval, True, clock, public_sources=False)
    return app


def _show_codes(members, slot=None):
    pending = members.pending()
    if pending:
        print("仅供本机测试，请勿转发。每位研究者使用不同的邀请码注册。")
    for number, (code, expiry) in pending.items():
        if slot is not None and slot != number:
            continue
        print(f"名额 {number} · 有效至 {expiry.astimezone(UTC):%Y-%m-%d %H:%M} UTC")
        print("本机一次性邀请码", code, flush=True)
    if not pending:
        print("当前没有可用邀请码。已注册的用户可直接登录，过期名额由维护者补发。")


def _maintenance(args, root):
    if args.init and root.exists():
        raise Conflict("该目录已存在，请用 --codes 查看有效名额，或使用新目录初始化")
    with Members.initialize(root) if args.init else Members(root) as members:
        if args.init or args.codes:
            _show_codes(members)
        elif args.reset_pin:
            if not sys.stdin.isatty():
                raise AuthError("请在本机交互式终端重设 PIN")
            pin = getpass.getpass("请本人输入新的 6 位 PIN（不回显） ")
            if pin != getpass.getpass("请再次输入新的 PIN "):
                raise AuthError("两次输入不一致")
            members.reset_pin(args.reset_pin, pin)
            print("PIN 已重设。旧会话失效，原停用状态保留。")
        else:
            for action in ("issue", "reissue", "revoke"):
                slot = getattr(args, action)
                if slot is not None:
                    members.manage_invite(action, slot)
                    if action == "revoke":
                        print(f"名额 {slot} 的未使用邀请码已作废。")
                    else:
                        _show_codes(members, slot)
                    break


def main():
    from .desk_demo import _local_sockets_only, _serve

    parser = argparse.ArgumentParser(description="CagentOS 双人工作台 · 仅限本机离线")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--disable", metavar="USER")
    mode.add_argument("--enable", metavar="USER")
    mode.add_argument("--backup", type=Path, metavar="NEW_DIRECTORY")
    mode.add_argument("--restore", type=Path, metavar="SNAPSHOT")
    mode.add_argument(
        "--init", action="store_true", help="在全新专用目录创建两个内测名额"
    )
    mode.add_argument(
        "--codes", action="store_true", help="仅在维护者本机显示未用有效码"
    )
    for action in ("issue", "reissue", "revoke"):
        mode.add_argument("--" + action, type=int, choices=range(1, SEATS + 1))
    mode.add_argument(
        "--reset-pin", metavar="USER", help="交互式重设本人 PIN，旧会话失效"
    )
    args = parser.parse_args()
    os.umask(0o077)
    sys.addaudithook(_local_sockets_only)
    maintenance = (
        args.init
        or args.codes
        or args.issue
        or args.reissue
        or args.revoke
        or args.reset_pin is not None
    )
    if maintenance and not args.root:
        parser.error("成员维护须用 --root 指定独立内测目录")
    root = root_path(args.root or DEFAULT_ROOT)
    if maintenance:
        try:
            _maintenance(args, root)
        except (Conflict, AuthError) as exc:
            parser.error(str(exc))
        return 0
    if args.backup or args.restore:
        from .dual_backup import backup_workspace, restore_workspace

        if args.backup:
            backup_workspace(root, args.backup)
            print("已完成独立备份与校验。请将备份按私人数据保管。")
        else:
            if not args.root:
                parser.error("恢复需要用 --root 明确指定一个新目录")
            restore_workspace(args.restore, root)
            print("已恢复至新目录。所有账号保持停用，核对成员后逐一启用。")
        return 0
    if args.disable or args.enable:
        with Members(root) as members:
            members.set_disabled(args.disable or args.enable, bool(args.disable))
        print("账号状态已更新。")
        return 0
    with Members.initialize(root) as members, (root / MARKER).open("rb") as marker:
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("双人工作台已在运行，请回到原窗口或使用原终端中的本机网址。")
            return 0
        _show_codes(members)
        app = create_dual_app(root)
        with tempfile.TemporaryDirectory(prefix="cagent-04d-") as work:
            os.chdir(work)
            os.environ["HOME"] = work
            asyncio.run(_serve(app, None, open_browser=not args.no_browser))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        pass
    except (
        AuthError,
        StoreError,
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
    ) as exc:
        print(
            "未能打开本机工作台。请检查独立目录或已运行的窗口。",
            type(exc).__name__,
            file=sys.stderr,
        )
        raise SystemExit(1) from None
