"""Test doubles: a Moonraker that behaves like the U1's, and an inventory."""
from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from ams_bridge.adapters.base import AdapterError

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def load(name: str) -> Dict[str, Any]:
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)["result"]["status"]


class FakeMoonraker:
    """Holds the U1's objects and runs the two gcode commands the adapter sends."""

    def __init__(self, state: str = "complete", extruder: str = "extruder1", progress: float = 0.0):
        self.objects: Dict[str, Any] = {}
        self.objects.update(copy.deepcopy(load("u1_print_task_config.json")))
        self.objects.update(copy.deepcopy(load("u1_print_stats.json")))
        self.objects["print_stats"]["state"] = state
        self.objects["toolhead"] = {"extruder": extruder}
        self.objects["virtual_sdcard"] = {"progress": progress}
        # Synthetic tags (7 bytes each, as the U1 reports them), channel n reads 04 00 00 00 00 00 0n.
        self.objects["filament_detect"] = {"info": [
            {"CARD_UID": [4, 0, 0, 0, 0, 0, n]} for n in range(4)]}
        for name in ("extruder", "extruder1", "extruder2", "extruder3"):
            self.objects[name] = {"pressure_advance": 0.02}
        self.online = True
        self.accept_set_spool_id = True      # False: the macro runs but the channel stays unchanged
        self.scripts: List[str] = []

    def cfg(self) -> Dict[str, Any]:
        return self.objects["print_task_config"]

    def query(self, objects: str) -> Dict[str, Any]:
        if not self.online:
            raise AdapterError(503, "Moonraker not reachable")
        return {name: copy.deepcopy(self.objects[name]) for name in objects.split("&")}

    def gcode(self, script: str) -> None:
        if not self.online:
            raise AdapterError(503, "Moonraker not reachable")
        self.scripts.append(script)
        m = re.fullmatch(r"SET_SPOOL_ID CHANNEL=(\d+) SPOOL_ID=(\d+)", script)
        if m:
            if self.accept_set_spool_id:
                self.cfg()["filament_spool_id"][int(m.group(1))] = int(m.group(2))
            return
        m = re.fullmatch(r"SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=(\d+) FILAMENT_SPOOL_ID=0 FORCE=1", script)
        if m:
            n = int(m.group(1))
            self.cfg()["filament_spool_id"][n] = 0
            # The firmware runs FLOW_RESET_K with it: the head falls back to the material default.
            self.objects["extruder%d" % n if n else "extruder"]["pressure_advance"] = 0.02
            return
        m = re.fullmatch(r"SET_PRESSURE_ADVANCE EXTRUDER=(extruder\d?) ADVANCE=([0-9.]+)", script)
        if m:
            self.objects[m.group(1)]["pressure_advance"] = float(m.group(2))
            return
        raise AssertionError("unexpected gcode: %r" % script)


class FakeInventory:
    """Spoolman stand-in: spool ids 1..99 exist, 404 for the rest, 'down' on request."""

    base = "http://inventory.test"

    def __init__(self):
        self.down = False
        self.locations = {}

    def spool(self, spool_id: int) -> Tuple[str, Optional[dict]]:
        if self.down:
            return "down", None
        if 1 <= spool_id <= 99:
            return "ok", {"id": spool_id, "remaining_weight": 100.0 + spool_id}
        return "missing", None

    def set_location(self, spool_id: int, location: str) -> bool:
        if self.down:
            return False
        self.locations[spool_id] = location
        return True

    def remain_g(self, spool_id: int) -> Optional[int]:
        status, spool = self.spool(spool_id)
        return int(spool["remaining_weight"]) if status == "ok" and spool else None
