from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters import bambu, u1stock  # noqa: E402
from ams_bridge.adapters import build_adapter  # noqa: E402
from ams_bridge.adapters.base import AdapterError  # noqa: E402
from ams_bridge.adapters.u1stock import U1StockAdapter  # noqa: E402
from tests.fakes import FakeMoonraker  # noqa: E402


class StockTest(unittest.TestCase):
    """A U1 with the stock firmware: channel 0 official PETG-CF, 1 empty, 2 chipless (material entered by hand)."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "stock.json")
        old = bambu.EMPTY_DEBOUNCE_S
        bambu.EMPTY_DEBOUNCE_S = u1stock.EMPTY_DEBOUNCE_S = 0.2
        self.addCleanup(lambda: (setattr(bambu, "EMPTY_DEBOUNCE_S", old), setattr(u1stock, "EMPTY_DEBOUNCE_S", old)))
        self.fake = FakeMoonraker(state="complete")
        cfg = self.fake.cfg()
        cfg["filament_exist"] = [True, False, True, True]
        cfg["filament_official"] = [True, False, False, True]
        cfg["filament_sku"] = [11, 0, 0, 12]
        cfg["filament_vendor"] = ["Snapmaker", "NONE", "Generic", "Snapmaker"]
        cfg["filament_type"] = ["PETG-CF", "NONE", "PLA", "PLA"]
        cfg["filament_color_rgba"] = ["000000FF", "FFFFFFFF", "FF0000FF", "121313FF"]
        cfg["filament_spool_id"] = [82, 0, 53, 56]        # leftover of an earlier PAXX firmware, stock never writes it
        self.adapter = self.make()

    def make(self):
        return U1StockAdapter(self.fake, self.path)

    def trays(self):
        return {t["id"]: t for t in self.adapter.status()["ams"][0]["tray"]}

    def cfg(self):
        return self.fake.cfg()

    # -- reading

    def test_the_leftover_spool_ids_of_an_older_firmware_are_ignored(self):
        self.assertEqual([t["spool_id"] for t in self.trays().values()], [None] * 4)

    def test_none_is_no_material_and_an_empty_channel_is_empty(self):
        trays = self.trays()
        self.assertFalse(trays[1]["exists"])
        self.assertEqual(trays[1]["tray_type"], "")
        self.cfg()["filament_type"][2] = "NONE"
        self.cfg()["filament_vendor"][2] = "NONE"
        self.assertEqual((self.trays()[2]["tray_type"], self.trays()[2]["tray_sub_brands"]), ("", ""))

    def test_nothing_is_written_to_the_printer(self):
        self.adapter.assign(5, 0, 0)
        self.adapter.unassign(0, 0)
        self.assertEqual(self.fake.scripts, [])

    # -- assigning

    def test_assign_shows_the_spool_and_survives_a_new_adapter(self):
        self.adapter.assign(5, 0, 0)
        self.assertEqual(self.trays()[0]["spool_id"], 5)
        self.assertEqual(self.make().status()["ams"][0]["tray"][0]["spool_id"], 5)

    def test_one_tray_per_spool(self):
        self.adapter.assign(5, 0, 0)
        self.adapter.assign(5, 0, 2)
        trays = self.trays()
        self.assertEqual((trays[0]["spool_id"], trays[2]["spool_id"]), (None, 5))

    def test_unassign_returns_the_spool(self):
        self.adapter.assign(5, 0, 2)
        self.assertEqual(self.adapter.unassign(0, 2), 5)
        self.assertIsNone(self.trays()[2]["spool_id"])
        self.assertIsNone(self.adapter.unassign(0, 2))

    def test_an_unknown_channel_is_404(self):
        for ams, tray in ((0, 4), (1, 0)):
            with self.assertRaises(AdapterError) as ctx:
                self.adapter.assign(5, ams, tray)
            self.assertEqual(ctx.exception.code, 404)

    def test_assigning_works_while_printing(self):
        self.fake.objects["print_stats"]["state"] = "printing"
        self.adapter.assign(5, 0, 0)                      # only the bridge's file changes
        self.assertEqual(self.trays()[0]["spool_id"], 5)

    def test_an_unreachable_printer_is_503(self):
        self.fake.online = False
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.status()
        self.assertEqual(ctx.exception.code, 503)

    # -- the spool changes

    def test_a_channel_that_was_emptied_and_loaded_again_loses_the_assignment(self):
        self.adapter.assign(5, 0, 2)
        self.cfg()["filament_exist"][2] = False
        self.trays()
        import time
        time.sleep(0.3)
        self.trays()                                       # still empty
        self.cfg()["filament_exist"][2] = True             # the next spool, same material and colour
        self.assertIsNone(self.trays()[2]["spool_id"])
        self.assertNotIn("0/2", self.adapter.assign_store.data)

    def test_a_flicker_of_the_sensor_is_no_unload(self):
        self.adapter.assign(5, 0, 2)
        self.cfg()["filament_exist"][2] = False
        self.trays()
        self.cfg()["filament_exist"][2] = True
        self.assertEqual(self.trays()[2]["spool_id"], 5)

    def test_an_assignment_made_into_an_empty_channel_survives_the_loading(self):
        self.adapter.assign(5, 0, 1)
        self.assertIsNone(self.trays()[1]["spool_id"])     # nothing in it yet
        self.cfg()["filament_exist"][1] = True
        self.cfg()["filament_type"][1] = "PLA"
        self.assertEqual(self.trays()[1]["spool_id"], 5)   # adopted

    def test_material_entered_on_the_display_after_the_assignment_keeps_it(self):
        self.cfg()["filament_vendor"][2] = "NONE"
        self.cfg()["filament_type"][2] = "NONE"
        self.adapter.assign(5, 0, 2)                       # the spool is loaded, the display does not know it yet
        self.assertEqual(self.trays()[2]["spool_id"], 5)
        self.cfg()["filament_type"][2] = "PETG"
        self.cfg()["filament_vendor"][2] = "eSun"
        self.assertEqual(self.trays()[2]["spool_id"], 5)

    def test_correcting_a_chipless_spool_keeps_the_assignment(self):
        self.adapter.assign(5, 0, 2)
        self.cfg()["filament_color_rgba"][2] = "00FF00FF"
        self.assertEqual(self.trays()[2]["spool_id"], 5)

    def test_another_official_spool_ends_the_assignment(self):
        self.adapter.assign(5, 0, 0)
        self.cfg()["filament_sku"][0] = 99                  # the reader found a different official spool
        self.assertIsNone(self.trays()[0]["spool_id"])
        self.assertNotIn("0/0", self.adapter.assign_store.data)

    def test_the_background_poll_sees_a_short_unload(self):
        """The scale only asks now and then, the poll thread is what notices a spool taken out and put back."""
        import time
        self.adapter.poll_s = 0.02
        self.adapter.assign(5, 0, 2)
        self.adapter.start()
        self.addCleanup(self.adapter.stop)
        self.cfg()["filament_exist"][2] = False
        time.sleep(0.4)
        self.cfg()["filament_exist"][2] = True
        time.sleep(0.2)
        self.assertNotIn("0/2", self.adapter.assign_store.data)


class RegistryTest(unittest.TestCase):
    def test_the_type_builds_the_adapter(self):
        with tempfile.TemporaryDirectory() as d:
            a = build_adapter({"type": "u1stock", "url": "http://x:7125", "assignments_file": os.path.join(d, "a.json")})
            self.addCleanup(a.stop)
            self.assertIsInstance(a, U1StockAdapter)


if __name__ == "__main__":
    unittest.main()
