#!/bin/sh
# Start, stop or query the bridge on a Snapmaker U1 (BusyBox, no systemd).
# Usage: ctl.sh start|stop|restart|status
# Lives in the bridge folder, which holds app/ (the package), config.json, the data files and bridge.log.

DIR="$(cd "$(dirname "$0")" && pwd)"
PIDFILE="$DIR/bridge.pid"
LOG="$DIR/bridge.log"
LOG_MAX=1048576

running() {
    [ -r "$PIDFILE" ] || return 1
    pid="$(cat "$PIDFILE" 2>/dev/null)"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 1
    # the pid may have been reused by another process
    tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'ams_bridge'
}

case "$1" in
  start)
    if running; then echo "ams-bridge already running (pid $(cat "$PIDFILE"))"; exit 0; fi
    if [ ! -f "$DIR/config.json" ]; then echo "ams-bridge: no config.json in $DIR, not started"; exit 1; fi
    # keep one old log, the bridge writes to stdout
    if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt "$LOG_MAX" ]; then mv -f "$LOG" "$LOG.1"; fi
    if [ "$(id -u)" = 0 ]; then USER_ARG="-c lava"; else USER_ARG=""; fi
    # run.sh writes its own pid and replaces itself by python, so the pid stays valid
    # shellcheck disable=SC2086
    start-stop-daemon -S -q -N 10 $USER_ARG -b -x "$DIR/run.sh"
    sleep 1
    if running; then echo "ams-bridge started (pid $(cat "$PIDFILE"))"; else echo "ams-bridge failed to start, see $LOG"; exit 1; fi
    ;;
  stop)
    if running; then kill "$(cat "$PIDFILE")"; rm -f "$PIDFILE"; echo "ams-bridge stopped"; else echo "ams-bridge not running"; fi
    ;;
  restart)
    "$0" stop
    sleep 1
    "$0" start
    ;;
  status)
    if running; then echo "ams-bridge running (pid $(cat "$PIDFILE"))"; else echo "ams-bridge not running"; exit 3; fi
    ;;
  *)
    echo "Usage: $0 {start|stop|restart|status}"
    exit 2
    ;;
esac
