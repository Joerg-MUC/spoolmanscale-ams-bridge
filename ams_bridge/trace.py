"""An optional trace of what the printers report, for finding out how a load looks on the wire.

Off by default. When it is on, the bridge records (with milliseconds)
- every change of a printer's state, connection and trays as the scale would see them (polled once a second),
- for Bambu printers every change of the tray and RFID fields in the MQTT report, in the order they arrive.
Nothing here is a secret: no serial number, no access code, tag ids are cut to eight characters.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

TRAY_FIELDS = ("tray_type", "tray_sub_brands", "tray_color", "tray_info_idx", "tray_uuid", "tag_uid", "remain",
               "tray_id_name")
AMS_FIELDS = ("tray_exist_bits", "tray_is_bbl_bits", "tray_read_done_bits", "tray_reading_bits",
              "tray_now", "tray_pre", "tray_tar")


class Trace:
    """A ring buffer with a switch. `add` does nothing while the trace is off."""

    def __init__(self, enabled: bool = False, size: int = 800, log: Optional[Callable[[str], None]] = None):
        self.enabled = bool(enabled)
        self._lock = threading.Lock()
        self._items: Deque[Tuple[float, str, str]] = deque(maxlen=size)
        self._log = log

    def _append(self, source: str, text: str) -> None:
        with self._lock:
            self._items.append((time.time(), source, text))
        if self._log:
            self._log("trace %s: %s" % (source, text))

    def add(self, source: str, text: str) -> None:
        if self.enabled:
            self._append(source, text)

    def set_enabled(self, on: bool) -> None:
        if bool(on) != self.enabled:
            self.enabled = bool(on)
            self._append("trace", "switched " + ("on" if on else "off"))

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    @staticmethod
    def _stamp(t: float) -> str:
        return time.strftime("%H:%M:%S", time.localtime(t)) + ".%03d" % int((t % 1) * 1000)

    def recent(self, n: int = 80) -> List[Dict[str, str]]:
        """The newest lines first."""
        with self._lock:
            items = list(self._items)[-n:]
        return [{"time": self._stamp(t), "source": s, "text": x} for t, s, x in reversed(items)]

    def text(self) -> str:
        """Everything, oldest first, one line each."""
        with self._lock:
            items = list(self._items)
        return "".join("%s  %-14s %s\n" % (self._stamp(t), s, x) for t, s, x in items)


def short(key: str, value: Any) -> str:
    """Chip ids are shortened, an all-zero id reads `0`."""
    text = str(value)
    if key in ("tray_uuid", "tag_uid"):
        return "0" if not text.strip("0") else text[:8] + "…"
    return repr(value) if isinstance(value, str) else str(value)


def describe_report_changes(report: Dict[str, Any], partial: Dict[str, Any]) -> List[str]:
    """What a partial Bambu report changes in the tray and RFID fields of the merged report."""
    out: List[str] = []
    if "gcode_state" in partial and partial["gcode_state"] != report.get("gcode_state"):
        out.append("gcode_state %r -> %r" % (report.get("gcode_state"), partial["gcode_state"]))
    new_ams = partial.get("ams")
    if isinstance(new_ams, dict):
        old_ams = report.get("ams") if isinstance(report.get("ams"), dict) else {}
        for key in AMS_FIELDS:
            if key in new_ams and new_ams[key] != old_ams.get(key):
                out.append("ams.%s %s -> %s" % (key, short(key, old_ams.get(key)), short(key, new_ams[key])))
        old_units = {str(u.get("id")): u for u in old_ams.get("ams", []) or [] if isinstance(u, dict)}
        for unit in new_ams.get("ams", []) or []:
            if not isinstance(unit, dict):
                continue
            old_unit = old_units.get(str(unit.get("id")), {})
            old_trays = {str(t.get("id")): t for t in old_unit.get("tray", []) or [] if isinstance(t, dict)}
            for tray in unit.get("tray", []) or []:
                if isinstance(tray, dict):
                    out += _tray_changes("ams %s tray %s" % (unit.get("id"), tray.get("id")),
                                         old_trays.get(str(tray.get("id")), {}), tray)
    vt = partial.get("vt_tray")
    if isinstance(vt, dict):
        old_vt = report.get("vt_tray") if isinstance(report.get("vt_tray"), dict) else {}
        out += _tray_changes("external", old_vt, vt)
    return out


def _tray_changes(label: str, old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    return ["%s %s %s -> %s" % (label, key, short(key, old.get(key)), short(key, new[key]))
            for key in TRAY_FIELDS if key in new and new[key] != old.get(key)]


def tray_line(tray: Dict[str, Any]) -> str:
    text = "loaded" if tray.get("exists") else "empty"
    if tray.get("exists"):
        text += " %s %s" % (tray.get("tray_type") or "-", tray.get("tray_color") or "-")
        text += " spool %s" % (tray.get("spool_id") or "-")
        for key in ("tray_uuid", "tag_uid"):
            if tray.get(key) and tray[key].strip("0"):
                text += " %s %s" % (key, short(key, tray[key]))
    return text


def tray_map(doc: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for unit in doc.get("ams", []):
        for tray in unit.get("tray", []):
            out["%s/%s" % (unit["id"], tray["id"])] = tray
    for tray in doc.get("vt_tray", []):
        out["ext/%s" % tray["id"]] = tray
    return out


class TracePoller(threading.Thread):
    """While the trace is on, reads each real printer once a second and writes what changed."""

    def __init__(self, trace: Trace, printers: List[Any], poll_s: float = 1.0):
        super().__init__(daemon=True, name="trace-poller")
        self.trace = trace
        self.printers = list(printers)
        self.poll_s = poll_s
        self.stop_flag = threading.Event()
        self._prev: Dict[int, Dict[str, Any]] = {}

    def stop(self) -> None:
        self.stop_flag.set()

    def run(self) -> None:
        while not self.stop_flag.is_set():
            if self.trace.enabled:
                try:
                    self.step()
                except Exception as e:                  # a trace must never take the bridge down
                    self.trace.add("trace", "error %s: %s" % (type(e).__name__, e))
                self.stop_flag.wait(self.poll_s)
            else:
                self._prev.clear()                      # the next switch-on starts with a fresh summary
                self.stop_flag.wait(0.5)

    def step(self) -> None:
        for p in self.printers:
            p.forget()
            snap = p.snapshot()
            now = {"connected": bool(snap.get("connected")), "state": snap.get("gcode_state", ""),
                   "trays": {k: tray_line(t) for k, t in tray_map(snap).items()}}
            before = self._prev.get(p.id)
            self._prev[p.id] = now
            if before is None:
                self.trace.add(p.full_name, "start: %s, state %s, %s" % (
                    "connected" if now["connected"] else "not connected", now["state"] or "-",
                    "; ".join("%s %s" % (k, v) for k, v in now["trays"].items()) or "no trays"))
                continue
            if now["connected"] != before["connected"]:
                self.trace.add(p.full_name, "connected" if now["connected"] else "connection lost")
            if now["state"] != before["state"]:
                self.trace.add(p.full_name, "state %s -> %s" % (before["state"] or "-", now["state"] or "-"))
            for key, line in now["trays"].items():
                if line != before["trays"].get(key):
                    self.trace.add(p.full_name, "tray %s: %s -> %s" % (key, before["trays"].get(key, "-"), line))
