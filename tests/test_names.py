"""The two lines on how agents and sessions are named (nudge.py, part 11). Suggested, never enforced."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import LIB  # noqa: F401  (puts lib/synapse on the path)

import nudge
import paths

START = nudge.START_SESSION


class ShapeTests(unittest.TestCase):
    def test_accepted(self):
        for name in ("tool-load: deny rules", "tool-load (2): deny rules", "Cache: a 1h trial",
                     "éléves: noté", "Überprüfung: Regeln", "e\u0301te\u0301: plan", "проверка: правила",
                     "कीमत: जांच", "  release  notes :  draft ".replace(" :", ":")):
            with self.subTest(name=name):
                self.assertTrue(nudge.well_named(name))

    def test_short_words_cjk_and_full_width_colon(self):
        for name in ("CI: fix flakes", "UI: polish", "\u4e2d: \u4fee\u590d", "\u30ad: fix",
                     "cache\uff1atrial", "cache\uff1a trial"):
            with self.subTest(name=name):
                self.assertTrue(nudge.well_named(name))
        for name in ("T: x", "D1: x", "CI1 D2: x", "AB1: x", "cache\uff1a", "cache trial"):
            with self.subTest(name=name):
                self.assertFalse(nudge.well_named(name))

    def test_refused(self):
        for name in ("D1: x", "T: y", "B2 H3: run the tests", "Run the tests", "tool-load:deny rules",
                     "tool-load: ", ": deny rules", "1234: deny rules", "", "a: b: c"):
            with self.subTest(name=name):
                self.assertFalse(nudge.well_named(name))


class NameLineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, SYNAPSE_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def hook(self, tool="Agent", ti=None, sid="s1", event="PostToolUse", **extra):
        out = nudge.handle({"session_id": sid, "hook_event_name": event, "tool_name": tool,
                            "tool_input": ti, **extra})
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def agent(self, name, **kw):
        return self.hook(ti={"description": name}, **kw)

    def session(self, title, initiation="user_asked", **kw):
        return self.hook(START, {"title": title, "initiation": initiation}, **kw)

    def test_shape_line_once_per_session(self):
        self.assertEqual(self.agent("D1: x"), nudge.NAME_LINE)
        self.assertEqual(self.agent("T: y"), "")
        self.assertEqual(self.session("Fix the bug"), "")
        self.assertEqual(self.agent("D1: x", sid="s2"), nudge.NAME_LINE)

    def test_good_names_draw_nothing(self):
        self.assertEqual(self.agent("tool-load: deny rules"), "")
        self.assertEqual(self.agent("tool-load (2): deny rules"), "")
        self.assertEqual(self.session("tool-load: live check"), "")

    def test_repeat_line_once_across_agents_and_sessions(self):
        self.assertEqual(self.agent("tool-load: deny rules"), "")
        self.assertEqual(self.session("Tool-Load:  deny  RULES"), nudge.REPEAT_LINE)
        self.assertEqual(self.agent("tool-load: deny rules"), "")
        self.assertEqual(self.session("cache: trial", sid="s2"), "")
        self.assertEqual(self.hook("Task", {"description": "cache: trial"}, sid="s2"), nudge.REPEAT_LINE)

    def test_one_line_a_call_shape_first(self):
        self.assertEqual(self.agent("D1: x"), nudge.NAME_LINE)
        self.assertEqual(self.agent("D1: x"), nudge.REPEAT_LINE)

    def test_only_a_successful_start_of_the_main_session(self):
        self.assertEqual(self.agent("D1: x", agent_id="a1"), "")
        self.assertEqual(self.agent("D1: x", event="PostToolUseFailure"), "")
        self.assertEqual(self.session("D1: x", initiation="own_initiative"), "")
        self.assertEqual(self.session("D1: x", initiation="offer"), "")
        self.assertEqual(list(self.home.glob("state/context-*")), [])
        self.assertEqual(self.hook(START, {"title": "D1: x"}), nudge.NAME_LINE)   # no initiation: started

    def test_malformed_input(self):
        for ti in (None, "D1: x", [], {}, {"description": None}, {"description": 5}, {"description": ["D1"]},
                   {"description": "   "}, {"title": "D1: x"}):
            with self.subTest(ti=ti):
                self.assertEqual(self.hook(ti=ti), "")
        self.assertEqual(self.hook(START, {"description": "D1: x"}), "")
        self.assertEqual(self.agent("lone \ud800 surrogate: x"), "")

    def test_off_by_config(self):
        (self.home / "config.toml").write_text("[nudge]\nnames = false\n")
        self.assertEqual(self.agent("D1: x"), "")
        self.assertEqual(self.agent("D1: x"), "")
        self.assertFalse((self.home / "state").exists() and list((self.home / "state").glob("context-*name*")))

    def test_markers_are_plain_file_names_and_bounded(self):
        with mock.patch.object(nudge, "NAMES_KEPT", 3):
            for i in range(6):
                self.agent(f"tool-load: run {i}: a/b\\c")
        marks = [f.name for f in (self.home / "state").glob("context-s1.named-*")]
        self.assertEqual(len(marks), 3)
        for name in marks:
            self.assertRegex(name, r"\Acontext-s1\.named-[0-9a-f]{16}\Z")

    def test_prune_clears_an_old_sessions_names(self):
        self.agent("D1: x", sid="old")
        for f in (self.home / "state").glob("context-old.*"):
            os.utime(f, (1, 1))
        nudge.prune(paths, "new")
        self.assertEqual(list((self.home / "state").glob("context-old.*")), [])

    def test_a_broken_state_folder_draws_no_line_and_breaks_no_other(self):
        (self.home / "state").write_text("not a folder")
        self.assertEqual(self.agent("D1: x"), "")
        self.assertEqual(self.session("D1: x"), "")

    def test_a_marker_that_is_a_folder_does_not_raise(self):
        (self.home / "state" / "context-s1.name-hint").mkdir(parents=True)
        self.assertEqual(self.agent("D1: x"), "")

    def test_start_session_changes_no_counter(self):
        for _ in range(4):
            self.hook("Bash", {"command": "ls"})
        count = paths.nudge_state("s1")
        self.session("tool-load: deny rules")
        self.assertEqual(count.stat().st_size, 4)
        self.assertEqual(list(count.parent.glob("context-s1.briefs")), [])
        self.assertIn("5 hands-on calls", self.hook("Bash", {"command": "ls"}))

    def test_other_lines_come_out_beside_it(self):
        with mock.patch("continuation.context_nudge", return_value="OTHER LINE"):
            self.assertEqual(self.agent("D1: x"), "OTHER LINE\n" + nudge.NAME_LINE)
        with \
                mock.patch("gate._marker", side_effect=OSError), \
                mock.patch("continuation.context_nudge", return_value="OTHER LINE"):
            self.assertEqual(self.agent("T: y"), "OTHER LINE")


if __name__ == "__main__":
    unittest.main()
