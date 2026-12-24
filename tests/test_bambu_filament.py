from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters.base import AdapterError  # noqa: E402
from ams_bridge.adapters.bambu import BambuAdapter  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge.writer import FilamentWriter  # noqa: E402
from ams_bridge.bambu_filament import base_material, filament_commands, tray_color  # noqa: E402
from ams_bridge.server import Bridge, Printer, serve  # noqa: E402
from tests.fake_broker import FakeBroker  # noqa: E402
from tests.fakes import FakeInventory  # noqa: E402
from tests.test_bambu import FULL, SERIAL, UUID_A, tray  # noqa: E402


def spool(material="PETG", color="00ff00", sid=7, vendor=""):
    filament = {"material": material, "color_hex": color}
    if vendor:
        filament["vendor"] = {"name": vendor}
    return {"id": sid, "filament": filament}


class CommandTest(unittest.TestCase):
    def test_the_materials(self):
        for text, key in (("PLA", "PLA"), ("pla+", "PLA"), ("PLA Silk", "PLA"), ("PETG-CF", "PETG-CF"), ("petg cf", "PETG-CF"),
                          ("PA6-CF", "PA-CF"), ("Nylon", "PA"), ("ASA", "ASA"), ("TPU 95A", "TPU")):
            self.assertEqual(base_material(text), key, text)
        for text in ("", None, "Wood", "Unobtainium"):
            self.assertIsNone(base_material(text), text)

    def test_the_colour(self):
        self.assertEqual(tray_color(spool(color="ff8000")), "FF8000FF")
        self.assertEqual(tray_color(spool(color="#FF8000")), "FF8000FF")
        self.assertEqual(tray_color(spool(color="ff8000cc")), "FF8000FF")      # the tray takes no alpha
        for bad in ("", None, "red", "12345"):
            self.assertIsNone(tray_color(spool(color=bad)), bad)

    def test_the_two_messages(self):
        sp = spool()
        sp["filament"]["vendor"] = {"name": "Nobufil"}
        setting, cali = filament_commands(sp, 1, 2, "0.4")
        self.assertEqual(setting, {"print": {
            "sequence_id": "0", "command": "ams_filament_setting", "ams_id": 1, "tray_id": 2, "slot_id": 2,
            "tray_info_idx": "GFG99", "tray_type": "PETG", "tray_sub_brands": "Nobufil PETG", "tray_color": "00FF00FF",
            "nozzle_temp_min": 220, "nozzle_temp_max": 260}})
        self.assertEqual(cali, {"print": {
            "sequence_id": "0", "command": "extrusion_cali_sel", "tray_id": 6, "ams_id": 1, "slot_id": 2,
            "cali_idx": -1, "filament_id": "GFG99", "nozzle_diameter": "0.4"}})

    def test_the_same_material_keeps_profile_temperatures_and_pressure_advance(self):
        current = {"tray_type": "PETG", "tray_info_idx": "GFG00", "cali_idx": 3,
                   "nozzle_temp_min": "230", "nozzle_temp_max": "270"}
        setting, cali = filament_commands(spool(), 0, 1, "0.4", current=current)
        self.assertEqual([setting["print"][k] for k in ("tray_info_idx", "nozzle_temp_min", "nozzle_temp_max")],
                         ["GFG00", 230, 270])
        self.assertEqual((cali["print"]["cali_idx"], cali["print"]["filament_id"]), (3, "GFG00"))

    def test_the_same_material_without_a_reported_selection_selects_nothing(self):
        commands = filament_commands(spool(), 0, 1, "0.4", current={"tray_type": "PETG", "tray_info_idx": "GFG00"})
        self.assertEqual([c["print"]["command"] for c in commands], ["ams_filament_setting"])

    def test_another_material_takes_the_default(self):
        current = {"tray_type": "PLA", "tray_info_idx": "GFL00", "cali_idx": 3}
        setting, cali = filament_commands(spool(), 0, 1, "0.4", current=current)
        self.assertEqual((setting["print"]["tray_info_idx"], cali["print"]["cali_idx"]), ("GFG99", -1))

    def test_the_sub_brand_without_a_vendor(self):
        self.assertEqual(filament_commands(spool(material="PETG-CF"), 0, 0)[0]["print"]["tray_sub_brands"], "PETG-CF")

    def test_the_nozzle_comes_from_the_printer(self):
        self.assertEqual(filament_commands(spool(), 0, 0, "0.6")[1]["print"]["nozzle_diameter"], "0.6")
        self.assertEqual(filament_commands(spool(), 0, 0, 0.8)[1]["print"]["nozzle_diameter"], "0.8")
        self.assertEqual(filament_commands(spool(), 0, 0, None)[1]["print"]["nozzle_diameter"], "0.4")

    def test_no_way_without_material_or_colour(self):
        with self.assertRaises(ValueError):
            filament_commands(spool(material="Wood"), 0, 0)
        with self.assertRaises(ValueError):
            filament_commands(spool(color=""), 0, 0)


def report(state="IDLE"):
    doc = copy.deepcopy(FULL)
    doc["gcode_state"] = state
    doc["nozzle_diameter"] = "0.4"
    return doc


class PrinterBase(unittest.TestCase):
    """A Bambu adapter with write_filament on, against the fake broker. Tray 0/3 holds a spool without chip (PLA, blue)."""

    def setUp(self):
        self.broker = FakeBroker(SERIAL, report())
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "assign.json")
        self.adapter = BambuAdapter("127.0.0.1", SERIAL, "secret", assignments_path=self.path, port=self.broker.port,
                                    tls=False, log=lambda m: None, write_filament=True)
        self.adapter.start()
        self.addCleanup(self.broker.close)
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(self.adapter.client.stop)
        for _ in range(100):
            try:
                self.adapter.status()
                break
            except AdapterError:
                time.sleep(0.05)
        else:
            self.fail("no status")

    def sent(self, n, tries=100):
        for _ in range(tries):
            commands = [r["print"]["command"] for r in self.broker.requests if "print" in r]
            if len(commands) >= n:
                return [r["print"] for r in self.broker.requests if "print" in r]
            time.sleep(0.02)
        return [r["print"] for r in self.broker.requests if "print" in r]

    def nothing_sent(self):
        time.sleep(0.3)
        self.assertEqual([r for r in self.broker.requests if "print" in r], [])


class WriteTest(PrinterBase):

    def test_it_is_announced(self):
        self.assertTrue(self.adapter.sets_printer_filament)

    def test_a_spool_without_chip_is_written(self):
        self.adapter.assign(7, 0, 3)
        ok, note = self.adapter.push_filament(spool(), 0, 3)
        self.assertTrue(ok, note)
        self.assertIn("filament sent: PETG #00FF00", note)
        commands = self.sent(2)
        self.assertEqual([c["command"] for c in commands], ["ams_filament_setting", "extrusion_cali_sel"])
        self.assertEqual(self.broker.qos[-2:], [1, 1])                     # acknowledged publishes, like Bambu Studio
        self.assertEqual((commands[0]["ams_id"], commands[0]["tray_id"], commands[0]["tray_color"]), (0, 3, "00FF00FF"))
        self.assertEqual((commands[1]["tray_id"], commands[1]["slot_id"], commands[1]["cali_idx"]), (3, 3, -1))

    def calibrated(self, vendor="eSun"):
        """Tray 0/3 (PLA blue) with a selected calibration, known to the bridge as `vendor` PLA."""
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_info_idx": "GFL00", "cali_idx": 2}]}]}})
        time.sleep(0.2)
        self.adapter.assign(7, 0, 3)
        ok, note = self.adapter.push_filament(spool(material="PLA", color="0000ff", vendor=vendor), 0, 3)
        self.assertIn("nothing sent", note)

    def written(self, **kw):
        ok, note = self.adapter.push_filament(spool(material="PLA", **kw), 0, 3)
        self.assertTrue(ok, note)
        return self.sent(2)

    def test_the_same_maker_and_material_keeps_the_pressure_advance(self):
        self.calibrated()
        setting, cali = self.written(color="ff0000", vendor="eSun")
        self.assertEqual((setting["tray_info_idx"], setting["tray_color"]), ("GFL00", "FF0000FF"))
        self.assertEqual((cali["cali_idx"], cali["filament_id"]), (2, "GFL00"))

    def test_another_maker_takes_the_default_also_in_the_same_colour(self):
        self.calibrated()
        setting, cali = self.written(color="0000ff", vendor="Polymaker")
        self.assertEqual((setting["tray_info_idx"], cali["cali_idx"]), ("GFL99", -1))

    def test_an_unknown_tray_takes_the_default(self):
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_info_idx": "GFL00", "cali_idx": 2}]}]}})
        time.sleep(0.2)
        self.adapter.assign(7, 0, 3)
        self.assertEqual(self.written(color="ff0000", vendor="eSun")[1]["cali_idx"], -1)

    def test_a_tray_set_up_anew_on_the_printer_takes_the_default(self):
        self.calibrated()
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_color": "112233FF"}]}]}})
        time.sleep(0.2)
        self.adapter.assign(7, 0, 3)
        self.assertEqual(self.written(color="ff0000", vendor="eSun")[1]["cali_idx"], -1)

    def test_the_assignment_survives_the_change_it_caused(self):
        self.adapter.assign(7, 0, 3)
        self.adapter.push_filament(spool(), 0, 3)
        tray3 = lambda: self.adapter.status(False)["ams"][0]["tray"][3]
        self.assertEqual(tray3()["spool_id"], 7)                       # the printer still reports PLA blue
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_type": "PETG", "tray_color": "00FF00FF"}]}]}})
        time.sleep(0.2)
        self.assertEqual(tray3()["spool_id"], 7)                       # now it reports what was written
        self.assertNotIn("until", self.adapter.assign_store.data["0/3"])
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_type": "PETG", "tray_color": "00FF00FF"}]}]}})
        time.sleep(0.1)
        self.assertEqual(tray3()["spool_id"], 7)

    def test_a_printer_that_never_confirms_is_taken_as_it_is(self):
        self.adapter.assign(7, 0, 3)
        self.adapter.push_filament(spool(), 0, 3)
        self.adapter.assign_store.data["0/3"]["until"] = time.time() - 1       # the waiting time is over
        self.assertEqual(self.adapter.status(False)["ams"][0]["tray"][3]["spool_id"], 7)
        self.assertNotIn("until", self.adapter.assign_store.data["0/3"])
        self.assertEqual(self.adapter.assign_store.data["0/3"]["sig"][:2], ["PLA", "0000FFFF"])   # what it shows now

    def test_nothing_is_sent_when_the_tray_already_shows_it(self):
        self.adapter.assign(7, 0, 3)
        ok, note = self.adapter.push_filament(spool(material="PLA", color="0000ff"), 0, 3)
        self.assertTrue(ok)
        self.assertIn("nothing sent", note)
        self.nothing_sent()

    def test_not_while_the_printer_is_busy(self):
        for state in ("RUNNING", "PAUSE", "PREPARE", ""):
            self.broker.push({"gcode_state": state})
            time.sleep(0.15)
            ok, note = self.adapter.push_filament(spool(), 0, 3)
            self.assertFalse(ok, state)
            self.assertIn("not sent", note)
        self.nothing_sent()

    def test_the_idle_states_are_allowed(self):
        for state in ("FINISH", "FAILED"):
            self.broker.push({"gcode_state": state})
            time.sleep(0.15)
            self.assertTrue(self.adapter.push_filament(spool(), 0, 3)[0], state)

    def test_not_to_an_empty_tray(self):
        ok, note = self.adapter.push_filament(spool(), 0, 2)
        self.assertFalse(ok)
        self.assertIn("empty", note)
        self.nothing_sent()

    def test_not_to_a_spool_with_a_bambu_chip(self):
        ok, note = self.adapter.push_filament(spool(), 0, 0)
        self.assertFalse(ok)
        self.assertIn("Bambu chip", note)
        self.nothing_sent()

    def test_not_to_the_external_spool_or_an_ams_ht(self):
        for ams_id, tray_id in ((255, 254), (128, 0)):
            ok, note = self.adapter.push_filament(spool(), ams_id, tray_id)
            self.assertFalse(ok)
            self.assertIn("only the trays of an AMS unit", note)
        self.nothing_sent()

    def test_not_without_profile_or_colour(self):
        self.assertIn("generic profile", self.adapter.push_filament(spool(material="Wood"), 0, 3)[1])
        self.assertIn("no colour", self.adapter.push_filament(spool(color=""), 0, 3)[1])
        self.nothing_sent()

    def test_not_when_the_printer_is_not_connected(self):
        self.adapter.client.stop()
        self.broker.close()
        time.sleep(0.3)
        ok, note = self.adapter.push_filament(spool(), 0, 3)
        self.assertFalse(ok)
        self.assertIn("not connected", note)


class AnswerTest(PrinterBase):
    """What the printer says about a write, and a write it did not take, become notes for the user."""

    def setUp(self):
        super().setUp()
        self.notes = []
        self.adapter.note = self.notes.append

    def test_the_answer_of_the_printer_is_passed_on(self):
        self.broker.push({"command": "ams_filament_setting", "result": "success", "ams_id": 0, "tray_id": 3})
        self.broker.push({"command": "extrusion_cali_sel", "result": "fail", "reason": "not allowed", "sequence_id": "0"})
        self.broker.push({"command": "push_status", "gcode_state": "IDLE"})        # other messages are not an answer
        time.sleep(0.3)
        self.assertEqual(self.notes, ['printer answers ams_filament_setting: success {"ams_id":0,"tray_id":3}',
                                      'printer answers extrusion_cali_sel: fail {"reason":"not allowed"}'])

    def test_a_tray_that_keeps_its_old_values_is_reported(self):
        self.adapter.assign(7, 0, 3)
        self.adapter.push_filament(spool(), 0, 3)
        self.adapter.assign_store.data["0/3"]["until"] = time.time() - 1
        self.adapter.status(False)
        self.assertEqual(self.notes, ["tray 0/3 did not take the written values, it shows PLA #0000FF"])

    def test_a_tray_that_took_them_is_not(self):
        self.adapter.assign(7, 0, 3)
        self.adapter.push_filament(spool(), 0, 3)
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "3", "tray_type": "PETG", "tray_color": "00FF00FF"}]}]}})
        time.sleep(0.2)
        self.adapter.status(False)
        self.assertEqual(self.notes, [])


class DeferredTest(PrinterBase):
    """A spool assigned to the empty tray 0/2 is written once the tray is loaded (the usual order on the scale)."""

    def setUp(self):
        super().setUp()
        from ams_bridge.adapters import bambu
        self._settle = bambu.WRITE_SETTLE_S
        bambu.WRITE_SETTLE_S = 0.3
        self.addCleanup(setattr, bambu, "WRITE_SETTLE_S", self._settle)
        self.events = Events()

        class Inventory:
            def spool(self, spool_id):
                return "ok", spool(material="ABS+", color="93081C", sid=spool_id)

        self.writer = FilamentWriter([Printer(1, "X1", self.adapter)], Inventory(), self.events)

    def load_tray_2(self, **fields):
        tray2 = {"id": "2", "tray_type": "PLA", "tray_color": "FFFFFFFF"}
        tray2.update(fields)
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [tray2]}]}})
        time.sleep(0.15)

    def texts(self):
        return [e["text"] for e in self.events.recent()]

    def test_an_empty_tray_is_noted_not_written(self):
        self.adapter.assign(69, 0, 2)
        ok, note = self.adapter.push_filament(spool(sid=69), 0, 2)
        self.assertFalse(ok)
        self.assertIn("sent when the spool is loaded", note)
        self.assertTrue(self.adapter.assign_store.data["0/2"]["write"])
        self.assertEqual(self.adapter.due_writes(), [])               # still empty
        self.nothing_sent()

    def test_it_is_written_after_the_loading(self):
        self.adapter.assign(69, 0, 2)
        self.adapter.push_filament(spool(sid=69), 0, 2)
        self.load_tray_2()
        self.writer.once()
        self.assertEqual(self.texts(), [])                              # not yet: the settle time
        self.nothing_sent()
        time.sleep(0.4)
        self.writer.once()
        commands = self.sent(2)
        self.assertEqual([c["command"] for c in commands], ["ams_filament_setting", "extrusion_cali_sel"])
        self.assertEqual((commands[0]["tray_id"], commands[0]["tray_info_idx"], commands[0]["tray_color"]), (2, "GFB99", "93081CFF"))
        self.assertIn("X1 0/2: filament sent: ABS #93081C", self.texts()[0])
        self.assertNotIn("write", self.adapter.assign_store.data["0/2"])
        self.writer.once()
        self.assertEqual(len(self.sent(2)), 2)                          # once only

    def test_the_assignment_holds_through_the_loading_and_the_write(self):
        self.adapter.assign(69, 0, 2)
        self.adapter.push_filament(spool(sid=69), 0, 2)
        self.load_tray_2()
        self.writer.once()
        time.sleep(0.4)
        self.writer.once()
        self.broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "ABS", "tray_color": "93081CFF"}]}]}})
        time.sleep(0.2)
        self.assertEqual(self.adapter.status(False)["ams"][0]["tray"][2]["spool_id"], 69)

    def test_a_spool_with_a_bambu_chip_is_left_alone(self):
        self.adapter.assign(69, 0, 2)
        self.adapter.push_filament(spool(sid=69), 0, 2)
        self.load_tray_2(tray_uuid="C" * 32)
        self.writer.once()                                              # the settle time starts with the first look
        time.sleep(0.4)
        self.writer.once()
        self.assertIn("Bambu chip", self.texts()[0])
        self.assertNotIn("write", self.adapter.assign_store.data["0/2"])
        self.nothing_sent()

    def test_a_new_assignment_drops_the_old_wish(self):
        self.adapter.assign(69, 0, 2)
        self.adapter.push_filament(spool(sid=69), 0, 2)
        self.adapter.unassign(0, 2)
        self.load_tray_2()
        self.writer.once()
        time.sleep(0.4)
        self.writer.once()
        self.nothing_sent()


class BridgeTest(unittest.TestCase):
    """The bridge tells the scale, books the assignment first and reports what happened with the printer."""

    class Stub:
        def __init__(self, enabled):
            self.sets_printer_filament = enabled
            self.pushed = []

        def assign(self, spool_id, ams_id, tray_id):
            pass

        def push_filament(self, spool, ams_id, tray_id):
            self.pushed.append((spool["id"], ams_id, tray_id))
            return True, "filament sent: PLA #FFFFFF, profile GFL99"

        def status(self):
            return {"ams_exists": False, "tray_now": 255, "gcode_state": "", "mc_percent": 0, "ams": [], "vt_tray": []}

    def setUp(self):
        self.inv = FakeInventory()

    def bridge(self, enabled):
        stub = self.Stub(enabled)
        return Bridge([Printer(1, "X1", stub)], self.inv, key=""), stub

    def test_assign_pushes_and_reports(self):
        bridge, stub = self.bridge(True)
        bridge.assign(bridge.printers[1], 7, 0, 3)
        self.assertEqual(stub.pushed, [(7, 0, 3)])
        texts = [e["text"] for e in bridge.events.recent()]
        self.assertIn("X1 0/3: filament sent: PLA #FFFFFF, profile GFL99", texts)
        self.assertLess(texts.index("X1 0/3: filament sent: PLA #FFFFFF, profile GFL99"), texts.index("Spool 7 -> X1 0/3"))

    def test_nothing_is_pushed_when_it_is_off(self):
        bridge, stub = self.bridge(False)
        bridge.assign(bridge.printers[1], 7, 0, 3)
        self.assertEqual(stub.pushed, [])

    def test_discovery_names_the_capability_only_when_a_printer_has_it(self):
        for enabled, expected in ((False, ["assign", "unassign"]), (True, ["assign", "unassign", "sets_printer_filament"])):
            bridge, _stub = self.bridge(enabled)
            srv = serve(bridge, "127.0.0.1", 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/api/v1/ams-source" % srv.server_address[1], timeout=5) as r:
                    self.assertEqual(json.loads(r.read())["capabilities"], expected)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
