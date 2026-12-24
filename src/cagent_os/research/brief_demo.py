"""Isolated opt-in host for the active holding brief. No production credentials."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import os
import re
import secrets
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .active_brief import PILOT, PILOT_TASK, BriefStore, Monitor
from .desk_demo import _local_sockets_only, _serve, create_demo_app
from .portfolio import Position
from .store import ResearchStore, StoreError

ROOT = Path(__file__).resolve().parents[3]
MARKER = ".active-brief-v01"


def seed_active(store: ResearchStore):
    active = BriefStore(store)
    day = datetime.now(UTC)
    for user, threshold, thesis in (
        ("demo-a", "20", PILOT["thesis"]),
        ("demo-b", "12", "若总营收保持环比增长且不低于我的观察线，继续观察产品组合。"),
    ):
        active.desk.mutate(
            user,
            {"action": "checkpoint", "request_id": "first-day"},
            day - timedelta(days=2),
        )
        active.desk.mutate(
            user,
            {
                "action": "watch",
                "instrument": "NASDAQ:MU",
                "label": "美光",
                "group_name": "存储",
                "request_id": "watch-mu",
            },
            day,
        )
        store.create_task(
            user,
            PILOT_TASK,
            {
                "kind": "manual",
                "instrument": "NASDAQ:MU",
                "lot": "观察仓",
                "question": "AI 存储需求有没有转化为收入？",
                "judgment": thesis,
            },
            "pilot-task",
        )
        active.portfolio.submit(
            user,
            Position(
                action="position",
                request_id="seed-holding",
                expected_version=0,
                instrument="NASDAQ:MU",
                label="美光 · 模拟持仓",
                lot="观察仓",
                quantity="10" if user == "demo-a" else "5",
                currency="USD",
                as_of=day - timedelta(days=2),
            ),
        )
        active.bind(
            user,
            Monitor(
                task_id=PILOT_TASK,
                symbol="NASDAQ:MU",
                holding=True,
                topic="revenue",
                fiscal_quarter=PILOT["fiscal_quarter"],
                threshold=threshold,
            ),
            datetime.fromisoformat(PILOT["confirmed_at"]),
            demo=user == "demo-a",
        )


def create_brief_app(
    root: Path,
    *,
    symbols=("NASDAQ:MU",),
    collector=None,
    interval=1800,
    seed=True,
    receipts=None,
):
    """Only an explicitly marked lab can be reopened; never accept an old desk path."""
    root = Path(root)
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("需要专用的绝对路径")
    marker = root / MARKER
    if not root.exists():
        root.mkdir(mode=0o700)
        marker.write_text("cagent-v01", encoding="ascii")
    if (
        marker.is_symlink()
        or not marker.is_file()
        or marker.read_text(encoding="ascii") != "cagent-v01"
    ):
        raise ValueError("只允许主动日报的专用目录")
    from cagent_os.interfaces.http.routes_brief import enable_brief

    app, key = create_demo_app(
        root / "lab", lab=True, initializer=seed_active if seed else lambda _: None
    )
    enable_brief(
        app, symbols=symbols, collector=collector, interval=interval, receipts=receipts
    )
    return app, key


def main():
    parser = argparse.ArgumentParser(
        description="本机主动持仓日报 · 仅公开 SEC 与模拟计划"
    )
    parser.add_argument("--root", type=Path, default=ROOT / "temp" / "active-daily-v01")
    parser.add_argument(
        "--issuer", action="append", help="公开发行人，如 NASDAQ:MU，可指定多次"
    )
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--empty", action="store_true", help="新目录不预置演练计划")
    args = parser.parse_args()
    symbols = tuple(dict.fromkeys(args.issuer or ["NASDAQ:MU"]))
    if not all(
        re.fullmatch(r"(NASDAQ|NYSE|AMEX):[A-Z][A-Z0-9.-]{0,11}", x) for x in symbols
    ):
        parser.error("请指定含交易所的公开代码")
    fd = None
    with tempfile.TemporaryDirectory(prefix="cagent-brief-home-") as home:
        os.environ.clear()
        os.environ.update(
            HOME=home, PATH=os.defpath, LANG="en_US.UTF-8", PYTHON_DOTENV_DISABLED="1"
        )
        os.chdir(home)
        sys.addaudithook(_local_sockets_only)
        try:
            # Check only this launcher's own path, never open the pre-existing lab.
            if (
                args.root.exists()
                and (args.root / MARKER).is_file()
                and not args.root.is_symlink()
            ):
                fd = os.open(args.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print("主动日报已在运行，请回到原浏览器，或使用原终端里的链接。")
                    return 0
            app, key = create_brief_app(args.root, symbols=symbols, seed=not args.empty)
            if fd is None:
                fd = os.open(args.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(64)
            print(
                "主动持仓日报 v0.1 · SEC 公开原件与合成观察计划。仅本机运行。",
                flush=True,
            )
            asyncio.run(_serve(app, key, open_browser=not args.no_browser))
        except (OSError, ValueError, StoreError, RuntimeError) as exc:
            print(f"无法启动日报：{exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            pass
        finally:
            if fd is not None:
                os.close(fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
