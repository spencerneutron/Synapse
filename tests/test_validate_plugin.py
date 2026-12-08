"""tools/validate-plugin.sh allows exactly one known warning under --strict.

A fake `claude` script stands in for the CLI. Env vars set its output text
file, its --strict exit code and its plain-run exit code.
"""

import helpers  # noqa: F401  (isolated home first)

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "validate-plugin.sh"
BASH = shutil.which("bash")

FAKE = """#!/usr/bin/env bash
if [ "$2" = "validate" ] && [ "${4:-}" = "--strict" ]; then
  cat "$FAKE_OUT"
  exit "$FAKE_STRICT_RC"
fi
exit "$FAKE_PLAIN_RC"
"""

BIN = ("  \u276f bin: claude.ai refuses a plugin with files in its bin/ folder, "
       "though Claude Code loads it. To publish there, move the files to "
       "another folder and run them by path.")
OTHER = "  \u276f skills: invented warning for a test"
TAIL = """
Provides:

  \u276f hooks: SessionStart command "run.sh"
  \u276f skills: demo

Hosts not read for: hooks (1), skills (1), bin (1)
"""


def report(count, lines):
    head = "Validating plugin: /some/dir\n\n"
    if count is None:
        return head + "Something went wrong.\n" + TAIL
    word = "warning" if count == 1 else "warnings"
    body = "\n\n".join(lines)
    return (head + "\u26a0 Found %d %s:\n\n%s\n" % (count, word, body) + TAIL
            + "\n\u2718 Validation failed (--strict treats warnings as errors)\n")


@unittest.skipIf(sys.platform == "win32", "bash script, run on POSIX")
@unittest.skipUnless(BASH, "bash not found")
class ValidatePluginTests(unittest.TestCase):
    def run_script(self, text, strict_rc, plain_rc=0):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fake = d / "claude"
            fake.write_text(FAKE)
            fake.chmod(0o755)
            out = d / "out.txt"
            out.write_text(text, encoding="utf-8")
            env = dict(os.environ)
            env["PATH"] = str(d) + os.pathsep + env.get("PATH", "")
            env["FAKE_OUT"] = str(out)
            env["FAKE_STRICT_RC"] = str(strict_rc)
            env["FAKE_PLAIN_RC"] = str(plain_rc)
            return subprocess.run([BASH, str(SCRIPT)], env=env,
                                  capture_output=True, text=True,
                                  encoding="utf-8")

    def test_strict_passes(self):
        self.assertEqual(self.run_script("ok\n", 0).returncode, 0)

    def test_only_bin_warning_passes(self):
        r = self.run_script(report(1, [BIN]), 1)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_bin_plus_other_warning_fails(self):
        r = self.run_script(report(2, [BIN, OTHER]), 1)
        self.assertEqual(r.returncode, 1)
        self.assertIn("invented warning for a test", r.stderr)

    def test_other_warning_only_fails(self):
        r = self.run_script(report(1, [OTHER]), 1)
        self.assertEqual(r.returncode, 1)

    def test_error_fails(self):
        r = self.run_script(report(1, [BIN]), 1, plain_rc=1)
        self.assertEqual(r.returncode, 1)

    def test_no_warning_block_fails(self):
        r = self.run_script(report(None, []), 1)
        self.assertEqual(r.returncode, 1)

    def test_declared_count_mismatch_fails(self):
        r = self.run_script(report(2, [BIN]), 1)
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
