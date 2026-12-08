import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (sets sys.path)
import doctor
import paths
from test_hooks import BASH

FAST = lambda bash: (60.0, 5.0)  # noqa: E731
SLOW = lambda bash: (1500.0, 40.0)  # noqa: E731
FAKE_WHICH = lambda name: "/usr/bin/" + name  # noqa: E731


def boom(bash):
    raise RuntimeError("exit 3: no python")


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {k: v for k, v in os.environ.items() if k not in ("SYNAPSE_PY_CACHE", "SYNAPSE_PY_DEBUG")}
        env["SYNAPSE_HOME"] = str(self.tmp / "home")
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.home = paths.home()
        self.assertEqual(self.home, self.tmp / "home")
        self.home.mkdir(parents=True)
        self.cache = self.home / "launcher-cache"

    def write_cache(self, exe, ver="3.14"):
        self.cache.write_text(f"py1\t{ver}\t{int(time.time())}\t{exe}\t{exe}\n", encoding="utf-8")

    def fake_exe(self, *parts):
        d = self.tmp.joinpath(*parts)
        d.mkdir(parents=True, exist_ok=True)
        exe = d / "python"
        exe.write_text("x")
        return exe

    def check(self, **kw):
        rep = doctor.Report()
        kw.setdefault("which", FAKE_WHICH)
        kw.setdefault("measure", FAST)
        doctor.check_launch(rep, **kw)
        return rep.items

    def row(self, items, check_id):
        found = [i for i in items if i["check"] == check_id]
        self.assertLessEqual(len(found), 1, found)
        return found[0] if found else None

    def test_fast_with_valid_cache_is_ok(self):
        exe = self.fake_exe("bin")
        self.write_cache(exe)
        items = self.check(windows=False)
        self.assertEqual([i["level"] for i in items], ["ok"], items)
        d = items[0]["detail"]
        self.assertIn("60 ms per hook start", d)
        self.assertIn("bash 5 ms", d)
        self.assertIn("Python 3.14", d)
        self.assertIn("no search", d)

    def test_slow_windows_warns_with_antivirus_fix(self):
        self.write_cache(self.fake_exe("bin"))
        row = self.row(self.check(windows=True, measure=SLOW), "hook-launch")
        self.assertEqual(row["level"], "warn")
        self.assertIn("10 s timeout", row["detail"])
        self.assertIn("antivirus", row["fix"])

    def test_slow_elsewhere_warns_without_antivirus_fix(self):
        self.write_cache(self.fake_exe("bin"))
        row = self.row(self.check(windows=False, measure=SLOW), "hook-launch")
        self.assertEqual(row["level"], "warn")
        self.assertNotIn("antivirus", row["fix"])
        self.assertIn("slow to start processes", row["fix"])

    def test_missing_cache_warns(self):
        row = self.row(self.check(windows=False), "launcher")
        self.assertEqual(row["level"], "warn")
        self.assertIn("run synapse doctor again", row["fix"])

    def test_cache_off_is_info(self):
        with mock.patch.dict(os.environ, {"SYNAPSE_PY_CACHE": "0"}):
            items = self.check(windows=False)
        row = self.row(items, "launcher")
        self.assertEqual(row["level"], "info")
        self.assertIn("searches for Python", row["detail"])
        self.assertFalse([i for i in items if i["level"] == "warn"])

    def test_garbage_cache_warns_without_raising(self):
        self.cache.write_bytes(b"\xff\xfe\x00 not a cache\npy1\n\t\t\n")
        row = self.row(self.check(windows=False), "launcher")
        self.assertEqual(row["level"], "warn")

    def test_windowsapps_interpreter_warns(self):
        for sep in ("/", "\\"):
            self.write_cache(f"C:{sep}Users{sep}x{sep}AppData{sep}Local{sep}Microsoft{sep}WindowsApps{sep}python3.exe")
            row = self.row(self.check(windows=True), "launcher")
            self.assertEqual(row["level"], "warn", sep)
            self.assertIn("python.org", row["fix"])

    def test_missing_interpreter_file_warns(self):
        self.write_cache(self.tmp / "gone" / "python")
        self.assertEqual(self.row(self.check(windows=False), "launcher")["level"], "warn")

    def test_git_bash_path_is_not_called_missing_on_windows(self):
        # py.sh can cache a Git Bash path (/c/...), which a Windows Python cannot check.
        self.write_cache("/c/Windows/py")
        items = self.check(windows=True)
        self.assertIsNone(self.row(items, "launcher"), items)
        self.assertIn("/c/Windows/py", self.row(items, "hook-launch")["detail"])
        self.assertEqual(self.row(self.check(windows=False), "launcher")["level"], "warn")

    def test_python_alias_windows_only(self):
        alias = lambda name: r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\%s.exe" % name  # noqa: E731
        row = self.row(self.check(windows=True, which=alias), "python-alias")
        self.assertEqual(row["level"], "info")
        self.assertIn("python3", row["detail"])
        self.assertIn("last", row["detail"])
        self.assertIsNone(self.row(self.check(windows=False, which=alias), "python-alias"))
        self.assertIsNone(self.row(self.check(windows=True, which=FAKE_WHICH), "python-alias"))

    def test_bash_missing_warns_and_skips_timing(self):
        called = []
        items = self.check(windows=False, which=lambda n: None, measure=lambda b: called.append(b))
        row = self.row(items, "hook-launch")
        self.assertEqual(row["level"], "warn")
        self.assertIn("bash was not found", row["detail"])
        self.assertEqual(called, [])

    def test_measure_failure_warns_without_raising(self):
        for fn in (boom, lambda b: None):
            row = self.row(self.check(windows=False, measure=fn), "hook-launch")
            self.assertEqual(row["level"], "warn")
            self.assertIn("could not time", row["detail"])

    def test_default_measure_runs(self):
        if not BASH:
            self.skipTest("bash unavailable")
        res = doctor._measure_launch(BASH)
        self.assertEqual(len(res), 3)
        launcher, base, hit = res
        for v in (launcher, base):
            self.assertIsInstance(v, float)
            self.assertGreaterEqual(v, 0)
        self.assertIn(hit, (True, False, None))

    def test_default_measure_hits_a_warm_cache(self):
        if not BASH:
            self.skipTest("bash unavailable")
        root = Path(doctor.__file__).resolve().parent.parent.parent
        noop = str(root / "lib" / "synapse" / "noop.py")
        subprocess.run([BASH, str(root / "lib" / "py.sh"), "--refresh", noop], capture_output=True, timeout=30)
        self.assertTrue(self.cache.exists())
        self.assertIs(doctor._measure_launch(BASH)[2], True)

    def test_hit_reported_is_ok_and_names_interpreter(self):
        self.write_cache(self.fake_exe("bin"))
        items = self.check(windows=False, measure=lambda b: (60.0, 5.0, True))
        self.assertEqual([i["level"] for i in items], ["ok"], items)
        self.assertIn("no search", items[0]["detail"])
        self.assertIn("Python 3.14", items[0]["detail"])

    def test_miss_with_valid_looking_file_warns(self):
        self.write_cache(self.fake_exe("bin"))
        items = self.check(windows=False, measure=lambda b: (60.0, 5.0, False))
        row = self.row(items, "launcher")
        self.assertEqual(row["level"], "warn")
        self.assertIn("could not use its cache", row["fix"])

    def test_miss_with_cache_off_is_info_only(self):
        with mock.patch.dict(os.environ, {"SYNAPSE_PY_CACHE": "0"}):
            items = self.check(windows=False, measure=lambda b: (60.0, 5.0, False))
        self.assertFalse([i for i in items if i["level"] == "warn"], items)
        self.assertEqual(self.row(items, "launcher")["level"], "info")

    def test_five_field_cache_line_parses(self):
        exe = self.fake_exe("bin")
        self.cache.write_text(f"py1\t3.12\t{int(time.time())}\t{exe}\t{exe}\t-X\n", encoding="utf-8")
        items = self.check(windows=False)
        self.assertEqual([i["level"] for i in items], ["ok"], items)
        self.assertIn("Python 3.12", items[0]["detail"])

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlinked_cache_is_ignored(self):
        real = self.tmp / "real-cache"
        exe = self.fake_exe("bin")
        real.write_text(f"py1\t3.14\t{int(time.time())}\t{exe}\t{exe}\n", encoding="utf-8")
        self.cache.symlink_to(real)
        self.assertEqual(self.row(self.check(windows=False), "launcher")["level"], "warn")

    def test_which_raising_warns_without_raising(self):
        def bad(name):
            raise OSError("path lookup failed")
        row = self.row(self.check(windows=False, which=bad), "hook-launch")
        self.assertEqual(row["level"], "warn")
        # On Windows the alias lookup uses it too, and must not raise either.
        row = self.row(self.check(windows=True, which=bad), "hook-launch")
        self.assertEqual(row["level"], "warn")

    # ---- fake bash scripts (POSIX) ----

    def fake_bash(self, body):
        f = self.tmp / "fakebash"
        f.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        f.chmod(0o755)
        return str(f)

    @unittest.skipIf(os.name == "nt", "fake bash is a shell script")
    def test_hit_then_miss_reports_a_miss(self):
        bash = self.fake_bash('[ "$1" = "-c" ] && exit 0\necho "synapse-py: hit /x/python" >&2\n'
                              'echo "synapse-py: miss" >&2')
        self.assertIs(doctor._measure_launch(bash)[2], False)

    @unittest.skipIf(os.name == "nt", "fake bash is a shell script")
    def test_hit_alone_reports_a_hit(self):
        bash = self.fake_bash('[ "$1" = "-c" ] && exit 0\necho "synapse-py: hit /x/python" >&2')
        self.assertIs(doctor._measure_launch(bash)[2], True)

    @unittest.skipIf(os.name == "nt", "fake bash is a shell script")
    def test_timeout_is_a_bound_and_stops_further_runs(self):
        log = self.tmp / "runs.log"
        bash = self.fake_bash(f'echo run >> "{log}"\nexec sleep 30')
        t0 = time.perf_counter()
        with self.assertRaises(subprocess.TimeoutExpired):
            doctor._measure_launch(bash, timeout=0.5)
        self.assertLess(time.perf_counter() - t0, 5)
        self.assertEqual(log.read_text().split(), ["run"])
        self.write_cache(self.fake_exe("bin"))
        row = self.row(self.check(windows=False, which=lambda n: bash,
                                  measure=lambda b: doctor._measure_launch(b, timeout=0.5)), "hook-launch")
        self.assertEqual(row["level"], "warn")
        self.assertIn("timed out", row["detail"])
        self.assertEqual(row["fix"], doctor.LAUNCH_FIX_OTHER)

    @unittest.skipIf(os.name == "nt", "fake bash is a shell script")
    def test_launcher_does_not_inherit_stdin(self):
        bash = self.fake_bash('[ "$1" = "-c" ] && exit 0\nif read x; then echo "synapse-py: miss" >&2; '
                              'else echo "synapse-py: hit /x" >&2; fi')
        r, w = os.pipe()
        os.write(w, b"data\n")
        saved = os.dup(0)
        os.dup2(r, 0)
        try:
            hit = doctor._measure_launch(bash)[2]
        finally:
            os.dup2(saved, 0)
            for fd in (r, w, saved):
                os.close(fd)
        self.assertIs(hit, True)

    @unittest.skipIf(os.name == "nt", "fake bash is a shell script")
    def test_launcher_failure_gets_its_own_message_not_the_slow_fix(self):
        bash = self.fake_bash('[ "$1" = "-c" ] && exit 0\necho "synapse: no Python 3.11+ found" >&2\nexit 1')
        row = self.row(self.check(windows=False, which=lambda n: bash, measure=doctor._measure_launch),
                       "hook-launch")
        self.assertEqual(row["level"], "warn")
        self.assertIn("no Python 3.11+ found", row["detail"])
        self.assertIn("synapse setup", row["fix"])
        self.assertIn("Python 3.11+", row["fix"])
        for slow in (doctor.LAUNCH_FIX_OTHER, doctor.LAUNCH_FIX_WINDOWS):
            self.assertNotIn(slow, row["fix"])
        self.assertNotIn("antivirus", row["fix"])
        self.assertNotIn("reduce", row["fix"])

    def test_threshold(self):
        self.write_cache(self.fake_exe("bin"))
        under = lambda b: (doctor.LAUNCH_WARN_MS - 1, 5.0, True)  # noqa: E731
        over = lambda b: (doctor.LAUNCH_WARN_MS + 1, 5.0, True)  # noqa: E731
        self.assertEqual(self.row(self.check(windows=False, measure=under), "hook-launch")["level"], "ok")
        self.assertEqual(self.row(self.check(windows=False, measure=over), "hook-launch")["level"], "warn")

    def test_median_is_not_the_max(self):
        with mock.patch.object(doctor, "_run_bounded", return_value=(0, "")), \
                mock.patch.object(doctor.time, "perf_counter", side_effect=[0, 0.010, 1, 1.500, 2, 2.100]):
            med, _ = doctor._median_ms(["x"])
        self.assertAlmostEqual(med, 100.0, places=3)

    def test_find_bash_windows_refuses_system32_and_takes_git_bash(self):
        git = self.tmp / "Git"
        (git / "cmd").mkdir(parents=True)
        (git / "bin").mkdir()
        (git / "cmd" / "git.exe").write_text("x")
        (git / "bin" / "bash.exe").write_text("x")
        system32 = r"C:\Windows\System32\bash.exe"
        with mock.patch.dict(os.environ, {"ProgramFiles": str(self.tmp / "none")}):
            which = {"bash": system32, "git": str(git / "cmd" / "git.exe")}.get
            got = doctor._find_bash(which, True)
            self.assertEqual(Path(got).resolve(), (git / "bin" / "bash.exe").resolve())
            # without Git, the WSL launcher is not returned
            self.assertIsNone(doctor._find_bash({"bash": system32}.get, True))
            # the WSL alias under WindowsApps (Windows 11) is refused the same way
            alias = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\bash.exe"
            got = doctor._find_bash({"bash": alias, "git": str(git / "cmd" / "git.exe")}.get, True)
            self.assertEqual(Path(got).resolve(), (git / "bin" / "bash.exe").resolve())
            self.assertIsNone(doctor._find_bash({"bash": alias}.get, True))
            # a bash that is not in System32 is used as found
            other = r"C:\Program Files\Git\usr\bin\bash.exe"
            self.assertEqual(doctor._find_bash({"bash": other}.get, True), other)
            # off Windows, whatever is first on PATH is used
            self.assertEqual(doctor._find_bash({"bash": system32}.get, False), system32)

    def test_python_alias_checks_python_as_well_as_python3(self):
        # python3 first, then python: either one being a WindowsApps alias is reported by name.
        alias = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"
        only_python = lambda name: alias if name == "python" else "/real/" + name  # noqa: E731
        row = self.row(self.check(windows=True, which=only_python), "python-alias")
        self.assertIsNotNone(row)
        self.assertIn("python on PATH", row["detail"])

    def test_cache_reader_takes_the_last_py1_line(self):
        a, b = self.fake_exe("a"), self.fake_exe("b")
        self.cache.write_text(f"py1\t3.11\t1\t{a}\t{a}\npath1\tx\ty\npy1\t3.14\t2\t{b}\t{b}\n", encoding="utf-8")
        self.assertEqual(doctor._read_launcher_cache(), ("3.14", str(b)))

    def test_cache_reader_needs_the_launchers_field_count(self):
        self.cache.write_text("py1\t3.14\t1\t/x/python\n", encoding="utf-8")
        self.assertIsNone(doctor._read_launcher_cache())
        self.cache.write_text("py1\t3.14\t1\t/x/python\t/x/python\n", encoding="utf-8")
        self.assertEqual(doctor._read_launcher_cache(), ("3.14", "/x/python"))
        # the launcher uses the last py1 line, so a bad last line wins over a good first one
        self.cache.write_text("py1\t3.14\t1\t/x/python\t/x/python\npy1\t3.14\t1\t/y\n", encoding="utf-8")
        self.assertIsNone(doctor._read_launcher_cache())

    def test_cache_reader_survives_a_home_that_cannot_expand(self):
        with mock.patch.object(doctor.paths, "home", side_effect=RuntimeError("no home")):
            self.assertIsNone(doctor._read_launcher_cache())

    def test_hit_with_a_path_this_python_cannot_see_is_not_called_missing(self):
        self.write_cache(self.tmp / "gone" / "python")
        items = self.check(windows=False, measure=lambda b: (60.0, 5.0, True))
        self.assertEqual([i["level"] for i in items], ["ok"], items)
        self.assertIn("gone", items[0]["detail"])
        # the same path with no hit reported is the missing-file warning
        items = self.check(windows=False, measure=lambda b: (60.0, 5.0, None))
        self.assertEqual(self.row(items, "launcher")["level"], "warn")

    def test_hit_with_no_cache_file_is_ok_without_an_interpreter_name(self):
        items = self.check(windows=False, measure=lambda b: (60.0, 5.0, True))
        self.assertEqual([i["level"] for i in items], ["ok"], items)
        self.assertIn("hooks start with no search", items[0]["detail"])
        self.assertNotIn("Python 3", items[0]["detail"])


class RunTests(unittest.TestCase):
    def test_run_reports_a_hook_launch_row(self):
        # Every other check reads the user's Claude Code folders, so each is replaced by a
        # no-op; paths.resolve and check_launch run for real against a throwaway home.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            env = {k: v for k, v in os.environ.items() if k not in ("SYNAPSE_PY_CACHE", "SYNAPSE_PY_DEBUG")}
            env["SYNAPSE_HOME"] = str(tmp / "home")
            (tmp / "home").mkdir()
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(doctor, "_find_bash", lambda *a, **k: "/usr/bin/bash"), \
                    mock.patch.object(doctor, "_measure_launch", FAST):
                for name in ("check_runtime", "check_teams", "check_skills", "check_rules",
                             "check_settings", "check_namesake", "check_subagent_models",
                             "check_old_installs", "check_gitignore", "check_efforts"):
                    p = mock.patch.object(doctor, name, lambda *a, **k: None)
                    p.start()
                    self.addCleanup(p.stop)
                rep = doctor.run(tmp)
        self.assertIn("hook-launch", [i["check"] for i in rep.items], rep.items)


if __name__ == "__main__":
    unittest.main()
