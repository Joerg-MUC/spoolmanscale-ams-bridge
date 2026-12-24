from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters.base import AdapterError  # noqa: E402
from ams_bridge.adapters.u1 import U1Adapter, extruder_index  # noqa: E402
from ams_bridge.inventory import spool_uids  # noqa: E402
from tests.fakes import FakeMoonraker  # noqa: E402


def adapter(fake: FakeMoonraker) -> U1Adapter:
    return U1Adapter(fake, settle_s=0.3, poll_s=0.05)


class ChannelCountTest(unittest.TestCase):
    def six_channels(self) -> FakeMoonraker:
        fake = FakeMoonraker(state="complete")
        cfg = fake.objects["print_task_config"]
        for key in ("filament_exist", "filament_type", "filament_vendor", "filament_color_rgba", "filament_spool_id"):
            cfg[key] = list(cfg[key]) + [cfg[key][0]] * 2
        cfg["filament_spool_id"][4:] = [0, 0]
        return fake

    def test_the_printer_says_how_many_channels_it_has(self):
        st = adapter(self.six_channels()).status()
        self.assertEqual([t["id"] for t in st["ams"][0]["tray"]], [0, 1, 2, 3, 4, 5])

    def test_a_channel_beyond_the_reported_ones_is_not_found(self):
        with self.assertRaises(AdapterError) as ctx:
            adapter(FakeMoonraker(state="complete")).assign(5, 0, 4)       # a normal U1 has 4
        self.assertEqual(ctx.exception.code, 404)

    def test_assigning_to_a_further_channel_works(self):
        fake = self.six_channels()
        adapter(fake).assign(5, 0, 5)
        self.assertEqual(fake.objects["print_task_config"]["filament_spool_id"][5], 5)


class StatusTest(unittest.TestCase):
    def test_idle_after_a_print(self):
        st = adapter(FakeMoonraker(state="complete")).status()
        self.assertEqual(st["gcode_state"], "FINISH")
        self.assertEqual(st["mc_percent"], 100)
        self.assertEqual(st["tray_now"], 255)            # nothing feeds when the print is over
        self.assertEqual(len(st["ams"]), 1)
        trays = st["ams"][0]["tray"]
        self.assertEqual([t["id"] for t in trays], [0, 1, 2, 3])
        self.assertEqual([t["spool_id"] for t in trays], [82, 36, 53, 56])   # from the real probe
        self.assertEqual(trays[0]["tray_sub_brands"], "Tinmorry PETG-CF"[:19])
        self.assertTrue(all(t["exists"] for t in trays))
        self.assertEqual(st["vt_tray"], [])

    def test_printing_marks_the_active_toolhead(self):
        st = adapter(FakeMoonraker(state="printing", extruder="extruder2", progress=0.372)).status()
        self.assertEqual(st["gcode_state"], "RUNNING")
        self.assertEqual(st["mc_percent"], 37)
        self.assertEqual(st["tray_now"], 2)

    def test_paused_and_error_states(self):
        self.assertEqual(adapter(FakeMoonraker(state="paused")).status()["gcode_state"], "PAUSE")
        self.assertEqual(adapter(FakeMoonraker(state="error")).status()["gcode_state"], "FAILED")
        self.assertEqual(adapter(FakeMoonraker(state="standby")).status()["gcode_state"], "IDLE")

    def test_spool_id_zero_is_no_spool(self):
        fake = FakeMoonraker()
        fake.cfg()["filament_spool_id"][1] = 0
        self.assertIsNone(adapter(fake).status()["ams"][0]["tray"][1]["spool_id"])

    def test_empty_channel_has_no_material(self):
        fake = FakeMoonraker()
        fake.cfg()["filament_exist"][3] = False
        tray = adapter(fake).status()["ams"][0]["tray"][3]
        self.assertFalse(tray["exists"])
        self.assertEqual(tray["tray_type"], "")

    def test_offline_raises_503(self):
        fake = FakeMoonraker()
        fake.online = False
        with self.assertRaises(AdapterError) as cm:
            adapter(fake).status()
        self.assertEqual(cm.exception.code, 503)

    def test_extruder_names(self):
        self.assertEqual(extruder_index("extruder"), 0)
        self.assertEqual(extruder_index("extruder3"), 3)
        self.assertIsNone(extruder_index("heater_bed"))


class AssignTest(unittest.TestCase):
    def test_assign_sends_the_macro_and_reads_back(self):
        fake = FakeMoonraker()
        adapter(fake).assign(70, 0, 2)
        self.assertEqual(fake.scripts, ["SET_SPOOL_ID CHANNEL=2 SPOOL_ID=70"])
        self.assertEqual(fake.cfg()["filament_spool_id"], [82, 36, 70, 56])

    def test_the_same_spool_in_another_channel_is_cleared_first(self):
        fake = FakeMoonraker()
        adapter(fake).assign(36, 0, 3)                      # 36 sits in channel 1
        self.assertEqual(fake.scripts, [
            "SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=1 FILAMENT_SPOOL_ID=0 FORCE=1",
            "SET_SPOOL_ID CHANNEL=3 SPOOL_ID=36"])
        self.assertEqual(fake.cfg()["filament_spool_id"], [82, 0, 53, 36])

    def test_assigning_the_spool_that_is_already_there_succeeds(self):
        fake = FakeMoonraker()
        adapter(fake).assign(82, 0, 0)
        self.assertEqual(fake.cfg()["filament_spool_id"], [82, 36, 53, 56])

    def test_refused_while_printing_or_unknown_and_nothing_is_sent(self):
        for state in ("printing", "", "shutdown"):
            fake = FakeMoonraker(state=state)
            with self.assertRaises(AdapterError) as cm:
                adapter(fake).assign(70, 0, 2)
            self.assertEqual(cm.exception.code, 503)
            self.assertEqual(fake.scripts, [])

    def test_a_paused_print_is_written_like_an_idle_printer(self):
        fake = FakeMoonraker(state="paused")
        adapter(fake).assign(36, 0, 3)                      # 36 moves over from channel 1
        self.assertEqual(fake.cfg()["filament_spool_id"], [82, 0, 53, 36])
        self.assertEqual(adapter(fake).unassign(0, 3), 36)

    def test_emptying_a_channel_keeps_the_pressure_advance(self):
        fake = FakeMoonraker(state="paused")
        fake.objects["extruder1"]["pressure_advance"] = 0.035
        adapter(fake).unassign(0, 1)
        self.assertEqual(fake.objects["extruder1"]["pressure_advance"], 0.035)
        self.assertEqual(fake.scripts[-1], "SET_PRESSURE_ADVANCE EXTRUDER=extruder1 ADVANCE=0.035")

    def test_moving_a_spool_keeps_the_pressure_advance_of_the_old_head(self):
        fake = FakeMoonraker()
        fake.objects["extruder1"]["pressure_advance"] = 0.035
        adapter(fake).assign(36, 0, 3)                      # 36 moves over from channel 1
        self.assertEqual(fake.objects["extruder1"]["pressure_advance"], 0.035)

    def test_unknown_tray_is_404_and_nothing_is_sent(self):
        fake = FakeMoonraker()
        for ams, tray in ((1, 0), (0, 4), (0, -1), (255, 254)):
            with self.assertRaises(AdapterError) as cm:
                adapter(fake).assign(70, ams, tray)
            self.assertEqual(cm.exception.code, 404)
        self.assertEqual(fake.scripts, [])

    def test_a_printer_that_ignores_the_macro_is_a_502(self):
        fake = FakeMoonraker()
        fake.accept_set_spool_id = False
        with self.assertRaises(AdapterError) as cm:
            adapter(fake).assign(70, 0, 2)
        self.assertEqual(cm.exception.code, 502)


class TagGuardTest(unittest.TestCase):
    """SET_SPOOL_ID links the scanned tag to the spool and takes it from any other one."""

    CARD_2 = "04000000000002"          # what the fake reader sees at channel 2

    def guarded(self, owners):
        fake = FakeMoonraker()
        return fake, U1Adapter(fake, settle_s=0.3, poll_s=0.05, tag_owners=lambda uid: owners(uid))

    def test_the_tag_of_this_spool_goes_through(self):
        fake, a = self.guarded(lambda uid: {70} if uid == self.CARD_2 else set())
        a.assign(70, 0, 2)
        self.assertEqual(fake.scripts, ["SET_SPOOL_ID CHANNEL=2 SPOOL_ID=70"])

    def test_the_tag_of_another_spool_is_refused_before_anything_is_sent(self):
        fake, a = self.guarded(lambda uid: {53})
        with self.assertRaises(AdapterError) as cm:
            a.assign(70, 0, 2)
        self.assertEqual(cm.exception.code, 400)
        self.assertIn("53", cm.exception.message)
        self.assertEqual(fake.scripts, [])

    def test_a_tag_nobody_holds_may_be_linked(self):
        fake, a = self.guarded(lambda uid: set())
        a.assign(70, 0, 2)
        self.assertEqual(len(fake.scripts), 1)

    def test_an_inventory_that_does_not_answer_blocks_the_write(self):
        fake, a = self.guarded(lambda uid: None)
        with self.assertRaises(AdapterError) as cm:
            a.assign(70, 0, 2)
        self.assertEqual(cm.exception.code, 502)
        self.assertEqual(fake.scripts, [])

    def test_no_tag_at_the_reader_means_nothing_to_link(self):
        fake, a = self.guarded(lambda uid: {53})
        fake.objects["filament_detect"]["info"][2]["CARD_UID"] = []
        a.assign(70, 0, 2)
        self.assertEqual(len(fake.scripts), 1)


class SpoolUidsTest(unittest.TestCase):
    def test_all_places_a_tag_can_live(self):
        spool = {"tags": [{"uid": "04b1ad28bf2a81", "format": "bambu"}],
                 "extra": {"card_uids": '"AA11,bb22"', "rfid_tag": '"6E9AD4A0"'}}
        self.assertEqual(spool_uids(spool), {"04B1AD28BF2A81", "AA11", "BB22", "6E9AD4A0"})

    def test_empty_values(self):
        self.assertEqual(spool_uids({"extra": {"card_uids": '""'}}), set())
        self.assertEqual(spool_uids({}), set())


class UnassignTest(unittest.TestCase):
    def test_unassign_returns_the_released_spool_and_does_not_unlink_a_card(self):
        fake = FakeMoonraker()
        self.assertEqual(adapter(fake).unassign(0, 1), 36)
        self.assertEqual(fake.scripts, ["SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=1 FILAMENT_SPOOL_ID=0 FORCE=1"])
        self.assertFalse(any(s.startswith("SET_SPOOL_ID") for s in fake.scripts))

    def test_unassign_of_an_empty_channel_is_a_no_op(self):
        fake = FakeMoonraker()
        fake.cfg()["filament_spool_id"][1] = 0
        self.assertIsNone(adapter(fake).unassign(0, 1))
        self.assertEqual(fake.scripts, [])

    def test_refused_while_printing(self):
        with self.assertRaises(AdapterError):
            adapter(FakeMoonraker(state="printing")).unassign(0, 1)

    def test_refused_when_the_state_is_unknown(self):
        fake = FakeMoonraker(state="")
        with self.assertRaises(AdapterError):
            adapter(fake).unassign(0, 1)
        self.assertEqual(fake.scripts, [])


if __name__ == "__main__":
    unittest.main()
