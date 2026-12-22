from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ams_bridge import config  # noqa: E402
from ams_bridge.__main__ import main  # noqa: E402


class SetPasswordTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        config.save(self.path, {"spoolman": "http://x:1", "printers": []})

    def tearDown(self):
        self.dir.cleanup()

    def run_with(self, *answers):
        with mock.patch("getpass.getpass", side_effect=list(answers)):
            return main(["--config", self.path, "--set-ui-password"])

    def test_stores_a_hash_and_keeps_the_rest(self):
        self.assertEqual(self.run_with("a long password", "a long password"), 0)
        cfg = config.load(self.path)
        self.assertTrue(cfg["ui_password"].startswith("pbkdf2$"))
        self.assertTrue(config.check_password(cfg["ui_password"], "a long password"))
        self.assertNotIn("a long password", open(self.path).read())
        self.assertEqual(cfg["spoolman"], "http://x:1")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_refuses_a_short_or_mismatching_password(self):
        self.assertEqual(self.run_with("short"), 2)
        self.assertEqual(self.run_with("a long password", "another one"), 2)
        self.assertNotIn("ui_password", config.load(self.path))


if __name__ == "__main__":
    unittest.main()
