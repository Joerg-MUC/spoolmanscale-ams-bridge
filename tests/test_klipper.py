from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from typing import Any, Dict
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters import build_adapter  # noqa: E402
from ams_bridge.adapters.base import AdapterError  # noqa: E402
from ams_bridge.adapters.klipper import ACTIVE_SPOOL, KlipperAdapter  # noqa: E402

SPOOLS = {
    12: {"id": 12, "filament": {"material": "PLA", "color_hex": "FF8800", "vendor": {"name": "eSun"}}},
    13: {"id": 13, "filament": {"material": "PETG-CF", "color_hex": "#000000", "vendor": {"name": "Tinmorry"}}},
    14: {"id": 14, "filament": {"material": "ABS", "color_hex": "FFFFFF", "vendor": {"name": "Bambu Lab"}}},
}


def lookup(spool_id):
    return ("ok", SPOOLS[spool_id]) if spool_id in SPOOLS else ("missing", None)


class FakeKlipper:
    """Moonraker as far as the adapter needs it: three objects and the active spool."""

    def __init__(self, state: str = "standby", extruder: str = "extruder"):
        self.objects: Dict[str, Any] = {"print_stats": {"state": state}, "toolhead": {"extruder": extruder},
                                        "virtual_sdcard": {"progress": 0.4}}
        self.active = None
        self.posts = []
        self.accept = True
        self.scripts = []
        self.accept_gcode = True

    def query(self, objects: str):
        # like Moonraker: an object the printer does not have is left out
        names = [unquote(n) for n in objects.split("&")]
        return {name: dict(self.objects[name]) for name in names if name in self.objects}

    def gcode(self, script: str):
        self.scripts.append(script)
        m = re.match(r"SET_SPOOL_ID LANE=(\S+) SPOOL_ID=(\d*)$", script)
        assert m, script
        lane = self.objects["AFC_lane " + m.group(1)]
        if self.accept_gcode:
            lane["spool_id"] = int(m.group(2)) if m.group(2) else None

    def add_afc(self, names, **fields):
        """Lanes of the AFC add-on, as the real objects look (the fields the adapter reads)."""
        self.objects["AFC"] = {"lanes": list(names), "current_lane": None}
        for n, name in enumerate(names):
            lane = {"name": name, "lane": n, "extruder": "extruder", "map": "T%d" % n, "load": True, "prep": True,
                    "material": "PLA", "filament_name": "eSun PLA", "spool_id": None, "color": "#A6A9AE"}
            lane.update(fields)
            self.objects["AFC_lane " + name] = lane

    def get(self, path: str):
        assert path == ACTIVE_SPOOL
        return {"result": {"spool_id": self.active}}

    def post(self, path: str, doc: dict):
        assert path == ACTIVE_SPOOL
        self.posts.append(doc)
        if self.accept:
            self.active = doc["spool_id"]
        return {"result": doc}


class SingleSlotTest(unittest.TestCase):
    def setUp(self):
        self.moon = FakeKlipper()
        self.adapter = KlipperAdapter(self.moon, 1, spool_lookup=lookup)

    def tray(self):
        return self.adapter.status()["ams"][0]["tray"][0]

    def test_empty_when_moonraker_has_no_spool(self):
        doc = self.adapter.status()
        self.assertEqual([len(u["tray"]) for u in doc["ams"]], [1])
        self.assertFalse(self.tray()["exists"])

    def test_the_active_spool_is_the_slot(self):
        self.moon.active = 12
        t = self.tray()
        self.assertEqual((t["exists"], t["spool_id"], t["tray_type"], t["tray_color"]), (True, 12, "PLA", "FF8800FF"))
        self.assertEqual(t["tray_sub_brands"], "eSun PLA")

    def test_assign_sets_moonrakers_active_spool(self):
        self.adapter.assign(13, 0, 0)
        self.assertEqual(self.moon.posts, [{"spool_id": 13}])
        self.assertEqual(self.tray()["spool_id"], 13)
        self.assertEqual(self.tray()["tray_color"], "000000FF")          # a leading # is dropped

    def test_unassign_clears_it(self):
        self.moon.active = 12
        self.assertEqual(self.adapter.unassign(0, 0), 12)
        self.assertEqual(self.moon.posts, [{"spool_id": None}])
        self.assertIsNone(self.adapter.unassign(0, 0))

    def test_a_moonraker_that_does_not_take_it_is_an_error(self):
        self.moon.accept = False
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(12, 0, 0)
        self.assertEqual(ctx.exception.code, 502)

    def test_nothing_is_written_while_printing_or_unknown(self):
        for state in ("printing", ""):
            self.moon.objects["print_stats"]["state"] = state
            with self.assertRaises(AdapterError) as ctx:
                self.adapter.assign(12, 0, 0)
            self.assertEqual(ctx.exception.code, 503)
        self.assertEqual(self.moon.posts, [])

    def test_a_paused_print_takes_a_new_spool(self):
        self.moon.objects["print_stats"]["state"] = "paused"
        self.adapter.assign(12, 0, 0)
        self.assertEqual(self.moon.posts, [{"spool_id": 12}])

    def test_unknown_tray(self):
        for ams, tray in ((0, 1), (1, 0)):
            with self.assertRaises(AdapterError) as ctx:
                self.adapter.assign(12, ams, tray)
            self.assertEqual(ctx.exception.code, 404)

    def test_printing_shows_the_slot_as_active(self):
        self.moon.active = 12
        self.moon.objects["print_stats"]["state"] = "printing"
        doc = self.adapter.status()
        self.assertEqual((doc["tray_now"], doc["gcode_state"], doc["mc_percent"]), (0, "RUNNING", 40))


class SeveralSlotsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "slots.json")
        self.moon = FakeKlipper()
        self.adapter = KlipperAdapter(self.moon, 7, self.path, spool_lookup=lookup)

    def tearDown(self):
        self.dir.cleanup()

    def test_seven_slots_are_two_units(self):
        doc = self.adapter.status()
        self.assertEqual([(u["id"], len(u["tray"])) for u in doc["ams"]], [(0, 4), (1, 3)])
        self.assertFalse(any(t["exists"] for u in doc["ams"] for t in u["tray"]))

    def test_assign_keeps_the_spool_in_the_file_and_not_in_the_printer(self):
        self.adapter.assign(12, 1, 2)                       # slot 6
        self.assertEqual(self.moon.posts, [])
        tray = self.adapter.status()["ams"][1]["tray"][2]
        self.assertEqual((tray["exists"], tray["spool_id"], tray["tray_type"]), (True, 12, "PLA"))
        again = KlipperAdapter(self.moon, 7, self.path, spool_lookup=lookup)         # survives a restart
        self.assertEqual(again.status()["ams"][1]["tray"][2]["spool_id"], 12)

    def test_one_slot_per_spool_and_a_new_spool_replaces_the_old_one(self):
        self.adapter.assign(12, 0, 0)
        self.adapter.assign(12, 0, 3)
        trays = {(u["id"], t["id"]): t["spool_id"] for u in self.adapter.status()["ams"] for t in u["tray"]}
        self.assertIsNone(trays[(0, 0)])
        self.assertEqual(trays[(0, 3)], 12)
        self.adapter.assign(13, 0, 3)
        self.assertEqual(self.adapter.status()["ams"][0]["tray"][3]["spool_id"], 13)

    def test_unassign_returns_the_spool(self):
        self.adapter.assign(14, 0, 1)
        self.assertEqual(self.adapter.unassign(0, 1), 14)
        self.assertIsNone(self.adapter.unassign(0, 1))

    def test_the_slot_after_the_last_does_not_exist(self):
        for ams, tray in ((1, 3), (2, 0), (0, 4)):
            with self.assertRaises(AdapterError) as ctx:
                self.adapter.assign(12, ams, tray)
            self.assertEqual(ctx.exception.code, 404)

    def test_the_active_extruder_is_the_active_slot(self):
        self.moon.objects["print_stats"]["state"] = "printing"
        self.moon.objects["toolhead"]["extruder"] = "extruder5"
        self.assertEqual(self.adapter.status()["tray_now"], 5)
        self.moon.objects["toolhead"]["extruder"] = "extruder9"          # not one of the slots
        self.assertEqual(self.adapter.status()["tray_now"], 255)

    def test_a_spool_the_inventory_does_not_know_is_still_shown(self):
        self.adapter.assign(99, 0, 0)
        tray = self.adapter.status()["ams"][0]["tray"][0]
        self.assertEqual((tray["exists"], tray["spool_id"], tray["tray_type"]), (True, 99, ""))

    def test_built_from_a_config_entry(self):
        adapter = build_adapter({"type": "klipper", "url": "http://x:7125", "slots": 4,
                                 "assignments_file": self.path}, spool_lookup=lookup)
        self.assertIsInstance(adapter, KlipperAdapter)
        self.assertEqual(adapter.slots, 4)


if __name__ == "__main__":
    unittest.main()


class AfcTest(unittest.TestCase):
    def setUp(self):
        self.moon = FakeKlipper()
        self.moon.add_afc(["E0", "E1", "E2", "E3", "E4", "E5"])           # six lanes on one extruder
        self.moon.objects["AFC_lane E0"].update(spool_id=12, material="PETG-CF", color="#000000",
                                                filament_name="Tinmorry PETG-CF")
        self.moon.objects["AFC_lane E3"].update(spool_id=14, prep=False, load=False)
        self.adapter = KlipperAdapter(self.moon, 0, spool_lookup=lookup, settle_s=0.2, poll_s=0.02)

    def trays(self):
        st = self.adapter.status()
        return st, [t for u in st["ams"] for t in u["tray"]]

    def test_the_lanes_are_the_slots_not_the_extruders(self):
        st, trays = self.trays()
        self.assertEqual([len(u["tray"]) for u in st["ams"]], [4, 2])
        self.assertEqual(len(trays), 6)
        self.assertEqual(self.adapter.source, "AFC")

    def test_a_lane_gives_material_colour_and_spool(self):
        _st, trays = self.trays()
        self.assertTrue(trays[0]["exists"])
        self.assertEqual((trays[0]["tray_type"], trays[0]["tray_color"], trays[0]["spool_id"]), ("PETG-CF", "000000FF", 12))
        self.assertEqual(trays[0]["tray_sub_brands"], "Tinmorry PETG-CF"[:19])
        self.assertTrue(trays[1]["exists"])
        self.assertIsNone(trays[1]["spool_id"])

    def test_an_empty_lane_is_empty_even_with_a_spool_id(self):
        _st, trays = self.trays()
        self.assertFalse(trays[3]["exists"])
        self.assertIsNone(trays[3]["spool_id"])

    def test_a_lane_without_material_takes_it_from_spoolman(self):
        self.moon.objects["AFC_lane E1"].update(spool_id=13, material="", color="")
        _st, trays = self.trays()
        self.assertEqual((trays[1]["tray_type"], trays[1]["tray_color"]), ("PETG-CF", "000000FF"))

    def test_the_active_lane_while_printing(self):
        self.moon.objects["print_stats"]["state"] = "printing"
        self.moon.objects["AFC"]["current_lane"] = "E4"
        self.assertEqual(self.adapter.status()["tray_now"], 4)
        self.moon.objects["print_stats"]["state"] = "standby"
        self.assertEqual(self.adapter.status()["tray_now"], 255)

    def test_assign_runs_set_spool_id_for_the_lane(self):
        self.adapter.assign(13, 1, 0)                                     # slot 4 = lane E4
        self.assertEqual(self.moon.scripts, ["SET_SPOOL_ID LANE=E4 SPOOL_ID=13"])
        self.assertEqual(self.moon.objects["AFC_lane E4"]["spool_id"], 13)

    def test_a_spool_sits_in_one_lane_only(self):
        self.adapter.assign(12, 1, 1)
        self.assertEqual(self.moon.scripts, ["SET_SPOOL_ID LANE=E0 SPOOL_ID=", "SET_SPOOL_ID LANE=E5 SPOOL_ID=12"])
        self.assertIsNone(self.moon.objects["AFC_lane E0"]["spool_id"])

    def test_unassign_clears_the_lane(self):
        self.assertEqual(self.adapter.unassign(0, 0), 12)
        self.assertIsNone(self.moon.objects["AFC_lane E0"]["spool_id"])
        self.assertIsNone(self.adapter.unassign(0, 1))                    # nothing there, nothing sent
        self.assertEqual(len(self.moon.scripts), 1)

    def test_not_a_lane_is_404(self):
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(12, 1, 2)                                 # slot 6, only 0 to 5 exist
        self.assertEqual(ctx.exception.code, 404)

    def test_nothing_is_written_while_printing(self):
        self.moon.objects["print_stats"]["state"] = "printing"
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(13, 0, 1)
        self.assertEqual(ctx.exception.code, 503)
        self.assertEqual(self.moon.scripts, [])

    def test_a_paused_print_takes_a_new_spool(self):
        self.moon.objects["print_stats"]["state"] = "paused"
        self.adapter.assign(13, 0, 1)
        self.assertEqual(self.moon.scripts, ["SET_SPOOL_ID LANE=E1 SPOOL_ID=13"])

    def test_a_printer_that_ignores_the_change_is_reported(self):
        self.moon.accept_gcode = False
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(13, 0, 1)
        self.assertEqual(ctx.exception.code, 502)

    def test_afc_can_be_switched_off(self):
        adapter = KlipperAdapter(self.moon, 3, spool_lookup=lookup, use_afc=False)
        st = adapter.status()
        self.assertEqual([len(u["tray"]) for u in st["ams"]], [3])
        self.assertEqual(adapter.source, "list of the bridge")

    def test_without_afc_slots_zero_is_one_slot(self):
        plain = FakeKlipper()
        adapter = KlipperAdapter(plain, 0, spool_lookup=lookup)
        self.assertEqual(len(adapter.status()["ams"][0]["tray"]), 1)
        self.assertEqual(adapter.source, "Moonraker active spool")

    def test_a_lane_name_that_cannot_be_sent_is_refused(self):
        self.moon.add_afc(["E 0"])
        with self.assertRaises(AdapterError):
            KlipperAdapter(self.moon, 0, settle_s=0.1, poll_s=0.02).assign(12, 0, 0)
