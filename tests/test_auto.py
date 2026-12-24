from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters.base import Adapter, AdapterError, empty_tray, make_unit  # noqa: E402
from ams_bridge.auto import AutoAdapter, AutoState, AutoWatcher  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge import server  # noqa: E402
from ams_bridge.server import Bridge, Printer  # noqa: E402
from tests.fakes import FakeInventory  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ScriptedAdapter(Adapter):
    """A printer whose trays the test sets by hand."""

    def __init__(self, trays: int = 4):
        self.trays: List[Dict[str, Any]] = [empty_tray(i) for i in range(trays)]
        self.state = "IDLE"
        self.online = True
        self.assigned: List[tuple] = []
        self.fail: Optional[AdapterError] = None

    def load(self, i: int, material: str = "PLA", color: str = "FF0000FF", spool_id: Optional[int] = None) -> None:
        self.trays[i].update({"exists": True, "tray_type": material, "tray_color": color, "spool_id": spool_id})

    def empty(self, i: int) -> None:
        self.trays[i] = empty_tray(i)

    def status(self) -> Dict[str, Any]:
        if not self.online:
            raise AdapterError(503, "offline")
        return {"ams_exists": True, "tray_now": 255, "gcode_state": self.state, "mc_percent": 0,
                "ams": [make_unit(0, [dict(t) for t in self.trays])], "vt_tray": []}

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        if self.fail:
            raise self.fail
        self.assigned.append((spool_id, ams_id, tray_id))
        self.trays[tray_id]["spool_id"] = spool_id

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        return None


class AutoStateTest(unittest.TestCase):
    def test_a_note_runs_out(self):
        clock, expired = Clock(), []
        state = AutoState(window_s=60, clock=clock, on_expire=expired.append)
        state.arm(7)
        self.assertEqual(state.current(), 7)
        clock.now += 59
        self.assertEqual(state.current(), 7)
        self.assertEqual(state.remaining_s(), 1)
        clock.now += 2
        self.assertIsNone(state.current())
        self.assertEqual(expired, [7])

    def test_a_new_note_replaces_the_old_one(self):
        state = AutoState()
        state.arm(1)
        generation = state.generation
        state.arm(2)
        self.assertEqual(state.current(), 2)
        self.assertGreater(state.generation, generation)


class AutoAdapterTest(unittest.TestCase):
    def setUp(self):
        self.state = AutoState(window_s=60)
        self.events = Events()
        self.adapter = AutoAdapter(self.state, self.events)

    def test_one_empty_tray(self):
        doc = self.adapter.status()
        trays = [t for u in doc["ams"] for t in u["tray"]]
        self.assertEqual(len(trays), 1)
        self.assertFalse(trays[0]["exists"])
        self.assertEqual((doc["ams"][0]["id"], trays[0]["id"]), (0, 0))

    def test_assign_makes_a_note_and_the_tray_shows_it(self):
        self.adapter.assign(22, 0, 0)
        self.assertEqual(self.state.current(), 22)
        self.assertEqual(self.adapter.status()["ams"][0]["tray"][0]["spool_id"], 22)

    def test_other_trays_do_not_exist(self):
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.assign(22, 0, 1)
        self.assertEqual(ctx.exception.code, 404)
        self.assertIsNone(self.state.current())

    def test_unassign_withdraws_the_note(self):
        self.adapter.assign(22, 0, 0)
        self.assertEqual(self.adapter.unassign(0, 0), 22)
        self.assertIsNone(self.state.current())


class OneTrayPerSpoolTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = ScriptedAdapter(), ScriptedAdapter()
        self.a.unassigned = []

        def unassign(ams_id, tray_id):
            self.a.unassigned.append((ams_id, tray_id))
            self.a.trays[tray_id]["spool_id"] = None

        self.a.unassign = unassign
        self.one, self.two = Printer(1, "one", self.a), Printer(2, "two", self.b)
        self.events = Events()
        inventory = FakeInventory()
        inventory.spool = lambda spool_id, fresh=False: ("ok", {"id": spool_id})
        self.bridge = Bridge([self.one, self.two], inventory, events=self.events)
        self.a.load(2, spool_id=7)

    def test_the_spool_leaves_the_other_printer(self):
        self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(self.b.assigned, [(7, 0, 1)])
        self.assertEqual(self.a.unassigned, [(0, 2)])

    def test_a_printing_holder_refuses_before_anything_is_written(self):
        self.a.state = "RUNNING"
        with self.assertRaises(AdapterError) as caught:
            self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual((self.b.assigned, self.a.unassigned), ([], []))

    def test_a_paused_holder_releases_it(self):
        self.a.state = "PAUSE"
        self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(self.a.unassigned, [(0, 2)])

    def test_an_offline_holder_does_not_block(self):
        self.one.snapshot()
        self.a.online, self.a.state = False, "RUNNING"
        self.one.forget()

        def fail(ams_id, tray_id):
            raise AdapterError(503, "offline")

        self.a.unassign = fail
        self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(self.b.assigned, [(7, 0, 1)])
        self.assertIn("still listed in one 0/2", str(self.events.recent()))

    def test_a_known_offline_holder_is_not_asked_again(self):
        self.one.snapshot()
        self.a.online = False
        self.one.forget()
        self.one.snapshot()
        asked = []
        self.a.status = lambda: asked.append(1)
        self.one._read_at = 1.0                        # long ago, a normal snapshot would ask again
        self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(asked, [])

    def test_a_failed_assignment_releases_nothing(self):
        self.b.fail = AdapterError(502, "no")
        with self.assertRaises(AdapterError):
            self.bridge.assign(self.two, 7, 0, 1)
        self.assertEqual(self.a.unassigned, [])


class AutoTrayTest(unittest.TestCase):
    def test_the_tray_shows_the_waiting_spool_until_the_note_ends(self):
        clock, inventory = Clock(), FakeInventory()
        inventory.spool = lambda spool_id, fresh=False: ("ok", {"filament": {
            "material": "PETG", "color_hex": "c61528", "vendor": {"name": "Nobufil"}}})
        adapter = AutoAdapter(AutoState(window_s=60, clock=clock), Events(), inventory)
        adapter.assign(7, 0, 0)
        tray = adapter.status()["ams"][0]["tray"][0]
        self.assertEqual((tray["exists"], tray["spool_id"], tray["tray_type"], tray["tray_color"]),
                         (True, 7, "PETG", "C61528FF"))
        self.assertEqual(tray["tray_sub_brands"], "Nobufil PETG")
        clock.now += 61
        tray = adapter.status()["ams"][0]["tray"][0]
        self.assertEqual((tray["exists"], tray["spool_id"]), (False, None))


class WatcherTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.events = Events()
        self.state = AutoState(window_s=120, clock=self.clock)
        self.inv = FakeInventory()
        self.a = ScriptedAdapter()
        self.b = ScriptedAdapter()
        self.pa = Printer(1, "X1C", self.a, auto=True, set_location=True)
        self.pb = Printer(2, "U1", self.b, auto=True)
        self.bridge = Bridge([self.pa, self.pb], self.inv, events=self.events, auto=self.state)
        self.watcher = AutoWatcher(self.state, [self.pa, self.pb], self.bridge.assign, self.events,
                                   settle_s=8, clock=self.clock)

    def step(self, seconds: float = 0) -> None:
        self.clock.now += seconds
        self.pa.forget()
        self.pb.forget()
        self.watcher.step()

    def arm(self, spool: int = 5) -> None:
        self.state.arm(spool)
        self.step()                      # takes the baseline

    def texts(self) -> str:
        return "\n".join(e["text"] for e in self.events.recent(100))

    def test_the_next_loaded_tray_gets_the_spool(self):
        self.arm(5)
        self.a.load(1)
        self.step(1)
        self.assertEqual(self.a.assigned, [])
        self.step(3)
        self.assertEqual(self.a.assigned, [])
        self.step(6)                     # 10 s after loading, longer than the settle time
        self.assertEqual(self.a.assigned, [(5, 0, 1)])
        self.assertIsNone(self.state.current())
        self.assertEqual(self.inv.locations, {5: "X1C"})

    def test_a_tray_that_was_loaded_before_does_not_count(self):
        self.a.load(0)
        self.arm(5)
        self.step(20)
        self.assertEqual(self.a.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_the_printer_names_the_spool_itself(self):
        self.arm(5)
        self.b.load(2, spool_id=5)
        self.step(1)
        self.step(9)
        self.assertEqual(self.b.assigned, [])
        self.assertIsNone(self.state.current())

    def test_a_different_spool_from_the_printer_is_respected(self):
        self.arm(5)
        self.b.load(2, spool_id=9)
        self.step(1)
        self.step(9)
        self.assertEqual(self.b.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_a_tray_emptied_again_drops_the_candidate(self):
        self.arm(5)
        self.a.load(1)
        self.step(1)
        self.a.empty(1)
        self.step(2)
        self.step(20)
        self.assertEqual(self.a.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_two_trays_at_once_are_not_guessed(self):
        self.arm(5)
        self.a.load(0)
        self.b.load(3)
        self.step(1)
        self.step(20)
        self.assertEqual(self.a.assigned + self.b.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_a_second_tray_during_the_wait_is_not_guessed(self):
        self.arm(5)
        self.a.load(0)
        self.step(1)
        self.b.load(1)
        self.step(2)
        self.step(20)
        self.assertEqual(self.a.assigned + self.b.assigned, [])

    def test_a_printer_that_prints_is_left_alone(self):
        self.arm(5)
        self.a.state = "RUNNING"
        self.a.load(0)
        self.step(1)
        self.step(20)
        self.assertEqual(self.a.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_a_paused_printer_takes_the_note(self):
        state = AutoState(window_s=60)
        printer = ScriptedAdapter()
        printer.state = "PAUSE"
        assigned = []
        watcher = AutoWatcher(state, [Printer(1, "U1", printer, auto=True)],
                              lambda p, spool, ams, tray: assigned.append((spool, ams, tray)), Events(), settle_s=0)
        state.arm(7)
        watcher.step()                                      # baseline: all trays empty
        printer.load(1)
        watcher.printers[0].forget()
        watcher.step()
        self.assertEqual(assigned, [(7, 0, 1)])

    def test_a_printer_that_goes_offline_is_skipped(self):
        self.arm(5)
        self.a.online = False
        self.step(1)
        self.assertEqual(self.state.current(), 5)

    def test_a_swapped_spool_counts(self):
        self.a.load(0, "PLA", "FF0000FF")
        self.arm(5)
        self.a.load(0, "PETG", "00FF00FF")
        self.step(1)
        self.step(9)
        self.assertEqual(self.a.assigned, [(5, 0, 0)])

    def test_the_next_weighing_replaces_the_note(self):
        self.arm(5)
        self.a.load(1)
        self.step(1)
        self.arm(6)                      # the baseline is taken again, tray 1 counts as loaded already
        self.step(20)
        self.assertEqual(self.a.assigned, [])
        self.assertEqual(self.state.current(), 6)

    def test_the_note_runs_out(self):
        self.arm(5)
        self.step(121)
        self.assertIsNone(self.state.current())

    def test_a_failed_assignment_keeps_the_note(self):
        self.arm(5)
        self.a.fail = AdapterError(503, "printer is printing")
        self.a.load(1)
        self.step(1)
        self.step(9)
        self.assertEqual(self.state.current(), 5)
        self.assertIn("failed", self.texts())

    def test_a_printer_that_does_not_take_part_is_not_watched(self):
        watcher = AutoWatcher(self.state, [self.pa], self.bridge.assign, self.events, settle_s=0, clock=self.clock)
        self.state.arm(5)
        watcher.step()
        self.b.load(0)
        self.pb.forget()
        watcher.step()
        self.assertEqual(self.b.assigned, [])
        self.assertEqual(self.state.current(), 5)

    def test_no_settle_time_assigns_at_once(self):
        watcher = AutoWatcher(self.state, [self.pa], self.bridge.assign, self.events, settle_s=0, clock=self.clock)
        self.state.arm(5)
        watcher.step()
        self.a.load(2)
        self.pa.forget()
        watcher.step()
        self.assertEqual(self.a.assigned, [(5, 0, 2)])


class EndToEndTest(unittest.TestCase):
    """The scale's way: assign to the Auto printer over HTTP, then a tray gets loaded."""

    def setUp(self):
        old_ttl = server.STATUS_TTL_S
        server.STATUS_TTL_S = 0.0
        self.addCleanup(setattr, server, "STATUS_TTL_S", old_ttl)
        self.events = Events()
        self.state = AutoState(window_s=30)
        self.inv = FakeInventory()
        self.adapter = ScriptedAdapter()
        printer = Printer(1, "X1C", self.adapter, auto=True)
        auto = Printer(2, "Auto", AutoAdapter(self.state, self.events), kind="auto", virtual=True)
        self.bridge = Bridge([printer, auto], self.inv, events=self.events, auto=self.state)
        self.watcher = AutoWatcher(self.state, [printer], self.bridge.assign, self.events,
                                   poll_s=0.05, settle_s=0.2)
        self.watcher.start()
        self.srv = server.serve(self.bridge, "127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d/api/v1/ams-source" % self.srv.server_address[1]

    def tearDown(self):
        self.watcher.stop()
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, doc):
        req = urllib.request.Request(self.base + path, data=json.dumps(doc).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())

    def test_weigh_tap_auto_load(self):
        code, doc = self.post("/printers/2/assign", {"spool_id": 22, "ams_id": 0, "tray_id": 0})
        self.assertEqual((code, doc["spool_id"]), (200, 22))
        time.sleep(0.3)                                  # the watcher takes its baseline
        self.adapter.load(2)
        deadline = time.time() + 5
        while time.time() < deadline and not self.adapter.assigned:
            time.sleep(0.05)
        self.assertEqual(self.adapter.assigned, [(22, 0, 2)])
        self.assertIsNone(self.state.current())

    def test_an_unknown_spool_makes_no_note(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/printers/2/assign", {"spool_id": 500, "ams_id": 0, "tray_id": 0})
        self.assertEqual(ctx.exception.code, 404)
        self.assertIsNone(self.state.current())


if __name__ == "__main__":
    unittest.main()
