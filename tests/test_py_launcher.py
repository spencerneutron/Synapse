"""lib/py.sh: finding a Python, and remembering it in <home>/launcher-cache.

No real interpreter is needed: the tests put small `#!/bin/sh` fakes named
python3, python, py, python3.12 and cygpath on a restricted PATH. A fake logs
one line per call to $FAKE_LOG: `probe|<name>` for the launcher's `-c` probe,
`run|<name>|<args...>` for a real run. One test uses the real interpreter.
"""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from helpers import LIB, ROOT

from test_hooks import BASH

PY_SH = Path(os.environ.get("SYNAPSE_TEST_PY_SH") or ROOT / "lib" / "py.sh")
BIN_SYNAPSE = ROOT / "scripts" / "synapse"
CLI = ROOT / "lib" / "synapse" / "cli.py"
POSIX = os.name != "nt"
CLEARED = ("SYNAPSE_HOME", "SYNAPSE_MIN_PY", "SYNAPSE_OPTIONAL", "SYNAPSE_PY_CACHE",
           "SYNAPSE_PY_DEBUG",
           "EVAL_SYNAPSE_HOME", "CLAUDE_CONFIG_DIR", "OS", "BASH_ENV", "ENV")

# @NAME@ (log label), @VERSION@, @EXE@ and @REAL@ (what the probe reports), @EOL@,
# @SILENT@, @MARKER@ (marker=None drops the marker and its tab) and @READCHK@ are filled in.
FAKE = r"""#!/bin/sh
kind=run
case "$1" in
  -c) kind=probe ;;
  -3) [ "$2" = "-c" ] && kind=probe ;;
esac
if [ "$kind" = run ]; then
  { printf 'run|@NAME@'; for a in "$@"; do printf '|%s' "$a"; done; printf '\n'; } >> "$FAKE_LOG"
  exit 0
fi
[ "$1" = "-3" ] && shift
printf 'probe|@NAME@\n' >> "$FAKE_LOG"
@SILENT@
V=@VERSION@
if [ "${V%%.*}" -lt "${4%%.*}" ]; then exit 1; fi
if [ "${V%%.*}" -eq "${4%%.*}" ] && [ "${V#*.}" -lt "${4#*.}" ]; then exit 1; fi
@READCHK@
printf '@MARKER@\t%s\t%s\t%s@EOL@' "$V" @EXE@ @REAL@
exit 0
"""

CYGPATH = r"""#!/bin/sh
for a in "$@"; do last="$a"; done
printf 'cygpath|%s\n' "$last" >> "$FAKE_LOG"
printf 'W:%s\n' "$last"
"""


def make_fake(directory, name, version="3.12", reported=None, real=None, crlf=False,
              check_read=True, silent=False, label=None, marker="synapse-py"):
    """A fake interpreter. reported=None reports its own path, "" reports none;
    real defaults to the reported path; silent exits 0 with no output."""
    exe = '"$0"' if reported is None else shlex.quote(reported)
    text = (FAKE.replace("@NAME@", label or name).replace("@VERSION@", version)
            .replace("@EXE@", exe)
            .replace("@REAL@", exe if real is None else shlex.quote(real))
            .replace("@MARKER@\\t" if marker is None else "@MARKER@",
                     "" if marker is None else marker)
            .replace("@SILENT@", "exit 0" if silent else "")
            .replace("@EOL@", r"\r\n" if crlf else r"\n")
            .replace("@READCHK@", '[ -r "$3" ] || exit 1' if check_read else ""))
    path = Path(directory) / name
    path.write_bytes(text.encode())
    path.chmod(0o755)
    return path


def make_cygpath(directory):
    path = Path(directory) / "cygpath"
    path.write_bytes(CYGPATH.encode())
    path.chmod(0o755)
    return path


@unittest.skipIf(BASH is None, "bash not found")
class LauncherCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="plauncher-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.cache = self.home / "launcher-cache"
        self.logfile = self.tmp / "fake.log"
        self.script = self.tmp / "work" / "hook.py"
        self.script.parent.mkdir()
        self.script.write_text("# not run by the fakes\n")
        self.s = str(self.script)
        self.tools = self._dir("tools")
        self._link("date", shutil.which("date"))
        self.bin = self._dir("bin")
        self.dirs = [self.bin]

    def _dir(self, name):
        path = self.tmp / "dirs" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _link(self, name, target):
        # macOS bash 3.2 needs `date`; Windows Git Bash has its own tools.
        if POSIX and target:
            os.symlink(target, self.tools / name)

    def bindir(self, name="bin", sub=None):
        path = self._dir(f"{name}-{sub}" if sub else name)
        if sub:  # a differently named folder on the path, e.g. WindowsApps
            path = self._dir(f"{name}-{sub}-x") / sub
            path.mkdir(exist_ok=True)
        return path

    def make_env(self, dirs=None, over=None, home="default"):
        dirs = self.dirs if dirs is None else dirs
        env = {k: v for k, v in os.environ.items() if k not in CLEARED}
        env["PATH"] = os.pathsep.join([str(d) for d in dirs] + [str(self.tools)])
        env["FAKE_LOG"] = str(self.logfile)
        if home == "default":
            home = self.home
        if home is not None:
            env["SYNAPSE_HOME"] = str(home)
        for key, value in (over or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = str(value)
        return env

    def run_bash(self, argv, dirs=None, env=None, home="default"):
        return subprocess.run([BASH, *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              env=self.make_env(dirs, env, home), cwd=self.tmp)

    def launch(self, *args, dirs=None, env=None, home="default"):
        return self.run_bash([str(PY_SH), *args], dirs, env, home)

    def take_log(self):
        if not self.logfile.exists():
            return []
        text = self.logfile.read_text()
        self.logfile.unlink()
        return [line.split("|") for line in text.splitlines() if line]

    def cache_lines(self):
        return self.cache.read_bytes().decode().splitlines()

    def py1(self):
        for line in self.cache_lines():
            fields = line.split("\t")
            if fields[0] == "py1":
                return fields
        self.fail(f"no py1 line in {self.cache_lines()!r}")

    def set_stamp(self, value):
        out = []
        for line in self.cache_lines():
            fields = line.split("\t")
            if fields[0] == "py1":
                fields[2] = str(value)
            out.append("\t".join(fields))
        self.cache.write_bytes(("\n".join(out) + "\n").encode())

    def assertSame(self, cached, expected):
        """Same file, whichever spelling (Git Bash /c/x or C:\\x) each side uses."""
        same = subprocess.run([BASH, "-c", '[ "$1" -ef "$2" ]', "_", str(cached), str(expected)])
        self.assertEqual(same.returncode, 0, f"not the same file: {cached!r} vs {expected!r}")

    def ok(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")

    def assert_probed(self, log):
        self.assertTrue([e for e in log if e[0] == "probe"], f"expected a probe: {log}")

    def assert_hit(self, log, name, *args):
        self.assertEqual(log, [["run", name, *args]])


class CacheHitTests(LauncherCase):
    def test_second_launch_is_a_hit_with_args_intact(self):
        fake = make_fake(self.bin, "python3")
        args = [self.s, "hello world", "x"]
        self.ok(self.launch(*args))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", *args]])
        fields = self.py1()
        self.assertEqual(fields[:2], ["py1", "3.12"])
        self.assertTrue(int(time.time()) - 10 <= int(fields[2]) <= int(time.time()) + 1)
        self.assertEqual(len(fields), 5)
        self.assertSame(fields[3], fake)
        self.assertSame(fields[4], fake)
        self.ok(self.launch(*args))
        self.assert_hit(self.take_log(), "python3", *args)

    def test_stale_interpreter_path_probes_and_rewrites(self):
        first = make_fake(self.bin, "python3")
        other = make_fake(self.bindir("other"), "python3.12")
        self.dirs = [self.bin, other.parent]
        self.ok(self.launch(self.s))
        self.assertSame(self.py1()[3], first)
        self.take_log()
        first.unlink()
        self.ok(self.launch(self.s))
        log = self.take_log()
        self.assertEqual(log, [["probe", "python3.12"], ["run", "python3.12", self.s]])
        self.assertSame(self.py1()[3], other)

    def test_interpreter_newer_than_cache_probes_again(self):
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        self.take_log()
        past = time.time() - 1000
        os.utime(self.cache, (past, past))
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "python3", self.s)

    def _check_minimum(self, via_env):
        old = make_fake(self.bin, "python3", version="3.9")
        new = make_fake(self.bindir("new"), "python3.12", version="3.12")

        def low(*args):
            if via_env:
                return self.launch(*args, env={"SYNAPSE_MIN_PY": "3.9"})
            return self.launch("--min-py", "3.9", *args)

        self.dirs = [self.bin]
        self.ok(low(self.s))
        self.assertEqual(self.py1()[1], "3.9")
        self.assertSame(self.py1()[3], old)
        self.take_log()
        self.dirs = [self.bin, new.parent]
        self.ok(self.launch(self.s))  # default minimum 3.11
        self.assert_probed(self.take_log())
        self.assertEqual(self.py1()[1], "3.12")
        self.assertSame(self.py1()[3], new)
        self.ok(low(self.s))
        self.assert_hit(self.take_log(), "python3.12", self.s)

    def test_cached_version_below_minimum_probes_flag(self):
        self._check_minimum(via_env=False)

    def test_cached_version_below_minimum_probes_env(self):
        self._check_minimum(via_env=True)

    def test_expired_or_invalid_stamp_probes(self):
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        for label, stamp in (("old", int(time.time()) - 90000),
                             ("future", int(time.time()) + 100000),
                             ("non-numeric", "soon")):
            with self.subTest(label):
                self.set_stamp(stamp)
                self.take_log()
                self.ok(self.launch(self.s))
                self.assert_probed(self.take_log())
                self.assertGreater(int(self.py1()[2]), int(time.time()) - 10)

    def test_refresh_probes_despite_valid_cache_and_rewrites(self):
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        old = int(time.time()) - 5000  # still inside the day, so a plain run would hit
        self.set_stamp(old)
        self.take_log()
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "python3", self.s)
        self.ok(self.launch("--refresh", self.s, "a"))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s, "a"]])
        self.assertGreater(int(self.py1()[2]), old + 1000)


class NoInterpreterTests(LauncherCase):
    def test_optional_flag_is_silent_and_writes_nothing(self):
        proc = self.launch("--optional", self.s, dirs=[])
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        self.assertFalse(self.cache.exists())

    def test_optional_env_is_silent(self):
        proc = self.launch(self.s, dirs=[], env={"SYNAPSE_OPTIONAL": "1"})
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_without_optional_it_fails_with_message(self):
        proc = self.launch(self.s, dirs=[])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no Python", proc.stderr)
        self.assertFalse(self.cache.exists())

    def test_cache_naming_missing_interpreter_with_optional_is_silent(self):
        gone = self.tmp / "gone" / "python3"
        self.cache.write_bytes(f"py1\t3.12\t{int(time.time())}\t{gone}\t{gone}\n".encode())
        proc = self.launch("--optional", self.s, dirs=[])
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_missing_script_with_valid_cache_never_runs_interpreter(self):
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        self.take_log()
        proc = self.launch("--optional", str(self.tmp / "missing.py"))
        self.ok(proc)
        self.assertEqual([e for e in self.take_log() if e[0] == "run"], [])


class CacheSwitchTests(LauncherCase):
    def test_cache_off_writes_nothing_and_probes_every_time(self):
        make_fake(self.bin, "python3")
        for _ in range(2):
            self.ok(self.launch(self.s, env={"SYNAPSE_PY_CACHE": "0"}))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]] * 2)
        self.assertFalse(self.cache.exists())

    def test_absent_home_is_not_created(self):
        make_fake(self.bin, "python3")
        home = self.tmp / "no-such-home"
        for _ in range(2):
            self.ok(self.launch(self.s, home=home))
        self.assertFalse(home.exists())
        self.assertEqual(len([e for e in self.take_log() if e[0] == "run"]), 2)

    def test_garbage_cache_is_never_used_and_is_rewritten(self):
        fake = make_fake(self.bin, "python3")
        adir = self.tmp / "adir"
        adir.mkdir()
        now = int(time.time())
        cases = {
            "random text": b"hello world\nnot a cache\n",
            "relative path": f"py1\t3.12\t{now}\trel/python3\trel/python3\n".encode(),
            "missing fields": b"py1\t3.12\n",
            "no real-path field": f"py1\t3.12\t{now}\t{fake}\n".encode(),
            "directory": f"py1\t3.12\t{now}\t{adir}\t{adir}\n".encode(),
            "empty": b"",
            "30-digit stamp": f"py1\t3.12\t{'1' * 30}\t{fake}\t{fake}\n".encode(),
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.cache.write_bytes(content)
                self.take_log()
                self.ok(self.launch(self.s, "arg"))
                self.assertEqual(self.take_log(),
                                 [["probe", "python3"], ["run", "python3", self.s, "arg"]])
                fields = self.py1()
                self.assertEqual((fields[0], fields[1]), ("py1", "3.12"))
                self.assertSame(fields[3], fake)
                self.assertTrue(fields[2].isdigit())


class ResolutionTests(LauncherCase):
    def test_reported_executable_is_cached_and_alias_not_touched_again(self):
        real = make_fake(self.bindir("real"), "python3.12")
        make_fake(self.bin, "python3", reported=str(real))
        self.dirs = [self.bin, real.parent]
        self.ok(self.launch(self.s))
        self.assertSame(self.py1()[3], real)
        self.take_log()
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "python3.12", self.s)

    def test_unusable_reported_path_falls_back_to_candidate_path(self):
        alias = make_fake(self.bin, "python3", reported=str(self.tmp / "nowhere" / "python"))
        self.ok(self.launch(self.s))
        self.assertSame(self.py1()[3], alias)
        self.assertEqual(len(self.py1()), 5)
        self.take_log()
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "python3", self.s)

    def test_py_launcher_caches_its_dash_3_argument(self):
        make_fake(self.bin, "py", reported=str(self.tmp / "nowhere" / "python"))
        self.ok(self.launch(self.s, "a b"))
        self.assertEqual(self.take_log(), [["probe", "py"], ["run", "py", "-3", self.s, "a b"]])
        self.assertTrue(self.cache_lines()[0].endswith("\t-3"))
        self.assertEqual(len(self.py1()), 6)
        self.assertSame(self.py1()[3], self.bin / "py")
        self.assertEqual(self.py1()[5], "-3")
        self.ok(self.launch(self.s, "a b"))
        self.assert_hit(self.take_log(), "py", "-3", self.s, "a b")

    def test_crlf_probe_line_is_stripped(self):
        make_fake(self.bin, "python3", crlf=True)
        self.ok(self.launch(self.s))
        self.assertNotIn(b"\r", self.cache.read_bytes())
        self.take_log()
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "python3", self.s)


class CandidateOrderTests(LauncherCase):
    def _both(self):
        make_fake(self.bin, "python3")
        make_fake(self.bin, "python")

    def test_windows_prefers_python_over_python3(self):
        self._both()
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        self.assertEqual(self.take_log(), [["probe", "python"], ["run", "python", self.s]])
        self.assertSame(self.py1()[3], self.bin / "python")

    @unittest.skipIf(not POSIX, "Git Bash is always detected as Windows")
    def test_other_systems_prefer_python3(self):
        self._both()
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])

    def test_windowsapps_candidates_wait_for_the_others(self):
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python")
        make_fake(apps, "python3")
        good = make_fake(self.bindir("good"), "python3.12")
        self.dirs = [apps, good.parent]
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        self.assertEqual(self.take_log(), [["probe", "python3.12"], ["run", "python3.12", self.s]])
        self.assertSame(self.py1()[3], good)

    def test_windowsapps_alias_first_on_path_does_not_hide_a_real_install(self):
        # Same name twice on PATH: the alias folder first, the real install after it.
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python", label="alias-python")
        make_fake(apps, "python3", label="alias-python3")
        good = make_fake(self.bindir("good"), "python3", label="good")
        self.dirs = [apps, good.parent]
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        # `python` exists only as the alias, so it waits; the second python3 is probed first.
        self.assertEqual(self.take_log(), [["probe", "good"], ["run", "good", self.s]])
        self.assertSame(self.py1()[3], good)
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        self.assert_hit(self.take_log(), "good", self.s)

    def test_windowsapps_alone_is_the_last_resort(self):
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python")
        make_fake(apps, "python3")
        self.dirs = [apps]
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        self.assertEqual(self.take_log(), [["probe", "python"], ["run", "python", self.s]])
        self.assertSame(self.py1()[3], apps / "python")

    @unittest.skipIf(not POSIX, "Git Bash is always detected as Windows")
    def test_windowsapps_gets_no_special_treatment_elsewhere(self):
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python3")
        good = make_fake(self.bindir("good"), "python3.12")
        self.dirs = [apps, good.parent]
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])


@unittest.skipIf(not POSIX, "needs a script path that starts with /")
class CygpathTests(LauncherCase):
    def setUp(self):
        super().setUp()
        make_cygpath(self.bin)
        make_fake(self.bin, "python3", check_read=False)  # it is handed the converted path

    def calls(self):
        log = self.take_log()
        return [e[1] for e in log if e[0] == "cygpath"], [e for e in log if e[0] == "run"]

    def test_script_conversion_is_cached_and_later_arguments_are_not(self):
        w = "W:" + self.s
        self.ok(self.launch(self.s, "a b"))
        calls, runs = self.calls()
        self.assertEqual(calls, [self.s])
        self.assertEqual(runs, [["run", "python3", w, "a b"]])
        self.assertIn(f"path1\t{self.s}\t{w}", self.cache_lines())
        self.ok(self.launch(self.s, "a b"))
        calls, runs = self.calls()
        self.assertEqual((calls, runs), ([], [["run", "python3", w, "a b"]]))

        other = self.tmp / "work" / "other.py"
        other.write_text("#\n")
        for expected_calls in ([str(other)], []):
            self.ok(self.launch(str(other)))
            calls, runs = self.calls()
            self.assertEqual(calls, expected_calls)
            self.assertEqual(runs, [["run", "python3", "W:" + str(other)]])
        self.assertEqual([l.split("\t")[0] for l in self.cache_lines()], ["py1", "path1", "path1"])

        extra = "/some/extra/arg"
        for _ in range(2):
            self.ok(self.launch(self.s, extra))
            calls, runs = self.calls()
            self.assertEqual(calls, [extra])
            self.assertEqual(runs, [["run", "python3", w, "W:" + extra]])


class HomeResolutionTests(LauncherCase):
    def test_py_sh_agrees_with_paths_home(self):
        make_fake(self.bin, "python3")
        h = self.tmp / "userhome"
        h.mkdir()
        base = {"HOME": h, "USERPROFILE": h}
        scenarios = {
            "SYNAPSE_HOME": {"SYNAPSE_HOME": self.tmp / "s1"},
            "EVAL_SYNAPSE_HOME": {"EVAL_SYNAPSE_HOME": self.tmp / "s2"},
            "CLAUDE_CONFIG_DIR": {"CLAUDE_CONFIG_DIR": self.tmp / "cfg"},
            "default": {},
            "tilde": {"SYNAPSE_HOME": "~/sub"},
        }
        code = f"import sys; sys.path.insert(0, {str(LIB)!r}); import paths; print(paths.home())"
        for label, over in scenarios.items():
            with self.subTest(label):
                env = {**base, **over}
                shown = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                       env=self.make_env(over=env, home=None), cwd=self.tmp)
                self.assertEqual(shown.returncode, 0, shown.stderr)
                folder = Path(shown.stdout.strip())
                folder.mkdir(parents=True, exist_ok=True)
                self.ok(self.launch(self.s, env=env, home=None))
                self.assertTrue((folder / "launcher-cache").is_file(), label)


class RealInterpreterTests(LauncherCase):
    def test_second_run_skips_the_probe(self):
        script = self.tmp / "work" / "ver.py"
        script.write_text("import sys\nprint(sys.version_info[:2])\n")
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        outs = []
        for _ in range(2):
            proc = self.run_bash(["-x", str(PY_SH), str(script)], env={"PATH": path})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outs.append(proc)
        # bash -x shows the probe command (the interpreter's own path may hold "synapse-py").
        probe_cmd = "-c 'import os, sys; t, m"
        self.assertIn(probe_cmd, outs[0].stderr)
        self.assertNotIn(probe_cmd, outs[1].stderr)
        self.assertEqual(outs[0].stdout, outs[1].stdout)
        self.assertRegex(outs[1].stdout, r"^\(\d+, \d+\)\s*$")
        exe = self.py1()[3]  # Git Bash caches /c/... here, which a Windows Python cannot check
        usable = subprocess.run([BASH, "-c", '[ -f "$1" ] && [ -x "$1" ]', "_", exe])
        self.assertEqual(usable.returncode, 0, exe)

    def test_concurrent_cold_launches_all_succeed(self):
        make_fake(self.bin, "python3")
        env = self.make_env()
        procs = [subprocess.Popen([BASH, str(PY_SH), self.s, str(i)], env=env, cwd=self.tmp,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for i in range(8)]
        for proc in procs:
            _, err = proc.communicate(timeout=60)
            self.assertEqual((proc.returncode, err), (0, ""))
        lines = self.cache_lines()
        self.assertEqual(len(lines), 1, lines)
        fields = lines[0].split("\t")
        self.assertEqual((fields[0], fields[1]), ("py1", "3.12"))
        self.assertSame(fields[3], self.bin / "python3")
        self.assertTrue(fields[2].isdigit())


def bash_has_clock():
    """True when this bash has the printf %(%s)T builtin (4.2+), so `date` is never needed."""
    probe = subprocess.run([BASH, "-c", "printf -v n '%(%s)T' -1 2>/dev/null"])
    return probe.returncode == 0


class CacheEdgeTests(LauncherCase):
    """Behaviours each pinned by a mutation of lib/py.sh."""

    def entry(self, exe, ver="3.12", stamp=None, real=None):
        stamp = int(time.time()) if stamp is None else stamp
        text = f"py1\t{ver}\t{stamp}\t{exe}\t{exe if real is None else real}\n"
        self.cache.write_bytes(text.encode())

    def drive_fake(self):
        folder = self.tmp / "C:" / "Python312"
        folder.mkdir(parents=True)
        make_fake(folder, "python.exe", label="relfake")
        return "C:/Python312/python.exe"

    @unittest.skipIf(not POSIX, "on Windows a drive path is absolute")
    def test_drive_path_is_relative_off_windows(self):
        drive = self.drive_fake()
        make_fake(self.bin, "python3")
        self.entry(drive)  # the launch cwd is self.tmp, where C:/Python312/python.exe exists
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])

    @unittest.skipIf(not POSIX, "needs a POSIX shell to stand in for the drive")
    def test_drive_path_is_absolute_when_windows_is_set(self):
        # Honest limit: a POSIX shell cannot run a real C: path. The file in the cwd
        # stands in for it, so this pins only that absolute() accepts the drive form.
        drive = self.drive_fake()
        make_fake(self.bin, "python3")
        self.entry(drive)
        self.ok(self.launch(self.s, env={"OS": "Windows_NT"}))
        self.assertEqual(self.take_log(), [["run", "relfake", self.s]])

    def test_stamp_zero_entry_is_a_miss(self):
        fake = make_fake(self.bin, "python3")
        self.entry(fake, stamp=0)
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])

    @unittest.skipIf(not POSIX, "a PATH with no date needs a POSIX shell")
    def test_no_clock_never_hits_and_writes_nothing(self):
        if bash_has_clock():
            self.skipTest("bash 4.2+ has the clock builtin, so a missing date changes nothing")
        (self.tools / "date").unlink()
        fake = make_fake(self.bin, "python3")
        for _ in range(2):
            self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]] * 2)
        self.assertFalse(self.cache.exists() and b"py1" in self.cache.read_bytes(),
                         self.cache.read_bytes() if self.cache.exists() else b"")
        self.entry(fake, stamp=0)  # with no clock NOW is 0 as well: it must not count as fresh
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])

    def test_tilde_user_home_gets_no_cache(self):
        make_fake(self.bin, "python3")
        folder = self.tmp / "~someuser" / "syn"
        folder.mkdir(parents=True)
        for _ in range(2):
            self.ok(self.launch(self.s, home=None, env={"SYNAPSE_HOME": "~someuser/syn"}))
        self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]] * 2)

    @unittest.skipIf(not POSIX, "exec of a non-program differs on Windows")
    def test_remembered_file_that_cannot_run_is_forgotten(self):
        junk = self.tmp / "junk"
        junk.write_bytes(b"\x00\x01\x02 not a program\n")
        junk.chmod(0o755)
        self.entry(junk)
        first = self.launch("--optional", self.s, dirs=[])
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.cache.read_bytes(), b"")
        second = self.launch("--optional", self.s, dirs=[])
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, "", ""))

    def test_version_equal_to_the_minimum_is_a_hit(self):
        make_fake(self.bin, "python3", version="3.11")
        for label, args in (("default minimum", []), ("--min-py", ["--min-py", "3.11"])):
            with self.subTest(label):
                self.cache.unlink(missing_ok=True)
                self.take_log()
                self.ok(self.launch(*args, self.s))
                self.ok(self.launch(*args, self.s))
                self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s],
                                                   ["run", "python3", self.s]])

    def test_synapse_home_wins_over_eval_home(self):
        make_fake(self.bin, "python3")
        eval_home = self.tmp / "eval-home"
        eval_home.mkdir()
        self.ok(self.launch(self.s, env={"EVAL_SYNAPSE_HOME": eval_home}))
        self.assertTrue(self.cache.is_file())
        self.assertEqual(list(eval_home.iterdir()), [])

    def test_probe_line_without_the_marker_is_rejected(self):
        make_fake(self.bin, "python3", label="stub", marker=None)
        good = make_fake(self.bindir("good"), "python3.12", label="good")
        self.dirs = [self.bin, good.parent]
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(),
                         [["probe", "stub"], ["probe", "good"], ["run", "good", self.s]])
        self.assertSame(self.py1()[3], good)

    @unittest.skipIf(not POSIX, "file modes do not apply")
    def test_read_only_cache_is_used_but_never_changed(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores file modes")
        real = make_fake(self.bindir("real"), "python3.12", label="real")
        make_fake(self.bin, "python3", label="alias", reported=str(real))
        self.dirs = [self.bin, real.parent]
        self.ok(self.launch(self.s))
        self.assertSame(self.py1()[3], real)
        self.cache.chmod(0o444)
        self.addCleanup(self.cache.chmod, 0o644)
        before = self.cache.read_bytes()
        self.take_log()
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["run", "real", self.s]])
        self.assertEqual(self.cache.read_bytes(), before)
        # An entry that is too old is a miss; with nothing to write, the reported
        # executable is not probed (that probe only serves the entry).
        self.cache.chmod(0o644)
        self.set_stamp(int(time.time()) - 90000)
        self.cache.chmod(0o444)
        before = self.cache.read_bytes()
        self.take_log()
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "alias"], ["run", "alias", self.s]])
        self.assertEqual(self.cache.read_bytes(), before)


class BinSynapseTests(LauncherCase):
    def test_doctor_and_setup_refresh_but_other_commands_do_not(self):
        # scripts/synapse itself calls bash and dirname by name.
        self._link("bash", BASH)
        self._link("dirname", shutil.which("dirname"))
        make_fake(self.bin, "python3")
        self.ok(self.launch(str(CLI)))
        for command, probes in (("doctor", 1), ("setup", 1), ("where", 0)):
            with self.subTest(command):
                self.take_log()
                self.ok(self.run_bash([str(BIN_SYNAPSE), command]))
                log = self.take_log()
                self.assertEqual(len([e for e in log if e[0] == "probe"]), probes, log)
                self.assertEqual([e[:1] + e[3:] for e in log if e[0] == "run"],
                                 [["run", command]])


class CacheFlawTests(LauncherCase):
    """Entries and files a launch must refuse without noise."""

    def entry(self, exe, ver="3.12", stamp=None, real=None):
        stamp = int(time.time()) if stamp is None else stamp
        text = f"py1\t{ver}\t{stamp}\t{exe}\t{exe if real is None else real}\n"
        self.cache.write_bytes(text.encode())  # bytes: write_text would write CRLF on Windows

    def expect_probe(self, label=""):
        self.take_log()
        proc = self.launch("--optional", self.s)
        self.ok(proc)
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]], label)

    @unittest.skipIf(not POSIX, "file modes do not apply")
    def test_cached_file_that_is_not_executable_probes(self):
        first = make_fake(self.bin, "python3")
        other = make_fake(self.bindir("other"), "python3.12")
        self.dirs = [self.bin, other.parent]
        self.ok(self.launch(self.s))
        self.take_log()
        first.chmod(0o644)
        proc = self.launch(self.s, env={"SYNAPSE_PY_DEBUG": "1"})
        self.assertEqual(proc.returncode, 0)
        # A missing -x check would still end up here, through the failed exec.
        self.assertIn("synapse-py: miss", proc.stderr)
        self.assertNotIn("synapse-py: hit", proc.stderr)
        self.assertEqual(self.take_log(), [["probe", "python3.12"], ["run", "python3.12", self.s]])
        self.assertSame(self.py1()[3], other)

    @unittest.skipIf(not POSIX, "file modes do not apply")
    def test_unreadable_home_still_launches_without_a_second_probe(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores file modes")
        real = make_fake(self.bindir("real"), "python3.12")
        make_fake(self.bin, "python3", reported=str(real))
        self.dirs = [self.bin, real.parent]
        self.home.chmod(0o555)
        self.addCleanup(self.home.chmod, 0o755)
        proc = self.launch("--optional", self.s, "a b")
        self.ok(proc)
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s, "a b"]])
        self.assertEqual(list(self.home.iterdir()), [])

    @unittest.skipIf(not POSIX, "file modes do not apply")
    def test_cache_that_is_a_symlink_is_left_alone(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("keep\n")
        os.symlink(outside, self.cache)
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        self.ok(self.launch(self.s))
        self.assertEqual(outside.read_text(), "keep\n")
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]] * 2)

    def test_stamp_with_leading_zero_is_decimal_and_expired(self):
        make_fake(self.bin, "python3")
        self.ok(self.launch(self.s))
        self.set_stamp("089")
        self.expect_probe("089")

    def test_relative_interpreter_in_cwd_is_never_run(self):
        rel = self.tmp / "rel"
        rel.mkdir()
        make_fake(rel, "python3", label="relfake")
        make_fake(self.bin, "python3")
        self.entry("rel/python3")  # the launch cwd is self.tmp
        self.expect_probe()

    def test_version_field_with_many_digits_or_three_parts_probes(self):
        fake = make_fake(self.bin, "python3")
        for ver in ("3.99999", "3.12.1"):
            with self.subTest(ver):
                self.entry(fake, ver=ver)
                self.expect_probe(ver)

    def test_debug_says_miss_then_hit(self):
        fake = make_fake(self.bin, "python3")
        first = self.launch(self.s, env={"SYNAPSE_PY_DEBUG": "1"})
        self.assertEqual(first.returncode, 0)
        self.assertIn("synapse-py: miss", first.stderr)
        second = self.launch(self.s, env={"SYNAPSE_PY_DEBUG": "1"})
        self.assertEqual(second.returncode, 0)
        self.assertIn("synapse-py: hit ", second.stderr)
        self.assertNotIn("synapse-py: miss", second.stderr)
        self.assertSame(second.stderr.split("synapse-py: hit ", 1)[1].strip(), fake)

    @unittest.skipIf(not POSIX, "exec of a non-program differs on Windows")
    def test_remembered_file_that_cannot_run_falls_through_to_the_search(self):
        junk = self.tmp / "junk"
        junk.write_bytes(b"\x00\x01\x02 not a program\n")
        junk.chmod(0o755)
        fake = make_fake(self.bin, "python3")
        self.entry(junk)
        proc = self.launch(self.s)  # bash prints one "cannot execute" line: stderr is not asserted
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.take_log(), [["probe", "python3"], ["run", "python3", self.s]])
        self.assertSame(self.py1()[3], fake)


@unittest.skipIf(not POSIX, "symlinks are unreliable on Windows")
class SymlinkTests(LauncherCase):
    def setUp(self):
        super().setUp()
        self.targets = self.bindir("targets")
        self.link = self.bin / "python3"
        self.v312 = self.targets / "real312"
        self.v39 = self.targets / "real39"
        make_fake(self.targets, "real312", label="v312", reported=str(self.v312))
        make_fake(self.targets, "real39", label="v39", version="3.9", reported=str(self.v39))

    def repoint(self):
        os.symlink(self.v312, self.link)
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "v312"], ["run", "v312", self.s]])
        os.unlink(self.link)
        os.symlink(self.v39, self.link)
        old = time.time() - 5000  # older than the cache, so -nt cannot notice
        os.utime(self.v39, (old, old))
        os.utime(self.link, (old, old), follow_symlinks=False)

    def test_repointed_symlink_is_rejected_on_the_next_launch(self):
        self.repoint()
        proc = self.launch("--optional", self.s)
        self.ok(proc)
        self.assertEqual(self.take_log(), [["probe", "v39"]])

    def test_repointed_symlink_gives_way_to_another_candidate(self):
        other = make_fake(self.bindir("other"), "python3.12", label="other")
        self.dirs = [self.bin, other.parent]
        self.repoint()
        self.ok(self.launch("--optional", self.s))
        self.assertEqual(self.take_log(),
                         [["probe", "v39"], ["probe", "other"], ["run", "other", self.s]])

    def test_candidate_that_is_a_symlink_to_the_reporter_is_probed_once(self):
        os.symlink(self.v312, self.link)
        # CRLF as well: the real-path field is the line's last, so it must lose its CR.
        make_fake(self.targets, "real312", label="v312", reported=str(self.v312), crlf=True)
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(), [["probe", "v312"], ["run", "v312", self.s]])
        fields = self.py1()
        self.assertSame(fields[3], self.link)
        self.assertEqual(fields[3], str(self.link))
        self.assertEqual(fields[4], str(self.v312))
        self.assertNotIn(b"\r", self.cache.read_bytes())
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "v312", self.s)


class AliasTests(LauncherCase):
    def alias(self, **kw):
        real = make_fake(self.bindir("real"), "python3.12", label="real")
        make_fake(self.bin, "python3", label="alias", reported=str(real), **kw)
        self.dirs = [self.bin, real.parent]
        return real

    def test_crlf_alias_caches_the_reported_executable(self):
        real = self.alias(crlf=True)
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(),
                         [["probe", "alias"], ["probe", "real"], ["run", "real", self.s]])
        self.assertNotIn(b"\r", self.cache.read_bytes())
        self.assertSame(self.py1()[3], real)
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "real", self.s)

    def test_reported_executable_that_fails_its_own_probe_is_not_cached(self):
        broken = make_fake(self.bindir("broken"), "pybroken", version="3.9", label="broken")
        alias = make_fake(self.bin, "python3", label="alias", reported=str(broken))
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(),
                         [["probe", "alias"], ["probe", "broken"], ["run", "alias", self.s]])
        self.assertSame(self.py1()[3], alias)
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "alias", self.s)

    def test_cache_off_runs_the_candidate_without_probing_the_reported_one(self):
        self.alias()
        self.ok(self.launch(self.s, env={"SYNAPSE_PY_CACHE": "0"}))
        self.assertEqual(self.take_log(), [["probe", "alias"], ["run", "alias", self.s]])

    def test_silent_candidate_is_rejected_for_the_next_one(self):
        make_fake(self.bin, "python3", label="stub", silent=True)
        good = make_fake(self.bindir("good"), "python3.12", label="good")
        self.dirs = [self.bin, good.parent]
        self.ok(self.launch(self.s))
        self.assertEqual(self.take_log(),
                         [["probe", "stub"], ["probe", "good"], ["run", "good", self.s]])
        self.assertSame(self.py1()[3], good)

    def test_silent_candidate_alone_with_optional_runs_nothing(self):
        make_fake(self.bin, "python3", label="stub", silent=True)
        self.ok(self.launch("--optional", self.s))
        self.assertEqual(self.take_log(), [["probe", "stub"]])
        self.assertFalse(self.cache.exists())

    def test_silent_windowsapps_stub_is_rejected_for_the_next_one(self):
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python", label="stub", silent=True)
        make_fake(apps, "python3", label="good")
        self.dirs = [apps]
        win = {"OS": "Windows_NT"}
        self.ok(self.launch(self.s, env=win))
        self.assertEqual(self.take_log(),
                         [["probe", "stub"], ["probe", "good"], ["run", "good", self.s]])

    def test_silent_windowsapps_stub_alone_with_optional_runs_nothing(self):
        apps = self.bindir("apps", sub="WindowsApps")
        make_fake(apps, "python", label="stub", silent=True)
        self.dirs = [apps]
        self.ok(self.launch("--optional", self.s, env={"OS": "Windows_NT"}))
        self.assertEqual(self.take_log(), [["probe", "stub"]])

    def test_windows_home_comes_from_userprofile(self):
        make_fake(self.bin, "python3")
        home, profile = self.tmp / "home-var", self.tmp / "profile-var"
        home.mkdir()
        folder = profile / ".claude" / "synapse"
        folder.mkdir(parents=True)
        env = {"OS": "Windows_NT", "HOME": home, "USERPROFILE": profile}
        self.ok(self.launch(self.s, env=env, home=None))
        self.assertTrue((folder / "launcher-cache").is_file())
        self.assertEqual(list(home.iterdir()), [])


@unittest.skipIf(not POSIX, "needs a script path that starts with /")
class CygpathCacheTests(LauncherCase):
    def setUp(self):
        super().setUp()
        make_cygpath(self.bin)
        make_fake(self.bin, "python3", check_read=False)

    def path1(self):
        return [l for l in self.cache_lines() if l.startswith("path1\t")]

    def script_n(self, n):
        path = self.tmp / "work" / f"s{n}.py"
        path.write_text("#\n")
        return str(path)

    def test_script_path_with_a_tab_is_never_cached(self):
        odd = self.tmp / "work" / "a\tb.py"
        odd.write_text("#\n")
        for _ in range(2):
            self.ok(self.launch(str(odd)))
            self.assertEqual([e for e in self.take_log() if e[0] == "run"],
                             [["run", "python3", "W:" + str(odd)]])
        self.assertEqual(self.path1(), [])
        self.assertEqual(self.py1()[:2], ["py1", "3.12"])

    def test_path_lines_stop_at_sixteen(self):
        for n in range(20):
            self.ok(self.launch(self.script_n(n)))
        self.assertEqual(len(self.path1()), 16)

    def test_a_miss_drops_the_old_path_lines(self):
        for n in range(3):
            self.ok(self.launch(self.script_n(n)))
        self.assertEqual(len(self.path1()), 3)
        self.set_stamp(int(time.time()) - 90000)
        self.take_log()
        self.ok(self.launch(self.script_n(0)))
        self.assertEqual([e[1] for e in self.take_log() if e[0] == "cygpath"], [self.script_n(0)])
        self.assertEqual(len(self.path1()), 1)


class EnvironmentPassThroughTests(LauncherCase):
    """The launcher's own variables must not replace the user's: whatever the
    environment exports under a generic name reaches the interpreter unchanged."""

    NAMES = ("TARGET", "CACHE", "NOW", "TTL", "WINDOWS", "HOME_DIR", "HIT")

    def env_fake(self):
        fake = make_fake(self.bin, "python3")
        line = "printf 'env' >> \"$FAKE_ENV\"; " + "".join(
            f"printf '|%s' \"${{{n}-unset}}\" >> \"$FAKE_ENV\"; " for n in self.NAMES
        ) + "printf '\\n' >> \"$FAKE_ENV\"\n"
        text = fake.read_text().replace('if [ "$kind" = run ]; then', line + 'if [ "$kind" = run ]; then', 1)
        fake.write_bytes(text.encode())   # bytes: write_text would write CRLF on Windows

    def test_exported_generic_names_reach_the_interpreter_unchanged(self):
        self.env_fake()
        envfile = self.tmp / "env.log"
        odd = {n: f"odd-{n.lower()}" for n in self.NAMES}
        over = dict(odd, FAKE_ENV=envfile)
        expected = ["env", *odd.values()]
        for label in ("miss", "hit"):
            with self.subTest(label):
                self.ok(self.launch(self.s, env=over))
                log = self.take_log()
                self.assertEqual(log[-1][:2], ["run", "python3"])
                self.assertEqual("probe" in [e[0] for e in log], label == "miss", log)
                rows = [l.split("|") for l in envfile.read_text().splitlines()]
                envfile.unlink()
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual(row, expected)


class LastEntryAndHooksTests(LauncherCase):
    def test_the_last_py1_line_wins(self):
        # Forward slashes, as the launcher writes them (Windows would give backslashes).
        first = Path(make_fake(self.bin, "first-python")).as_posix()
        second = Path(make_fake(self.bin, "second-python")).as_posix()
        stamp = int(time.time())
        self.cache.write_bytes(
            f"py1\t3.12\t{stamp}\t{first}\t{first}\npy1\t3.12\t{stamp}\t{second}\t{second}\n".encode())
        self.ok(self.launch(self.s))
        self.assert_hit(self.take_log(), "second-python", self.s)

    def test_stop_hooks_have_15_seconds_and_every_py_file_goes_through_the_launcher(self):
        # test_hooks.HooksJsonShapeTests already pins the 16 commands and their shape.
        import json
        import re
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        stop = [h for g in hooks["Stop"] for h in g["hooks"]]
        self.assertTrue(stop)
        for h in stop:
            with self.subTest(command=h["command"]):
                self.assertEqual(h["timeout"], 15)
        scripts = 0
        for groups in hooks.values():
            for g in groups:
                for h in g["hooks"]:
                    if re.search(r"\.py\b", h["command"]):
                        scripts += 1
                        with self.subTest(command=h["command"]):
                            self.assertIn('bash "${CLAUDE_PLUGIN_ROOT}/lib/py.sh" ', h["command"])
        self.assertGreater(scripts, 0)


if __name__ == "__main__":
    unittest.main()
