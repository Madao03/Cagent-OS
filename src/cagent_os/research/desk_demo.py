"""Loopback-only Cagent workbench with two synthetic research identities."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from cagent_os.auth.jwt_utils import create_access_token
from cagent_os.interfaces.http.routes_market import router as market_router
from cagent_os.interfaces.http.routes_research import mount_research
from cagent_os.research.market_demo import seed_market
from cagent_os.research.market_store import MarketStore
from cagent_os.research.service import ResearchSession, command_schema
from cagent_os.research.store import ResearchStore, StoreError

WORKSPACE = "cagent-workbench-synthetic-v1"
MARKER = ".cagent-workbench-demo"
FIXTURES = Path(__file__).resolve().parents[3] / "examples" / "phase1"


class UnlockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: Literal["a", "b"]
    key: str = Field(max_length=160)


def _period(start: date) -> dict:
    quarter = (start.month - 1) // 3 + 1
    following = date(
        start.year + int(quarter == 4), quarter * 3 + 1 if quarter < 4 else 1, 1
    )
    return {
        "fiscal_quarter": f"FY{start.year}Q{quarter}",
        "start": start.isoformat(),
        "end": (following - timedelta(days=1)).isoformat(),
    }


def _times(start: datetime) -> dict:
    return {
        "published_at": start,
        "received_at": start + timedelta(seconds=10),
        "available_at": start + timedelta(seconds=20),
    }


def seed(store: ResearchStore) -> None:
    """Build an initial fixture once. Reopening an existing demo preserves local changes."""
    from cagent_os.research.desk_store import DeskStore

    desk = DeskStore(store)
    now = datetime.now(UTC)
    mu = json.loads((FIXTURES / "mu.json").read_text(encoding="utf-8"))
    btc = json.loads((FIXTURES / "btc.json").read_text(encoding="utf-8"))

    this_period = _period(date(now.year, ((now.month - 1) // 3) * 3 + 1, 1))
    next_period = _period(date.fromisoformat(this_period["end"]) + timedelta(days=1))
    # Always select a completed UTC week, including when opened on Monday morning.
    anchor = now - timedelta(hours=3)
    week_end = datetime.combine(
        anchor.date() - timedelta(days=anchor.weekday()), time.min, UTC
    )
    week_start = week_end - timedelta(days=7)
    spot = {
        **btc["spot"],
        **_times(now - timedelta(hours=2)),
        "opened_at": week_start,
        "ends_at": week_end,
        "observed_at": now - timedelta(hours=2),
    }
    latest_gap = {
        **btc["perp"],
        **_times(now - timedelta(hours=1)),
        "revision": 4,
        "opened_at": week_start,
        "ends_at": week_end,
    }
    gaap = {**mu["gaap"], **_times(now - timedelta(days=1)), "period": this_period}
    table = {**mu["table"], **_times(now - timedelta(hours=5)), "period": this_period}
    next_table = {
        **table,
        **_times(now - timedelta(hours=3)),
        "period": next_period,
        "source_id": "SIM-MU-NEXT",
        "revision": 1,
        "locator": "模拟指引表 / 下一财季",
        "rows": [{**table["rows"][1], "low": "56", "high": "58"}],
    }

    watchlist = [
        ("BTC/USD:spot", "BTC 现货", "主流币"),
        ("NASDAQ:MU", "美光", "半导体"),
        ("NASDAQ:NVDA", "英伟达", "半导体"),
        ("NASDAQ:CRWV", "CoreWeave", "算力"),
    ]
    for actor in ("a", "b"):
        owner = f"demo-{actor}"
        user = ResearchSession(store, owner)
        desk.mutate(
            owner,
            {"action": "checkpoint", "request_id": "demo-checkpoint"},
            now - timedelta(days=2),
        )
        for i, (instrument, label, group) in enumerate(watchlist):
            desk.mutate(
                owner,
                {
                    "action": "watch",
                    "instrument": instrument,
                    "label": label,
                    "group_name": group,
                    "request_id": f"demo-watch-{i}",
                },
                now,
            )

        plan = {**mu["plan_" + actor], "period": this_period}
        cases = [
            (
                "btc-core",
                "底仓",
                {**btc["plan"], "week_start": week_start.date()},
                (spot, latest_gap),
            ),
            ("mu-core", "底仓", plan, (gaap, table)),
            ("mu-add", "增量仓", plan, (gaap,)),
            ("mu-next", "下一财季", {**plan, "period": next_period}, (next_table,)),
        ]
        for task_id, lot, spec, sources in cases:
            state = user.execute(
                command_schema.validate_python(
                    {
                        "action": "create",
                        "task_id": task_id,
                        "request_id": "demo-create",
                        "spec": spec,
                    }
                )
            )
            desk.mutate(
                owner,
                {
                    "action": "label",
                    "task_id": task_id,
                    "lot": lot,
                    "request_id": f"demo-label-{task_id}",
                },
                now,
            )
            for idx, source in enumerate(sources):
                active = user.execute(
                    command_schema.validate_python(
                        {
                            "action": "start",
                            "task_id": task_id,
                            "request_id": f"demo-start-{idx}",
                            "expected_version": state["version"],
                        }
                    )
                )
                state = user.execute(
                    command_schema.validate_python(
                        {
                            "action": "submit",
                            "task_id": task_id,
                            "request_id": f"demo-check-{idx}",
                            "expected_version": active["version"],
                            "run_id": active["run_id"],
                            "evidence": source,
                            "as_of": source["available_at"],
                        }
                    )
                )


def _workspace(root: Path, initializer=seed) -> Path:
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("演练目录须为绝对路径，且不能是符号链接")
    workspace = root / "workspace"
    marker = workspace / MARKER
    if root.exists():
        if (
            not root.is_dir()
            or workspace.is_symlink()
            or marker.is_symlink()
            or not marker.is_file()
            or marker.stat().st_size != len(WORKSPACE)
        ):
            raise ValueError("已有目录缺少专用演练标识，请指定一个尚未存在的新目录")
        if marker.read_text(encoding="ascii") != WORKSPACE:
            raise ValueError("演练标识不符")
    else:
        # Publish the database and marker only after all fixture commands succeed.
        # Use an exclusive directory to avoid overwriting another workspace.
        root.mkdir(mode=0o700)
        try:
            with TemporaryDirectory(dir=root) as tmp:
                staged = Path(tmp) / "workspace"
                with ResearchStore.create(staged, WORKSPACE) as store:
                    initializer(store)
                (staged / MARKER).write_text(WORKSPACE, encoding="ascii")
                staged.rename(workspace)
        except BaseException:
            if not any(root.iterdir()):
                root.rmdir()
            raise
    return workspace


def create_demo_app(
    root: Path | None = None, *, lab: bool = False, initializer=seed
) -> tuple[FastAPI, str]:
    """Create the standalone synthetic API. Never mount its unlock route on the normal application."""
    if os.environ.get("JWT_SECRET_KEY", "").strip():
        raise ValueError(
            "演练不能使用已有服务的签名密钥，请通过 open_workbench.command 启动"
        )
    tmp = TemporaryDirectory(prefix="cagent-desk-") if root is None else None
    try:
        directory = _workspace(
            Path(tmp.name) / "desk" if tmp else Path(root), initializer
        )
    except BaseException:
        if tmp:
            tmp.cleanup()
        raise
    unlock_key = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            # Rebuild the fixed replay in an isolated SQLite file on every start.
            # Neither a user's DB nor an existing demo DB is used for price data.
            with (
                TemporaryDirectory(prefix="cagent-market-") as folder,
                MarketStore(Path(folder) / "market.db") as market,
            ):
                seed_market(market)
                _app.state.market = market
                try:
                    yield
                finally:
                    del _app.state.market
        finally:
            if tmp:
                tmp.cleanup()

    app = FastAPI(
        title="CagentOS 工作台演练",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    mount_research(app, workspace=(directory, WORKSPACE))
    app.include_router(market_router)
    if lab:
        from cagent_os.interfaces.http.routes_daily import router as daily_router
        from cagent_os.interfaces.http.routes_lookup import router as lookup_router
        from cagent_os.interfaces.http.routes_notebook import router as notebook_router
        from cagent_os.interfaces.http.routes_paper import router as paper_router
        from cagent_os.interfaces.http.routes_portfolio import (
            router as portfolio_router,
        )

        app.include_router(notebook_router)
        app.include_router(paper_router)
        app.include_router(lookup_router)
        app.include_router(portfolio_router)
        app.include_router(daily_router)

    @app.post("/api/v2/research/demo/session")
    def unlock(body: UnlockRequest, response: Response) -> dict:
        if not secrets.compare_digest(body.key.encode(), unlock_key.encode()):
            raise HTTPException(403, "请使用本次启动时生成的演练链接")
        # Use a unique subject namespace; only these two fixture identities can be issued.
        token = create_access_token(
            user_id=f"demo-{body.actor}",
            username="甲" if body.actor == "a" else "乙",
            expires_in_seconds=8 * 3600,
        )
        response.headers["Cache-Control"] = "no-store"
        result = {"token": token, "actor": body.actor, "market": True, "lab": lab}
        if getattr(app.state, "decision_demo", False) or getattr(
            app.state, "execution_demo", False
        ):
            result["decision_demo"] = True
        if getattr(app.state, "validation_demo", False):
            result["validation_demo"] = True
        return result

    return app, unlock_key


def _local_sockets_only(event: str, args: tuple) -> None:
    if event in {"socket.connect", "socket.bind", "socket.sendto"}:
        address = args[-1]
        if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "::1"}:
            raise RuntimeError("演练进程仅允许回环地址")
    if event == "socket.getaddrinfo" and args[0] not in {
        None,
        "127.0.0.1",
        "::1",
        "localhost",
    }:
        raise RuntimeError("演练进程不解析外部地址")


async def _serve(app: FastAPI, key: str | None, open_browser: bool) -> None:
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app, access_log=False, log_level="warning", proxy_headers=False
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started and not task.done():
                await asyncio.sleep(0.025)
            if server.started:
                url = f"http://127.0.0.1:{port}/workbench"
                if key is not None:
                    url += f"#demo={key}"
                label = (
                    "仅本机可用的合成演练"
                    if key is not None
                    else "双人工作台 · 仅本机离线内测"
                )
                print(f"{label}，按 Ctrl+C 关闭。\n{url}", flush=True)
                if open_browser:
                    try:
                        if sys.platform == "darwin":
                            await asyncio.to_thread(
                                subprocess.run, ["/usr/bin/open", url], check=True
                            )
                        else:
                            import webbrowser

                            await asyncio.to_thread(webbrowser.open, url)
                    except (OSError, subprocess.SubprocessError):
                        print("请在本机浏览器打开上方链接。", file=sys.stderr)
            await task
            if not server.started:
                raise RuntimeError("演练服务未能启动")
        finally:
            server.should_exit = True


def main() -> int:
    parser = argparse.ArgumentParser(description="启动只含合成数据的本地 Cagent 工作台")
    parser.add_argument(
        "--root", type=Path, help="首次须为尚未存在的专用绝对路径；以后可重开"
    )
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--lab", action="store_true", help="打开本地个人投研演练的今日页"
    )
    args = parser.parse_args()
    # This entry point owns its process. Both token signing and network access
    # are independent of the developer's normal accounts and service config.
    with TemporaryDirectory(prefix="cagent-desk-home-") as home:
        os.environ.clear()
        os.environ.update(
            HOME=home, PATH=os.defpath, LANG="en_US.UTF-8", PYTHON_DOTENV_DISABLED="1"
        )
        os.chdir(home)
        sys.addaudithook(_local_sockets_only)
        try:
            app, key = create_demo_app(args.root, lab=args.lab)
            # Install a fresh signing key in this isolated server process before it accepts requests.
            os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(64)
            asyncio.run(_serve(app, key, open_browser=not args.no_browser))
        except (OSError, ValueError, StoreError, RuntimeError) as exc:
            print(f"无法启动演练：{exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
