#!/bin/sh
# Independent local rehearsal. The regular brief and research lab keep their own locks.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$here/open_daily_brief.command" --root "$(dirname "$here")/temp/active-daily-v01-review" \
    --issuer NASDAQ:MU --issuer NASDAQ:AMD "$@"
