"""Snapmaker U1 with the official (stock) firmware, through Moonraker.

The stock firmware knows material, vendor and colour of each channel (`print_task_config`) and
whether a channel holds filament (`filament_exist`), but it has no spool id and no Spoolman link.
So this adapter works like the Bambu one: the assignment is kept in a small JSON file of the
bridge, and nothing is written to the printer. The grams come from the scale, nothing is booked
from the print.

The list `filament_spool_id` that the status may still carry is ignored on purpose: it is a leftover
of an earlier PAXX firmware (the stock firmware never writes it), so its values are stale.

An assignment ends when

- the channel is reported empty and loaded again (the printer resets material and vendor of a
  chipless spool when it is taken out, so the next spool must not inherit the old one), or
- the spool of an official (tagged) channel changes: vendor, material, colour or SKU differ.

Entering the material of a spool without tag on the display (or correcting it later) does not end it.
The status is read every second in the background, so a short unload is seen.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from .base import AdapterError
from .bambu import Assignments, EMPTY_DEBOUNCE_S
from .moonraker import MoonrakerClient
from .u1 import OBJECTS, U1Adapter, _at, channel_count

POLL_S = 1.0


def _clean(value: Any) -> str:
    """The stock firmware writes NONE for "no material"."""
    text = str(value or "")
    return "" if text.upper() == "NONE" else text


def channel_signature(cfg: Dict[str, Any], n: int) -> List[str]:
    """What identifies the spool in a channel: vendor, material, colour and the SKU of an official spool."""
    return [_clean(_at(cfg.get("filament_vendor"), n, "")),
            _clean(_at(cfg.get("filament_type"), n, "")),
            str(_at(cfg.get("filament_color_rgba"), n, "") or ""),
            str(_at(cfg.get("filament_sku"), n, 0) or 0)]


class U1StockAdapter(U1Adapter):
    def __init__(self, client: MoonrakerClient, assignments_path: str = "", poll_s: float = POLL_S):
        super().__init__(client)
        self.assign_store = Assignments(assignments_path)
        self.poll_s = poll_s
        self._emptied: Dict[str, float] = {}         # "0/n" -> when the channel was first seen empty (guarded by assign_store.lock)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- the background reading

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="u1stock-poll")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                self.status()
            except AdapterError:
                pass                                 # the printer is off or busy: nothing to learn now

    # -- reading

    def status(self) -> Dict[str, Any]:
        raw = self.client.query(OBJECTS)
        status = self.map_status(raw)
        cfg = raw.get("print_task_config") or {}
        official = cfg.get("filament_official")
        now = time.time()
        with self.assign_store.lock:
            changed = False
            for tray in status["ams"][0]["tray"]:
                n = tray["id"]
                key = "0/%d" % n
                sig = channel_signature(cfg, n)
                tray["spool_id"] = None                                   # never the leftover list of the PAXX firmware
                if not tray["exists"]:
                    self._emptied.setdefault(key, now)
                    continue
                tray["tray_type"] = _clean(tray["tray_type"])
                if not tray["tray_type"]:
                    tray["tray_sub_brands"] = ""
                since = self._emptied.pop(key, None)
                entry = self.assign_store.data.get(key)
                if entry is None:
                    continue
                if since is not None and now - since >= EMPTY_DEBOUNCE_S:
                    del self.assign_store.data[key]                       # the spool was taken out and another one put in
                    changed = True
                    continue
                if entry.get("sig") is None:
                    entry["sig"] = sig                                    # assigned before loading: adopts the spool
                    changed = True
                elif entry["sig"] != sig:
                    if bool(_at(official, n, False)):
                        del self.assign_store.data[key]                   # another official spool
                        changed = True
                        continue
                    entry["sig"] = sig                                    # entered or corrected on the display
                    changed = True
                tray["spool_id"] = entry["spool_id"] or None
            if changed:
                self.assign_store.save()
        return status

    # -- writing (the assignment only, never the printer)

    def _find(self, ams_id: int, tray_id: int) -> Dict[str, Any]:
        raw = self.client.query(OBJECTS)
        cfg = raw.get("print_task_config") or {}
        self._channel(ams_id, tray_id, cfg)                               # raises 404 for a channel that is not there
        return cfg

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        shown = self.status()
        cfg = self._find(ams_id, tray_id)
        held = {t["id"]: t["spool_id"] for t in shown["ams"][0]["tray"]}
        with self.assign_store.lock:
            self._emptied.pop("0/%d" % tray_id, None)                     # a new assignment is not the old spool's
            for other, spool in held.items():
                if spool == spool_id and other != tray_id:                # one tray per spool
                    self.assign_store.data["0/%d" % other] = {"spool_id": 0, "sig": channel_signature(cfg, other)}
            exists = bool(_at(cfg.get("filament_exist"), tray_id, False))
            self.assign_store.data["0/%d" % tray_id] = {
                "spool_id": spool_id, "sig": channel_signature(cfg, tray_id) if exists else None}
            self.assign_store.save()

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        shown = self.status()
        cfg = self._find(ams_id, tray_id)
        held = {t["id"]: t["spool_id"] for t in shown["ams"][0]["tray"]}.get(tray_id)
        with self.assign_store.lock:
            self._emptied.pop("0/%d" % tray_id, None)
            exists = bool(_at(cfg.get("filament_exist"), tray_id, False))
            self.assign_store.data["0/%d" % tray_id] = {
                "spool_id": 0, "sig": channel_signature(cfg, tray_id) if exists else None}
            self.assign_store.save()
        return held
