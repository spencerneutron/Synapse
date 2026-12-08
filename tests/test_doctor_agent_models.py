import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import doctor


class DoctorAgentModelsTests(unittest.TestCase):
    def run_check(self, env, settings_env):
        """Run the check with `env` in os.environ and `settings_env` in the user settings file."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "home").mkdir()
            (t / "proj").mkdir()
            (t / "home" / "settings.json").write_text(json.dumps({"env": settings_env}))
            rep = doctor.Report()
            clean = {k: v for k, v in os.environ.items()
                     if not k.startswith("CLAUDE_CODE_SUBAGENT_MODEL")
                     and k != "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"}   # it adds its own row (2.10.0)
            with mock.patch.dict(os.environ, clean, clear=True), mock.patch.dict(os.environ, env), \
                    mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                    mock.patch.object(doctor, "MANAGED_SETTINGS", {}):
                doctor.check_subagent_models(rep, t / "proj")
            return [i for i in rep.items if i["check"] == "agent-models"]

    def test_same_setting_in_environment_and_file_is_one_row(self):
        found = self.run_check({"CLAUDE_CODE_SUBAGENT_MODEL": "sonnet"},
                               {"CLAUDE_CODE_SUBAGENT_MODEL": "sonnet"})
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("environment", found[0]["detail"])
        self.assertIn("settings.json", found[0]["detail"])

    def test_forced_in_environment_and_file_is_one_warn_row(self):
        env = {"CLAUDE_CODE_SUBAGENT_MODEL": "sonnet", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}
        found = self.run_check(env, env)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "warn")
        self.assertIn("environment", found[0]["detail"])
        self.assertIn("settings.json", found[0]["detail"])

    def test_forced_haiku_in_user_settings_and_opus_in_project_lists_both(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "home").mkdir()
            (t / "proj" / ".claude").mkdir(parents=True)
            (t / "home" / "settings.json").write_text(json.dumps({"env": {
                "CLAUDE_CODE_SUBAGENT_MODEL": "haiku", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}}))
            (t / "proj" / ".claude" / "settings.json").write_text(json.dumps({"env": {
                "CLAUDE_CODE_SUBAGENT_MODEL": "opus"}}))
            rep = doctor.Report()
            clean = {k: v for k, v in os.environ.items()
                     if not k.startswith("CLAUDE_CODE_SUBAGENT_MODEL")
                     and k != "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"}
            with mock.patch.dict(os.environ, clean, clear=True), \
                    mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                    mock.patch.object(doctor, "MANAGED_SETTINGS", {}):
                doctor.check_subagent_models(rep, t / "proj")
            found = [i for i in rep.items if i["check"] == "agent-models"]
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "warn")
        self.assertIn("haiku", found[0]["detail"])
        self.assertIn("opus", found[0]["detail"])
        self.assertIn("settings.json", found[0]["detail"])

    def test_nothing_set_no_rows(self):
        self.assertEqual(self.run_check({}, {}), [])


if __name__ == "__main__":
    unittest.main()
