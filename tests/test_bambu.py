from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters import bambu  # noqa: E402
from ams_bridge.adapters.base import AdapterError  # noqa: E402
from ams_bridge.adapters.bambu import BambuAdapter, _temp, merge, to_int  # noqa: E402
from tests.fake_broker import FakeBroker  # noqa: E402

SERIAL = "TESTSERIAL0001"
UUID_A = "A" * 32
UUID_B = "B" * 32


def tray(i, ttype="", color="", uuid="0" * 32, tag="0" * 16, remain="-1"):
    return {"id": str(i), "tray_type": ttype, "tray_color": color, "tray_uuid": uuid,
            "tag_uid": tag, "tray_sub_brands": ttype and "Bambu " + ttype, "remain": remain,
            "tray_info_idx": "GFA00" if ttype else ""}


FULL = {
    "gcode_state": "RUNNING", "mc_percent": 62,
    "ams": {"tray_now": "1", "ams": [
        {"id": "0", "humidity": "4", "temp": "24.5", "tray": [
            tray(0, "PLA", "FF0000FF", UUID_A, "1122334455667788", "88"),
            tray(1, "PETG", "00FF00FF", UUID_B, "0" * 16, "50"),
            tray(2),
            tray(3, "PLA", "0000FFFF"),                 # third-party spool, no chip
        ]},
        {"id": "128", "humidity": "2", "temp": "30", "tray": [tray(0, "TPU", "FFFFFFFF")]},
    ]},
    "vt_tray": {"id": "254", "tray_type": "ABS", "tray_color": "000000FF", "tray_uuid": "0" * 32,
                "tag_uid": "0" * 16, "remain": "0"},
}


class Owners:
    """tag uid -> set of spool ids, like Inventory.card_owners."""

    def __init__(self, table):
        self.table = table

    def __call__(self, uid):
        return self.table.get(uid, set())


class BambuBase(unittest.TestCase):
    def setUp(self):
        self.broker = FakeBroker(SERIAL, FULL)
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "assign.json")
        self.owners = Owners({UUID_A: {11}, UUID_B: {12}})
        self.adapters = []
        self.adapter = self.make()

    def make(self, owners=None, password="secret"):
        a = BambuAdapter("127.0.0.1", SERIAL, password, tag_owners=owners or self.owners,
                         assignments_path=self.path, port=self.broker.port, tls=False, log=lambda m: None)
        a.start()
        self.adapters.append(a)
        return a

    def tearDown(self):
        for a in self.adapters:
            a.client.stop()
        self.broker.close()
        self.dir.cleanup()

    def wait_status(self, adapter=None, tries=100):
        adapter = adapter or self.adapter
        for _ in range(tries):
            try:
                return adapter.status()
            except AdapterError:
                time.sleep(0.05)
        self.fail("no status")


class BambuTest(BambuBase):
    def test_status_is_normalized_to_integers(self):
        s = self.wait_status()
        self.assertEqual((s["tray_now"], s["mc_percent"], s["gcode_state"]), (1, 62, "RUNNING"))
        self.assertTrue(s["ams_exists"])
        unit = s["ams"][0]
        self.assertEqual((unit["id"], unit["humidity"], unit["is_ams_ht"]), (0, None, False))
        self.assertEqual([t["id"] for t in unit["tray"]], [0, 1, 2, 3])
        self.assertEqual(unit["tray"][0]["remain"], 88)
        self.assertTrue(s["ams"][1]["is_ams_ht"])
        self.assertEqual(s["ams"][1]["id"], 128)
        self.assertEqual(s["vt_tray"][0]["id"], 254)

    def test_no_sensor_and_unchipped_spool(self):
        s = self.wait_status()
        self.assertEqual(s["ams"][0]["temp"], 24.5)
        self.assertEqual(s["ams"][0]["tray"][3]["remain"], -1)       # no chip: remain unknown
        self.assertEqual(s["ams"][0]["tray"][0]["remain"], 88)
        self.assertIsNone(_temp("-47.0"))

    def test_humidity_is_a_percentage_never_the_index(self):
        s = self.wait_status()
        self.assertIsNone(s["ams"][0]["humidity"])            # report has only the 1 to 5 index
        self.broker.push({"ams": {"ams": [{"id": "0", "humidity_raw": "37"}]}})
        for _ in range(100):
            if self.adapter.status()["ams"][0]["humidity"] == 37:
                break
            time.sleep(0.05)
        self.assertEqual(self.adapter.status()["ams"][0]["humidity"], 37)

    def test_tray_exist_bits_decide_what_is_loaded(self):
        self.wait_status()
        # Tray 2 is reported as present by the printer although it names no material yet.
        self.broker.push({"ams": {"tray_exist_bits": "d"}})           # trays 0, 2, 3
        for _ in range(100):
            ex = [t["exists"] for t in self.adapter.status()["ams"][0]["tray"]]
            if ex == [True, False, True, True]:
                break
            time.sleep(0.05)
        self.assertEqual(ex, [True, False, True, True])

    def test_empty_tray_and_unknown_spool(self):
        s = self.wait_status()
        self.assertFalse(s["ams"][0]["tray"][2]["exists"])
        self.assertIsNone(s["ams"][0]["tray"][3]["spool_id"])      # no chip, not assigned
        self.assertIsNone(s["vt_tray"][0]["spool_id"])

    def test_spool_found_by_tray_uuid(self):
        s = self.wait_status()
        self.assertEqual(s["ams"][0]["tray"][0]["spool_id"], 11)
        self.assertEqual(s["ams"][0]["tray"][1]["spool_id"], 12)

    def test_spool_found_by_chip_uid_when_uuid_is_unknown(self):
        owners = Owners({"1122334455667788": {21}})
        a = self.make(owners)
        self.assertEqual(self.wait_status(a)["ams"][0]["tray"][0]["spool_id"], 21)

    def test_ambiguous_tag_is_not_guessed(self):
        a = self.make(Owners({UUID_A: {11, 13}}))
        self.assertIsNone(self.wait_status(a)["ams"][0]["tray"][0]["spool_id"])

    def test_requests_a_full_report_and_nothing_else(self):
        self.wait_status()
        self.assertEqual(self.broker.requests[0]["pushing"]["command"], "pushall")
        self.assertTrue(all("pushing" in r for r in self.broker.requests))

    def test_partial_report_changes_only_what_it_names(self):
        self.wait_status()
        self.broker.push({"mc_percent": 70, "ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "PLA",
                          "tray_color": "ABCDEFFF"}]}]}})
        for _ in range(100):
            s = self.adapter.status()
            if s["mc_percent"] == 70:
                break
            time.sleep(0.05)
        self.assertEqual(s["mc_percent"], 70)
        self.assertEqual(s["tray_now"], 1)
        self.assertEqual(s["ams"][0]["tray"][2]["tray_color"], "ABCDEFFF")
        self.assertEqual(s["ams"][0]["tray"][0]["spool_id"], 11)

    def test_not_connected_is_503(self):
        a = self.make(password="wrong")
        for _ in range(100):
            if self.broker.refused:
                break
            time.sleep(0.05)
        self.assertGreaterEqual(self.broker.refused, 1)
        with self.assertRaises(AdapterError) as ctx:
            a.status()
        self.assertEqual(ctx.exception.code, 503)

    def test_manual_assignment_overrides_and_survives_restart(self):
        self.wait_status()
        self.adapter.assign(40, 0, 3)
        self.assertEqual(self.adapter.status()["ams"][0]["tray"][3]["spool_id"], 40)
        again = self.make()
        self.assertEqual(self.wait_status(again)["ams"][0]["tray"][3]["spool_id"], 40)

    def test_link_survives_a_busy_printer(self):
        # A printer that talks all the time must still be pinged, or its broker hangs up.
        self.adapter.client.stop()                    # only this client may talk to the broker
        time.sleep(0.3)
        self.broker.drop_silent_after = 1.0
        a = self.make()
        a.client.keepalive = 1
        self.wait_status(a)
        for _ in range(35):                           # 3.5 s of reports every 0.1 s
            self.broker.push({"mc_percent": 1})
            time.sleep(0.1)
        self.assertTrue(a.client.connected.is_set())
        self.assertGreaterEqual(self.broker.pings, 2)

    def test_assignment_works_while_the_link_is_down(self):
        self.wait_status()
        self.adapter.client.stop()
        for _ in range(100):
            if not self.adapter.client.connected.is_set():
                break
            time.sleep(0.05)
        with self.assertRaises(AdapterError):
            self.adapter.status()                     # the status needs the live link
        self.adapter.assign(40, 0, 3)                 # the assignment does not
        self.assertEqual(self.adapter.unassign(0, 3), 40)

    def test_assignment_ends_when_the_spool_in_the_tray_changes(self):
        self.wait_status()
        self.adapter.assign(40, 0, 3)
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_color": "123456FF"}]}]}})
        for _ in range(100):
            t = self.adapter.status()["ams"][0]["tray"][3]
            if t["tray_color"] == "123456FF":
                break
            time.sleep(0.05)
        self.assertIsNone(t["spool_id"])

    def test_one_tray_per_spool(self):
        self.wait_status()
        self.adapter.assign(40, 0, 3)
        self.adapter.assign(40, 255, 254)
        s = self.adapter.status()
        self.assertIsNone(s["ams"][0]["tray"][3]["spool_id"])
        self.assertEqual(s["vt_tray"][0]["spool_id"], 40)

    def test_assign_can_take_a_spool_from_a_tray_where_the_tag_found_it(self):
        self.wait_status()
        self.adapter.assign(11, 0, 3)                   # spool 11 is recognised in tray 0
        s = self.adapter.status()
        self.assertEqual(s["ams"][0]["tray"][3]["spool_id"], 11)
        self.assertIsNone(s["ams"][0]["tray"][0]["spool_id"])

    def test_unassign_keeps_the_tag_match_off(self):
        self.wait_status()
        self.assertEqual(self.adapter.unassign(0, 0), 11)
        self.assertIsNone(self.adapter.status()["ams"][0]["tray"][0]["spool_id"])

    def test_assign_unknown_tray_is_404(self):
        self.wait_status()
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(40, 0, 7)
        self.assertEqual(ctx.exception.code, 404)

    def test_material_filled_in_later_when_the_first_report_had_no_tag_fields(self):
        """As seen on a real X1C: the tray was first reported without any field, then with zero tags and the material."""
        self.wait_status()
        self.adapter.assign_store.data["0/2"] = {"spool_id": 41, "sig": ["", "00000000", "", ""]}
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "ABS", "tray_color": "161616FF",
                          "tray_uuid": "0" * 32, "tag_uid": "0" * 16}]}]}})
        for _ in range(100):
            t = self.adapter.status()["ams"][0]["tray"][2]
            if t["tray_type"] == "ABS":
                break
            time.sleep(0.05)
        self.assertEqual(t["spool_id"], 41)

    def test_assignment_into_an_empty_tray_adopts_the_next_spool(self):
        self.wait_status()
        self.adapter.assign(41, 0, 2)
        self.assertIsNone(self.adapter.status()["ams"][0]["tray"][2]["spool_id"])   # nothing in it
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "PLA",
                          "tray_color": "ABCDEFFF"}]}]}})
        for _ in range(100):
            t = self.adapter.status()["ams"][0]["tray"][2]
            if t["exists"]:
                break
            time.sleep(0.05)
        self.assertEqual(t["spool_id"], 41)


class UnloadTest(BambuBase):
    """An assignment ends when its tray is emptied: the printer keeps material and colour of a spool without chip."""

    def setUp(self):
        super().setUp()
        old = bambu.EMPTY_DEBOUNCE_S
        bambu.EMPTY_DEBOUNCE_S = 0.3
        self.addCleanup(setattr, bambu, "EMPTY_DEBOUNCE_S", old)
        self.wait_status()
        self.push_bits("b")                                # trays 0, 1 and 3 are loaded
        self.adapter.assign(40, 0, 3)

    def push_bits(self, bits):
        self.broker.push({"ams": {"tray_exist_bits": bits}})
        for _ in range(100):
            with self.adapter.lock:
                if self.adapter.report["ams"].get("tray_exist_bits") == bits:
                    return
            time.sleep(0.02)
        self.fail("report not applied")

    def spool_3(self):
        return self.adapter.status()["ams"][0]["tray"][3]["spool_id"]

    def test_the_assignment_does_not_carry_over_to_the_next_spool(self):
        self.assertEqual(self.spool_3(), 40)
        self.push_bits("3")                                # tray 3 emptied
        time.sleep(0.5)
        self.push_bits("b")                                # something is loaded again, same material and colour
        self.assertIsNone(self.spool_3())
        self.assertNotIn("0/3", self.adapter.assign_store.data)

    def test_a_flicker_is_no_unload(self):
        self.push_bits("3")
        self.push_bits("b")                                # back within the debounce time
        self.assertEqual(self.spool_3(), 40)

    def test_a_tray_that_stays_empty_loses_the_assignment_too(self):
        self.push_bits("3")
        time.sleep(0.5)
        self.adapter.status()
        self.assertNotIn("0/3", self.adapter.assign_store.data)

    def test_an_assignment_made_after_the_unload_survives_the_load(self):
        self.push_bits("3")
        time.sleep(0.5)
        self.adapter.assign(41, 0, 3)                      # tapped on the scale while the tray is empty
        self.push_bits("b")
        self.assertEqual(self.spool_3(), 41)

    def test_a_unit_that_goes_away_is_no_unload(self):
        self.broker.push({"ams": {"ams_exist_bits": "1"}})
        self.push_bits("0")                                # everything reports empty, the unit is still there
        self.broker.push({"ams": {"ams_exist_bits": "0"}})
        self.push_bits("b")
        self.assertEqual(self.spool_3(), 40)


class HelperTest(unittest.TestCase):
    def test_a_tag_that_is_absent_or_all_zeros_is_the_same_in_a_signature(self):
        from ams_bridge.adapters.bambu import norm_signature, tray_signature
        bare = {"tray_type": "ABS", "tray_color": "161616FF"}
        zeros = dict(bare, tray_uuid="0" * 32, tag_uid="0" * 16)
        self.assertEqual(tray_signature(bare), tray_signature(zeros))
        self.assertEqual(norm_signature(["", "00000000", "", ""]), norm_signature(["", "00000000", "0" * 32, "0" * 16]))
        self.assertEqual(norm_signature(None), None)
        chip = dict(bare, tray_uuid="C" * 32)
        self.assertNotEqual(tray_signature(chip), tray_signature(zeros))

    def test_merge_lists_by_id(self):
        a = {"x": [{"id": "0", "v": 1}, {"id": "1", "v": 2}]}
        merge(a, {"x": [{"id": "1", "v": 3}, {"id": "2", "v": 4}]})
        self.assertEqual(a, {"x": [{"id": "0", "v": 1}, {"id": "1", "v": 3}, {"id": "2", "v": 4}]})

    def test_to_int(self):
        self.assertEqual((to_int("12", 0), to_int("12.7", 0), to_int("", 5), to_int(None, 7)), (12, 12, 5, 7))


if __name__ == "__main__":
    unittest.main()
