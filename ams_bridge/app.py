"""Builds the running bridge from a config."""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional, Tuple

from .adapters import build_adapter
from .auto import AutoAdapter, AutoState, AutoWatcher
from .config import wants_slot
from .events import Events
from .inventory import Inventory
from .location import LocationWatcher
from .mqtt import stamp
from .server import Bridge, Printer
from .trace import Trace, TracePoller
from .writer import FilamentWriter

PATH_KEYS = ("access_code_file", "assignments_file")
PLACES_FILE = "places.json"          # what the location watcher wrote, next to the config


def resolve_paths(spec: Dict[str, Any], base_dir: str) -> Dict[str, Any]:
    """A copy of a printer entry with its files made absolute: a relative path is relative to the config."""
    out = dict(spec)
    for key in PATH_KEYS:
        if out.get(key) and not os.path.isabs(out[key]):
            out[key] = os.path.join(base_dir, out[key])
    return out


def build_bridge(cfg: Dict[str, Any], config_path: str = "", restart: Optional[Callable[[], None]] = None,
                 events: Optional[Events] = None) -> Tuple[Bridge, Optional[AutoWatcher]]:
    """The bridge and, when Auto is on, the watcher (not started yet)."""
    base_dir = os.path.dirname(os.path.abspath(config_path)) if config_path else os.getcwd()
    events = events or Events(log=stamp)
    inventory = Inventory(str(cfg.get("spoolman", "")))
    printers = []
    for spec in cfg.get("printers", []):
        spec = resolve_paths(spec, base_dir)
        kind = str(spec.get("type", ""))
        printers.append(Printer(int(spec["id"]), str(spec["name"]),
                                build_adapter(spec, inventory.card_owners, inventory.spool),
                                set_location=bool(spec.get("set_location", False)),
                                set_slot=wants_slot(spec),
                                auto=bool(spec.get("auto", False)) and kind != "klipper", kind=kind))

    auto_cfg = cfg.get("auto") or {}
    state: Optional[AutoState] = None
    if auto_cfg.get("enabled"):
        state = AutoState(window_s=float(auto_cfg.get("window_s", 120)),
                          on_expire=lambda spool: events.add(
                              "Auto: spool %d was not loaded in time, the note is dropped" % spool))
        printers.append(Printer(int(auto_cfg["id"]), str(auto_cfg.get("name") or "Auto"),
                                AutoAdapter(state, events, inventory), kind="auto", virtual=True))

    for p in printers:
        if hasattr(p.adapter, "note"):                  # Bambu: answers of the printer and failed writes become events
            p.adapter.note = (lambda name: lambda text: events.add("%s: %s" % (name, text)))(p.full_name)

    trace = Trace(enabled=bool(cfg.get("trace", False)), log=stamp)
    for p in printers:
        if hasattr(p.adapter, "trace"):                 # Bambu: the MQTT fields of every report
            p.adapter.trace, p.adapter.trace_name = trace, p.full_name + " mqtt"
    bridge = Bridge(printers, inventory, str(cfg.get("api_key", "")), events=events, auto=state,
                    config_path=config_path, restart=restart, ui_password=str(cfg.get("ui_password", "")),
                    trace=trace)
    bridge.trace_poller = TracePoller(trace, [p for p in printers if not p.virtual])
    bridge.location_watcher = None
    if any((p.set_location or p.set_slot) and not p.virtual for p in printers):
        default = cfg.get("default_location")
        bridge.location_watcher = LocationWatcher(printers, inventory, events,
                                                  str(default) if default else None,
                                                  state_path=os.path.join(base_dir, PLACES_FILE) if config_path else "")
    bridge.filament_writer = None
    if any(getattr(p.adapter, "sets_printer_filament", False) for p in printers):
        bridge.filament_writer = FilamentWriter(printers, inventory, events)
    watcher = None
    if state is not None:
        watcher = AutoWatcher(state, [p for p in printers if p.auto and not p.virtual], bridge.assign, events,
                              settle_s=float(auto_cfg.get("settle_s", 8)))
    return bridge, watcher
