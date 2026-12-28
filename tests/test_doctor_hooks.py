import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import doctor

HOOK = {"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
PRE_HOOK = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}


class DoctorPostToolUseTests(unittest.TestCase):
    check_id = "posttooluse-hooks"

    def run_check(self, project=None, plugin_hooks=None):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / ".claude").mkdir()
            (t / "home").mkdir()
            if project is not None:
                (t / ".claude" / "settings.json").write_text(json.dumps(project))
            if plugin_hooks is not None:
                plug = t / "plug"
                (plug / "hooks").mkdir(parents=True)
                (plug / "hooks" / "hooks.json").write_text(json.dumps({"hooks": plugin_hooks}))
                (t / "home" / "settings.json").write_text(json.dumps({"enabledPlugins": {"other@m": True}}))
                (t / "home" / "plugins").mkdir()
                (t / "home" / "plugins" / "installed_plugins.json").write_text(json.dumps(
                    {"plugins": {"other@m": [{"installPath": str(plug)}]}}))
            rep = doctor.Report()
            with mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                    mock.patch.object(doctor, "MANAGED_SETTINGS", {}):
                doctor.check_settings(rep, t)
            return [i for i in rep.items if i["check"] == self.check_id]

    def test_settings_layer_hook_is_info(self):
        found = self.run_check(project=HOOK)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("echo hi", found[0]["detail"])

    def test_plugin_hook_is_info(self):
        found = self.run_check(plugin_hooks=HOOK["hooks"])
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("other@m", found[0]["detail"])

    def test_no_hooks_no_rows(self):
        self.assertEqual(self.run_check(project={}), [])


class DoctorPreToolUseTests(DoctorPostToolUseTests):
    check_id = "pretooluse-hooks"

    def test_settings_layer_hook_is_info(self):
        found = self.run_check(project=PRE_HOOK)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("echo hi", found[0]["detail"])

    def test_plugin_hook_is_info(self):
        found = self.run_check(plugin_hooks=PRE_HOOK["hooks"])
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("other@m", found[0]["detail"])


END_HOOK = {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}


class DoctorSessionEndTests(DoctorPostToolUseTests):
    check_id = "sessionend-hooks"

    def test_settings_layer_hook_is_info(self):
        found = self.run_check(project=END_HOOK)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS", found[0]["fix"])

    def test_plugin_hook_is_info(self):
        found = self.run_check(plugin_hooks=END_HOOK["hooks"])
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["level"], "info")
        self.assertIn("other@m", found[0]["detail"])


class DoctorTitleHookTests(unittest.TestCase):
    def run_check(self, command, script=None, plugin=False, event="UserPromptSubmit"):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / ".claude").mkdir()
            (t / "home" / "plugins").mkdir(parents=True)
            plug = t / "plug"
            (plug / "hooks").mkdir(parents=True)
            if script is not None:
                (plug / "name.py").write_text(script)
            hooks = {event: [{"hooks": [{"type": "command", "command": command.replace("@", plug.as_posix())}]}]}
            if plugin:
                (plug / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}))
                (t / "home" / "settings.json").write_text(json.dumps({"enabledPlugins": {"other@m": True}}))
                (t / "home" / "plugins" / "installed_plugins.json").write_text(json.dumps(
                    {"plugins": {"other@m": [{"installPath": str(plug)}]}}))
            else:
                (t / ".claude" / "settings.json").write_text(json.dumps({"hooks": hooks}))
            rep = doctor.Report()
            with mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                    mock.patch.object(doctor, "MANAGED_SETTINGS", {}):
                doctor.check_settings(rep, t)
            return [i for i in rep.items if i["check"] == "session-title"]

    def test_warns(self):
        script = 'print({"sessionTitle": 1})'
        for args in (("echo sessionTitle",), ('python3 "@/name.py"', script), ("python3 @/name.py", script),
                     ('python3 "${CLAUDE_PLUGIN_ROOT}/name.py"', script, True), ("echo sessionTitle", None, True)):
            with self.subTest(args=args):
                found = self.run_check(*args)
                self.assertEqual([f["level"] for f in found], ["warn"], found)

    def test_touching_pieces_are_one_word(self):
        script = 'print({"sessionTitle": 1})'
        for command in ('python3 "$CLAUDE_PLUGIN_ROOT"/name.py', 'python3 "${CLAUDE_PLUGIN_ROOT}"/name.py',
                        "python3 '@'/name.py"):
            with self.subTest(command=command):
                self.assertEqual(len(self.run_check(command, script, True)), 1)

    def test_a_malformed_entry_does_not_silence_the_rest(self):
        hooks = ["x", {"hooks": ["y", {"type": "command", "command": "echo sessionTitle"}]}, {"hooks": 5}]
        rep = doctor.Report()
        doctor.check_title_hooks(rep, Path("."), [("here", {"UserPromptSubmit": hooks}, "")])
        self.assertEqual([i["check"] for i in rep.items], ["session-title"])

    def test_the_row_names_the_script_or_program_only(self):
        script = 'print({"sessionTitle": 1})'
        for args, name in ((("TOKEN=hunter2 python3 @/name.py --key hunter2", script), "name.py"),
                           (('TOKEN="hunter2 x" /usr/bin/jq -n sessionTitle --arg k hunter2',), "jq"),
                           (("$env:TOKEN='hunter2'; echo '{sessionTitle}'",), "echo")):
            with self.subTest(name=name):
                detail = self.run_check(*args)[0]["detail"]
                self.assertNotIn("hunter2", detail)
                self.assertTrue(detail.endswith(name), detail)
                self.assertIn("settings.json", detail)

    def test_silent(self):
        for args in (("echo hi",), ('python3 "@/name.py"', "print(1)"), ("python3 @/missing.py",),
                     ("echo sessionTitle", None, False, "Stop")):
            with self.subTest(args=args):
                self.assertEqual(self.run_check(*args), [])


if __name__ == "__main__":
    unittest.main()
