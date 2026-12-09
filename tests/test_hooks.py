"""The compaction hooks: adding and removing them from Claude's settings.json and Copilot's hooks folder. Run: python3 -m unittest discover -s tests"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts lib/ on the path)
from helpers import slurp, TetherTestCase
from tetherlib import core, hooks, settings


class Hooks(TetherTestCase):
    def setUp(self):
        super().setUp()
        self.claude, self.copilot = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "copilot-home")
        self.addCleanup(shutil.rmtree, self.claude, True)
        self.addCleanup(shutil.rmtree, os.path.dirname(self.copilot), True)
        env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.claude, "COPILOT_HOME": self.copilot})
        env.start()
        self.addCleanup(env.stop)
        self.settings = os.path.join(self.claude, "settings.json")

    def write_settings(self, data):
        with open(self.settings, "w") as f:
            json.dump(data, f)

    def read_settings(self):
        with open(self.settings) as f:
            return json.load(f)

    def test_install_adds_one_pre_compact_entry_and_keeps_everything_else(self):
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
        self.write_settings({"cleanupPeriodDays": 365, "hooks": {"PreToolUse": [other], "PreCompact": [{"hooks": [{"type": "command", "command": "mine.sh"}]}]}})
        self.assertIn("added", " ".join(hooks.install()))
        data = self.read_settings()
        self.assertEqual(data["cleanupPeriodDays"], 365)
        self.assertEqual(data["hooks"]["PreToolUse"], [other])
        self.assertEqual(len(data["hooks"]["PreCompact"]), 2)
        ours = data["hooks"]["PreCompact"][1]
        self.assertEqual(ours["matcher"], "manual|auto")
        self.assertIn("backup --hook --agent claude", ours["hooks"][0]["command"])
        self.assertEqual(hooks.status(), {"claude": True, "copilot": False})
        self.assertTrue(os.path.exists(self.settings + ".tether-bak"), "the previous settings are kept")

    def test_install_is_idempotent(self):
        hooks.install()
        before = slurp(self.settings)
        self.assertIn("already", " ".join(hooks.install()))
        self.assertEqual(slurp(self.settings), before)

    def test_install_creates_settings_when_there_are_none(self):
        hooks.install()
        self.assertEqual(list(self.read_settings()["hooks"]), ["PreCompact"])

    def test_remove_takes_out_only_tethers_entry_and_tidies_what_it_leaves_empty(self):
        mine = {"hooks": [{"type": "command", "command": "mine.sh"}]}
        self.write_settings({"hooks": {"PreCompact": [mine]}, "theme": "dark"})
        hooks.install()
        hooks.remove()
        self.assertEqual(self.read_settings(), {"hooks": {"PreCompact": [mine]}, "theme": "dark"})
        hooks.remove()   # nothing to do the second time
        os.remove(self.settings)
        hooks.install()
        hooks.remove()
        self.assertEqual(self.read_settings(), {}, "an empty hooks section is not left behind")

    def test_an_unreadable_settings_file_is_left_alone(self):
        with open(self.settings, "w") as f:
            f.write("{not json")
        with self.assertRaises(core.TetherError):
            hooks.install()
        self.assertEqual(slurp(self.settings), "{not json")
        self.assertEqual(hooks.status()["claude"], False)
        for odd in ({"hooks": []}, {"hooks": {"PreCompact": "x"}}):
            self.write_settings(odd)
            with self.assertRaises(core.TetherError):
                hooks.install()
            self.assertEqual(self.read_settings(), odd)

    def test_copilot_gets_a_file_of_its_own_only_when_copilot_is_there(self):
        hooks.install()
        self.assertFalse(os.path.exists(self.copilot))
        os.makedirs(self.copilot)
        hooks.install()
        with open(hooks.copilot_hook_file()) as f:
            data = json.load(f)
        entry = data["hooks"]["preCompact"][0]
        self.assertEqual((data["version"], entry["type"]), (1, "command"))
        self.assertIn("backup --hook --agent copilot", entry["bash"])
        self.assertEqual(hooks.status(), {"claude": True, "copilot": True})
        hooks.remove()
        self.assertFalse(os.path.exists(hooks.copilot_hook_file()))
        self.assertEqual(hooks.status(), {"claude": False, "copilot": False})

    def test_with_neither_agent_there_is_nothing_to_install(self):
        shutil.rmtree(self.claude)
        with self.assertRaises(core.TetherError):
            hooks.install()

    def test_the_settings_row_is_the_switch(self):
        row = lambda: next(r for r in settings.config_rows() if r["key"] == "compact_hook")
        self.assertEqual((row()["value"], row()["source"], row()["editable"]), (False, "default", True))
        self.assertIn("added", settings.config_set("compact_hook", "on"))
        self.assertTrue(row()["value"])
        self.assertIn("removed", settings.config_set("compact_hook", "off"))
        self.assertFalse(row()["value"])
        settings.config_set("compact_hook", "on")
        settings.config_set("compact_hook", "default")
        self.assertFalse(row()["value"], "'default' means off")
        with self.assertRaises(core.TetherError):
            settings.config_set("compact_hook", "maybe")
        self.assertNotIn("compact_hook", core.load_config(), "it is not a value in config.json")

    def test_the_command_is_quoted_so_a_path_with_a_space_still_runs(self):
        with mock.patch.object(hooks.os.path, "expanduser", return_value="/Users/a b/.local/bin/tether"), mock.patch.object(hooks.os.path, "exists", return_value=True):
            self.assertEqual(hooks.tether_command(), "'/Users/a b/.local/bin/tether'")


if __name__ == "__main__":
    unittest.main()
