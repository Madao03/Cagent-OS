#!/bin/sh
# Install into this checkout only. No accounts, real data, or remote services.
set -eu
cd "$(dirname "$0")/.."
case "$(uname -s)" in Darwin|Linux) ;; *) echo "需要 macOS 或 Linux（依赖 fcntl）。" >&2;exit 1;; esac
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--update" ]; }; then
    echo '用法 sh dev/setup.sh [--update]' >&2;exit 2
fi
marker=.venv/.cagent-dev
if [ -e .venv ] || [ -L .venv ];then
    if [ -L .venv ] || [ ! -f "$marker" ] || [ "$(cat "$marker")" != "$PWD" ];then
        echo '已有环境并非由此目录初始化。为避免覆盖，请在新克隆或独立 worktree 安装。' >&2;exit 1
    fi
    if [ "${1:-}" != "--update" ];then
        echo '已初始化，保留现有环境。更新依赖请显式传 --update。'
        exec .venv/bin/python -IB scripts/dev.py doctor
    fi
else
    if command -v uv >/dev/null 2>&1; then uv venv --python 3.11 .venv
    else
        command -v python3.11 >/dev/null 2>&1 || { echo '请先安装 Python 3.11 或 uv。' >&2;exit 1; }
        python3.11 -m venv .venv
    fi
    printf '%s\n' "$PWD" > "$marker"
fi
if command -v uv >/dev/null 2>&1;then
    uv pip install --python .venv/bin/python -r dev/requirements-macos.txt
    uv pip check --python .venv/bin/python
else
    .venv/bin/python -I -m pip install -r dev/requirements-macos.txt
    .venv/bin/python -I -m pip check
fi
.venv/bin/python -IB - <<'PY'
import sysconfig
from pathlib import Path
(Path(sysconfig.get_path("purelib")) / "cagent_checkout.pth").write_text(
    str(Path.cwd() / "src") + "\n", encoding="utf-8"
)
PY
.venv/bin/python -IB scripts/dev_samples.py
.venv/bin/python -IB scripts/dev.py doctor
