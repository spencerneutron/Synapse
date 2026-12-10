import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import doctor

MINE = helpers.ROOT / "scripts" / "synapse"


class CliPathTests(unittest.TestCase):
    def row(self, which, in_session):
        rep = doctor.Report()
        doctor.check_cli_path(rep, which=lambda name: which, in_session=in_session)
        rows = [i for i in rep.items if i["check"] == "cli-path"]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def test_found_here_is_ok(self):
        self.assertEqual(self.row(str(MINE), True)["level"], "ok")

    def test_found_here_through_a_link_is_ok(self):
        with tempfile.TemporaryDirectory() as t:
            link = Path(t) / "synapse"
            try:
                link.symlink_to(MINE)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available")
            self.assertEqual(self.row(str(link), False)["level"], "ok")

    def test_another_copy_warns_and_names_it(self):
        with tempfile.TemporaryDirectory() as t:
            other = Path(t) / "bin" / "synapse"
            other.parent.mkdir()
            other.write_bytes(b"#!/bin/sh\n")
            row = self.row(str(other), True)
        self.assertEqual(row["level"], "warn")
        self.assertIn(doctor.tilde(other), row["detail"])

    def test_missing_in_a_session_warns(self):
        row = self.row(None, True)
        self.assertEqual(row["level"], "warn")
        self.assertIn("new session", row["fix"])
        self.assertIn("by path", row["fix"])

    def test_missing_outside_a_session_is_not_a_warning(self):
        self.assertEqual(self.row(None, False)["level"], "info")

    def test_session_is_read_from_claudecode(self):
        for value, level in (("1", "warn"), (None, "info")):
            env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
            if value:
                env["CLAUDECODE"] = value
            rep = doctor.Report()
            with mock.patch.dict(os.environ, env, clear=True):
                doctor.check_cli_path(rep, which=lambda name: None)
            self.assertEqual(rep.items[0]["level"], level)


class CliPathRealLookupTests(unittest.TestCase):
    """The real PATH lookup, with sys.platform patched to win32 (shutil.which cannot find a bare script there)."""

    def run_row(self, path_dirs, platform="win32"):
        rep = doctor.Report()
        env = dict(os.environ, PATH=os.pathsep.join(str(d) for d in path_dirs))
        with mock.patch.object(sys, "platform", platform), mock.patch.dict(os.environ, env, clear=True):
            doctor.check_cli_path(rep, in_session=True)
        return rep.items[0]

    def test_windows_finds_the_extensionless_script_here(self):
        row = self.run_row([MINE.parent])
        self.assertEqual(row["level"], "ok", row)

    def test_windows_finds_an_exe_copy_elsewhere_and_warns(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "synapse.exe").write_bytes(b"MZ")
            row = self.run_row([t, MINE.parent])
        self.assertEqual(row["level"], "warn")
        self.assertIn("synapse.exe", row["detail"])

    def test_windows_not_found_warns_with_a_forward_slash_path(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(doctor, "tilde", lambda p: "~/shortened"):
            row = self.run_row([t])
        self.assertEqual(row["level"], "warn")
        self.assertIn(MINE.as_posix(), row["fix"])
        self.assertNotIn("~", row["fix"])

    def test_elsewhere_uses_shutil_which(self):
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(doctor.shutil, "which", return_value=str(MINE)) as w:
            rep = doctor.Report()
            doctor.check_cli_path(rep, in_session=True)
        w.assert_called_once_with("synapse")
        self.assertEqual(rep.items[0]["level"], "ok")


class RunCallsBothRowsTests(unittest.TestCase):
    def test_run_calls_check_cli_path_and_check_env_file(self):
        names = [n for n in dir(doctor) if n.startswith("check_") and n not in ("check_cli_path", "check_env_file")]
        with tempfile.TemporaryDirectory() as t:
            with mock.patch.multiple(doctor, **{n: mock.DEFAULT for n in names},
                                     check_cli_path=mock.DEFAULT, check_env_file=mock.DEFAULT) as m:
                doctor.run(Path(t))
        m["check_cli_path"].assert_called_once()
        m["check_env_file"].assert_called_once()


class EnvFileTests(unittest.TestCase):
    def run_check(self, windows, project=None, user=None, local=None, plugin_hooks=None, plugin_files=None,
                  enabled=True, plugin_id="other@m", files=None, env=None, enabled_in="user",
                  installed_raw=None, chdir=None):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / ".claude").mkdir()
            (t / "home").mkdir()
            for name, data in (("settings.json", project), ("settings.local.json", local)):
                if data is not None:
                    (t / ".claude" / name).write_text(json.dumps(data))
            for rel, data in (files or {}).items():
                (t / rel).parent.mkdir(parents=True, exist_ok=True)
                (t / rel).write_bytes(data)
            settings = dict(user or {})
            if enabled_in != "user" and (plugin_hooks is not None or plugin_files is not None):
                (t / ".claude" / "settings.json").write_text(json.dumps(
                    {**(project or {}), "enabledPlugins": {plugin_id: enabled}}))
            if plugin_hooks is not None or plugin_files is not None:
                plug = t / "plug"
                (plug / "hooks").mkdir(parents=True)
                if plugin_hooks is not None:
                    (plug / "hooks" / "hooks.json").write_text(json.dumps({"hooks": plugin_hooks}))
                for rel, data in (plugin_files or {}).items():
                    (plug / "hooks" / rel).write_bytes(data)
                if enabled_in == "user":
                    settings["enabledPlugins"] = {plugin_id: enabled}
                (t / "home" / "plugins").mkdir()
                (t / "home" / "plugins" / "installed_plugins.json").write_text(json.dumps(
                    {"plugins": {plugin_id: [{"installPath": str(plug)}]}}))
            if installed_raw is not None:
                (t / "home" / "plugins").mkdir(exist_ok=True)
                (t / "home" / "plugins" / "installed_plugins.json").write_text(json.dumps(installed_raw))
                settings["enabledPlugins"] = {plugin_id: enabled}
            (t / "home" / "settings.json").write_text(json.dumps(settings))
            rep = doctor.Report()
            clean = {k: v for k, v in os.environ.items() if k != "CLAUDE_ENV_FILE"}
            clean.update(env or {})
            if chdir:
                (t / "cwd" / "hooks").mkdir(parents=True)
                (t / "cwd" / "hooks" / "a.sh").write_bytes(b"echo $CLAUDE_ENV_FILE\n")
            old = os.getcwd()
            try:
                os.chdir(t / "cwd" if chdir else old)
                with mock.patch.object(doctor, "claude_dir", return_value=t / "home"), \
                        mock.patch.dict(os.environ, clean, clear=True):
                    doctor.check_env_file(rep, t, windows=windows)
            finally:
                os.chdir(old)
            return [i for i in rep.items if i["check"] == "env-file"]

    USES = {"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": 'echo "export X=1" >> "$CLAUDE_ENV_FILE"'}]}]}}

    def test_windows_with_a_project_hook_warns(self):
        rows = self.run_check(True, project=self.USES)
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["level"], "warn")
        self.assertIn("PowerShell", rows[0]["detail"])

    def test_windows_with_a_user_hook_warns(self):
        self.assertEqual(len(self.run_check(True, user=self.USES)), 1)

    def test_windows_with_a_plugin_hook_warns(self):
        rows = self.run_check(True, plugin_hooks=self.USES["hooks"])
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("other@m", rows[0]["detail"])

    def test_windows_settings_local_json_is_read(self):
        self.assertEqual(len(self.run_check(True, local=self.USES)), 1)

    def test_windows_script_file_in_another_plugins_hooks_folder_warns(self):
        rows = self.run_check(True, plugin_hooks={}, plugin_files={"start.sh": b'echo "export X=1" >> "$CLAUDE_ENV_FILE"\n'})
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("may", rows[0]["detail"])

    def test_windows_script_named_by_a_settings_hook_warns(self):
        cmd = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "bash scripts/env.sh"}]}]}}
        t_script = {"scripts/env.sh": b'echo X=1 >> "$CLAUDE_ENV_FILE"\n'}
        # the command names the file by absolute path; build it inside the temp project
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "env.sh"
            f.write_bytes(t_script["scripts/env.sh"])
            cmd["hooks"]["SessionStart"][0]["hooks"][0]["command"] = f'bash "{f}"'
            rows = self.run_check(True, project=cmd)
        self.assertEqual(len(rows), 1, rows)

    def test_windows_quoted_script_path_with_a_space(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "my dir" / "env.sh"
            f.parent.mkdir()
            f.write_bytes(b'echo X=1 >> "$CLAUDE_ENV_FILE"\n')
            cmd = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f'bash "{f}"'}]}]}}
            self.assertEqual(len(self.run_check(True, project=cmd)), 1)

    def test_windows_unbalanced_quote_falls_back_to_plain_split(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "env.sh"
            f.write_bytes(b'echo X=1 >> "$CLAUDE_ENV_FILE"\n')
            cmd = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f"bash {f} 'oops"}]}]}}
            self.assertEqual(len(self.run_check(True, project=cmd)), 1)

    def test_windows_plugin_enabled_only_in_project_settings(self):
        for layer in ("project",):
            rows = self.run_check(True, plugin_hooks=self.USES["hooks"], enabled_in=layer)
            self.assertEqual(len(rows), 1, rows)

    def test_windows_relative_script_path_is_resolved_against_the_project(self):
        cmd = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "bash scripts/env.sh"}]}]}}
        rows = self.run_check(True, project=cmd, files={"scripts/env.sh": b'echo X >> "$CLAUDE_ENV_FILE"\n'})
        self.assertEqual(len(rows), 1, rows)

    def test_windows_only_synapse_at_synapse_is_exempt(self):
        self.assertEqual(len(self.run_check(True, plugin_hooks=self.USES["hooks"], plugin_id="synapse@other")), 1)

    def test_windows_empty_or_null_install_path_is_skipped(self):
        for raw in ({"plugins": {"other@m": [{"installPath": ""}]}},
                    {"plugins": {"other@m": [{"installPath": None}]}},
                    {"plugins": {"other@m": [None, "x", {}]}},
                    {"plugins": []}, {"plugins": None}, []):
            self.assertEqual(self.run_check(True, installed_raw=raw, chdir=True), [], raw)

    def test_windows_unresolvable_tilde_user_does_not_crash(self):
        cmd = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "cat ~nosuchuser_zz/x.sh"}]}]}}
        self.assertEqual(self.run_check(True, project=cmd), [])

    def test_windows_disabled_plugin_is_not_scanned(self):
        self.assertEqual(self.run_check(True, plugin_hooks=self.USES["hooks"], enabled=False), [])

    def test_windows_synapses_own_entry_is_excluded(self):
        self.assertEqual(self.run_check(True, plugin_hooks=self.USES["hooks"], plugin_id="synapse@synapse"), [])

    def test_windows_variable_already_in_the_environment_warns(self):
        rows = self.run_check(True, env={"CLAUDE_ENV_FILE": "x"})
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(self.run_check(False, env={"CLAUDE_ENV_FILE": "x"}), [])

    def test_a_non_utf8_file_does_not_crash(self):
        rows = self.run_check(True, plugin_hooks={}, plugin_files={"bad.sh": b"\xff\xfe\x00CLAUDE_ENV_FILE"},
                              files={"junk": b"\xff"})
        self.assertEqual(rows, [])
        self.assertEqual(self.run_check(True, user={"hooks": {}}, files={".claude/settings.json": b"\xff\xfe"}), [])

    def test_windows_without_such_a_hook_is_silent(self):
        other = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
        self.assertEqual(self.run_check(True, project=other, plugin_hooks=other["hooks"]), [])
        self.assertEqual(self.run_check(True), [])

    def test_elsewhere_is_silent(self):
        self.assertEqual(self.run_check(False, project=self.USES, plugin_hooks=self.USES["hooks"]), [])


if __name__ == "__main__":
    unittest.main()
