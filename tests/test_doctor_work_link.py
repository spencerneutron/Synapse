import os
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import doctor


def run_check(root: Path):
    rep = doctor.Report()
    doctor.check_work_link(rep, root)
    return rep.items


class DoctorWorkLinkTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.root = self.tmp / "checkout"
        self.other = self.tmp / "other"
        self.root.mkdir()
        for name in ("current", "efforts"):
            (self.other / ".claude-work" / name).mkdir(parents=True)

    def link(self, at: Path, target: Path):
        try:
            os.symlink(target, at, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"cannot make a symlink: {e}")

    def assert_one_warning(self, rows, name):
        self.assertEqual([r["level"] for r in rows], ["warn"], rows)
        self.assertIn(name, rows[0]["detail"])
        self.assertIn("auto mode prompts", rows[0]["detail"])
        self.assertIn("synapse effort take <slug>", rows[0]["fix"])

    def test_real_folders_are_silent(self):
        self.assertEqual(run_check(self.root), [])   # no .claude-work at all
        for name in ("current", "efforts"):
            (self.root / ".claude-work" / name).mkdir(parents=True)
        self.assertEqual(run_check(self.root), [])

    def test_linked_claude_work_warns_once(self):
        self.link(self.root / ".claude-work", self.other / ".claude-work")
        self.assert_one_warning(run_check(self.root), ".claude-work")

    def test_linked_current_or_efforts_warns(self):
        (self.root / ".claude-work").mkdir()
        for name in ("current", "efforts"):
            with self.subTest(name=name):
                link = self.root / ".claude-work" / name
                self.link(link, self.other / ".claude-work" / name)
                self.assert_one_warning(run_check(self.root), name)
                link.unlink()

    def test_link_that_stays_inside_the_checkout_warns(self):
        (self.root / "plans").mkdir()
        self.link(self.root / ".claude-work", self.root / "plans")
        self.assert_one_warning(run_check(self.root), "plans")

    def test_linked_parent_folder_is_silent(self):
        (self.root / ".claude-work" / "current").mkdir(parents=True)
        self.link(self.tmp / "alias", self.tmp)
        self.assertEqual(run_check(self.tmp / "alias" / "checkout"), [])

    @unittest.skipUnless(os.name == "nt", "junctions are Windows only")
    def test_junction_warns(self):
        import _winapi
        _winapi.CreateJunction(str(self.other / ".claude-work"), str(self.root / ".claude-work"))
        self.assert_one_warning(run_check(self.root), ".claude-work")


if __name__ == "__main__":
    unittest.main()
