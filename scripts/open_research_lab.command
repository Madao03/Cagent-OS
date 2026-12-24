#!/bin/sh
set -eu
repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
# Finder gets a dedicated exercise workspace. Test invocations with --no-browser
# get disposable storage unless they explicitly supply a fresh --root.
if [ "$#" -eq 0 ]; then
    mkdir -p "$repo_dir/temp"
    set -- --root "$repo_dir/temp/research-lab"
fi
exec /bin/sh "$repo_dir/scripts/open_workbench.command" --lab "$@"
