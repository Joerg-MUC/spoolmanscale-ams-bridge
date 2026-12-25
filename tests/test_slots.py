from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge import config  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge.location import LocationWatcher, places_in, slot_label, slot_of  # noqa: E402


class FakePrinter:
    virtual = False

    def __init__(self, pid: int, name: str, kind: str, set_slot: bool = True, set_location: bool = False,
                 size: int = 4):
        self.id, self.full_name, self.kind = pid, name, kind
        self.set_slot, self.set_location, self.size = set_slot, set_location, size
        self.connected = True
        self.trays: Dict[int, int] = {}                     # tray -> spool id

    def snapshot(self):
        trays = [{"id": t, "spool_id": self.trays.get(t)} for t in range(self.size)]
        return {"connected": self.connected, "ams": [{"id": 0, "tray": trays}], "vt_tray": []}


class FakeInventory:
    def __init__(self, *spools: int):
        self.slots: Dict[int, str] = {s: "" for s in spools}
        self.locations: Dict[int, str] = {s: "Lager" for s in spools}
        self.writes: List[tuple] = []
        self.down = False

    def spool(self, spool_id: int, fresh: bool = False):
        if self.down:
            return "down", None
        if spool_id not in self.slots:
            return "missing", None
        slot = self.slots[spool_id]
        return "ok", {"id": spool_id, "location": self.locations[spool_id],
                      "extra": {"slot": json.dumps(slot)} if slot else {}}

    def set_slot(self, spool_id: int, slot: Optional[str]) -> bool:
        if self.down:
            return False
        self.writes.append((spool_id, slot))
        self.slots[spool_id] = slot or ""
        return True

    def set_location(self, spool_id: int, location: str) -> bool:
        self.locations[spool_id] = location
        return True


class Labels(unittest.TestCase):
    def test_names_per_type(self):
        self.assertEqual([slot_label("u1stock", 0, n) for n in range(4)], ["T1", "T2", "T3", "T4"])
        self.assertEqual(slot_label("bambu", 0, 1), "A2")
        self.assertEqual(slot_label("bambu", 1, 3), "B4")
        self.assertEqual(slot_label("bambu", 128, 0), "HT1")
        self.assertEqual(slot_label("klipper", 1, 2), "7")

    def test_external_and_single_tray(self):
        snap = {"ams": [{"id": 0, "tray": [{"id": 0, "spool_id": 8}]}], "vt_tray": [{"id": 254, "spool_id": 9}]}
        self.assertEqual(places_in("bambu", snap), {8: "A1", 9: "Ext"})
        self.assertEqual(slot_of("bambu", snap, 255, 254), "Ext")
        only = {"ams": [], "vt_tray": [{"id": 254, "spool_id": 9}]}
        self.assertEqual(places_in("bambu", only), {9: None})
        self.assertIsNone(slot_of("klipper", {"ams": [{"id": 0, "tray": [{"id": 0}]}]}, 0, 0))


class Defaults(unittest.TestCase):
    def test_by_type(self):
        for kind, wanted in (("u1stock", True), ("bambu", True), ("klipper", True), ("u1paxx", False), ("u1", False)):
            self.assertIs(config.wants_slot({"type": kind}), wanted, kind)

    def test_the_entry_wins(self):
        self.assertTrue(config.wants_slot({"type": "u1paxx", "set_slot": True}))
        self.assertFalse(config.wants_slot({"type": "u1stock", "set_slot": False}))

    def test_the_interface_writes_only_what_differs_from_the_default(self):
        base = {"listen": {"port": 8001}, "spoolman": "http://s:7912", "printers": []}
        for kind, value, written in (("u1paxx", False, None), ("u1paxx", True, True),
                                     ("u1stock", True, None), ("u1stock", False, False)):
            payload = dict(base, printers=[{"id": 1, "name": "U", "type": kind, "url": "http://u", "set_slot": value}])
            spec = config.apply_payload(base, payload)[0]["printers"][0]
            self.assertEqual(spec.get("set_slot"), written, (kind, value))
            self.assertIs(config.public_view({"printers": [spec]})["printers"][0]["set_slot"], value)


class Base(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.x1c = FakePrinter(1, "X1-PO", "bambu", set_location=True)
        self.u1 = FakePrinter(2, "U1", "u1stock", set_location=True)
        self.paxx = FakePrinter(3, "colorDragon", "u1paxx", set_slot=False)
        self.voron = FakePrinter(4, "Voron", "klipper", size=1)
        self.inv = FakeInventory(8, 9)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "places.json")
        self.watch = self.make()

    def make(self) -> LocationWatcher:
        return LocationWatcher([self.x1c, self.u1, self.paxx, self.voron], self.inv, Events(), "Lager",
                               clock=lambda: self.now, state_path=self.path)

    def run_for(self, seconds: float = 20.0) -> None:
        end = self.now + seconds
        while self.now < end:
            self.watch.step()
            self.now += 5.0
        self.watch.step()

    def load(self, printer: FakePrinter, tray: int = 1, spool: int = 8) -> None:
        printer.trays = {tray: spool}
        self.run_for()
        self.inv.writes.clear()


class SlotTest(Base):
    def test_written_once_the_spool_has_settled(self):
        self.x1c.trays = {1: 8}
        self.watch.step()
        self.assertEqual(self.inv.writes, [])
        self.run_for()
        self.assertEqual(self.inv.writes, [(8, "A2")])
        self.assertEqual(self.inv.locations[8], "X1-PO")

    def test_a_move_to_another_tray(self):
        self.load(self.x1c)
        self.x1c.trays = {3: 8}
        self.run_for()
        self.assertEqual(self.inv.writes, [(8, "A4")])

    def test_removed_when_the_spool_leaves(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.run_for()
        self.assertEqual(self.inv.writes, [(8, None)])
        self.assertEqual(self.inv.locations[8], "Lager")

    def test_a_slot_set_by_hand_is_not_removed(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.inv.slots[8] = "2-4"
        self.run_for()
        self.assertEqual(self.inv.writes, [])
        self.assertEqual(self.inv.slots[8], "2-4")

    def test_a_shelf_slot_is_replaced_in_a_printer(self):
        self.inv.slots[8] = "2-4"
        self.u1.trays = {0: 8}
        self.run_for()
        self.assertEqual(self.inv.slots[8], "T1")

    def test_a_printer_with_one_tray_has_no_slot(self):
        self.inv.slots[8] = "2-4"
        self.voron.trays = {0: 8}
        self.run_for()
        self.assertEqual(self.inv.writes, [(8, None)])

    def test_paxx_is_left_to_spoollink(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.paxx.trays = {2: 8}
        self.inv.slots[8] = "T3"                             # what SpoolLink wrote
        self.run_for()
        self.assertEqual(self.inv.writes, [])
        self.assertEqual(self.inv.slots[8], "T3")

    def test_moved_to_paxx_before_spoollink_wrote_anything(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.paxx.trays = {2: 8}
        self.run_for()
        self.assertEqual(self.inv.writes, [(8, None)])

    def test_moved_between_two_managed_printers(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.u1.trays = {2: 8}
        self.run_for(40)
        self.assertEqual(self.inv.slots[8], "T3")
        self.assertEqual(self.inv.locations[8], "U1")

    def test_an_offline_printer_keeps_its_own_spool_only(self):
        self.load(self.x1c)
        self.load(self.u1, spool=9)
        self.x1c.connected = False
        self.u1.trays = {}
        self.run_for(60)
        self.assertEqual(self.inv.slots, {8: "A2", 9: ""})
        self.assertEqual(self.inv.locations, {8: "X1-PO", 9: "Lager"})

    def test_left_while_the_bridge_was_down(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.watch = self.make()                             # restart: only the file remembers
        self.run_for()
        self.assertEqual(self.inv.slots[8], "")
        self.assertEqual(self.inv.locations[8], "Lager")

    def test_still_there_after_a_restart(self):
        self.load(self.x1c)
        self.watch = self.make()
        self.run_for()
        self.assertEqual(self.inv.writes, [])

    def test_spoolman_down_is_tried_again(self):
        self.load(self.x1c)
        self.x1c.trays = {}
        self.inv.down = True
        self.run_for(60)
        self.inv.down = False
        self.run_for(10)
        self.assertEqual(self.inv.writes, [(8, None)])

    def test_a_broken_file_does_not_stop_the_start(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.watch = self.make()
        self.load(self.x1c)
        self.assertEqual(self.inv.slots[8], "A2")

    def test_assigned_writes_at_once(self):
        self.u1.trays = {2: 9}
        self.watch.assigned(self.u1, 9, 0, 2)
        self.assertEqual(self.inv.writes, [(9, "T3")])


if __name__ == "__main__":
    unittest.main()
