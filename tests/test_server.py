from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge.adapters.u1 import U1Adapter  # noqa: E402
from ams_bridge.server import NAME_MAX, Bridge, Printer, serve  # noqa: E402
from tests.fakes import FakeInventory, FakeMoonraker  # noqa: E402


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.moon = FakeMoonraker()
        self.inv = FakeInventory()
        adapter = U1Adapter(self.moon, settle_s=0.3, poll_s=0.05)
        self.printer = Printer(1, "U1 colorDragon with a very long name", adapter)
        self.bridge = Bridge([self.printer], self.inv, key="")
        self.srv = serve(self.bridge, "127.0.0.1", 0)
        self.base = "http://127.0.0.1:%d/api/v1/ams-source" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, method: str, path: str, doc: Any = None, key: Optional[str] = None) -> Tuple[int, Any]:
        data = json.dumps(doc).encode() if doc is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data:
            req.add_header("Content-Type", "application/json")
        if key is not None:
            req.add_header("X-API-Key", key)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # -- discovery and lists

    def test_assign_sets_the_location_to_the_printer_name_when_asked(self):
        self.printer.set_location = True
        code, _ = self.call("POST", "/printers/1/assign", {"spool_id": 82, "ams_id": 0, "tray_id": 0})
        self.assertEqual(code, 200)
        self.assertEqual(self.inv.locations, {82: "U1 colorDragon with a very long name"})

    def test_location_is_left_alone_by_default(self):
        self.call("POST", "/printers/1/assign", {"spool_id": 82, "ams_id": 0, "tray_id": 0})
        self.assertEqual(self.inv.locations, {})

    def test_status_carries_the_printer_name(self):
        # The scale takes the name it shows from the status, not from the printer list.
        code, doc = self.call("GET", "/printers/1/status")
        self.assertEqual(code, 200)
        self.assertEqual(doc["name"], "U1 colorDragon with a v")

    def test_discovery(self):
        code, doc = self.call("GET", "")
        self.assertEqual(code, 200)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["capabilities"], ["assign", "unassign"])
        self.assertEqual(doc["inventory"], {"url": "http://inventory.test"})

    def test_printer_list_cuts_the_name_to_23_bytes(self):
        code, doc = self.call("GET", "/printers")
        self.assertEqual(code, 200)
        self.assertEqual(doc[0]["id"], 1)
        self.assertLessEqual(len(doc[0]["name"].encode()), NAME_MAX)
        self.assertTrue(doc[0]["connected"])

    def test_status_fills_the_grams_from_the_inventory(self):
        code, doc = self.call("GET", "/printers/1/status")
        self.assertEqual(code, 200)
        trays = doc["ams"][0]["tray"]
        self.assertEqual([t["remain_g"] for t in trays], [182, 136, 153, 156])
        self.assertTrue(doc["connected"])

    def test_unknown_printer_and_route(self):
        self.assertEqual(self.call("GET", "/printers/9/status")[0], 404)
        self.assertEqual(self.call("GET", "/nothing")[0], 404)

    # -- offline

    def test_offline_keeps_the_last_state_and_refuses_writes(self):
        self.call("GET", "/printers/1/status")
        self.moon.online = False
        self.printer.forget()
        code, doc = self.call("GET", "/printers/1/status")
        self.assertEqual(code, 200)
        self.assertFalse(doc["connected"])
        self.assertEqual(doc["ams"][0]["tray"][0]["spool_id"], 82)       # last known
        self.assertEqual(self.call("GET", "/printers")[1][0]["connected"], False)
        code, doc = self.call("POST", "/printers/1/assign", {"spool_id": 70, "ams_id": 0, "tray_id": 2})
        self.assertEqual(code, 503)
        self.assertIn("error", doc)

    def test_offline_from_the_start_gives_an_empty_state(self):
        self.moon.online = False
        code, doc = self.call("GET", "/printers/1/status")
        self.assertEqual((code, doc["connected"], doc["ams"]), (200, False, []))

    # -- assign and unassign

    def test_assign_round_trip(self):
        code, doc = self.call("POST", "/printers/1/assign", {"spool_id": 70, "ams_id": 0, "tray_id": 2})
        self.assertEqual((code, doc), (200, {"printer_id": 1, "ams_id": 0, "tray_id": 2, "spool_id": 70}))
        trays = self.call("GET", "/printers/1/status")[1]["ams"][0]["tray"]
        self.assertEqual(trays[2]["spool_id"], 70)                       # next status shows it at once
        self.assertEqual(trays[2]["remain_g"], 170)

    def test_assign_one_spool_per_tray_and_tray_per_spool(self):
        self.call("POST", "/printers/1/assign", {"spool_id": 36, "ams_id": 0, "tray_id": 3})
        spools = [t["spool_id"] for t in self.call("GET", "/printers/1/status")[1]["ams"][0]["tray"]]
        self.assertEqual(spools, [82, None, 53, 36])

    def test_assign_errors(self):
        post = lambda body: self.call("POST", "/printers/1/assign", body)       # noqa: E731
        self.assertEqual(post({"spool_id": 500, "ams_id": 0, "tray_id": 1})[0], 404)   # unknown spool
        self.assertEqual(post({"spool_id": 70, "ams_id": 0, "tray_id": 9})[0], 404)    # unknown tray
        self.assertEqual(post({"ams_id": 0, "tray_id": 1})[0], 400)                    # no spool
        self.assertEqual(post({"spool_id": "70", "ams_id": 0, "tray_id": 1})[0], 400)  # wrong type
        self.inv.down = True
        self.assertEqual(post({"spool_id": 70, "ams_id": 0, "tray_id": 1})[0], 502)    # inventory down
        self.assertEqual(self.moon.scripts, [])                                        # nothing reached the printer

    def test_busy_printer_answers_503(self):
        self.moon.objects["print_stats"]["state"] = "printing"
        code, _ = self.call("POST", "/printers/1/assign", {"spool_id": 70, "ams_id": 0, "tray_id": 2})
        self.assertEqual(code, 503)

    def test_unassign(self):
        code, doc = self.call("POST", "/printers/1/unassign", {"ams_id": 0, "tray_id": 1})
        self.assertEqual((code, doc["spool_id"]), (200, 36))
        trays = self.call("GET", "/printers/1/status")[1]["ams"][0]["tray"]
        self.assertIsNone(trays[1]["spool_id"])

    # -- key

    def test_key(self):
        self.bridge.key = "k"
        self.assertEqual(self.call("GET", "/printers")[0], 401)
        self.assertEqual(self.call("GET", "/printers", key="wrong")[0], 401)
        self.assertEqual(self.call("GET", "/printers", key="k")[0], 200)
        self.assertEqual(self.call("POST", "/printers/1/assign",
                                   {"spool_id": 70, "ams_id": 0, "tray_id": 2})[0], 401)


if __name__ == "__main__":
    unittest.main()
