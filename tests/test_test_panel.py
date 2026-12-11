# -*- coding: utf-8 -*-
"""
Tests scripts/test_panel.py's panel_config.json loading without hardware:
the panel test must build the panel with the box's own settings (tuned
hopper angles, hopper_release), the same keys scripts/behave forwards, or
it tests the hopper at the built-in defaults instead of the angles the box
really uses.
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(REPO_ROOT, "scripts", "test_panel.py")

if "pigpio" not in sys.modules:
    try:
        import pigpio  # noqa: F401
    except ImportError:
        sys.modules["pigpio"] = MagicMock()

from pyoperant import utils  # noqa: E402

spec = importlib.util.spec_from_file_location("test_panel_script", SCRIPT_PATH)
test_panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_panel)


class TestLoadPanelKwargs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = os.path.join(self.tmp.name, "panel_config.json")
        p = patch.object(utils, "PANEL_CONFIG_PATH", self.config_path)
        p.start()
        self.addCleanup(p.stop)

    def load(self):
        out = io.StringIO()
        with redirect_stdout(out):
            kwargs = test_panel.load_panel_kwargs()
        return kwargs, out.getvalue()

    def test_no_file_gives_defaults(self):
        kwargs, out = self.load()
        self.assertEqual(kwargs, {})
        self.assertNotIn("WARNING", out)

    def test_forwards_only_panel_config_keys(self):
        with open(self.config_path, "w") as f:
            json.dump({"hopper_up_angle": 33.0, "hopper_down_angle": 12.0,
                       "hopper_release": True, "mic_serial": "7198793",
                       "external_buttons": False, "unrelated": 1}, f)
        kwargs, out = self.load()
        self.assertEqual(kwargs, {"hopper_up_angle": 33.0, "hopper_down_angle": 12.0,
                                  "hopper_release": True, "mic_serial": "7198793",
                                  "external_buttons": False})
        self.assertEqual(set(kwargs), set(utils.PANEL_CONFIG_KEYS))
        self.assertIn("hopper_up_angle=33.0", out)

    def test_invalid_json_warns_and_falls_back(self):
        with open(self.config_path, "w") as f:
            f.write('{"hopper_up_angle": 33.0,')
        kwargs, out = self.load()
        self.assertEqual(kwargs, {})
        self.assertIn("WARNING", out)


if __name__ == "__main__":
    unittest.main()
