"""Local development commands for CagentOS v2.1. No production workspace required."""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTTP = "src/cagent_os/interfaces/http"
PREFIX = {"r": "src/cagent_os/research", "http": HTTP, "ui": HTTP + "/static"}
MODULES = tomllib.loads((ROOT / "dev/modules.toml").read_text(encoding="utf-8"))


def path_for(pattern):
    head, sep, tail = pattern.partition("/")
    return PREFIX.get(head, head) + sep + tail


def owners(path):
    if path.startswith(HTTP + "/static/workbench/") and path.endswith("-index.json"):
        return ["instruments"]
    result = []
    for key, spec in MODULES.items():
        patterns = [path_for(p) for p in spec["paths"]]
        patterns += ["tests/" + p for p in spec["tests"]]
        patterns += ["scripts/" + p for p in spec["browser"] + spec.get("tools", [])]
        if any(fnmatchcase(path, p) for p in patterns):
            result.append(key)
    return result


def violations(source, file):
    """The three P2b calculation files consume observations, not routes or accounts."""
    allowed = {
        "contracts",
        "g1_market",
        "g1_universe",
        "g2_strategy_data",
        "g2_strategy_replay",
        "g4c_frames",
    }
    forbidden = {
        "fastapi",
        "starlette",
        "uvicorn",
        "requests",
        "httpx",
        "aiohttp",
        "urllib",
        "socket",
    }
    for node in ast.walk(ast.parse(source, filename=file)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 1:
                yield f"{file}:{node.lineno} 跨包相对导入"
                continue
            base = "cagent_os.research." if node.level else ""
            base += node.module or ""
            names = [base.rstrip(".") + "." + alias.name for alias in node.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] in forbidden or (
                parts[0] == "cagent_os"
                and (
                    len(parts) < 3 or parts[1] != "research" or parts[2] not in allowed
                )
            ):
                yield f"{file}:{node.lineno} P2b 计算层不应直接依赖 {name}"


def check():
    errors = []
    if set(MODULES) != {
        "platform",
        "identity",
        "instruments",
        "daily",
        "research",
        "strategy",
        "portfolio",
        "web",
    }:
        errors.append("必须登记八个开发分区")
    for key, spec in MODULES.items():
        for field in (
            "title",
            "flow",
            "interface",
            "access",
            "cross",
            "downstream",
            "paths",
            "tests",
            "browser",
        ):
            if not spec.get(field):
                errors.append(f"{key} 缺少 {field}")
        if set(spec["downstream"] + spec["cross"]) - MODULES.keys():
            errors.append(f"{key} 依赖了未知分区")
        for pattern in spec["paths"]:
            if not any(ROOT.glob(path_for(pattern))):
                errors.append(f"{key} 无匹配路径 {pattern}")
        for group, folder in (
            ("tests", "tests"),
            ("browser", "scripts"),
            ("tools", "scripts"),
        ):
            for pattern in spec.get(group, []):
                if not any((ROOT / folder).glob(pattern)):
                    errors.append(f"{key} 缺少测试 {folder}/{pattern}")
    count = 0
    for pattern in (
        "r/*.py",
        "http/routes_goal*.py",
        "http/routes_strategy*.py",
        "http/research_*.py",
        "ui/workbench/*",
        "ui/goal01/*",
        "ui/brief/*",
        "ui/paper/*",
    ):
        for f in ROOT.glob(path_for(pattern)):
            if not f.is_file() or f.name.startswith("."):
                continue
            count += 1
            path = f.relative_to(ROOT).as_posix()
            if not owners(path):
                errors.append("请在 dev/modules.toml 登记 " + path)
    for name in ("g2_strategy", "g2_strategy_data", "g2_strategy_replay"):
        path = path_for("r/" + name + ".py")
        errors.extend(violations((ROOT / path).read_text(), path))
    if errors:
        raise SystemExit("\n".join(errors))
    print(
        f"{len(MODULES)} 个开发分区，{count} 个业务与前端文件已归类。P2b 直接依赖检查通过。"
    )


def doctor():
    print(
        f"{platform.system()} {platform.machine()} · Python {platform.python_version()} · Git {bool(shutil.which('git'))} · Node {bool(shutil.which('node'))}"
    )
    if platform.system() not in ("Darwin", "Linux") or sys.version_info[:2] != (3, 11):
        raise SystemExit("本版工作台需要 macOS/Linux 和测试基线 Python 3.11。")
    check()
    incorrect = []
    for pin in (ROOT / "dev/requirements-macos.txt").read_text().splitlines():
        if "==" not in pin:
            continue
        name, expected = pin.split("==")
        try:
            found = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            found = "缺失"
        if found != expected:
            incorrect.append(f"{name} {found} → {expected}")
    if incorrect:
        raise SystemExit(
            "开发依赖不匹配，请从新克隆初始化或按更新说明处理。\n"
            + "\n".join(incorrect)
        )
    from cagent_os.research import dual

    if Path(dual.__file__).resolve() != ROOT / path_for("r/dual.py"):
        raise SystemExit("当前 Python 加载了其他工作目录，请切换本项目环境。")
    import pytest

    print(
        f"Python {sys.version.split()[0]} · pytest {pytest.__version__} · 已确认当前目录的双人应用"
    )
    print("浏览器回归另需 Node、Playwright 和 Chrome。")


def run(*command, env=None):
    subprocess.run(command, cwd=ROOT, check=True, env=env)


def test(name, ui, cross=False):
    check()
    keys = (
        list(MODULES)
        if name == "all"
        else [name] + (MODULES[name]["cross"] if cross else [])
    )
    print("选中分区　" + "、".join(keys), flush=True)
    spec = {
        group: sorted({value for key in keys for value in MODULES[key].get(group, [])})
        for group in ("tests", "tools", "browser")
    }
    tests = sorted(
        {
            p.relative_to(ROOT)
            for pat in spec["tests"]
            for p in (ROOT / "tests").glob(pat)
        }
    )
    run(sys.executable, "-IB", "scripts/test_phase1_offline.py", *tests)
    for tool in spec.get("tools", []):
        run(sys.executable, "-IB", "scripts/" + tool)
    if ui:
        env = os.environ.copy()
        env["NODE_PATH"] = os.pathsep.join(
            filter(None, [str(ROOT / "dev/node_modules"), env.get("NODE_PATH")])
        )
        for script in spec["browser"]:
            run("node", "scripts/" + script, env=env)


def demo(wait_days):
    from cagent_os.research import g4c_validation
    from cagent_os.research.g2_strategy import P2bConfig, run_strategy

    tape = []
    run_data = run_strategy(
        P2bConfig(),
        source="demo",
        now=datetime(2026, 12, 18, 5, tzinfo=UTC),
        sessions=70,
        capture=tape,
    )
    g4c_validation.prepare(run_data, tape)
    result = g4c_validation.compare_wait(run_data, tape, wait_days)
    print(
        f"合成行情 · 70 个交易日 · 对照末 {result['sessions']} 日 · 不读取或保存个人数据"
    )
    for key in ("old", "new"):
        leg = result[key]
        hits = [
            (s["instrument"], s["date"])
            for s in leg["signals"]
            if s["state"] == "triggered"
        ]
        print(
            f"等待 {leg['wait_days']} 日 · {leg['version']} · 模拟买入 {leg['score']['entries']} 次"
        )
        print("触发记录　" + "，".join(f"{sym} {day}" for sym, day in hits))
    return result


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def revision(ref):
    return (
        git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        .decode()
        .strip()
    )


def changes(base):
    tracked = git("diff", "--name-only", "--no-renames", "-z", revision(base), "--")
    others = git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted(os.fsdecode(x) for x in set((tracked + others).split(b"\0")) if x)


def compatibility(old, new):
    """Flag removed operations and changed DTOs. Behavior still needs review."""
    for path, methods in old["paths"].items():
        for method in methods:
            current = new["paths"].get(path, {})
            if method not in current:
                yield f"移除 {method} {path}"
            elif methods[method] != current[method]:
                yield f"接口有差异 {method} {path}"
    for key, schema in old.get("components", {}).get("schemas", {}).items():
        if schema != new.get("components", {}).get("schemas", {}).get(key):
            yield f"结构有差异 {key}"


def persistent_settings():
    file = ROOT / ".cagent-dev.toml"
    if not file.is_file() or file.is_symlink():
        raise SystemExit("请先运行 scripts/dev.py init")
    settings = tomllib.loads(file.read_text(encoding="utf-8"))
    name = settings.get("profile", "")
    if (
        not isinstance(name, str)
        or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,31}", name)
        or type(settings.get("open_browser")) is not bool
    ):
        raise SystemExit("本地 profile 或 open_browser 格式错误。")
    folder = ROOT / "temp" / ("dev-" + name)
    if folder.resolve() != folder:
        raise SystemExit("开发数据库目录不能是符号链接。")
    return folder, settings["open_browser"]


def contract(write=False, base=None):
    """Compare the offline FastAPI schema. Runtime guards also require behavior tests."""
    from cagent_os.research.dual import create_dual_app

    with tempfile.TemporaryDirectory(prefix="cagent-contract-") as folder:
        schema = create_dual_app(Path(folder) / "desk").openapi()
    target = ROOT / "docs/coengineering/openapi.json"
    if base:
        prior = json.loads(
            git("show", revision(base) + ":docs/coengineering/openapi.json")
        )
        diff = list(compatibility(prior, schema))
        if diff:
            raise SystemExit("请联合审查接口差异（包含兼容性扩展）\n" + "\n".join(diff))
    if write:
        target.write_text(
            json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    elif (
        not target.is_file() or json.loads(target.read_text(encoding="utf-8")) != schema
    ):
        raise SystemExit(
            "双人版接口与快照不同。请核对版本和字段，确认兼容性后用 contract --write 更新并审阅差异。"
        )
    print(
        f"双人版 OpenAPI · {len(schema['paths'])} 条路径 · {len(schema['components']['schemas'])} 个结构定义"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for key in ("doctor", "check", "list", "init"):
        commands.add_parser(key)
    contract_args = commands.add_parser("contract").add_mutually_exclusive_group()
    contract_args.add_argument("--write", action="store_true")
    contract_args.add_argument("--base")
    server = commands.add_parser("serve")
    server.add_argument("--no-browser", action="store_true")
    server.add_argument("--persist", action="store_true")
    impact = commands.add_parser("impact")
    impact.add_argument("paths", nargs="*")
    impact.add_argument("--base")
    commands.add_parser("demo").add_argument(
        "--wait-days", type=int, choices=range(1, 31), default=3
    )
    test_cmd = commands.add_parser("test")
    test_cmd.add_argument("module", choices=[*MODULES, "all"])
    test_cmd.add_argument("--cross", action="store_true")
    test_cmd.add_argument("--ui", action="store_true")
    args = parser.parse_args()
    if args.command == "check":
        check()
    elif args.command == "doctor":
        doctor()
    elif args.command == "list":
        for key, spec in MODULES.items():
            print(key.ljust(13), spec["title"])
    elif args.command == "init":
        run(sys.executable, "-IB", "scripts/dev_samples.py")
        path, _ = persistent_settings()
        if not path.exists():
            run("scripts/try_dual.command", "--root", str(path), "--init")
        else:
            print("保留已有本地开发数据。")
    elif args.command == "impact":
        paths = args.paths or changes(args.base or "HEAD")
        for value in paths:
            print(
                value,
                " → ",
                ", ".join(owners(Path(value).as_posix())) or "未登记，请复核关联测试",
            )
    elif args.command == "test":
        test(args.module, args.ui, args.cross)
    elif args.command == "contract":
        contract(args.write, args.base)
    elif args.command == "demo":
        demo(args.wait_days)
    elif args.command == "serve":
        if getattr(args, "persist", False):
            folder, open_browser = persistent_settings()
            options = [] if open_browser and not args.no_browser else ["--no-browser"]
            run("scripts/try_dual.command", "--root", str(folder), *options)
            return
        with tempfile.TemporaryDirectory(prefix="cagent-dev-") as folder:
            options = ["--no-browser"] if args.no_browser else []
            run(
                "scripts/try_dual.command",
                "--root",
                str(Path(folder) / "desk"),
                *options,
            )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
