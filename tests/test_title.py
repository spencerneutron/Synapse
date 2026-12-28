"""The effort's name in front of the session's title (nudge.py, part 12)."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import LIB  # noqa: F401  (puts lib/synapse on the path)

import effort
import nudge
import paths
from test_nudge import make_effort, run

_opened = None   # a list while opens are counted; an audit hook cannot be removed


def _audit(event, args):
    if _opened is not None and event == "open":
        _opened.append(str(args[0]))


sys.addaudithook(_audit)


class PrefixTests(unittest.TestCase):
    def test_prefix(self):
        for slug, want in (("shipper-api-overhaul", "shipper api overhaul: "),
                           ("cache", "cache: "),
                           ("abcdefghij-klmnopqrst-uv", "abcdefghij klmnopqrst uv: "),
                           ("abcdefghij-klmnopqrst-uvw", "abcdefghij klmnopqrst: "),
                           ("a" * 40, "a" * 24 + ": "),
                           ("a" * 30 + "-b", "a" * 24 + ": "),
                           ("a--b", "a b: ")):
            with self.subTest(slug=slug):
                self.assertEqual(nudge.title_prefix(slug), want)


class TitleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.proj = Path(tmp.name) / "proj"
        self.home.mkdir()
        self.proj.mkdir()
        env = mock.patch.dict(os.environ, SYNAPSE_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        make_effort(self.proj, "shipper-api-overhaul")
        make_effort(self.proj, "cache-trial")

    def bind(self, slug="shipper-api-overhaul", sid="s1"):
        effort.bind(sid, self.proj, slug)

    def prompt(self, title=None, text="go", sid="s1"):
        data = {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": text, "cwd": str(self.proj)}
        if title is not None:
            data["session_title"] = title
        out = nudge.handle(data)
        return json.loads(out)["hookSpecificOutput"] if out else {}

    def title(self, *args, **kw):
        return self.prompt(*args, **kw).get("sessionTitle")

    def state(self, sid="s1"):
        return json.loads(paths.effort_state(sid).read_text("utf-8"))

    def marker(self, sid="s1"):
        return paths.context_state(sid).with_name(f"context-{sid}.title")

    def close(self, slug):
        meta = paths.effort_file(self.proj, slug)
        meta.write_text(json.dumps({"slug": slug, "status": "done"}), "utf-8")

    def test_first_rename_then_silent(self):
        self.bind()
        self.assertEqual(self.title("Fix the retry logic"), "shipper api overhaul: Fix the retry logic")
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")
        out = self.prompt("shipper api overhaul: Fix the retry logic")
        self.assertNotIn("sessionTitle", out)
        self.assertIsNone(self.title("My own name"))

    def test_change_of_effort_swaps_the_prefix(self):
        self.bind()
        old = self.title("Fix it")
        self.bind("cache-trial")
        self.assertEqual(self.title(old), "cache trial: Fix it")

    def test_close_then_a_new_effort_does_not_stack(self):
        self.bind()
        old = self.title("Fix it")
        self.close("shipper-api-overhaul")
        out = self.prompt(old)
        self.assertIn("is closed", out["additionalContext"])
        self.assertNotIn("sessionTitle", out)
        self.assertFalse(paths.effort_state("s1").exists())
        self.bind("cache-trial")
        self.assertEqual(self.title(old), "cache trial: Fix it")

    def test_same_effort_again_leaves_the_users_name(self):
        self.bind()
        self.title("Fix it")
        self.bind()
        self.assertNotIn("titled", self.state())
        self.assertIsNone(self.title("My own name"))
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")

    def test_already_prefixed_is_only_marked(self):
        self.bind()
        self.assertIsNone(self.title("shipper api overhaul: Fix it"))
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")
        self.bind("cache-trial")
        self.assertEqual(self.title("shipper api overhaul: Fix it"), "cache trial: Fix it")

    def test_old_prefix_before_the_new_one_is_dropped(self):
        self.bind()
        self.title("Fix it")
        self.bind("cache-trial")
        self.assertEqual(self.title("shipper api overhaul: cache trial: Fix it"), "cache trial: Fix it")

    def test_a_title_that_names_the_effort_is_not_prefixed(self):
        make_effort(self.proj, "tool-load")
        make_effort(self.proj, "alpha-work")
        make_effort(self.proj, "abcdefghij-klmnopqrst-uvw")
        for n, (slug, title) in enumerate((("tool-load", "tool-load: deny rules"),
                                           ("tool-load", "Tool  Load (2): deny rules"),
                                           ("alpha-work", "Alpha work: fix"),
                                           ("abcdefghij-klmnopqrst-uvw", "abcdefghij klmnopqrst uvw: fix"),
                                           ("abcdefghij-klmnopqrst-uvw", "abcdefghij klmnopqrst: fix"))):
            with self.subTest(title=title):
                self.bind(slug, sid=f"n{n}")
                self.assertIsNone(self.title(title, sid=f"n{n}"))
                self.assertEqual(self.state(f"n{n}")["titled"], slug)
        self.bind("tool-load")
        self.assertEqual(self.title("Note: deny rules"), "tool load: Note: deny rules")

    def test_a_users_name_is_left_alone_on_a_change_of_effort(self):
        self.bind()
        self.title("Fix it")
        for slug in ("cache-trial", "shipper-api-overhaul", "cache-trial"):
            self.bind(slug)
            self.assertIsNone(self.title("My own name"), slug)
            self.assertEqual(self.state()["titled"], slug)

    def test_without_a_mark_another_efforts_name_makes_way(self):
        closed = paths.closed_dir(self.proj)
        for folder in ("2026-01-02-0304-old-work", "2026-01-02-0304-v2-migration-v2",
                       "2026-01-02-0304-done-thing-2"):
            (closed / folder).mkdir(parents=True)
        for n, head in enumerate(("shipper api overhaul", "old work", "v2 migration", "done thing")):
            with self.subTest(head=head):
                self.bind("cache-trial", sid=f"f{n}")
                self.assertEqual(self.title(f"{head}: Fix it", sid=f"f{n}"), "cache trial: Fix it")

    def test_without_a_mark_only_the_exact_text_makes_way(self):
        make_effort(self.proj, "docs")
        make_effort(self.proj, "release")
        for n, head in enumerate(("DOCS", "Docs", "shipper-api-overhaul", "shipper api overhaul (3)")):
            with self.subTest(head=head):
                self.bind("release", sid=f"e{n}")
                self.assertEqual(self.title(f"{head}: my own name", sid=f"e{n}"), f"release: {head}: my own name")

    def test_a_title_that_is_only_the_efforts_name(self):
        make_effort(self.proj, "shipper-api")
        self.bind("shipper-api")
        self.assertIsNone(self.title("Shipper API"))
        self.assertEqual(self.state()["titled"], "shipper-api")
        self.bind("cache-trial")
        new = self.title("Shipper API")
        self.assertEqual(new, "cache trial: Shipper API")
        self.bind()
        self.assertEqual(self.title(new), "shipper api overhaul: Shipper API")
        self.bind("shipper-api", sid="s2")
        self.assertIsNone(self.title("Shipper API", sid="s2"))
        self.bind("cache-trial", sid="s2")
        self.assertIsNone(self.title("Shipper API rework", sid="s2"))

    def transcript(self, *lines):
        f = self.home.parent / "t.jsonl"
        f.write_text("".join((x if isinstance(x, str) else json.dumps(x, separators=(",", ":"))) + "\n"
                             for x in lines), "utf-8")
        return f

    def ai(self, title):
        return {"type": "ai-title", "aiTitle": title, "sessionId": "s1"}

    def from_transcript(self, path, title=None):
        data = {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "go",
                "cwd": str(self.proj), "transcript_path": str(path)}
        if title is not None:
            data["session_title"] = title
        return json.loads(nudge.handle(data))["hookSpecificOutput"].get("sessionTitle")

    def test_the_generated_name_comes_from_the_transcript(self):
        filler = {"type": "user", "message": {"content": "x" * 100_000}}
        f = self.transcript(self.ai("Old name"), self.ai("Fix the retry logic"), filler,
                            '{"type":"ai-title","aiTitle":"half')
        self.bind()
        self.assertEqual(self.from_transcript(f, "  "), "shipper api overhaul: Fix the retry logic")

    def test_a_generated_name_is_one_clean_line(self):
        f = self.transcript(self.ai("Fix \x1b[31mthe\n retry\tlogic " + "x" * 5000))
        self.bind()
        title = self.from_transcript(f)
        self.assertTrue(title.startswith("shipper api overhaul: Fix [31mthe retry logic xxx"), title[:80])
        self.assertLess(len(title), 250)

    def test_no_generated_name_counts_a_try(self):
        self.bind()
        for path in (self.home / "missing.jsonl", self.home,
                     self.transcript(self.ai("Older"), self.ai(5))):
            self.assertNotIn("titled", self.state())
            self.assertIsNone(self.from_transcript(path))
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")

    def test_transcript_reads(self):
        global _opened
        f = self.transcript({"type": "user"})

        def opens(title):
            global _opened
            _opened = []
            try:
                self.from_transcript(f, title)
                return _opened.count(str(f))
            finally:
                _opened = None

        def reads(title=None):   # beyond the opens the prompt makes without the title code
            with mock.patch.object(nudge, "effort_title", lambda *a: ""):
                base = opens(title)
            return opens(title) - base

        self.bind()
        self.assertEqual([reads() for _ in range(5)], [1, 1, 1, 0, 0])
        self.bind("cache-trial")
        self.assertEqual(reads("Fix it"), 0)   # the desktop app passes the title

    def test_marking_done_again_keeps_the_marker(self):
        self.bind()
        new = self.title("Fix it")
        os.utime(self.marker(), (time.time() - 85 * 86400,) * 2)
        self.bind()
        self.assertIsNone(self.title("My own name"))
        self.assertLess(time.time() - self.marker().stat().st_mtime, 60)
        self.assertTrue(new)

    def test_prune_sets_a_kept_markers_time_only_when_it_differs(self):
        self.bind()
        self.title("Fix it")
        os.utime(self.marker(), (time.time() - 30 * 86400,) * 2)
        with mock.patch.object(os, "utime") as utime:
            nudge.prune(paths, "other")
        utime.assert_not_called()

    def test_old_marker_outlives_the_binding(self):
        self.bind()
        new = self.title("Fix it")
        old = time.time() - 30 * 86400
        for f in (self.home / "state").iterdir():
            os.utime(f, (old, old))
        nudge.prune(paths, "other")
        self.assertFalse(paths.effort_state("s1").exists())
        self.assertTrue(self.marker().exists())
        self.assertEqual(list((self.home / "state").glob("context-s1.*")), [self.marker()])
        self.bind()
        self.assertIsNone(self.title("My own name"))
        self.assertTrue(new)
        old = time.time() - 91 * 86400
        os.utime(self.marker(), (old, old))
        nudge.prune(paths, "other")
        self.assertFalse(self.marker().exists())

    def test_marker_idle_time_is_the_sessions(self):
        self.bind()
        self.title("Fix it")
        then = time.time()
        os.utime(self.marker(), (then - 100 * 86400,) * 2)
        other = paths.context_state("s1")
        other.write_text("{}", "utf-8")
        os.utime(other, (then - 30 * 86400,) * 2)
        nudge.prune(paths, "other")
        self.assertTrue(self.marker().exists())
        self.assertLess(abs(self.marker().stat().st_mtime - (then - 30 * 86400)), 5)

    def test_tries_belong_to_an_effort(self):
        self.bind()
        self.assertIsNone(self.title())
        self.assertIsNone(self.title())
        self.bind("cache-trial")
        self.assertIsNone(self.title())
        self.assertNotIn("titled", self.state())
        self.assertIsNone(self.title())
        self.assertNotIn("titled", self.state())
        self.assertIsNone(self.title())
        self.assertEqual(self.state()["titled"], "cache-trial")
        self.bind("cache-trial")
        self.assertIsNone(self.title())
        self.assertNotIn("titled", self.state())
        self.assertEqual(self.title("Fix it"), "cache trial: Fix it")

    def test_a_name_at_the_second_prompt(self):
        self.bind()
        self.assertIsNone(self.title())
        self.assertNotIn("titled", self.state())
        self.assertEqual(self.title("Fix it"), "shipper api overhaul: Fix it")

    def test_no_title_three_times_then_never_again(self):
        self.bind()
        for title in (None, "   ", 5):
            self.assertNotIn("titled", self.state())
            self.assertIsNone(self.title(title))
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")
        self.assertIsNone(self.title("Fix it"))

    def test_machine_prompt(self):
        self.bind()
        hand_in = "<task-notification><task-id>a</task-id></task-notification>"
        self.assertIsNone(self.title("Fix it", text=hand_in))
        self.assertNotIn("titled", self.state())
        self.assertFalse(self.marker().exists())

    def test_no_effort_and_closed_effort(self):
        self.assertIsNone(self.title("Fix it"))
        self.bind()
        self.close("shipper-api-overhaul")
        self.assertIsNone(self.title("Fix it"))
        self.assertFalse(self.marker().exists())

    def test_binding_of_another_project(self):
        effort.bind("s1", self.proj.parent / "elsewhere", "cache-trial")
        self.assertIsNone(self.title("Fix it"))
        self.assertNotIn("titled", self.state())

    def test_off_switch(self):
        (self.home / "config.toml").write_text("[nudge]\ntitle = false\n")
        self.bind()
        self.assertIsNone(self.title("Fix it"))
        self.assertNotIn("titled", self.state())
        self.assertFalse(self.marker().exists())

    def test_bad_config(self):
        (self.home / "config.toml").write_text("[nudge]\ntitle = 3\n")
        self.bind()
        self.assertEqual(nudge.effort_title(paths, "s1", {"cwd": str(self.proj), "session_title": "Fix it"},
                                            self.state()), "")

    def test_unreadable_state(self):
        for content in (b"{", b"[1]", b"\xff"):
            with self.subTest(content=content):
                self.bind()
                paths.effort_state("s1").write_bytes(content)
                self.assertIsNone(self.title("Fix it"))

    def test_unreadable_marker(self):
        self.bind()
        for content in (b"{", b"[1]", b"\xff"):
            with self.subTest(content=content):
                self.marker().write_bytes(content)
                out = self.prompt("Fix it")
                self.assertNotIn("sessionTitle", out)
                self.assertIn("additionalContext", out)
        self.marker().unlink()
        self.marker().mkdir()
        self.assertIsNone(self.title("Fix it"))

    def test_a_failing_marker_write_returns_no_title(self):
        self.bind()
        with mock.patch.object(effort, "_write_text", side_effect=OSError("read-only")):
            out = self.prompt("Fix it")
        self.assertNotIn("sessionTitle", out)
        self.assertIn("additionalContext", out)

    def test_a_failing_binding_write_still_renames(self):
        self.bind()
        write = effort._write_text

        def fail(path, text):
            if not path.name.endswith(".title"):
                raise OSError("locked")
            write(path, text)

        with mock.patch.object(effort, "_write_text", fail):
            new = self.title("Fix it")
        self.assertEqual(new, "shipper api overhaul: Fix it")
        self.assertNotIn("titled", self.state())
        self.assertIsNone(self.title(new))
        self.assertEqual(self.state()["titled"], "shipper-api-overhaul")

    def test_a_binding_made_meanwhile_is_kept(self):
        self.bind()
        write = effort._write_text

        def rebind(path, text):
            write(path, text)
            if path.name.endswith(".title"):
                with mock.patch.object(effort, "_write_text", write):
                    self.bind("cache-trial")

        with mock.patch.object(effort, "_write_text", rebind):
            self.assertEqual(self.title("Fix it"), "shipper api overhaul: Fix it")
        self.assertEqual(self.state()["slug"], "cache-trial")
        self.assertNotIn("titled", self.state())

    def test_marker_outlives_reset_and_goes_with_an_old_session(self):
        self.bind()
        self.title("Fix it")
        self.prompt()
        nudge.reset(paths, "s1")
        nudge.prune(paths, "s1")
        self.assertTrue(self.marker().exists())
        for f in (self.home / "state").glob("context-s1.*"):
            os.utime(f, (1, 1))
        nudge.prune(paths, "other")
        self.assertFalse(self.marker().exists())

    def test_the_hook_command(self):
        self.bind()
        r = run({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "go",
                 "cwd": str(self.proj), "session_title": "Überprüfung"}, self.home)
        out = json.loads(r.stdout.decode())["hookSpecificOutput"]
        self.assertEqual(out["sessionTitle"], "shipper api overhaul: Überprüfung")
        self.assertEqual(out["additionalContext"], nudge.DIGEST)

    def test_a_finished_session_costs_nothing(self):
        global _opened
        self.bind()
        self.title("Fix it")

        def cost():
            global _opened
            self.prompt("x")   # imports done, prompt markers settled
            with mock.patch.object(paths, "settings", wraps=paths.settings) as settings:
                _opened = []
                try:
                    self.prompt("x")
                    return len(_opened), settings.call_count
                finally:
                    _opened = None

        with_feature = cost()
        with mock.patch.object(nudge, "effort_title", lambda *a: ""):
            without = cost()
        self.assertGreater(with_feature[0], 0)
        self.assertEqual(with_feature, without)


if __name__ == "__main__":
    unittest.main()
