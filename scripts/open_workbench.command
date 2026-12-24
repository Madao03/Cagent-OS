#!/bin/sh
set -eu
repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
python_bin="$repo_dir/.venv/bin/python"
if [ ! -x "$python_bin" ]; then
    echo "缺少项目的 Python 环境：$python_bin" >&2
    exit 1
fi
# A normal Finder launch remembers only this synthetic sandbox across restarts.
# Automated runs pass --no-browser and get a disposable directory by default.
if [ "$#" -eq 0 ]; then
    mkdir -p "$repo_dir/temp"
    set -- --root "$repo_dir/temp/workbench-demo-2a"
fi
cd /
exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 PYTHON_DOTENV_DISABLED=1 \
    "$python_bin" -IB -m cagent_os.research.desk_demo "$@"
