"""tools/check-lengths.py: our own length limits warn and never fail."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "check-lengths.py"

spec = importlib.util.spec_from_file_location("check_lengths", SCRIPT)
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)

HEAD = "---\nname: x\n---\n"


class CheckLengthsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "agents").mkdir()
        (self.root / "instructions").mkdir()
        for name in cl.SOURCES:
            self.write(f"instructions/{name}.md", "x")
        self.role("newrole", 10)     # never one with a limit of its own

    def write(self, path, text):
        (self.root / path).write_text(text, encoding="utf-8")

    def role(self, name, size):
        self.write(f"agents/{name}.md", HEAD + "x" * size)

    def run_check(self, actions=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cl, "ROOT", self.root), mock.patch.dict(os.environ), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("GITHUB_ACTIONS", None)     # CI sets it
            if actions is not None:
                os.environ["GITHUB_ACTIONS"] = actions
            code = cl.main([])
        return code, out.getvalue(), err.getvalue()

    def body_message(self, size, limit):
        return (f"{size} characters, {size - limit + 1} over our own limit (body under {limit}, "
                "frontmatter not counted). A warning only; the limits are in tools/check-lengths.py")

    def test_under_at_and_over_the_limit(self):
        limit = cl.BODY_LIMIT
        for size in (limit - 1, limit, limit + 500):
            with self.subTest(size=size):
                self.role("newrole", size)
                code, out, err = self.run_check()
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"agents/newrole.md: {size} characters (limit: body under {limit}, "
                              "frontmatter not counted)\n", out)
                if size < limit:
                    self.assertNotIn("warning", out)
                else:
                    self.assertIn(f"warning: agents/newrole.md: {self.body_message(size, limit)}\n", out)
                    self.assertNotIn("::", out)

    def test_a_role_with_its_own_limit(self):
        limit = cl.BODY_LIMIT + 100
        with mock.patch.dict(cl.BODY_LIMIT_OVERRIDE, {"newrole": limit}):
            self.role("newrole", limit - 1)
            self.assertNotIn("warning", self.run_check()[1])
            self.role("newrole", limit)
            self.assertIn(f"warning: agents/newrole.md: {self.body_message(limit, limit)}\n",
                          self.run_check()[1])

    def test_instructions_over_the_headroom(self):
        self.write("instructions/core.md", "x" * cl.HEADROOM)
        self.assertNotIn("warning", self.run_check()[1])
        self.write("instructions/core.md", "x" * (cl.HEADROOM + 1))
        code, out, _ = self.run_check()
        self.assertEqual(code, 0)
        self.assertIn(f"warning: instructions/core.md: {cl.HEADROOM + 1} characters, 1 over our own limit "
                      f"(at most {cl.HEADROOM}). A warning only; the limit is HEADROOM in "
                      "tools/build_context.py\n", out)

    def test_annotation_under_github_actions(self):
        size = cl.BODY_LIMIT + 500
        self.role("newrole", size)
        code, out, _ = self.run_check(actions="true")
        self.assertEqual(code, 0)
        self.assertIn("\n::warning file=agents/newrole.md,line=1,title=Over the length limit::"
                      f"agents/newrole.md: {self.body_message(size, cl.BODY_LIMIT)}\n", out)
        self.assertNotIn("::warning", self.run_check(actions="false")[1])

    def test_escaping(self):
        self.assertEqual(cl.escape("5%\r\n: ,"), "5%25%0D%0A: ,")
        self.assertEqual(cl.escape("5%\r\n: ,", prop=True), "5%25%0D%0A%3A %2C")
        self.assertEqual(cl.warning("a,b:%.md", "1%", True),
                         "::warning file=a%2Cb%3A%25.md,line=1,title=Over the length limit::a,b:%25.md: 1%25")

    def test_missing_file(self):
        (self.root / "instructions" / "core.md").unlink()
        code, _, err = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("error: cannot read instructions/core.md", err)

    def test_unreadable_file(self):
        (self.root / "agents" / "newrole.md").write_bytes(b"\xff")
        code, _, err = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("error: cannot read agents/newrole.md", err)

    def test_no_role_files(self):
        (self.root / "agents" / "newrole.md").unlink()
        code, _, err = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("no role files", err)

    def test_role_without_frontmatter(self):
        for text in ("body\n", "---\nname: x\n"):
            with self.subTest(text=text):
                self.write("agents/newrole.md", text)
                code, _, err = self.run_check()
                self.assertEqual(code, 1)
                self.assertIn("error: agents/newrole.md has no frontmatter", err)

    def test_the_repo_passes(self):
        proc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("agents/deputy.md: ", proc.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
