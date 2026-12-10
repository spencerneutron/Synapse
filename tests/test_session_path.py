"""SessionStart (core call) appends one PATH line for scripts/ to $CLAUDE_ENV_FILE.

The line prepends the folder, so the last line written wins when a resumed session
holds an older version's line; it is skipped only when it is the file's last line.

Fixtures are written as bytes (no CRLF). Paths are compared inside bash, since a
Windows Python cannot read a /c/... path. zsh runs only where it exists.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT
from test_hooks import BASH

HOOK_SRC = ROOT / "hooks" / "session_start.sh"
CORE = (ROOT / "hooks" / "context" / "core.json").read_bytes()
ZSH = shutil.which("zsh")

# Source the env file, then print what `synapse` resolves to next to what it should.
CHECK = r"""
p() { if command -v cygpath >/dev/null 2>&1; then cygpath -u "$1"; else printf '%s' "$1"; fi; }
. "$(p "$ENVF")"
got="$(command -v synapse)"
want="$(cd "$(p "$SCRIPTS")" && pwd)/synapse"
[ "$got" -ef "$want" ] || { printf 'got [%s] want [%s]\n' "$got" "$want" >&2; exit 1; }
"""


def make_plugin(parent: Path, name: str = "plugin") -> Path:
    """A copy of the hook with a stub scripts/synapse, as laid out in the repo."""
    root = parent / name
    (root / "hooks" / "context").mkdir(parents=True)
    (root / "scripts").mkdir()
    shutil.copy(HOOK_SRC, root / "hooks" / "session_start.sh")
    (root / "hooks" / "context" / "core.json").write_bytes(CORE)
    stub = root / "scripts" / "synapse"
    stub.write_bytes(b"#!/bin/sh\necho stub\n")
    stub.chmod(0o755)
    return root


def run_hook(root: Path, arg: str | None, env_file, cwd=None, timeout=None):
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_ENV_FILE"}
    if env_file is not None:
        env["CLAUDE_ENV_FILE"] = str(env_file)
    script = str(root / "hooks" / "session_start.sh") if cwd is None else "session_start.sh"
    cmd = [BASH, script] + ([arg] if arg else [])
    return subprocess.run(cmd, env=env, capture_output=True, cwd=cwd, timeout=timeout)


def source_check(shell: str, envf: Path, scripts: Path):
    # No PATH cleaning: the line prepends, so ours wins over an installed Synapse too.
    env = dict(os.environ, ENVF=str(envf), SCRIPTS=str(scripts))
    return subprocess.run([shell, "-c", CHECK], env=env, capture_output=True, text=True)


@unittest.skipUnless(BASH, "bash (Git Bash on Windows) not available")
class SessionPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = make_plugin(self.tmp)
        self.envf = self.tmp / "envfile"

    def lines(self, envf=None):
        data = (envf or self.envf).read_bytes()
        return data.split(b"\n")

    def test_appends_exactly_one_line_and_is_idempotent(self):
        for _ in range(3):
            out = run_hook(self.root, "core", self.envf)
            self.assertEqual(out.returncode, 0)
        data = self.envf.read_bytes()
        self.assertEqual(data.count(b"\n"), 1, data)
        self.assertTrue(data.startswith(b'export PATH="'), data)
        self.assertTrue(data.endswith(b'/scripts:$PATH"\n'), data)

    def test_default_argument_is_core(self):
        run_hook(self.root, None, self.envf)
        self.assertEqual(self.envf.read_bytes().count(b"\n"), 1)

    def test_sourcing_puts_synapse_on_path_in_bash(self):
        run_hook(self.root, "core", self.envf)
        res = source_check(BASH, self.envf, self.root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(ZSH, "zsh not available")
    def test_sourcing_puts_synapse_on_path_in_zsh(self):
        run_hook(self.root, "core", self.envf)
        res = source_check(ZSH, self.envf, self.root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_stdout_is_core_json_whatever_the_variable(self):
        bad = self.tmp / "no" / "such" / "dir" / "envfile"
        for env_file in (None, self.envf, bad):
            out = run_hook(self.root, "core", env_file)
            self.assertEqual(out.returncode, 0, env_file)
            self.assertEqual(out.stdout, CORE, env_file)
        self.assertFalse(bad.exists())

    def test_env_file_that_is_a_directory_changes_nothing(self):
        d = self.tmp / "adir"
        d.mkdir()
        out = run_hook(self.root, "core", d)
        self.assertEqual((out.returncode, out.stdout), (0, CORE))

    def test_missing_scripts_folder_writes_nothing(self):
        shutil.rmtree(self.root / "scripts")
        out = run_hook(self.root, "core", self.envf)
        self.assertEqual((out.returncode, out.stdout), (0, CORE))
        self.assertFalse(self.envf.exists())

    def test_file_without_trailing_newline_gets_its_own_line(self):
        self.envf.write_bytes(b"export FOO=1")
        run_hook(self.root, "core", self.envf)
        run_hook(self.root, "core", self.envf)
        parts = self.lines()
        self.assertEqual(parts[0], b"export FOO=1")
        self.assertTrue(parts[1].startswith(b'export PATH="'))
        self.assertEqual(parts[2:], [b""])

    def test_existing_content_is_preserved(self):
        before = b"export A=1\nexport B='two words'\n"
        self.envf.write_bytes(before)
        run_hook(self.root, "core", self.envf)
        self.assertTrue(self.envf.read_bytes().startswith(before))
        self.assertEqual(self.envf.read_bytes().count(b"\n"), 3)

    def test_existing_line_without_newline_is_not_doubled(self):
        run_hook(self.root, "core", self.envf)
        self.envf.write_bytes(self.envf.read_bytes().rstrip(b"\n"))
        run_hook(self.root, "core", self.envf)
        self.assertEqual(self.envf.read_bytes().count(b"export PATH="), 1)

    def test_platform_call_writes_nothing(self):
        out = run_hook(self.root, "platform", self.envf)
        self.assertEqual(out.returncode, 0)
        self.assertFalse(self.envf.exists())
        self.envf.write_bytes(b"keep\n")
        run_hook(self.root, "platform", self.envf)
        self.assertEqual(self.envf.read_bytes(), b"keep\n")

    def test_unknown_call_writes_nothing(self):
        run_hook(self.root, "nope", self.envf)
        self.assertFalse(self.envf.exists())

    def test_plugin_root_with_a_space(self):
        root = make_plugin(self.tmp, "with space")
        run_hook(root, "core", self.envf)
        res = source_check(BASH, self.envf, root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_plugin_root_with_shell_metacharacters(self):
        name = "a$b" if sys.platform == "win32" else 'a$b"c`d\\e'
        root = make_plugin(self.tmp, name)
        run_hook(root, "core", self.envf)
        res = source_check(BASH, self.envf, root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)
        if ZSH:
            self.envf.unlink()
            run_hook(root, "core", self.envf)
            res = source_check(ZSH, self.envf, root / "scripts")
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_backslash_directly_before_a_quote(self):
        if sys.platform == "win32":
            self.skipTest("a backslash or quote cannot be in a Windows folder name")
        root = make_plugin(self.tmp, 'a\\"b')
        run_hook(root, "core", self.envf)
        res = source_check(BASH, self.envf, root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)
        if ZSH:
            self.envf.unlink()
            run_hook(root, "core", self.envf)
            self.assertEqual(source_check(ZSH, self.envf, root / "scripts").returncode, 0)

    def test_folder_with_a_colon_or_newline_writes_nothing(self):
        if sys.platform == "win32":
            self.skipTest("':' and newline cannot be in a Windows folder name")
        for name in ("a:b", "a\nb"):
            root = make_plugin(self.tmp, name)
            out = run_hook(root, "core", self.envf)
            self.assertEqual((out.returncode, out.stdout), (0, CORE), name)
            self.assertFalse(self.envf.exists(), name)

    def test_relative_script_path_without_a_slash(self):
        # bash session_start.sh run from hooks/: BASH_SOURCE has no slash. The real
        # backslash form ('bash C:\\...\\session_start.sh') cannot run here and stays untested.
        out = run_hook(self.root, "core", self.envf, cwd=self.root / "hooks")
        self.assertEqual((out.returncode, out.stdout), (0, CORE))
        res = source_check(BASH, self.envf, self.root / "scripts")
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_two_versions_share_one_env_file_and_the_last_written_wins(self):
        v1 = make_plugin(self.tmp, "v1")
        v2 = make_plugin(self.tmp, "v2")
        run_hook(v1, "core", self.envf)
        run_hook(v2, "core", self.envf)
        self.assertEqual(source_check(BASH, self.envf, v2 / "scripts").returncode, 0)
        self.assertNotEqual(source_check(BASH, self.envf, v1 / "scripts").returncode, 0)
        run_hook(v1, "core", self.envf)          # a rollback
        self.assertEqual(source_check(BASH, self.envf, v1 / "scripts").returncode, 0)
        self.assertEqual(self.envf.read_bytes().count(b"\n"), 3)
        run_hook(v1, "core", self.envf)          # same version again
        self.assertEqual(self.envf.read_bytes().count(b"\n"), 3)

    def test_same_line_earlier_in_the_file_is_added_again_when_not_last(self):
        v1 = make_plugin(self.tmp, "v1")
        v2 = make_plugin(self.tmp, "v2")
        for r in (v1, v2, v1, v2):
            run_hook(r, "core", self.envf)
        self.assertEqual(self.envf.read_bytes().count(b"\n"), 4)

    def test_crlf_env_file_does_not_grow(self):
        run_hook(self.root, "core", self.envf)
        self.envf.write_bytes(b"export A=1\r\n" + self.envf.read_bytes().replace(b"\n", b"\r\n") + b"\r\n")
        before = self.envf.read_bytes()
        run_hook(self.root, "core", self.envf)
        self.assertEqual(self.envf.read_bytes(), before)

    def test_trailing_blank_lines_do_not_hide_the_last_line(self):
        run_hook(self.root, "core", self.envf)
        self.envf.write_bytes(self.envf.read_bytes() + b"\n\n")
        before = self.envf.read_bytes()
        run_hook(self.root, "core", self.envf)
        self.assertEqual(self.envf.read_bytes(), before)

    def test_symlink_env_file_is_not_written(self):
        target = self.tmp / "target"
        target.write_bytes(b"keep\n")
        link = self.tmp / "link"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        out = run_hook(self.root, "core", link)
        self.assertEqual((out.returncode, out.stdout), (0, CORE))
        self.assertEqual(target.read_bytes(), b"keep\n")

    @unittest.skipIf(sys.platform == "win32", "no /dev/stdout")
    def test_dev_stdout_env_file_leaves_stdout_the_json(self):
        out = run_hook(self.root, "core", "/dev/stdout", timeout=20)
        self.assertEqual((out.returncode, out.stdout), (0, CORE))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs")
    def test_fifo_env_file_does_not_hang(self):
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        out = run_hook(self.root, "core", fifo, timeout=20)
        self.assertEqual((out.returncode, out.stdout), (0, CORE))


class RepoLayoutTests(unittest.TestCase):
    """The CLI lives in scripts/ alone; a top-level bin/ makes claude.ai refuse the plugin."""

    def git_files(self, *args):
        git = shutil.which("git")
        if not git or not (ROOT / ".git").exists():
            self.skipTest("git checkout not available")
        out = subprocess.run([git, "-C", str(ROOT), "ls-files", *args], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.splitlines()

    def test_no_top_level_bin(self):
        self.assertFalse((ROOT / "bin").exists())
        self.assertEqual(self.git_files("bin"), [])

    def test_scripts_holds_only_synapse(self):
        self.assertEqual(sorted(p.name for p in (ROOT / "scripts").iterdir()), ["synapse"])
        self.assertEqual(self.git_files("scripts"), ["scripts/synapse"])

    def test_synapse_is_executable_in_git(self):
        rows = self.git_files("-s", "scripts/synapse")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].startswith("100755 "), rows)


if __name__ == "__main__":
    unittest.main()
