#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
python_bin="$root/.venv/bin/python"
if [ ! -x "$python_bin" ]; then
    echo "未找到 CagentOS 的本机 Python 环境" >&2
    exit 1
fi
mkdir -p "$root/temp"
cd /
exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 PYTHON_DOTENV_DISABLED=1 \
    "$python_bin" -IB -m cagent_os.research.dual "$@"
