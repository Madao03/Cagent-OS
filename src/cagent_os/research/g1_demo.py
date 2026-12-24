"""Personal workbench with a separate data root, fixed public feeds and simulated positions."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import secrets
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .active_brief import PILOT_TASK
from .brief_demo import seed_active
from .desk_demo import _local_sockets_only, _serve, create_demo_app
from .desk_store import DeskStore
from .g1_agenda import Agenda, DatedItem
from .g1_market import metadata
from .g1_plans import CreatePlan, Plans
from .g1_portfolio import G1Portfolio, PortfolioUpdate
from .store import StoreError

ROOT = Path(__file__).resolve().parents[3]
MARKER = ".cagent-goal01"
IDENTITY = "local-discovery-v1"
VALIDATION_ID = "isolated-strategy-validation-04c"


def seed_goal(store):
    seed_active(store)
    book = G1Portfolio(store)
    desk = DeskStore(store)
    agenda = Agenda(store)
    plans = Plans(store)
    now = datetime.now(UTC)
    day = now.date()
    for owner in ("demo-a", "demo-b"):
        a = owner == "demo-a"
        for index, (sym, label, group) in enumerate(
            [
                ("NASDAQ:NVDA", "英伟达", "算力"),
                ("NASDAQ:AMD", "AMD", "算力"),
                ("OKX:BTC-USDT", "比特币", "加密现货"),
                ("NASDAQ:SOXX", "半导体 ETF", "行业参照"),
            ]
        ):
            desk.mutate(
                owner,
                {
                    "action": "watch",
                    "instrument": sym,
                    "label": label,
                    "group_name": group,
                    "request_id": f"watch-{index}",
                },
                now,
            )
        rows = [
            ("NASDAQ:MU", "美光", "观察仓", "10" if a else "5", "USD", "210"),
            ("NASDAQ:NVDA", "英伟达", "底仓", "16" if a else "7", "USD", "158"),
            ("CASH:USD", "美元现金", "现金", "5800" if a else "2400", "USD", None),
            (
                "OKX:BTC-USDT",
                "比特币",
                "现货",
                "0.025" if a else "0.01",
                "USDT",
                "68000",
            ),
        ]
        book.submit(
            owner,
            PortfolioUpdate(
                request_id="starter",
                expected_version=1,
                format="json",
                content=json.dumps(
                    [
                        {
                            "instrument": s,
                            "label": l,
                            "lot": lot,
                            "quantity": q,
                            "currency": ccy,
                            "cost_price": c,
                            "as_of": (now - timedelta(days=1)).isoformat(),
                        }
                        for s, l, lot, q, ccy, c in rows
                    ]
                ),
            ),
        )
        lots = {
            p["instrument"]: p["lot_id"]
            for p in book.snapshot(owner, {}, now=now)["positions"]
        }
        tasks = [
            (
                "g1-nvda",
                "NASDAQ:NVDA",
                "底仓",
                "新增订单能否按期转成收入？",
                "核对交付节奏与客户资本开支。",
            ),
            (
                "g1-btc",
                "OKX:BTC-USDT",
                "现货",
                "周线收盘能否确认突破？",
                "只跟踪 OKX 现货的 UTC 完整周线。",
            ),
        ]
        for tid, sym, lot, q, view in tasks:
            store.create_task(
                owner,
                tid,
                {
                    "kind": "manual",
                    "instrument": sym,
                    "lot": lot,
                    "question": q,
                    "judgment": view,
                },
                "s-" + tid,
            )
        for i, (
            tid,
            sym,
            price,
            relation,
            period,
            thesis,
            invalid,
            question,
        ) in enumerate(
            [
                (
                    PILOT_TASK,
                    "NASDAQ:MU",
                    "240" if a else "200",
                    "touch_below",
                    "1d",
                    "关注 HBM 出货能否支撑利润率。",
                    "客户验收推迟，重新评估兑现期。",
                    "比较业务单元收入与库存，寻找需求反证。",
                ),
                (
                    "g1-btc",
                    "OKX:BTC-USDT",
                    "90000" if a else "100000",
                    "close_above",
                    "1w",
                    "周收盘确认后再核对量能。",
                    "盘中越线不确认。",
                    "对照周成交量与前期高点。",
                ),
            ]
        ):
            plans.submit(
                owner,
                CreatePlan(
                    request_id=f"initial-{i}",
                    expected_version=i,
                    action="create",
                    task_id=tid,
                    instrument=sym,
                    lot_id=lots[sym],
                    threshold=price,
                    relation=relation,
                    period=period,
                    expires_at=now + timedelta(days=60),
                    thesis=thesis,
                    invalidation=invalid,
                    next_question=question,
                ),
                {sym: metadata(sym)},
                now=now,
            )
        for i, (tid, kind, due, title) in enumerate(
            [
                (
                    PILOT_TASK,
                    "todo",
                    day,
                    "核对 HBM 出货与存储价格，能否解释本季收入变化？",
                ),
                (
                    "g1-nvda",
                    "review",
                    day + timedelta(days=3),
                    "回看交付进度，确认哪些订单仍需验收",
                ),
            ]
        ):
            agenda.submit(
                owner,
                DatedItem(
                    action="add",
                    request_id=f"agenda-{i}",
                    expected_version=i,
                    title=title,
                    kind=kind,
                    due=due,
                    task_id=tid,
                ),
                now=now,
            )


def create_goal_app(
    root: Path,
    *,
    market_factory=None,
    collector=None,
    interval=1800,
    offline=False,
    seed=True,
    apple_ai=False,
    decision_demo=False,
    execution_demo=False,
    validation_demo=False,
    clock=None,
):
    from cagent_os.interfaces.http.routes_brief import enable_brief
    from cagent_os.interfaces.http.routes_goal01 import enable_goal

    if not root.is_absolute() or root.is_symlink():
        raise ValueError("请使用独立的本机绝对路径")
    from . import g4_demo, g4b_demo

    if sum((decision_demo, execution_demo, validation_demo)) > 1:
        raise ValueError("每个目录只允许一种演练")
    exercise = g4b_demo if execution_demo else g4_demo if decision_demo else None
    identity = (
        exercise.IDENTITY
        if exercise
        else VALIDATION_ID
        if validation_demo
        else IDENTITY
    )
    if validation_demo:
        offline = True
        apple_ai = False
        seed = False
    if exercise:
        offline = True
        market_factory = exercise.ExerciseMarket
        apple_ai = False
    marker = root / MARKER
    if not root.exists():
        root.mkdir(mode=0o700)
        marker.write_text(identity, encoding="ascii")
    if (
        marker.is_symlink()
        or not marker.is_file()
        or marker.stat().st_size != len(identity)
        or marker.read_text(encoding="ascii") != identity
    ):
        raise ValueError("仅允许与当前演练匹配的专用目录")
    initializer = seed_goal if seed else lambda _: None
    if exercise:

        def initializer(store):
            exercise.seed(store, clock)

    app, key = create_demo_app(root / "desk", lab=True, initializer=initializer)
    app.state.decision_demo = decision_demo
    app.state.execution_demo = execution_demo
    app.state.validation_demo = validation_demo
    enable_brief(
        app,
        symbols=() if offline else ("NASDAQ:MU", "NASDAQ:AMD", "NASDAQ:NVDA"),
        collector=collector,
        interval=interval,
        receipts=[],
    )
    app.state.g2_apple_ai = apple_ai
    enable_goal(
        app,
        root,
        market_factory,
        interval,
        offline,
        clock,
        public_sources=collector is None and market_factory is None,
    )
    return app, key


def main():
    parser = argparse.ArgumentParser(description="CagentOS 本机研究与策略工作台")
    parser.add_argument("--root", type=Path)
    demos = parser.add_mutually_exclusive_group()
    demos.add_argument(
        "--execution-demo",
        action="store_true",
        help="仅在独立目录演练 BTC 模拟回报与复盘",
    )
    demos.add_argument(
        "--decision-demo", action="store_true", help="仅在独立本机目录演练 MU 双批决策"
    )
    demos.add_argument(
        "--validation-demo", action="store_true", help="独立离线策略验证演练"
    )
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--offline", action="store_true", help="仅查看本地缓存，关闭公开采集和外部图表"
    )
    parser.add_argument(
        "--apple-ai",
        action="store_true",
        help="允许本机 Apple 模型核对已收录的公开 SEC 摘录",
    )
    args = parser.parse_args()
    if args.decision_demo or args.execution_demo or args.validation_demo:
        args.offline = True
    with tempfile.TemporaryDirectory(prefix="cagent-local-") as home:
        os.environ.clear()
        os.environ.update(
            HOME=home,
            PATH="/usr/bin:/bin",
            LANG="en_US.UTF-8",
            PYTHON_DOTENV_DISABLED="1",
        )
        os.chdir(home)
        sys.addaudithook(_local_sockets_only)
        fd = None
        try:
            from . import g4_demo, g4b_demo

            root = args.root or (
                ROOT
                / "temp"
                / (
                    "goal04c"
                    if args.validation_demo
                    else "goal04b"
                    if args.execution_demo
                    else "goal04a"
                    if args.decision_demo
                    else "goal01"
                )
            )
            if root.is_absolute() and not root.exists() and not root.is_symlink():
                root.mkdir(mode=0o700)
                (root / MARKER).write_text(
                    VALIDATION_ID
                    if args.validation_demo
                    else g4b_demo.IDENTITY
                    if args.execution_demo
                    else g4_demo.IDENTITY
                    if args.decision_demo
                    else IDENTITY,
                    encoding="ascii",
                )
            if (
                not root.is_absolute()
                or root.is_symlink()
                or not (root / MARKER).is_file()
            ):
                raise ValueError("请使用 Goal 01 独立目录，不能打开既有工作区")
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("CagentOS 已在运行。请回到原窗口，或使用原终端中的本机链接。")
                return 0
            app, key = create_goal_app(
                root,
                offline=args.offline,
                apple_ai=args.apple_ai,
                decision_demo=args.decision_demo,
                execution_demo=args.execution_demo,
                validation_demo=args.validation_demo,
            )
            os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(64)
            print(
                "CagentOS 2.0 · 本机模拟持仓 · "
                + (
                    "策略验证 · 离线模拟"
                    if args.validation_demo
                    else "BTC 执行与复盘 · 全部为合成数据"
                    if args.execution_demo
                    else "MU 双批演练 · 全部为合成数据"
                    if args.decision_demo
                    else "离线缓存"
                    if args.offline
                    else "公开行情与 SEC 公告"
                ),
                flush=True,
            )
            asyncio.run(_serve(app, key, open_browser=not args.no_browser))
        except (ValueError, RuntimeError, OSError, StoreError) as exc:
            print(f"启动失败，请检查本机工作区。{exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            pass
        finally:
            if fd is not None:
                os.close(fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
