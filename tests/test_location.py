from __future__ import annotations

import os
import sys
import unittest
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.events import Events  # noqa: E402
from ams_bridge.location import LocationWatcher, spools_in  # noqa: E402


class FakePrinter:
    virtual = False

    def __init__(self, pid: int, name: str, set_location: bool = True):
        self.id, self.full_name, self.set_location = pid, name, set_location
        self.connected = True
        self.trays: Dict[int, Optional[int]] = {}           # tray -> spool id
        self.external: Optional[int] = None

    def snapshot(self):
        return {"connected": self.connected,
                "ams": [{"id": 0, "tray": [{"id": t, "spool_id": s} for t, s in self.trays.items()]}],
                "vt_tray": [{"id": 254, "spool_id": self.external}] if self.external else []}


class FakeInventory:
    def __init__(self, locations: Dict[int, str]):
        self.locations = dict(locations)
        self.writes: List[tuple] = []
        self.down = False

    def spool(self, spool_id: int, fresh: bool = False):
        if self.down:
            return "down", None
        if spool_id not in self.locations:
            return "missing", None
        return "ok", {"id": spool_id, "location": self.locations[spool_id]}

    def set_location(self, spool_id: int, location: str) -> bool:
        self.writes.append((spool_id, location))
        self.locations[spool_id] = location
        return True


class Base(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.x1c = FakePrinter(1, "X1-PO")
        self.u1 = FakePrinter(2, "U1 colorDragon", set_location=False)
        self.inv = FakeInventory({8: "Lager", 9: "Lager", 10: "Lager"})
        self.watch = self.make("Lager")

    def make(self, default: Optional[str]) -> LocationWatcher:
        return LocationWatcher([self.x1c, self.u1], self.inv, Events(), default, settle_s=15.0, recheck_s=600.0,
                               clock=lambda: self.now)

    def run_for(self, seconds: float, every: float = 5.0) -> None:
        end = self.now + seconds
        while self.now < end:
            self.watch.step()
            self.now += every
        self.watch.step()


class SetLocationTest(Base):
    def test_a_spool_the_printer_names_gets_the_printer_as_location(self):
        self.x1c.trays = {0: 8}                              # a chip spool: no assign ever happened
        self.watch.step()
        self.assertEqual(self.inv.writes, [])                # not before it is settled
        self.run_for(20)
        self.assertEqual(self.inv.writes, [(8, "X1-PO")])

    def test_an_unmanaged_printer_is_not_touched(self):
        self.u1.trays = {0: 9}
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_the_right_location_is_not_written_again(self):
        self.inv.locations[8] = "X1-PO"
        self.x1c.trays = {0: 8}
        self.run_for(700)
        self.assertEqual(self.inv.writes, [])

    def test_a_location_changed_by_hand_is_set_back_at_the_recheck(self):
        self.x1c.trays = {0: 8}
        self.run_for(20)
        self.inv.locations[8] = "Regal"
        self.run_for(30)
        self.assertEqual(self.inv.writes, [(8, "X1-PO")])    # not yet: the next check is ten minutes after the first
        self.run_for(600)
        self.assertEqual(self.inv.writes, [(8, "X1-PO"), (8, "X1-PO")])

    def test_the_external_spool_counts(self):
        self.x1c.external = 10
        self.run_for(20)
        self.assertEqual(self.inv.writes, [(10, "X1-PO")])

    def test_spools_in(self):
        self.assertEqual(spools_in(self.x1c.snapshot()), set())
        self.x1c.trays = {0: 8, 1: None}
        self.x1c.external = 9
        self.assertEqual(spools_in(self.x1c.snapshot()), {8, 9})


class LeaveTest(Base):
    def loaded(self):
        self.x1c.trays = {0: 8}
        self.run_for(20)
        self.inv.writes.clear()

    def test_old_goes_to_the_default_and_new_to_the_printer(self):
        self.loaded()
        self.x1c.trays = {0: 9}                              # the tray reports another filament
        self.run_for(20)
        self.assertIn((8, "Lager"), self.inv.writes)
        self.assertIn((9, "X1-PO"), self.inv.writes)
        self.assertEqual(self.inv.locations, {8: "Lager", 9: "X1-PO", 10: "Lager"})

    def test_nothing_happens_before_the_change_is_settled(self):
        self.loaded()
        self.x1c.trays = {0: None}
        self.run_for(10)
        self.assertEqual(self.inv.writes, [])

    def test_a_short_gap_is_no_leaving(self):
        self.loaded()
        self.x1c.trays = {0: None}
        self.run_for(10)
        self.x1c.trays = {0: 8}                              # the printer read the tray again
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_an_emptied_tray_resets_the_spool(self):
        self.loaded()
        self.x1c.trays = {0: None}
        self.run_for(20)
        self.assertEqual(self.inv.writes, [(8, "Lager")])

    def test_a_spool_in_another_tray_of_the_same_printer_stays(self):
        self.loaded()
        self.x1c.trays = {2: 8}
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_a_spool_in_a_tray_of_any_printer_stays(self):
        self.loaded()
        self.x1c.trays = {}
        self.u1.trays = {1: 8}                               # moved to the U1, which does not set locations
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_the_other_managed_printer_takes_it_over(self):
        other = FakePrinter(3, "Voron")
        self.watch = LocationWatcher([self.x1c, self.u1, other], self.inv, Events(), "Lager", settle_s=15.0,
                                     clock=lambda: self.now)
        self.loaded()
        self.x1c.trays = {}
        other.trays = {0: 8}
        self.run_for(30)
        self.assertEqual(self.inv.writes, [(8, "Voron")])

    def test_a_location_put_there_by_hand_is_left_alone(self):
        self.loaded()
        self.inv.locations[8] = "Regal"
        self.x1c.trays = {}
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_a_spool_that_is_replaced_before_it_settled_is_still_reset_when_it_was_assigned(self):
        self.x1c.trays = {3: 25}
        self.watch.step()
        self.inv.locations[25] = "X1-PO"                    # what Bridge.assign did
        self.watch.register(25, "X1-PO")
        self.now += 10
        self.x1c.trays = {3: 90}                           # replaced after ten seconds
        self.run_for(30)
        self.assertIn((25, "Lager"), self.inv.writes)

    def test_the_name_of_another_printer_is_not_ours_to_reset(self):
        other = FakePrinter(3, "Voron")
        self.watch = LocationWatcher([self.x1c, self.u1, other], self.inv, Events(), "Lager", settle_s=15.0,
                                     clock=lambda: self.now)
        self.loaded()
        self.inv.locations[8] = "Voron"                      # registered on the X1C, but the location says Voron
        self.x1c.trays = {}
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_after_a_move_between_printers_the_new_printer_is_the_one(self):
        other = FakePrinter(3, "Voron")
        self.watch = LocationWatcher([self.x1c, self.u1, other], self.inv, Events(), "Lager", settle_s=15.0,
                                     clock=lambda: self.now)
        self.loaded()
        self.x1c.trays = {}
        other.trays = {0: 8}
        self.run_for(30)                                     # location is now Voron
        other.trays = {}
        self.run_for(30)
        self.assertEqual(self.inv.writes, [(8, "Voron"), (8, "Lager")])

    def test_no_default_means_no_reset(self):
        self.watch = self.make(None)
        self.loaded()
        self.x1c.trays = {}
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_another_printer_that_is_offline_does_not_hold_up_the_reset(self):
        self.loaded()
        self.x1c.trays = {}
        self.u1.connected = False
        self.run_for(20)
        self.assertEqual(self.inv.writes, [(8, "Lager")])

    def test_a_spool_last_seen_in_an_offline_printer_stays(self):
        self.loaded()
        self.x1c.trays = {}
        self.u1.trays = {1: 8}
        self.u1.connected = False                            # the fake keeps its trays, like Printer.snapshot
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])

    def test_an_offline_managed_printer_keeps_its_spools(self):
        self.loaded()
        self.x1c.connected = False
        self.run_for(120)
        self.assertEqual(self.inv.writes, [])

    def test_spoolman_down_is_tried_again(self):
        self.loaded()
        self.x1c.trays = {}
        self.inv.down = True
        self.run_for(60)
        self.assertEqual(self.inv.writes, [])
        self.inv.down = False
        self.run_for(10)
        self.assertEqual(self.inv.writes, [(8, "Lager")])


if __name__ == "__main__":
    unittest.main()
