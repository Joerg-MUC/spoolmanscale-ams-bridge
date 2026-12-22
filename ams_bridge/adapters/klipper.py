"""A Klipper printer with a number of slots, through Moonraker.

Where the printer says what it has, the adapter takes it from there. Otherwise Klipper itself does
not know which spool sits in which slot, and a plain printer cannot tell when a spool is loaded,
so the adapter works from what the scale assigns:

- AFC (the lane objects of Armored Turtle's AFC add-on, also offered by the Snapmaker U1 firmware):
  the lanes are the slots, in the order of `AFC.lanes`, and nothing is configured. A lane gives
  material, colour and `spool_id`. Assigning runs `SET_SPOOL_ID LANE=<lane> SPOOL_ID=<id>`, which the
  add-on answers by itself. The number of extruders does not matter, only the lanes count.
- One slot: the spool is Moonraker's active spool (`/server/spoolman/spool_id`, needs the
  `[spoolman]` section). Assigning sets it, unassigning clears it, so Mainsail and the
  consumption booking see the same spool.
- Several slots: the assignment is kept in a small JSON file of the bridge and nothing is written to
  the printer. Material, colour and the grams come from the Spoolman spool.

Slots are shown as units of four trays (slot n is unit n // 4, tray n % 4). While the printer is
printing, `tray_now` is the active lane (AFC) or the active extruder (`extruder`, `extruder1`, ...)
when it is one of the slots. Except with AFC a loaded slot cannot be seen, so a Klipper printer
does not take part in Auto.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from urllib.parse import quote
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import Adapter, AdapterError, empty_tray, make_unit
from .moonraker import MoonrakerClient
from .u1 import BUSY, STATE_MAP, extruder_index

PER_UNIT = 4
MAX_LANES = 16
OBJECTS = "print_stats&toolhead&virtual_sdcard"
LANE_NAME = re.compile(r"^[A-Za-z0-9_.\-]+$")
ACTIVE_SPOOL = "/server/spoolman/spool_id"

Lookup = Callable[[int], Tuple[str, Optional[dict]]]


class KlipperAdapter(Adapter):
    def __init__(self, client: MoonrakerClient, slots: int = 1, assignments_path: str = "",
                 spool_lookup: Optional[Lookup] = None, use_afc: bool = True,
                 settle_s: float = 6.0, poll_s: float = 0.5):
        if slots < 0:
            raise ValueError("the number of slots cannot be negative")
        self.client = client
        self.slots = max(1, slots)               # without AFC: slots 0 (auto) means one slot
        self.single = self.slots == 1
        self.use_afc = use_afc
        self.settle_s = settle_s
        self.poll_s = poll_s
        self.source = ""                         # where the slots came from at the last reading, for the interface
        self.path = assignments_path
        self.lookup = spool_lookup
        self.lock = threading.Lock()
        self.data: Dict[str, int] = {}
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.data = {str(k): int(v) for k, v in json.load(f).items()}
            except (OSError, ValueError, AttributeError):
                self.data = {}

    # -- which spool sits where

    def _active_spool(self) -> Optional[int]:
        doc = self.client.get(ACTIVE_SPOOL)
        try:
            value = doc["result"]["spool_id"]
        except (KeyError, TypeError):
            raise AdapterError(502, "unexpected Moonraker answer")
        return int(value) if isinstance(value, int) and value > 0 else None

    def _assigned(self) -> Dict[int, int]:
        if self.single:
            spool = self._active_spool()
            return {0: spool} if spool else {}
        with self.lock:
            return {int(k): v for k, v in self.data.items() if v and 0 <= int(k) < self.slots}

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)

    # -- AFC lanes

    def _lanes(self, raw: Dict[str, Any]) -> List[str]:
        """The lane names of the AFC add-on, or [] when the printer has none (or AFC is switched off)."""
        afc = raw.get("AFC")
        names = afc.get("lanes") if self.use_afc and isinstance(afc, dict) else None
        if not isinstance(names, list):
            return []
        return [n for n in names if isinstance(n, str) and n][:MAX_LANES]

    def _lane_objects(self, lanes: List[str]) -> Dict[str, Dict[str, Any]]:
        raw = self.client.query("&".join(quote("AFC_lane " + n) for n in lanes))
        return {n: raw.get("AFC_lane " + n) or {} for n in lanes}

    @staticmethod
    def _lane_spool(lane: Dict[str, Any]) -> Optional[int]:
        try:
            value = int(lane.get("spool_id") or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _lane_tray(self, tray_id: int, lane: Dict[str, Any]) -> Dict[str, Any]:
        spool_id = self._lane_spool(lane)
        if not (lane.get("prep") or lane.get("load")):
            return empty_tray(tray_id)                 # nothing in the lane
        tray = self._tray(tray_id, spool_id) if spool_id and not lane.get("material") else empty_tray(tray_id)
        tray["exists"] = True
        tray["spool_id"] = spool_id
        material = str(lane.get("material") or "")
        color = str(lane.get("color") or "").lstrip("#")
        if material:
            tray["tray_type"] = material
            tray["tray_sub_brands"] = str(lane.get("filament_name") or material)[:19]
        if len(color) == 6:
            tray["tray_color"] = color.upper() + "FF"
        return tray

    # -- reading

    def _tray(self, tray_id: int, spool_id: Optional[int]) -> Dict[str, Any]:
        tray = empty_tray(tray_id)
        if not spool_id:
            return tray
        tray.update({"exists": True, "spool_id": spool_id})
        status, spool = self.lookup(spool_id) if self.lookup else ("down", None)
        filament = (spool or {}).get("filament") or {} if status == "ok" else {}
        material = str(filament.get("material") or "")
        vendor = str((filament.get("vendor") or {}).get("name") or "")
        color = str(filament.get("color_hex") or "").lstrip("#")
        tray["tray_type"] = material
        tray["tray_sub_brands"] = ("%s %s" % (vendor, material)).strip()[:19]
        if len(color) == 6:
            tray["tray_color"] = color.upper() + "FF"
        return tray

    def status(self) -> Dict[str, Any]:
        raw = self.client.query(OBJECTS + "&AFC")
        state = (raw.get("print_stats") or {}).get("state", "")
        lanes = self._lanes(raw)
        if lanes:
            self.source = "AFC"
            lane_data = self._lane_objects(lanes)
            trays = [self._lane_tray(n % PER_UNIT, lane_data[name]) for n, name in enumerate(lanes)]
            count = len(lanes)
        else:
            assigned = self._assigned()
            self.source = "Moonraker active spool" if self.single else "list of the bridge"
            trays = [self._tray(slot % PER_UNIT, assigned.get(slot)) for slot in range(self.slots)]
            count = self.slots
        units: List[Dict[str, Any]] = [make_unit(first // PER_UNIT, trays[first:first + PER_UNIT])
                                       for first in range(0, count, PER_UNIT)]

        tray_now = 255
        if state in BUSY:
            if lanes:
                current = (raw.get("AFC") or {}).get("current_lane")
                tray_now = lanes.index(current) if current in lanes else 255
            else:
                idx = extruder_index((raw.get("toolhead") or {}).get("extruder", ""))
                if self.single and trays[0]["exists"]:
                    tray_now = 0
                elif idx is not None and idx < self.slots:
                    tray_now = idx
            progress = (raw.get("virtual_sdcard") or {}).get("progress") or 0
            percent = max(0, min(100, int(round(float(progress) * 100))))
        else:
            percent = 100 if state == "complete" else 0
        return {"ams_exists": True, "tray_now": tray_now, "gcode_state": STATE_MAP.get(state, "IDLE"),
                "mc_percent": percent, "ams": units, "vt_tray": []}

    # -- writing

    def _probe(self) -> List[str]:
        """Refuses while printing, returns the AFC lanes ([] without AFC)."""
        raw = self.client.query("print_stats&AFC")
        if (raw.get("print_stats") or {}).get("state") in BUSY:
            raise AdapterError(503, "printer is printing")
        return self._lanes(raw)

    def _slot(self, ams_id: int, tray_id: int, count: int) -> int:
        slot = ams_id * PER_UNIT + tray_id
        if ams_id < 0 or not 0 <= tray_id < PER_UNIT or not 0 <= slot < count:
            raise AdapterError(404, "tray %d/%d not found" % (ams_id, tray_id))
        return slot

    def _set_lane(self, lane: str, spool_id: Optional[int]) -> None:
        if not LANE_NAME.match(lane):
            raise AdapterError(502, "lane name %r cannot be sent" % lane)
        self.client.gcode("SET_SPOOL_ID LANE=%s SPOOL_ID=%s" % (lane, spool_id if spool_id else ""))

    def _wait_for(self, lane: str, spool_id: Optional[int]) -> None:
        deadline = time.time() + self.settle_s
        while True:
            if self._lane_spool(self._lane_objects([lane])[lane]) == spool_id:
                return
            if time.time() >= deadline:
                raise AdapterError(502, "the printer did not take the change")
            time.sleep(self.poll_s)

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        lanes = self._probe()
        if lanes:
            slot = self._slot(ams_id, tray_id, len(lanes))
            data = self._lane_objects(lanes)
            for other in lanes:                                        # one lane per spool
                if other != lanes[slot] and self._lane_spool(data[other]) == spool_id:
                    self._set_lane(other, None)
                    self._wait_for(other, None)
            self._set_lane(lanes[slot], spool_id)
            self._wait_for(lanes[slot], spool_id)
            return
        slot = self._slot(ams_id, tray_id, self.slots)
        if self.single:
            self.client.post(ACTIVE_SPOOL, {"spool_id": spool_id})
            if self._active_spool() != spool_id:
                raise AdapterError(502, "Moonraker did not take the spool (is [spoolman] configured?)")
            return
        with self.lock:
            for key in [k for k, v in self.data.items() if v == spool_id]:     # one slot per spool
                del self.data[key]
            self.data[str(slot)] = spool_id
            self._save()

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        lanes = self._probe()
        if lanes:
            slot = self._slot(ams_id, tray_id, len(lanes))
            held = self._lane_spool(self._lane_objects([lanes[slot]])[lanes[slot]])
            if held:
                self._set_lane(lanes[slot], None)
                self._wait_for(lanes[slot], None)
            return held
        slot = self._slot(ams_id, tray_id, self.slots)
        if self.single:
            held = self._active_spool()
            if held:
                self.client.post(ACTIVE_SPOOL, {"spool_id": None})
            return held
        with self.lock:
            held = self.data.pop(str(slot), None)
            self._save()
        return held or None
