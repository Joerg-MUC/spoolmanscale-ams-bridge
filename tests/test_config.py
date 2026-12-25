from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge import config  # noqa: E402

BASE = {
    "listen": {"host": "0.0.0.0", "port": 8001},
    "api_key": "SCALEKEY", "ui_password": "pw", "spoolman": "http://spoolman.test:7912",
    "printers": [
        {"id": 1, "name": "U1", "type": "u1paxx", "url": "http://u1.test:7125", "moonraker_key": "MOONKEY", "auto": True},
        {"id": 2, "name": "X1C", "type": "bambu", "host": "x1c.test", "serial": "SER1",
         "access_code_file": "x1c.code", "assignments_file": "x1c.json", "set_location": True},
    ],
    "auto": {"enabled": True, "id": 3, "name": "Auto", "window_s": 120, "settle_s": 8},
}


def payload_of(cfg):
    """What the web interface sends back for a config: no secrets unless changed."""
    view = config.public_view(cfg)
    view.pop("api_key_set"), view.pop("ui_password_set")
    view["api_key"] = None
    view["ui_password"] = None
    for p in view["printers"]:
        p.pop("moonraker_key_set", None), p.pop("access_code_set", None)
        if p["type"] == "u1paxx":
            p["moonraker_key"] = None
    return view


class PasswordTest(unittest.TestCase):
    def test_hash_and_plain(self):
        stored = config.hash_password("secret")
        self.assertTrue(stored.startswith("pbkdf2$"))
        self.assertTrue(config.check_password(stored, "secret"))
        self.assertFalse(config.check_password(stored, "other"))
        self.assertTrue(config.check_password("plain", "plain"))
        self.assertFalse(config.check_password("plain", "other"))
        self.assertFalse(config.check_password("", ""))
        self.assertFalse(config.check_password("pbkdf2$x$y$z", "x"))


class PublicViewTest(unittest.TestCase):
    def test_no_secret_leaves(self):
        text = json.dumps(config.public_view(BASE))
        for secret in ("SCALEKEY", "MOONKEY", "pw\""):
            self.assertNotIn(secret, text)
        view = config.public_view(BASE)
        self.assertTrue(view["api_key_set"])
        self.assertTrue(view["ui_password_set"])
        self.assertTrue(view["printers"][0]["moonraker_key_set"])

    def test_an_access_code_file_that_exists_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(config.public_view(BASE, d)["printers"][1]["access_code_set"])
            open(os.path.join(d, "x1c.code"), "w").write("12345678\n")
            self.assertTrue(config.public_view(BASE, d)["printers"][1]["access_code_set"])


class ApplyPayloadTest(unittest.TestCase):
    def test_unchanged_payload_keeps_every_secret(self):
        new, codes = config.apply_payload(BASE, payload_of(BASE))
        self.assertEqual(new["api_key"], "SCALEKEY")
        self.assertEqual(new["ui_password"], "pw")
        self.assertEqual(new["printers"][0]["moonraker_key"], "MOONKEY")
        self.assertEqual(codes, {})
        self.assertEqual(new["printers"], BASE["printers"])
        self.assertEqual(new["auto"], BASE["auto"])

    def test_a_new_key_replaces_and_an_empty_one_removes(self):
        payload = payload_of(BASE)
        payload["api_key"] = "NEW"
        self.assertEqual(config.apply_payload(BASE, payload)[0]["api_key"], "NEW")
        payload["api_key"] = ""
        self.assertEqual(config.apply_payload(BASE, payload)[0]["api_key"], "")

    def test_the_default_location_comes_through_and_empty_removes_it(self):
        payload = payload_of(BASE)
        self.assertEqual(payload["default_location"], "")
        self.assertNotIn("default_location", config.apply_payload(BASE, payload)[0])
        payload["default_location"] = " Lager "
        self.assertEqual(config.apply_payload(BASE, payload)[0]["default_location"], "Lager")

    def test_a_new_password_is_stored_as_a_hash(self):
        payload = payload_of(BASE)
        payload["ui_password"] = "brand new"
        stored = config.apply_payload(BASE, payload)[0]["ui_password"]
        self.assertNotIn("brand new", stored)
        self.assertTrue(config.check_password(stored, "brand new"))

    def test_an_access_code_is_collected_not_stored_in_the_config(self):
        payload = payload_of(BASE)
        payload["printers"][1]["access_code"] = " 87654321 "
        new, codes = config.apply_payload(BASE, payload)
        self.assertEqual(codes, {2: "87654321"})
        self.assertNotIn("87654321", json.dumps(new))

    def test_klipper_slots_and_ams_type_come_through(self):
        payload = payload_of(BASE)
        payload["printers"].append({"id": 7, "name": "Voron", "type": "klipper", "url": "http://v:7125",
                                    "slots": "6", "assignments_file": "v.json", "moonraker_key": None})
        payload["printers"][1]["ams_module"] = "ams_lite"
        new, _codes = config.apply_payload(BASE, payload)
        self.assertEqual(new["printers"][2]["slots"], 6)
        self.assertEqual(new["printers"][1]["ams_module"], "ams_lite")
        self.assertNotIn("moonraker_key", new["printers"][2])
        payload["printers"][2]["slots"] = "many"
        with self.assertRaises(ValueError):
            config.apply_payload(BASE, payload)

    def test_wrong_kinds_are_refused(self):
        payload = payload_of(BASE)
        payload["listen"]["port"] = "abc"
        with self.assertRaises(ValueError):
            config.apply_payload(BASE, payload)

    def test_unknown_keys_of_a_printer_are_dropped(self):
        payload = payload_of(BASE)
        payload["printers"][0]["evil"] = "x"
        self.assertNotIn("evil", config.apply_payload(BASE, payload)[0]["printers"][0])


class ValidateTest(unittest.TestCase):
    def check(self, cfg, **kw):
        return config.validate(cfg, ".", **kw)

    def test_the_example_is_fine(self):
        errors, _warnings = self.check(BASE)
        self.assertEqual(errors, [])

    def test_errors(self):
        cases = {
            "port": lambda c: c["listen"].update(port=70000),
            "spoolman": lambda c: c.update(spoolman="spoolman"),
            "duplicate id": lambda c: c["printers"][1].update(id=1),
            "id 0": lambda c: c["printers"][1].update(id=0),
            "type": lambda c: c["printers"][1].update(type="x"),
            "u1 url": lambda c: c["printers"][0].update(url="u1"),
            "bambu host": lambda c: c["printers"][1].update(host=""),
            "no name": lambda c: c["printers"][0].update(name=""),
            "auto id taken": lambda c: c["auto"].update(id=1),
            "auto window": lambda c: c["auto"].update(window_s=5),
            "auto settle": lambda c: c["auto"].update(settle_s=99),
            "no printers": lambda c: c.update(printers=[]),
            "path outside": lambda c: c["printers"][1].update(access_code_file="../x.code"),
        }
        for name, change in cases.items():
            cfg = copy.deepcopy(BASE)
            change(cfg)
            errors, _w = self.check(cfg)
            self.assertTrue(errors, name)

    def test_klipper_printers(self):
        def cfg_with(**spec):
            cfg = copy.deepcopy(BASE)
            cfg["printers"].append(dict({"id": 7, "name": "Voron", "type": "klipper", "url": "http://v:7125",
                                         "slots": 4, "assignments_file": "v.json"}, **spec))
            return cfg
        self.assertEqual(self.check(cfg_with())[0], [])
        self.assertEqual(self.check(cfg_with(slots=1, assignments_file=""))[0], [])
        self.assertEqual(self.check(cfg_with(slots=0, assignments_file=""))[0], [])     # 0: from the printer (AFC)
        for bad in (dict(slots=-1), dict(slots=17), dict(slots="4"), dict(assignments_file=""), dict(url="v"),
                    dict(assignments_file="../v.json")):
            self.assertTrue(self.check(cfg_with(**bad))[0], bad)
        self.assertIn("at best", " ".join(self.check(cfg_with(slots=12))[1]))
        self.assertIn("does not take part in Auto", " ".join(self.check(cfg_with(auto=True))[1]))

    def test_u1_stock_printers(self):
        def cfg_with(**spec):
            cfg = copy.deepcopy(BASE)
            cfg["printers"].append(dict({"id": 7, "name": "U1 stock", "type": "u1stock", "url": "http://u:7125",
                                         "assignments_file": "u1.json"}, **spec))
            return cfg
        self.assertEqual(self.check(cfg_with())[0], [])
        self.assertEqual(self.check(cfg_with(auto=True))[0], [])                 # it takes part in Auto
        for bad in (dict(assignments_file=""), dict(url="u"), dict(assignments_file="../u.json")):
            self.assertTrue(self.check(cfg_with(**bad))[0], bad)

    def test_a_printer_keeps_the_settings_of_its_other_types(self):
        old = copy.deepcopy(BASE)
        old["printers"] = [{"id": 7, "name": "U1", "type": "u1stock", "url": "http://u:7125", "moonraker_key": "SECRET",
                            "assignments_file": "u1.json", "set_location": True}]

        def as_type(cfg, kind, **fields):
            payload = config.public_view(cfg)
            payload["printers"][0].update(type=kind, **fields)
            return config.apply_payload(cfg, payload)[0]

        # stock -> PAXX: what the stock type had is kept, the key stays
        paxx = as_type(old, "u1paxx", url="http://u:7125", set_location=False, set_slot=False)     # the switches belong to the type
        self.assertEqual(paxx["printers"][0]["type"], "u1paxx")
        self.assertEqual(paxx["printers"][0]["moonraker_key"], "SECRET")
        self.assertEqual(paxx["printers"][0]["saved"], {"u1stock": {"url": "http://u:7125", "assignments_file": "u1.json", "set_location": True}})
        self.assertNotIn("assignments_file", paxx["printers"][0])
        self.assertNotIn("set_location", paxx["printers"][0])
        # the interface shows it, without a secret
        shown = config.public_view(paxx)["printers"][0]
        self.assertEqual(shown["saved"]["u1stock"]["assignments_file"], "u1.json")
        self.assertTrue(shown["moonraker_key_set"])
        self.assertNotIn("SECRET", json.dumps(shown))
        # PAXX -> stock: the entry comes back as it was, the PAXX settings are kept in turn
        stock = as_type(paxx, "u1stock", assignments_file="u1.json", set_location=True, set_slot=True)
        self.assertTrue(stock["printers"][0]["set_location"])
        self.assertEqual(stock["printers"][0]["assignments_file"], "u1.json")
        self.assertEqual(stock["printers"][0]["saved"], {"u1paxx": {"url": "http://u:7125"}})
        self.assertEqual(stock["printers"][0]["moonraker_key"], "SECRET")
        # a type that does not use the Moonraker key keeps it as well
        bambu = as_type(paxx, "bambu", host="10.0.0.5", serial="S", access_code_file="x.code", assignments_file="b.json")
        self.assertEqual(bambu["printers"][0]["moonraker_key"], "SECRET")
        self.assertEqual(set(bambu["printers"][0]["saved"]), {"u1paxx", "u1stock"})
        self.assertEqual(config.validate(bambu, strict_paths=False)[0], [])

    def test_a_changed_type_without_a_saved_part_still_keeps_the_old_values(self):
        old = copy.deepcopy(BASE)
        old["printers"] = [{"id": 7, "name": "U1", "type": "u1stock", "url": "http://u:7125", "assignments_file": "u1.json"}]
        payload = {"printers": [{"id": 7, "name": "U1", "type": "u1paxx", "url": "http://u:7125"}]}   # a client that knows nothing of `saved`
        new = config.apply_payload(old, payload)[0]
        self.assertEqual(new["printers"][0]["saved"]["u1stock"]["assignments_file"], "u1.json")

    def test_the_old_type_name_u1_is_read_as_u1paxx(self):
        raw = {"listen": {"port": 8001}, "spoolman": "http://s:7912",
               "printers": [{"id": 1, "name": "U1", "type": "u1", "url": "http://u:7125",
                             "saved": {"u1": {"url": "http://u:7125"}, "bambu": {"host": "h"}}},
                            {"id": 2, "name": "B", "type": "bambu", "host": "h", "serial": "S", "access_code_file": "c",
                             "saved": {"u1": {"url": "http://old:7125"}}}]}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            cfg = config.load(path)
        self.assertEqual(cfg["printers"][0]["type"], "u1paxx")
        self.assertEqual(set(cfg["printers"][0]["saved"]), {"u1paxx", "bambu"})
        self.assertEqual(set(cfg["printers"][1]["saved"]), {"u1paxx"})
        self.assertEqual(config.canonical_type("u1"), "u1paxx")
        self.assertEqual(config.canonical_type("u1stock"), "u1stock")
        self.assertEqual(config.validate(cfg, strict_paths=False)[0], [])

    def test_a_client_that_still_sends_u1_gets_it_stored_as_u1paxx(self):
        old = copy.deepcopy(BASE)
        payload = {"printers": [{"id": 7, "name": "U1", "type": "u1", "url": "http://u:7125"}]}
        new = config.apply_payload(old, payload)[0]
        self.assertEqual(new["printers"][0]["type"], "u1paxx")

    def test_saved_settings_are_cleaned(self):
        old = copy.deepcopy(BASE)
        payload = {"printers": [{"id": 7, "name": "U1", "type": "u1paxx", "url": "http://u:7125",
                                 "saved": {"u1paxx": {"url": "x"}, "nope": {"url": "x"}, "bambu": {"host": "h", "auto": True, "moonraker_key": "k", "evil": 1, "serial": ["a"]},
                                           "klipper": "text"}}]}
        new = config.apply_payload(old, payload)[0]
        self.assertEqual(new["printers"][0]["saved"], {"bambu": {"host": "h", "auto": True}})

    def test_the_ams_type_of_a_bambu_printer(self):
        for good in ("", "ams", "n3f", "ams_lite"):
            cfg = copy.deepcopy(BASE)
            cfg["printers"][1]["ams_module"] = good
            self.assertEqual(self.check(cfg)[0], [], good)
        cfg = copy.deepcopy(BASE)
        cfg["printers"][1]["ams_module"] = "n3s"
        self.assertTrue(self.check(cfg)[0])

    def test_a_path_outside_is_tolerated_at_start(self):
        cfg = copy.deepcopy(BASE)
        cfg["printers"][1]["access_code_file"] = "/etc/x1c.code"
        self.assertEqual(self.check(cfg, strict_paths=False)[0], [])

    def test_warnings(self):
        cfg = copy.deepcopy(BASE)
        cfg["printers"][0]["auto"] = False
        cfg["ui_password"] = ""
        cfg["spoolman"] = ""
        _e, warnings = self.check(cfg)
        text = " ".join(warnings)
        self.assertIn("no printer takes part", text)
        self.assertIn("password", text)
        self.assertIn("Spoolman", text)

    def test_many_klipper_slots_warn_about_the_old_scale_firmware(self):
        cfg = copy.deepcopy(BASE)
        cfg["printers"].append({"id": 7, "name": "Rack", "type": "klipper", "url": "http://x:1",
                                "slots": 9, "assignments_file": "rack.assignments.json"})
        text = " ".join(self.check(cfg)[1])
        self.assertIn("v0.9.0 and older", text)
        cfg["printers"][-1]["slots"] = 8
        self.assertNotIn("v0.9.0 and older", " ".join(self.check(cfg)[1]))

    def test_a_default_location_without_set_location_is_pointless(self):
        cfg = copy.deepcopy(BASE)
        cfg["default_location"] = "Lager"
        self.assertNotIn("nothing is reset", " ".join(self.check(cfg)[1]))
        cfg["printers"][1]["set_location"] = False
        self.assertIn("nothing is reset", " ".join(self.check(cfg)[1]))

    def test_too_many_printers_for_the_scale(self):
        cfg = copy.deepcopy(BASE)
        cfg["printers"] = [{"id": i, "name": "P%d" % i, "type": "u1paxx", "url": "http://x:1"} for i in range(1, 9)]
        cfg["auto"]["id"] = 9
        _e, warnings = self.check(cfg)
        self.assertIn("at most 8", " ".join(warnings))


class FilesTest(unittest.TestCase):
    def test_save_keeps_a_backup_and_mode_600(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            config.save(path, {"a": 1})
            config.save(path, {"a": 2})
            self.assertEqual(config.load(path), {"a": 2})
            self.assertEqual(config.load(path + ".bak"), {"a": 1})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_access_codes_go_into_their_file_with_mode_600(self):
        with tempfile.TemporaryDirectory() as d:
            config.write_access_codes(BASE, {2: "12345678"}, d)
            path = os.path.join(d, "x1c.code")
            self.assertEqual(open(path).read().strip(), "12345678")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_access_codes_never_leave_the_folder(self):
        cfg = copy.deepcopy(BASE)
        cfg["printers"][1]["access_code_file"] = "../escape.code"
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                config.write_access_codes(cfg, {2: "12345678"}, d)


if __name__ == "__main__":
    unittest.main()
