"""The AMS source HTTP server.

Routes under /api/v1/ams-source: discovery, printers, printers/{id}/status,
printers/{id}/assign and printers/{id}/unassign. Errors are {"error": "..."}.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import __version__, ui
from .adapters.base import Adapter, AdapterError
from .auto import BUSY_STATES, EXTERNAL_AMS
from .events import Events
from .trace import Trace
from .inventory import Inventory

PREFIX = "/api/v1/ams-source"
NAME_MAX = 23          # the scale cuts printer names to 23 bytes
STATUS_TTL_S = 2.0     # the scale asks for the list and then each status; one read is enough


class Printer:
    """One printer of the bridge: an id, a name, an adapter and the last status read."""

    def __init__(self, printer_id: int, name: str, adapter: Adapter, set_location: bool = False,
                 auto: bool = False, kind: str = "", virtual: bool = False,
                 set_slot: bool = False):
        self.id = printer_id
        self.full_name = name
        self.set_location = set_location       # on assign, put the printer's name into the spool's location
        self.set_slot = set_slot               # keep the extra field `slot` on the spool's tray
        self.auto = auto                       # may receive the spool noted by the Auto printer
        self.kind = kind                       # the `type` of the config ("u1paxx", "bambu"), shown in the interface
        self.virtual = virtual                 # the Auto printer: no hardware behind it
        self.name = name.encode("utf-8")[:NAME_MAX].decode("utf-8", "ignore")
        self.adapter = adapter
        self.lock = threading.Lock()
        self._status: Optional[Dict[str, Any]] = None
        self._read_at = 0.0
        self.connected = False

    def snapshot(self) -> Dict[str, Any]:
        """The status with `connected`. Offline keeps the last known state (or an empty one)."""
        with self.lock:
            if self._status is None or time.time() - self._read_at > STATUS_TTL_S:
                try:
                    self._status = self.adapter.status()
                    self.connected = True
                except AdapterError:
                    self.connected = False
                self._read_at = time.time()
            doc = dict(self._status) if self._status else {
                "ams_exists": False, "tray_now": 255, "gcode_state": "", "mc_percent": 0,
                "ams": [], "vt_tray": []}
            doc["connected"] = self.connected
            doc["name"] = self.name
            return doc

    def last_known(self) -> Dict[str, Any]:
        """For a look at the other printers: one known to be offline is not asked again, that would only
        make the caller wait for the timeout. The regular polls notice when it is back."""
        if self._read_at and not self.connected:
            return dict(self._status or {}, connected=False, name=self.name)
        return self.snapshot()

    def forget(self) -> None:
        with self.lock:
            self._read_at = 0.0


class Bridge:
    def __init__(self, printers: List[Printer], inventory: Inventory, key: str = "",
                 events: Optional[Events] = None, auto: Any = None, config_path: str = "",
                 restart: Optional[Callable[[], None]] = None, ui_password: str = "",
                 trace: Optional[Trace] = None):
        self.printers = {p.id: p for p in printers}
        self.inventory = inventory
        self.key = key
        self.events = events or Events()
        self.auto = auto                       # the AutoState, None when Auto is off
        self.config_path = config_path
        self.restart = restart
        self.ui_password = ui_password         # empty: the web interface is off
        self.trace = trace or Trace()
        self.location_watcher: Any = None      # keeps location and slot of the spools, None without the switches
        self.filament_writer: Any = None       # writes the filament of a spool assigned to an empty tray, None without write_filament
        self.trace_poller: Any = None          # started by __main__ when it exists
        self.started = time.time()

    def assign(self, p: Printer, spool_id: int, ams_id: int, tray_id: int) -> None:
        """Puts a spool into a tray: checks it in the inventory, lets the adapter book it, sets the location.

        Raises AdapterError. Used by the HTTP route and by the Auto watcher.
        """
        status, spool = self.inventory.spool(spool_id)
        if status == "missing":
            raise AdapterError(404, "spool %s not found" % spool_id)
        if status == "down":
            raise AdapterError(502, "inventory not answering")
        # One tray per spool, across all printers. A note on the Auto printer moves nothing yet.
        elsewhere = [] if p.virtual else self._held_elsewhere(p, spool_id)
        for other, _ams, _tray, doc in elsewhere:
            if doc["connected"] and doc.get("gcode_state") in BUSY_STATES:
                raise AdapterError(503, "spool %d is in %s, which is printing" % (spool_id, other.full_name))
        try:
            p.adapter.assign(spool_id, ams_id, tray_id)
        finally:
            p.forget()
        if not p.virtual:
            self.events.add("Spool %d -> %s %d/%d" % (spool_id, p.full_name, ams_id, tray_id))
        for other, other_ams, other_tray, _doc in elsewhere:
            self._release(spool_id, other, other_ams, other_tray)
        if getattr(p.adapter, "sets_printer_filament", False):
            _sent, note = p.adapter.push_filament(spool, ams_id, tray_id)
            self.events.add("%s %d/%d: %s" % (p.full_name, ams_id, tray_id, note))
        if p.set_location:
            if not self.inventory.set_location(spool_id, p.full_name):
                self.events.add("Could not set the location of spool %s" % spool_id)
            elif self.location_watcher is not None:
                self.location_watcher.register(spool_id, p.full_name)
        if p.set_slot and self.location_watcher is not None:
            self.location_watcher.assigned(p, spool_id, ams_id, tray_id)

    def _held_elsewhere(self, target: Printer, spool_id: int) -> List[Tuple[Printer, int, int, Dict[str, Any]]]:
        """The trays of the other printers that hold this spool."""
        found = []
        for p in self.printers.values():
            if p is target or p.virtual:
                continue
            doc = p.last_known()
            trays = [(int(u["id"]), t) for u in doc.get("ams", []) for t in u.get("tray", [])]
            trays += [(EXTERNAL_AMS, t) for t in doc.get("vt_tray", [])]
            found += [(p, ams, int(t["id"]), doc) for ams, t in trays if t.get("spool_id") == spool_id]
        return found

    def _release(self, spool_id: int, p: Printer, ams_id: int, tray_id: int) -> None:
        """Takes the spool out of the tray of another printer. A failure does not undo the new assignment."""
        where = "%s %d/%d" % (p.full_name, ams_id, tray_id)
        try:
            p.adapter.unassign(ams_id, tray_id)
        except AdapterError as e:
            self.events.add("Spool %d is still listed in %s: %s" % (spool_id, where, e.message))
            return
        finally:
            p.forget()
        self.events.add("Spool %d released from %s" % (spool_id, where))

    def unassign(self, p: Printer, ams_id: int, tray_id: int) -> Optional[int]:
        try:
            spool_id = p.adapter.unassign(ams_id, tray_id)
        finally:
            p.forget()
        if not p.virtual:
            self.events.add("%s %d/%d emptied (spool %s)" % (p.full_name, ams_id, tray_id, spool_id))
        return spool_id


def _trays(doc: Dict[str, Any]):
    for unit in doc.get("ams", []):
        for tray in unit.get("tray", []):
            yield tray
    for tray in doc.get("vt_tray", []):
        yield tray


def make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Request lines only, headers (and so the key) are never logged.
            print("%s %s %s" % (time.strftime("%H:%M:%S"), self.address_string(), fmt % args), flush=True)

        def send_json(self, code: int, doc: Any) -> None:
            body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def error(self, code: int, text: str) -> None:
            self.send_json(code, {"error": text})

        def authorized(self) -> bool:
            return not bridge.key or self.headers.get("X-API-Key", "") == bridge.key

        def body(self) -> Any:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4096:
                return None
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except ValueError:
                return None

        def route(self) -> List[str]:
            path = self.path.split("?", 1)[0].rstrip("/")
            return path[len(PREFIX):].strip("/").split("/") if path.startswith(PREFIX) else ["?"]

        def printer(self, text: str) -> Optional[Printer]:
            return bridge.printers.get(int(text)) if text.isdigit() else None

        def do_GET(self) -> None:
            if ui.handle(bridge, self, "GET", self.path.split("?", 1)[0]):
                return
            if not self.authorized():
                return self.error(401, "key missing or wrong")
            parts = self.route()
            if parts in ([""], []):
                doc: Dict[str, Any] = {"version": 1,
                                       "server": {"name": "ams-bridge", "version": __version__},
                                       "capabilities": ["assign", "unassign"] + (
                                           ["sets_printer_filament"] if any(
                                               getattr(p.adapter, "sets_printer_filament", False)
                                               for p in bridge.printers.values()) else [])}
                if bridge.inventory.base:
                    doc["inventory"] = {"url": bridge.inventory.base}
                return self.send_json(200, doc)
            if parts == ["printers"]:
                return self.send_json(200, [{"id": p.id, "name": p.name,
                                             "connected": p.snapshot()["connected"]}
                                            for p in bridge.printers.values()])
            if len(parts) == 3 and parts[0] == "printers" and parts[2] == "status":
                p = self.printer(parts[1])
                if not p:
                    return self.error(404, "Printer %s not found" % parts[1])
                doc = p.snapshot()
                for tray in _trays(doc):
                    if tray.get("spool_id") and tray.get("remain_g") is None:
                        tray["remain_g"] = bridge.inventory.remain_g(tray["spool_id"])
                return self.send_json(200, doc)
            self.error(404, "unknown route")

        def do_PUT(self) -> None:
            if not ui.handle(bridge, self, "PUT", self.path.split("?", 1)[0]):
                self.error(404, "unknown route")

        def do_POST(self) -> None:
            if ui.handle(bridge, self, "POST", self.path.split("?", 1)[0]):
                return
            if not self.authorized():
                return self.error(401, "key missing or wrong")
            parts = self.route()
            if len(parts) != 3 or parts[0] != "printers" or parts[2] not in ("assign", "unassign") \
                    or not parts[1].isdigit():
                return self.error(404, "unknown route")
            doc = self.body()
            assign = parts[2] == "assign"
            if not isinstance(doc, dict) or not isinstance(doc.get("ams_id"), int) \
                    or not isinstance(doc.get("tray_id"), int) \
                    or (assign and not isinstance(doc.get("spool_id"), int)):
                return self.error(400, "body needs ams_id, tray_id (and spool_id for assign) as integers")
            p = self.printer(parts[1])
            if not p:
                return self.error(404, "Printer %s not found" % parts[1])
            try:
                if assign:
                    bridge.assign(p, doc["spool_id"], doc["ams_id"], doc["tray_id"])
                    spool_id: Optional[int] = doc["spool_id"]
                else:
                    spool_id = bridge.unassign(p, doc["ams_id"], doc["tray_id"])
            except AdapterError as e:
                return self.error(e.code, e.message)
            return self.send_json(200, {"printer_id": p.id, "ams_id": doc["ams_id"],
                                        "tray_id": doc["tray_id"], "spool_id": spool_id})

    return Handler


def serve(bridge: Bridge, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(bridge))
