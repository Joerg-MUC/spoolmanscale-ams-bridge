"""Read-only look at what a Bambu Lab printer reports, for checking the adapter.

    python3 -m ams_bridge.probe --host 192.0.2.10 --serial <serial> --access-code-file code.txt

Connects once, subscribes, asks for a full status (pushall) and prints the AMS part with
tag values shortened. Serial number, access code and everything outside the AMS are not
printed, only the names of the other fields.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from .adapters.bambu import BambuAdapter

SECRET_KEYS = ("uuid", "tag_uid", "sn", "serial")


def mask(key: str, value):
    if isinstance(value, str) and any(k in key for k in SECRET_KEYS) and set(value) != {"0"} and value:
        return value[:4] + "…(%d)" % len(value)
    return value


def clean(key: str, value):
    if isinstance(value, dict):
        return {k: clean(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(key, v) for v in value]
    return mask(key, value)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", required=True)
    ap.add_argument("--serial", required=True)
    ap.add_argument("--access-code-file", required=True)
    ap.add_argument("--wait", type=float, default=15.0, help="seconds to wait for the report")
    args = ap.parse_args(argv)
    with open(args.access_code_file, encoding="utf-8") as f:
        code = f.read().strip()
    adapter = BambuAdapter(args.host, args.serial, code, log=lambda m: print(m.replace(args.serial, "<serial>"), file=sys.stderr))
    adapter.start()
    deadline = time.time() + args.wait
    while time.time() < deadline and not adapter.have_report:
        time.sleep(0.2)
    adapter.client.stop()
    if not adapter.have_report:
        print("no report within %.0f s (connected: %s)" % (args.wait, adapter.client.connected.is_set()))
        return 1
    with adapter.lock:
        report = json.loads(json.dumps(adapter.report))
    print("fields outside the AMS:", ", ".join(sorted(k for k in report if k not in ("ams", "vt_tray"))))
    print(json.dumps({"ams": clean("ams", report.get("ams")), "vt_tray": clean("vt_tray", report.get("vt_tray"))},
                     indent=1, sort_keys=True))
    status, _ = adapter._normalize(report)
    print("normalized: %d units, tray_now %s, state %s" % (len(status["ams"]), status["tray_now"], status["gcode_state"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
