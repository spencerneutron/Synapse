import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import doctor


class DoctorAgentModelsTests(unittest.TestCase):
    def rows(self, env, settings_env=None):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "home").mkdir()
            if settings_env is not None:
                (t / "home" / "settings.json").write_text(json.dumps({"env": settings_env}), encoding="utf-8")
            rep = doctor.Report()
            clean = {k: v for k, v in os.environ.items()
                     if k not in ("CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE",
                                  "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH")}
            clean.update(env)
            with mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                    mock.patch.object(doctor, "MANAGED_SETTINGS", {}), \
                    mock.patch.dict(os.environ, clean, clear=True):
                doctor.check_subagent_models(rep, t)
            return [i for i in rep.items if i["check"] == "agent-models"]

    def test_depth_one_is_info(self):
        found = self.rows({"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"})
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("synapse:scout", found[0]["detail"])

    def test_depth_one_in_environment_and_file_is_one_row(self):
        # Claude Code exports a settings file's env block into the process environment, so the
        # same setting arrives twice; the row names both sources once.
        depth = {"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"}
        found = self.rows(depth, settings_env=depth)
        self.assertEqual(len(found), 1, found)
        self.assertIn("environment", found[0]["detail"])
        self.assertIn("settings.json", found[0]["detail"])

    def test_depth_one_in_file_and_two_in_environment_names_both(self):
        found = self.rows({"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "2"},
                          settings_env={"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"})
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        for text in ("environment", "settings.json", "(2)", "(1)", "if 1 is the value in effect"):
            self.assertIn(text, found[0]["detail"])
        both = {"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"}
        found = self.rows(both, settings_env=both)
        self.assertEqual(len(found), 1, found)
        self.assertNotIn("if 1 is the value in effect", found[0]["detail"])

    def test_depth_one_beside_a_model_setting_is_two_rows(self):
        found = self.rows({"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1", "CLAUDE_CODE_SUBAGENT_MODEL": "sonnet"})
        self.assertEqual(sorted(i["level"] for i in found), ["info", "info"], found)

    def test_other_depths_unset_or_junk_are_silent(self):
        for value in ("0", "-1", "2", "x"):
            with self.subTest(value=value):
                self.assertEqual(self.rows({"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": value}), [])
        both_above_one = self.rows({"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "2"},
                                   settings_env={"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "3"})
        self.assertEqual(both_above_one, [])
        for env in ({},):
            with self.subTest(env=env):
                self.assertEqual(self.rows(env), [])


if __name__ == "__main__":
    unittest.main()
