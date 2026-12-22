from __future__ import annotations

import base64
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

from ams_bridge import config, server, ui  # noqa: E402
from ams_bridge.adapters.bambu import BambuAdapter  # noqa: E402
from ams_bridge.app import build_bridge  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge.server import Printer  # noqa: E402
from ams_bridge.trace import Trace, TracePoller, describe_report_changes, short  # noqa: E402
from tests.fake_broker import FakeBroker  # noqa: E402
from tests.test_auto import ScriptedAdapter  # noqa: E402
from tests.test_bambu import FULL, SERIAL  # noqa: E402


class TraceTest(unittest.TestCase):
    def test_off_records_nothing(self):
        trace = Trace()
        trace.add("X1C", "something")
        self.assertEqual(trace.recent(), [])

    def test_on_records_newest_first_and_text_oldest_first(self):
        trace = Trace(enabled=True)
        trace.add("A", "one")
        trace.add("B", "two")
        self.assertEqual([r["text"] for r in trace.recent()], ["two", "one"])
        lines = trace.text().splitlines()
        self.assertTrue(lines[0].endswith("one") and lines[1].endswith("two"))
        self.assertRegex(lines[0], r"^\d\d:\d\d:\d\d\.\d{3}  ")

    def test_switching_is_noted_and_the_ring_is_bounded(self):
        trace = Trace(size=5)
        trace.set_enabled(True)
        for i in range(20):
            trace.add("A", str(i))
        self.assertEqual(len(trace.recent(100)), 5)
        trace.set_enabled(False)
        self.assertIn("switched off", trace.recent()[0]["text"])
        trace.add("A", "ignored")
        self.assertNotIn("ignored", trace.text())

    def test_chip_ids_are_shortened(self):
        self.assertEqual(short("tray_uuid", "0" * 32), "0")
        self.assertEqual(short("tag_uid", "1122334455667788"), "11223344…")
        self.assertEqual(short("tray_type", "PLA"), "'PLA'")


class DescribeTest(unittest.TestCase):
    REPORT = {"gcode_state": "IDLE", "ams": {"tray_exist_bits": "b", "ams": [
        {"id": "0", "tray": [{"id": "2", "tray_type": "", "tray_uuid": "0" * 32}]}]},
        "vt_tray": {"id": "254", "tray_type": ""}}

    def test_only_changes_in_tray_and_rfid_fields(self):
        lines = describe_report_changes(self.REPORT, {
            "gcode_state": "IDLE", "mc_percent": 5,
            "ams": {"tray_exist_bits": "f", "tray_read_done_bits": "0", "ams": [
                {"id": "0", "humidity": "3", "tray": [
                    {"id": "2", "tray_type": "PLA", "tray_uuid": "0" * 32, "tray_color": "FF0000FF"}]}]},
            "vt_tray": {"id": "254", "tray_type": "TPU"}})
        text = "\n".join(lines)
        self.assertIn("ams.tray_exist_bits 'b' -> 'f'", text)
        self.assertIn("ams.tray_read_done_bits", text)
        self.assertIn("ams 0 tray 2 tray_type '' -> 'PLA'", text)
        self.assertIn("ams 0 tray 2 tray_color", text)
        self.assertIn("external tray_type '' -> 'TPU'", text)
        self.assertNotIn("humidity", text)
        self.assertNotIn("mc_percent", text)
        self.assertNotIn("gcode_state", text)              # unchanged
        self.assertNotIn("tray_uuid", text)                # unchanged

    def test_nothing_changed_nothing_said(self):
        self.assertEqual(describe_report_changes(self.REPORT, copy.deepcopy(self.REPORT)), [])


class PollerTest(unittest.TestCase):
    def test_changes_of_a_printer_are_written(self):
        old = server.STATUS_TTL_S
        server.STATUS_TTL_S = 0.0
        self.addCleanup(setattr, server, "STATUS_TTL_S", old)
        adapter = ScriptedAdapter()
        printer = Printer(1, "X1C", adapter)
        trace = Trace(enabled=True)
        poller = TracePoller(trace, [printer])
        poller.step()
        adapter.load(2, "PLA", "FF0000FF")
        poller.step()
        adapter.state = "RUNNING"
        poller.step()
        adapter.online = False
        poller.step()
        text = trace.text()
        self.assertIn("start: connected", text)
        self.assertIn("tray 0/2: empty -> loaded PLA FF0000FF spool -", text)
        self.assertIn("state IDLE -> RUNNING", text)
        self.assertIn("connection lost", text)


class BambuMqttTraceTest(unittest.TestCase):
    def test_the_report_changes_come_in_the_order_they_arrive(self):
        report = copy.deepcopy(FULL)
        report["gcode_state"] = "IDLE"
        report["ams"]["tray_exist_bits"] = "b"
        broker = FakeBroker(SERIAL, report)
        adapter = BambuAdapter("127.0.0.1", SERIAL, "secret", port=broker.port, tls=False, log=lambda m: None)
        trace = Trace(enabled=True)
        adapter.trace, adapter.trace_name = trace, "X1C mqtt"
        adapter.start()
        self.addCleanup(lambda: (adapter.client.stop(), broker.close()))
        deadline = time.time() + 5
        while time.time() < deadline and not adapter.have_report:
            time.sleep(0.05)
        trace.clear()
        broker.push({"ams": {"tray_exist_bits": "f"}})
        time.sleep(0.2)
        broker.push({"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_type": "PETG"}]}]}})
        deadline = time.time() + 5
        while time.time() < deadline and "PETG" not in trace.text():
            time.sleep(0.05)
        lines = [l for l in trace.text().splitlines()]
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("tray_exist_bits 'b' -> 'f'", lines[0])
        self.assertIn("tray_type '' -> 'PETG'", lines[1])
        self.assertIn("X1C mqtt", lines[0])


class TraceUiTest(unittest.TestCase):
    def setUp(self):
        ui._verified.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        cfg = {"listen": {"host": "127.0.0.1", "port": 8001}, "ui_password": "pw", "spoolman": "",
               "printers": [{"id": 1, "name": "U1", "type": "u1paxx", "url": "http://127.0.0.1:9"}]}
        config.save(self.path, cfg)
        self.bridge, _w = build_bridge(cfg, self.path, None, Events())
        self.srv = server.serve(self.bridge, "127.0.0.1", 0)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.auth = "Basic " + base64.b64encode(b"a:pw").decode()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dir.cleanup()

    def call(self, method, path, doc=None):
        data = json.dumps(doc).encode() if doc is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": self.auth, "X-Requested-With": "ams-bridge-ui", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read().decode()
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    def test_off_by_default_and_switchable(self):
        self.assertFalse(self.call("GET", "/ui/api/state")["trace"]["enabled"])
        self.assertTrue(self.call("POST", "/ui/api/trace", {"enabled": True})["enabled"])
        self.bridge.trace.add("test", "a line")
        state = self.call("GET", "/ui/api/state")["trace"]
        self.assertTrue(state["enabled"])
        self.assertTrue(any(l["text"] == "a line" for l in state["lines"]))
        self.assertIn("a line", self.call("GET", "/ui/api/trace.txt"))
        self.call("POST", "/ui/api/trace", {"clear": True, "enabled": False})
        self.assertEqual(self.call("GET", "/ui/api/state")["trace"]["lines"][0]["text"], "switched off")

    def test_the_start_value_is_a_config_setting(self):
        doc = self.call("GET", "/ui/api/config")
        self.assertFalse(doc["trace"])
        doc["trace"] = True
        doc["api_key"] = None
        doc["printers"][0]["moonraker_key"] = None
        self.call("PUT", "/ui/api/config", doc)
        self.assertTrue(config.load(self.path)["trace"])
        doc["trace"] = False
        self.call("PUT", "/ui/api/config", doc)
        self.assertNotIn("trace", config.load(self.path))


if __name__ == "__main__":
    unittest.main()
