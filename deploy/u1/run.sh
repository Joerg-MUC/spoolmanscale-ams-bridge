#!/bin/sh
# Started by ctl.sh. Writes its pid, then becomes the bridge process (same pid).
cd "$(dirname "$0")" || exit 1
echo $$ > bridge.pid
PYTHONPATH="$PWD/app" PYTHONUNBUFFERED=1 exec python3 -m ams_bridge --config config.json >> bridge.log 2>&1
