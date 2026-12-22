"""python3 -m ams_bridge --config config.json"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import threading
import time

from . import __version__, config
from .app import build_bridge
from .server import serve


def make_restart(args: list):
    """Replaces the process by a fresh one with the same arguments (after the answer went out)."""
    def restart() -> None:
        def go() -> None:
            time.sleep(0.8)
            os.execv(sys.executable, [sys.executable, "-m", "ams_bridge"] + args)
        threading.Thread(target=go, daemon=True).start()
    return restart


MIN_PASSWORD = 8


def set_ui_password(path: str) -> int:
    """Asks twice for a password (not echoed) and stores its hash as `ui_password`."""
    first = getpass.getpass("New password for the web interface: ")
    if len(first) < MIN_PASSWORD:
        print("The password needs at least %d characters." % MIN_PASSWORD, file=sys.stderr)
        return 2
    if getpass.getpass("Once more: ") != first:
        print("The two entries differ, nothing was changed.", file=sys.stderr)
        return 2
    cfg = config.load(path)
    cfg["ui_password"] = config.hash_password(first)
    config.save(path, cfg)
    print("Password stored in %s (the previous file is %s.bak). Restart the bridge to apply it." % (path, path))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ams_bridge", description="AMS source bridge for the SpoolmanScale")
    ap.add_argument("--config", required=True, help="path of the JSON config (see config.example.json)")
    ap.add_argument("--set-ui-password", action="store_true",
                    help="ask for the password of the web interface, store its hash in the config and exit")
    args = ap.parse_args(argv)
    if args.set_ui_password:
        return set_ui_password(args.config)
    cfg = config.load(args.config)

    errors, warnings = config.validate(cfg, os.path.dirname(os.path.abspath(args.config)), strict_paths=False)
    for text in warnings:
        print("note: " + text, flush=True)
    if errors:
        for text in errors:
            print("config error: " + text, file=sys.stderr)
        return 2

    bridge, watcher = build_bridge(cfg, args.config, make_restart(sys.argv[1:] if argv is None else list(argv)))
    listen = cfg.get("listen", {})
    host, port = listen.get("host", "0.0.0.0"), int(listen.get("port", 8001))
    srv = serve(bridge, host, port)
    if watcher:
        watcher.start()
    bridge.trace_poller.start()
    if bridge.location_watcher:
        bridge.location_watcher.start()
    if bridge.filament_writer:
        bridge.filament_writer.start()
    print("ams-bridge %s on %s:%d, %d printer(s)%s, inventory %s, key %s, web interface %s" % (
        __version__, host, port, len(bridge.printers), " (with Auto)" if watcher else "",
        cfg.get("spoolman") or "none", "set" if bridge.key else "none",
        "on" if bridge.ui_password else "off"), flush=True)
    if bridge.trace.enabled:
        print("trace is on (switch it off in the web interface or with `trace` in the config)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
