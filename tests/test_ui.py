from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from typing import Any, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge import config, ui  # noqa: E402
from ams_bridge.app import build_bridge  # noqa: E402
from ams_bridge.events import Events  # noqa: E402
from ams_bridge.server import serve  # noqa: E402
from ams_bridge import mqtt  # noqa: E402
from tests.fake_broker import FakeBroker  # noqa: E402

CFG = {
    "listen": {"host": "127.0.0.1", "port": 8001},
    "api_key": "SCALEKEY", "ui_password": "letmein", "spoolman": "http://127.0.0.1:9",
    "printers": [{"id": 1, "name": "U1", "type": "u1paxx", "url": "http://127.0.0.1:9",
                  "moonraker_key": "MOONKEY", "auto": True}],
    "auto": {"enabled": True, "id": 2, "name": "Auto", "window_s": 120, "settle_s": 8},
}
PW = "Basic " + base64.b64encode(b"admin:letmein").decode()


class UiTest(unittest.TestCase):
    def setUp(self):
        ui._verified.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        config.save(self.path, CFG)
        self.restarted = []
        self.start(CFG)

    def start(self, cfg):
        self.bridge, self.watcher = build_bridge(cfg, self.path, lambda: self.restarted.append(1),
                                                 Events())
        self.srv = serve(self.bridge, "127.0.0.1", 0)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dir.cleanup()

    def call(self, method: str, path: str, doc: Any = None, auth: Optional[str] = PW,
             csrf: bool = True, key: Optional[str] = None) -> Tuple[int, Any, str]:
        data = json.dumps(doc).encode() if doc is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data:
            req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", auth)
        if csrf:
            req.add_header("X-Requested-With", "ams-bridge-ui")
        if key:
            req.add_header("X-API-Key", key)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read().decode()
                status = r.status
        except urllib.error.HTTPError as e:
            raw, status = e.read().decode(), e.code
        try:
            return status, json.loads(raw), raw
        except ValueError:
            return status, None, raw

    # -- access

    def test_the_page_needs_the_password(self):
        self.assertEqual(self.call("GET", "/", auth=None)[0], 401)
        self.assertEqual(self.call("GET", "/", auth="Basic " + base64.b64encode(b"a:wrong").decode())[0], 401)
        code, _doc, raw = self.call("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("AMS bridge", raw)

    def test_without_a_password_the_interface_is_off(self):
        self.srv.shutdown()
        self.srv.server_close()
        cfg = dict(CFG, ui_password="")
        self.start(cfg)
        self.assertEqual(self.call("GET", "/")[0], 403)
        self.assertEqual(self.call("GET", "/ui/api/state")[0], 403)

    def test_a_hashed_password_works(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.start(dict(CFG, ui_password=config.hash_password("letmein")))
        self.assertEqual(self.call("GET", "/ui/api/state")[0], 200)

    def test_changes_need_the_header(self):
        self.assertEqual(self.call("POST", "/ui/api/auto/clear", {}, csrf=False)[0], 403)
        self.assertEqual(self.call("PUT", "/ui/api/config", {}, csrf=False)[0], 403)

    def test_the_scale_still_uses_its_own_key(self):
        code, _doc, _raw = self.call("GET", "/api/v1/ams-source/printers", auth=None)
        self.assertEqual(code, 401)
        code, doc, _raw = self.call("GET", "/api/v1/ams-source/printers", auth=None, key="SCALEKEY")
        self.assertEqual(code, 200)
        self.assertEqual([p["name"] for p in doc], ["U1", "Auto"])

    # -- state and config

    def test_state_lists_the_printers_and_the_auto_note(self):
        code, doc, _raw = self.call("GET", "/ui/api/state")
        self.assertEqual(code, 200)
        names = {p["name"]: p for p in doc["printers"]}
        self.assertTrue(names["Auto"]["virtual"])
        self.assertTrue(names["U1"]["auto"])
        self.assertFalse(names["U1"]["connected"])
        self.assertIsNone(doc["auto"]["spool_id"])
        self.assertTrue(doc["can_restart"])

    def test_detected_describes_what_the_printer_reports(self):
        def unit(uid, n, loaded, **kw):
            return dict({"id": uid, "tray": [{"id": i, "exists": i < loaded} for i in range(n)]}, **kw)
        snap = {"ams": [unit(0, 4, 2, module_type="n3f"), unit(1, 4, 0, module_type="ams_lite"),
                        unit(128, 1, 1, is_ams_ht=True)], "vt_tray": [{"id": 254}]}
        self.assertEqual(ui.detected(snap, "bambu"),
                         "AMS 2 Pro 0: 4 trays, 2 loaded; AMS Lite 1: 4 trays, 0 loaded; "
                         "AMS HT 128: 1 tray, 1 loaded; external spool")
        self.assertEqual(ui.detected({"ams": [unit(0, 6, 5)]}, "u1paxx"), "6 slots, 5 loaded")
        self.assertEqual(ui.detected({"ams": [unit(0, 4, 4), unit(1, 2, 1)]}, "klipper", "AFC"),
                         "6 slots, 5 loaded (from AFC)")
        self.assertEqual(ui.detected({"ams": [], "connected": False}, "bambu"), "nothing reported yet")
        code, doc, _raw = self.call("GET", "/ui/api/state")
        self.assertIn("detected", doc["printers"][0])

    def test_config_never_carries_a_secret(self):
        code, doc, raw = self.call("GET", "/ui/api/config")
        self.assertEqual(code, 200)
        for secret in ("SCALEKEY", "MOONKEY", "letmein"):
            self.assertNotIn(secret, raw)
        self.assertTrue(doc["api_key_set"])
        self.assertTrue(doc["printers"][0]["moonraker_key_set"])

    def test_saving_keeps_the_secrets_that_were_not_sent(self):
        _c, doc, _r = self.call("GET", "/ui/api/config")
        doc["spoolman"] = "http://127.0.0.1:7912"
        doc["api_key"] = None
        doc["printers"][0]["moonraker_key"] = None
        doc["printers"][0]["name"] = "U1 renamed"
        code, answer, _raw = self.call("PUT", "/ui/api/config", doc)
        self.assertEqual(code, 200, answer)
        saved = config.load(self.path)
        self.assertEqual(saved["spoolman"], "http://127.0.0.1:7912")
        self.assertEqual(saved["api_key"], "SCALEKEY")
        self.assertEqual(saved["printers"][0]["moonraker_key"], "MOONKEY")
        self.assertEqual(saved["printers"][0]["name"], "U1 renamed")
        self.assertTrue(os.path.exists(self.path + ".bak"))

    def test_an_invalid_config_is_not_saved(self):
        _c, doc, _r = self.call("GET", "/ui/api/config")
        doc["listen"]["port"] = 0
        code, answer, _raw = self.call("PUT", "/ui/api/config", doc)
        self.assertEqual(code, 400)
        self.assertTrue(answer["errors"])
        self.assertEqual(config.load(self.path)["listen"]["port"], 8001)

    def test_a_new_bambu_printer_with_its_access_code(self):
        _c, doc, _r = self.call("GET", "/ui/api/config")
        doc["printers"].append({"id": 3, "name": "X1C", "type": "bambu", "host": "x1c.local", "serial": "SER",
                                "access_code_file": "x1c.code", "assignments_file": "x1c.json",
                                "access_code": "12345678"})
        code, answer, raw = self.call("PUT", "/ui/api/config", doc)
        self.assertEqual(code, 200, answer)
        self.assertNotIn("12345678", raw)
        code_path = os.path.join(self.dir.name, "x1c.code")
        with open(code_path) as f:
            self.assertEqual(f.read().strip(), "12345678")
        self.assertEqual(stat.S_IMODE(os.stat(code_path).st_mode), 0o600)
        with open(self.path) as f:
            self.assertNotIn("12345678", f.read())
        _c, doc, raw = self.call("GET", "/ui/api/config")
        self.assertTrue(doc["printers"][1]["access_code_set"])
        self.assertNotIn("12345678", raw)

    def test_a_klipper_printer_with_slots_and_a_bambu_ams_type(self):
        _c, doc, _r = self.call("GET", "/ui/api/config")
        doc["printers"][0]["moonraker_key"] = None
        doc["printers"].append({"id": 3, "name": "Voron", "type": "klipper", "url": "http://127.0.0.1:9",
                                "slots": 7, "assignments_file": "voron.json", "auto": True})
        doc["auto"]["id"] = 4
        code, answer, _raw = self.call("PUT", "/ui/api/config", doc)
        self.assertEqual(code, 200, answer)
        self.assertIn("does not take part in Auto", " ".join(answer["warnings"]))
        saved = config.load(self.path)["printers"][1]
        self.assertEqual((saved["type"], saved["slots"], saved["assignments_file"]), ("klipper", 7, "voron.json"))
        _c, view, _r = self.call("GET", "/ui/api/config")
        self.assertEqual(view["printers"][1]["slots"], 7)
        doc["printers"][1]["slots"] = 17
        self.assertEqual(self.call("PUT", "/ui/api/config", doc)[0], 400)
        doc["printers"][1]["slots"] = 0                     # 0 is "from the printer", AFC on by default
        doc["printers"][1]["afc"] = False
        self.assertEqual(self.call("PUT", "/ui/api/config", doc)[0], 200)
        saved = config.load(self.path)["printers"][1]
        self.assertEqual((saved["slots"], saved["afc"]), (0, False))
        doc["printers"][1]["afc"] = True
        self.call("PUT", "/ui/api/config", doc)
        self.assertNotIn("afc", config.load(self.path)["printers"][1])        # written only when switched off

    def test_a_u1_stock_printer_is_saved_and_shown(self):
        _c, doc, _r = self.call("GET", "/ui/api/config")
        doc["printers"][0]["moonraker_key"] = None
        doc["printers"].append({"id": 3, "name": "U1 stock", "type": "u1stock", "url": "http://127.0.0.1:9",
                                "assignments_file": "u1stock.assignments.json", "auto": True})
        doc["auto"]["id"] = 4
        code, answer, _raw = self.call("PUT", "/ui/api/config", doc)
        self.assertEqual(code, 200, answer)
        self.assertNotIn("does not take part in Auto", " ".join(answer["warnings"]))
        saved = config.load(self.path)["printers"][1]
        self.assertEqual((saved["type"], saved["assignments_file"], saved["auto"]), ("u1stock", "u1stock.assignments.json", True))
        _c, view, _r = self.call("GET", "/ui/api/config")
        self.assertEqual(view["printers"][1]["type"], "u1stock")
        self.assertIn("u1stock", self.call("GET", "/")[2])                        # the page offers the type
        page = self.call("GET", "/")[2]
        self.assertIn("Add printer", page)                                         # one button, the type is picked in the card
        self.assertNotIn("Add Snapmaker U1", page)

    def test_restart_and_withdraw(self):
        self.assertEqual(self.call("POST", "/ui/api/restart", {})[0], 200)
        self.assertEqual(self.restarted, [1])
        self.bridge.auto.arm(7)
        code, doc, _raw = self.call("POST", "/ui/api/auto/clear", {})
        self.assertEqual((code, doc["cleared"]), (200, 7))
        self.assertIsNone(self.bridge.auto.current())

    # -- Auto through the protocol

    def test_assigning_to_the_auto_printer_makes_a_note(self):
        # Spoolman is not there (port 9): the spool check answers 502, so the note is made directly
        # through the adapter, as the route does after a successful check.
        auto = self.bridge.printers[2]
        auto.adapter.assign(22, 0, 0)
        code, doc, _raw = self.call("GET", "/ui/api/state")
        self.assertEqual(doc["auto"]["spool_id"], 22)
        code, doc, _raw = self.call("GET", "/api/v1/ams-source/printers/2/status", auth=None, key="SCALEKEY")
        self.assertEqual(code, 200)
        self.assertFalse(doc["ams"][0]["tray"][0]["exists"])
        self.assertEqual(doc["name"], "Auto")

    def test_auto_is_off_by_default(self):
        self.srv.shutdown()
        self.srv.server_close()
        cfg = dict(CFG, auto={"enabled": False})
        self.start(cfg)
        _c, doc, _r = self.call("GET", "/ui/api/state")
        self.assertIsNone(doc["auto"])
        self.assertEqual([p["name"] for p in doc["printers"]], ["U1"])
        self.assertIsNone(self.watcher)

    # -- tests of addresses

    def test_the_address_test_reports_a_dead_address(self):
        code, doc, _raw = self.call("POST", "/ui/api/test", {"kind": "spoolman", "url": "http://127.0.0.1:9"})
        self.assertEqual(code, 200)
        self.assertFalse(doc["ok"])
        code, doc, _raw = self.call("POST", "/ui/api/test", {"kind": "u1paxx", "url": "http://127.0.0.1:9"})
        self.assertFalse(doc["ok"])
        code, doc, _raw = self.call("POST", "/ui/api/test", {"kind": "nope"})
        self.assertFalse(doc["ok"])


class BambuLoginTest(unittest.TestCase):
    """The test button of a Bambu card logs in to the broker with the access code, without TLS here."""

    def setUp(self):
        self.broker = FakeBroker("SERIAL", {}, password="good-code")
        self.dir = tempfile.mkdtemp()
        real_login, real_connect = mqtt.check_login, ui.socket.create_connection
        self.client_ids = []

        def login(host, port, user, password, client_id, **kw):
            self.client_ids.append(client_id)
            return real_login(host, self.broker.port, user, password, client_id, tls=False)

        patches = (mock.patch.object(ui.mqtt, "check_login", side_effect=login),
                   mock.patch.object(ui.socket, "create_connection",
                                     side_effect=lambda addr, timeout=None: real_connect(("127.0.0.1", self.broker.port), timeout=timeout)))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.broker.close)

    def run_test(self, **doc):
        return ui.run_test(dict({"kind": "bambu", "host": "10.0.0.1"}, **doc), self.dir)

    def test_a_typed_code_is_checked(self):
        self.assertEqual(self.run_test(access_code="good-code"),
                         {"ok": True, "message": "The printer answers and accepts the access code."})
        bad = self.run_test(access_code="wrong-code")
        self.assertFalse(bad["ok"])
        self.assertIn("refuses the access code", bad["message"])
        self.assertNotIn("wrong-code", json.dumps(bad))

    def test_the_stored_code_is_used_when_none_is_typed(self):
        path = os.path.join(self.dir, "x1c.code")
        with open(path, "w") as f:
            f.write("good-code\n")
        self.assertTrue(self.run_test(access_code_file="x1c.code")["ok"])
        self.assertTrue(self.run_test(access_code="", access_code_file="x1c.code")["ok"])
        self.assertFalse(self.run_test(access_code="wrong-code", access_code_file="x1c.code")["ok"])   # the typed one wins

    def test_no_code_means_only_the_port_is_checked(self):
        out = self.run_test(access_code_file="missing.code")
        self.assertTrue(out["ok"])
        self.assertIn("no access code to test", out["message"])
        self.assertEqual(self.client_ids, [])

    def test_a_file_outside_the_config_folder_is_not_read(self):
        out = self.run_test(access_code_file="../../../../etc/passwd")
        self.assertIn("no access code to test", out["message"])

    def test_the_test_has_a_client_id_of_its_own(self):
        self.run_test(access_code="good-code")
        self.assertTrue(self.client_ids[0].startswith("ams-bridge-test-"))

    def test_check_login_codes(self):
        self.assertEqual(mqtt.check_login("127.0.0.1", self.broker.port, "bblp", "good-code", "t1", tls=False), 0)
        self.assertEqual(mqtt.check_login("127.0.0.1", self.broker.port, "bblp", "nope", "t2", tls=False), 5)
        self.assertEqual(self.broker.refused, 1)


if __name__ == "__main__":
    unittest.main()
