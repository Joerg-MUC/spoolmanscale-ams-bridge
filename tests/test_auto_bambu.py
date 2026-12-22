"""Auto with the real Bambu adapter: a spool without a chip is loaded and the printer names no ID."""
from __future__ import annotations

import copy
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge import server  # noqa: E402
from ams_bridge.adapters.bambu import BambuAdapter  # noqa: E402
from ams_bridge.auto import AutoAdapter, AutoState, AutoWatcher  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge.server import Bridge, Printer  # noqa: E402
from tests.fake_broker import FakeBroker  # noqa: E402
from tests.fakes import FakeInventory  # noqa: E402
from tests.test_bambu import FULL, SERIAL  # noqa: E402


def wait_for(check, seconds: float = 6.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


class AutoBambuTest(unittest.TestCase):
    def setUp(self):
        old = server.STATUS_TTL_S
        server.STATUS_TTL_S = 0.0
        self.addCleanup(setattr, server, "STATUS_TTL_S", old)
        report = copy.deepcopy(FULL)
        report["gcode_state"] = "IDLE"
        report["ams"]["tray_exist_bits"] = "b"                  # trays 0, 1 and 3; tray 2 is empty
        for t in report["ams"]["ams"][0]["tray"]:
            if t["id"] == "2":
                t.clear()
                t["id"] = "2"                                   # an empty tray reports its id only, as on a real X1C
        self.broker = FakeBroker(SERIAL, report)
        self.dir = tempfile.TemporaryDirectory()
        self.adapter = BambuAdapter("127.0.0.1", SERIAL, "secret", tag_owners=lambda uid: {9} if uid == "D" * 32 else set(),
                                    assignments_path=os.path.join(self.dir.name, "assign.json"),
                                    port=self.broker.port, tls=False, log=lambda m: None)
        self.adapter.start()
        self.events = Events()
        self.state = AutoState(window_s=60)
        self.printer = Printer(1, "X1C", self.adapter, auto=True, kind="bambu")
        self.bridge = Bridge([self.printer, Printer(2, "Auto", AutoAdapter(self.state, self.events), virtual=True)],
                             FakeInventory(), events=self.events, auto=self.state)
        self.watcher = AutoWatcher(self.state, [self.printer], self.bridge.assign, self.events,
                                   poll_s=0.05, settle_s=0.3)
        self.watcher.start()
        self.assertTrue(wait_for(lambda: self.printer.snapshot()["connected"]))

    def tearDown(self):
        self.watcher.stop()
        self.adapter.client.stop()
        self.broker.close()
        self.dir.cleanup()

    def spool_in_tray_2(self):
        self.printer.forget()
        return self.adapter.status()["ams"][0]["tray"][2]["spool_id"]

    def test_a_load_without_an_id_gets_the_note(self):
        self.state.arm(22)
        time.sleep(0.3)                                         # baseline
        self.broker.push({"ams": {"tray_exist_bits": "f"}})     # tray 2 appears, no material, no chip
        self.assertTrue(wait_for(lambda: self.spool_in_tray_2() == 22), "\n".join(e["text"] for e in self.events.recent()))
        self.assertIsNone(self.state.current())

    def test_the_assignment_survives_the_material_being_entered_later(self):
        self.state.arm(22)
        time.sleep(0.3)
        self.broker.push({"ams": {"tray_exist_bits": "f"}})
        self.assertTrue(wait_for(lambda: self.spool_in_tray_2() == 22))
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [
            {"id": "2", "tray_type": "PETG", "tray_color": "00FF00FF"}]}]}})
        self.assertTrue(wait_for(lambda: self.adapter.status()["ams"][0]["tray"][2]["tray_type"] == "PETG"))
        self.assertEqual(self.spool_in_tray_2(), 22)

    def test_a_hand_made_assignment_is_not_taken_over_by_auto(self):
        """As seen on a real X1C: the tray first appears without fields, then with zero tags and the material.

        The spool assigned to the tray before it was loaded has to stay, and the note of Auto keeps waiting."""
        self.bridge.assign(self.printer, 41, 0, 2)                # tapped on the scale, the tray is still empty
        self.state.arm(22)
        time.sleep(0.3)
        self.broker.push({"ams": {"tray_exist_bits": "f"}})       # the tray appears, nothing else yet
        self.assertTrue(wait_for(lambda: self.spool_in_tray_2() == 41))
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "ABS", "tray_color": "161616FF",
                          "tray_uuid": "0" * 32, "tag_uid": "0" * 16}]}]}})
        self.assertTrue(wait_for(lambda: self.adapter.status()["ams"][0]["tray"][2]["tray_type"] == "ABS"))
        time.sleep(1.0)                                           # longer than the settle time of the watcher
        self.assertEqual(self.spool_in_tray_2(), 41)
        self.assertEqual(self.state.current(), 22)                # the note was not used

    def test_a_swapped_spool_still_drops_the_assignment(self):
        self.state.arm(22)
        time.sleep(0.3)
        self.broker.push({"ams": {"tray_exist_bits": "f"}})
        self.assertTrue(wait_for(lambda: self.spool_in_tray_2() == 22))
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [
            {"id": "2", "tray_type": "PETG", "tray_color": "00FF00FF"}]}]}})
        self.assertTrue(wait_for(lambda: self.adapter.status()["ams"][0]["tray"][2]["tray_type"] == "PETG"))
        # a different spool with a chip goes in: the tags change, the assignment is not carried over
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [
            {"id": "2", "tray_uuid": "C" * 32, "tag_uid": "1122334455667788"}]}]}})
        self.assertTrue(wait_for(lambda: self.spool_in_tray_2() is None))

    def test_a_chip_that_belongs_to_another_spool_is_left_to_the_printer(self):
        self.state.arm(22)
        time.sleep(0.3)
        self.broker.push({"ams": {"tray_exist_bits": "f", "ams": [{"id": "0", "tray": [
            {"id": "2", "tray_type": "PLA", "tray_color": "FF0000FF", "tray_uuid": "D" * 32}]}]}})
        time.sleep(1.0)
        self.assertEqual(self.state.current(), 22)              # the printer names spool 9: the note keeps waiting
        self.assertEqual(self.spool_in_tray_2(), 9)


if __name__ == "__main__":
    unittest.main()


class MultipleAmsTest(unittest.TestCase):
    """Several AMS units, the AMS Lite and the AMS HT as the printer reports them."""

    def report(self, with_module: bool):
        def unit(uid, n=4):
            u = {"id": str(uid), "humidity_raw": "-1", "temp": "0" if uid == 2 else "-47", "tray": [
                {"id": str(i), "tray_type": "PLA", "tray_color": "FF0000FF", "tray_uuid": "0" * 32,
                 "tag_uid": "0" * 16, "remain": "0"} for i in range(n)]}
            if with_module:
                u["module_type"] = {0: "ams", 1: "n3f", 2: "ams_lite", 128: "n3s"}[uid]
            return u
        # unit 0: trays 0 and 1, unit 1: tray 2, unit 2: tray 0; bit = unit * 4 + tray
        bits = (1 << 0) | (1 << 1) | (1 << (4 + 2)) | (1 << (8 + 0))
        return {"gcode_state": "IDLE", "mc_percent": 0, "ams": {
            "tray_exist_bits": "%x" % bits, "tray_now": "255",
            "ams": [unit(0), unit(1), unit(2), unit(128, 1)]},
            "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "FFFFFFFF", "tray_uuid": "0" * 32,
                        "tag_uid": "0" * 16, "remain": "0"}}

    def status(self, report, **kw):
        broker = FakeBroker(SERIAL, report)
        adapter = BambuAdapter("127.0.0.1", SERIAL, "secret", port=broker.port, tls=False, log=lambda m: None, **kw)
        adapter.start()
        self.addCleanup(lambda: (adapter.client.stop(), broker.close()))
        self.assertTrue(wait_for(lambda: adapter.have_report))
        return adapter, adapter.status()

    def test_every_unit_is_passed_on_with_its_own_trays(self):
        _a, doc = self.status(self.report(True))
        self.assertEqual([(u["id"], len(u["tray"]), u["module_type"], u["is_ams_ht"]) for u in doc["ams"]],
                         [(0, 4, "ams", False), (1, 4, "n3f", False), (2, 4, "ams_lite", False), (128, 1, "n3s", True)])
        exists = {(u["id"], t["id"]) for u in doc["ams"] for t in u["tray"] if t["exists"]}
        self.assertEqual(exists, {(0, 0), (0, 1), (1, 2), (2, 0), (128, 0)})      # the HT has no bit, its material counts
        self.assertEqual(doc["vt_tray"][0]["id"], 254)

    def test_no_sensor_no_numbers(self):
        # the Lite reports a temperature of 0 here: it has no sensor, so it is not passed on
        _a, doc = self.status(self.report(True))
        self.assertTrue(all(u["temp"] is None for u in doc["ams"]))
        self.assertTrue(all(u["humidity"] is None for u in doc["ams"]))

    def test_units_without_a_type_get_the_configured_one(self):
        _a, doc = self.status(self.report(False), ams_module="ams_lite")
        self.assertEqual([u["module_type"] for u in doc["ams"]], ["ams_lite", "ams_lite", "ams_lite", ""])
        self.assertTrue(doc["ams"][3]["is_ams_ht"])                  # the HT is known by its id

    def test_a_reported_type_is_not_overridden(self):
        _a, doc = self.status(self.report(True), ams_module="ams_lite")
        self.assertEqual([u["module_type"] for u in doc["ams"]], ["ams", "n3f", "ams_lite", "n3s"])

    def test_assignment_in_a_second_unit(self):
        adapter, _doc = self.status(self.report(True))
        adapter.assign(22, 1, 2)
        doc = adapter.status()
        self.assertEqual(doc["ams"][1]["tray"][2]["spool_id"], 22)
        self.assertIsNone(doc["ams"][0]["tray"][2]["spool_id"])
