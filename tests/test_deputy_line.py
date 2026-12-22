"""The line that suggests a deputy (nudge.py, 9), over sequences as a real session sends them."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from helpers import LIB, ROOT  # noqa: F401  (sets up sys.path)
from test_nudge import run
from test_prompts import AGENT, TASK

import gate
import nudge
import paths

FABLE, OPUS, SONNET = "claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6"
SUGGESTS, SWITCH = "hand the rest of it to one synapse:deputy", "On Opus (/model opus)"


class Lead(unittest.TestCase):
    """One main session, s1: each step is the hook input that Claude Code sends for it."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home, self.proj, self.tr = self.dir / "home", self.dir / "proj", self.dir / "s1.jsonl"
        self.home.mkdir()
        self.work = self.proj / ".claude-work" / "current"
        self.work.mkdir(parents=True)
        self.enterContext(mock.patch.dict(os.environ, SYNAPSE_HOME=str(self.home)))
        os.environ.pop("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH", None)
        self.model, self.ctx, self.lines, self.compacted = FABLE, 120000, [], False

    def config(self, text):
        (self.home / "config.toml").write_text(text)

    def fresh_home(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        os.environ["SYNAPSE_HOME"] = str(self.home)

    def hook(self, event, module=nudge, **data):
        self.tr.write_text(json.dumps({"type": "assistant", "message": {"model": self.model, "content": [], "usage": {
            "input_tokens": 0, "cache_read_input_tokens": self.ctx}}}) + "\n" + self.compacted * (json.dumps(
                {"type": "system", "subtype": "compact_boundary"}) + "\n"))
        out = module.handle({"session_id": "s1", "hook_event_name": event, "transcript_path": str(self.tr),
                             "cwd": str(self.proj), **data})
        if not out:
            return ""
        out = json.loads(out)
        h = out.get("hookSpecificOutput", {})
        return h.get("additionalContext") or h.get("permissionDecisionReason") or out.get("reason")

    def dispatch(self, role="implementer", event="PostToolUse", **extra):
        """One Agent call, before and after; the deputy lines it drew are kept in self.lines."""
        call = {"tool_name": "Agent", "tool_input": {"subagent_type": f"synapse:{role}", "prompt": "p"},
                "tool_use_id": "t1", **extra}
        with mock.patch.object(gate, "caller_model", return_value=self.model):
            self.refused = self.hook("PreToolUse", gate, **call)
        if self.refused:
            return self.refused
        text = self.hook(event, **call)
        self.lines += [x for x in text.splitlines() if "implementers itself" in x]
        return text

    def briefs(self, n, *between, **extra):
        """n implementer briefs, each followed by the given steps."""
        for _ in range(n):
            self.dispatch(**extra)
            for step in between:
                step()

    def handin(self, text=TASK):
        return self.hook("UserPromptSubmit", prompt=text)

    def prompt(self, text="go on"):
        return self.hook("UserPromptSubmit", prompt=text)

    def start(self, source):
        return self.hook("SessionStart", source=source)

    def check(self):
        self.dispatch("verifier")


class SequenceTests(Lead):
    def test_a_small_session_stays_silent(self):
        for self.model in (FABLE, OPUS, SONNET):
            for self.ctx in (40000, 250000):
                self.prompt("fix the three findings")
                self.briefs(3, self.handin, self.check, self.handin)
                self.dispatch("reviewer")
                self.assertEqual(self.lines, [])
                self.fresh_home()

    def test_a_review_heavy_small_session_stays_silent(self):
        self.ctx = 200000
        self.briefs(2, *[self.check, lambda: self.dispatch("reviewer"), self.handin] * 6)
        for _ in range(20):
            self.dispatch("scout"), self.dispatch("researcher")
        self.assertEqual(self.lines, [])

    def test_a_long_wave_draws_one_line(self):
        for self.model, limit in ((FABLE, 5), (OPUS, 10)):
            self.lines, self.ctx = [], 150000
            self.fresh_home()
            self.briefs(limit, self.handin, self.check, self.handin)
            self.assertEqual(self.lines, [])
            self.briefs(1)
            self.assertEqual(len(self.lines), 1)
            self.assertIn(f"has now briefed {limit + 1} implementers itself", self.lines[0])
            self.assertIn(SUGGESTS, self.lines[0])
            self.briefs(30, self.handin, self.prompt)
            self.assertEqual(len(self.lines), 1)

    def test_a_wave_run_by_deputies_stays_silent(self):
        self.ctx = 200000
        self.dispatch("deputy")
        self.assertEqual(self.refused, "")
        for _ in range(12):      # its workers' calls carry its agent id
            self.dispatch(agent_id="d1", agent_type="synapse:deputy")
        self.handin(AGENT)
        self.briefs(8)           # small things the lead still does itself
        self.assertEqual(self.lines, [])

    def test_a_compaction_or_resume_does_not_bring_it_again(self):
        self.briefs(7)
        self.assertEqual(len(self.lines), 1)
        for source in ("compact", "resume", "startup"):
            self.start(source)
            self.briefs(12)
        self.assertEqual(len(self.lines), 1)

    def test_the_count_goes_on_over_a_compaction(self):
        self.briefs(4)
        self.start("compact")
        self.briefs(2)
        self.assertEqual(len(self.lines), 1)

    def test_another_session_does_not_prune_the_marker_of_one_at_work(self):
        self.briefs(7)
        state = self.home / "state"
        old = time.time() - 9 * 24 * 3600
        for f in state.glob("context-s1.*"):
            os.utime(f, (old, old))
        self.briefs(1)           # the count is new, the marker nine days old
        self.hook("SessionStart", source="startup", session_id="other")
        self.assertTrue((state / "context-s1.deputy-line").exists())
        self.briefs(8)
        self.assertEqual(len(self.lines), 1)
        for f in state.glob("context-s1.*"):
            os.utime(f, (old, old))
        self.hook("SessionStart", source="startup", session_id="other")
        self.assertEqual(list(state.glob("context-s1.*")), [])

    def test_never_inside_a_sub_agent_or_for_a_lead_that_is_a_role(self):
        self.briefs(20, agent_id="a1", agent_type="general-purpose")
        for _ in range(20):      # claude --agent synapse:implementer: the guard would refuse a deputy
            self.hook("PostToolUse", tool_name="Agent", agent_type="synapse:implementer",
                      tool_input={"subagent_type": "synapse:implementer"})
        self.assertEqual(self.lines, [])
        self.assertFalse(list((self.home / "state").glob("context-s1.briefs")))
        self.briefs(6, agent_type="my-lead")
        self.assertEqual(len(self.lines), 1)

    def test_a_dispatch_that_failed_is_no_brief(self):
        self.briefs(20, event="PostToolUseFailure")
        self.assertEqual(self.lines, [])


class LeadModelTests(Lead):
    def test_the_context_floor(self):
        for n, self.model in enumerate((OPUS, FABLE, SONNET), 1):
            self.fresh_home()
            self.ctx = 99999
            for _ in range(15):          # small unrelated tasks, one prompt each
                self.prompt("another small thing")
                self.briefs(1)
            self.assertEqual(len(self.lines), n - 1, self.model)
            self.ctx = 100000
            self.briefs(1)
            self.assertEqual(len(self.lines), n, self.model)

    def test_a_context_that_cannot_be_read_draws_nothing(self):
        self.compacted = True                # no answer yet since the compaction
        self.briefs(12)
        self.assertEqual(self.lines, [])
        self.compacted = False
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_a_model_that_cannot_be_told_gets_nothing(self):
        self.ctx = 250000
        for self.model in ("gpt-4o", "", None, "claude-sonnet-or-opus"):
            self.briefs(12)
        self.assertEqual(self.lines, [])

    def test_the_hook_inputs_model_comes_first(self):
        self.model = SONNET
        self.briefs(6, model=FABLE)
        self.assertIn(SUGGESTS, self.lines[0])

    def test_below_opus_one_suggestion_to_switch(self):
        self.model, self.ctx = SONNET, 150000
        self.briefs(10)
        self.assertEqual(self.lines, [])
        self.briefs(10)
        self.assertEqual(len(self.lines), 1)
        self.assertIn(SWITCH, self.lines[0])
        self.assertNotIn(SUGGESTS, self.lines[0])
        self.dispatch("deputy")
        self.assertIn("needs an Opus or Fable lead", self.refused)
        self.assertNotIn("switch", self.refused)         # the user has heard it
        self.model = OPUS                                # and did: the lead knows about deputies by now
        self.briefs(5)
        self.assertEqual(len(self.lines), 1)

    def test_no_second_suggestion_after_the_refusal(self):
        self.model, self.ctx = SONNET, 150000
        self.dispatch("deputy")
        self.assertIn("switch this session to Opus", self.refused)
        self.dispatch("deputy")
        self.assertIn("runs on claude-sonnet-5-6. Brief synapse:implementer", self.refused)
        self.assertNotIn("switch", self.refused)
        self.assertTrue(self.refused.endswith("directly."))
        self.briefs(15)
        self.assertEqual(self.lines, [])
        self.model = OPUS
        self.briefs(1)
        self.assertIn(SUGGESTS, self.lines[0])


class CheckpointTests(Lead):
    """Not in a turn in which Synapse asked for a checkpoint that is not written yet."""

    def resume(self, when=None):
        (self.work / "EXECUTION.md").write_text(
            "# E\n\n## Resume\nCheckpoint written: "
            + (when or datetime.now().astimezone()).strftime("%Y-%m-%d %H:%M %z") + "\n")

    def test_waits_while_the_context_line_is_open(self):
        self.config("[nudge]\ncontext_window = 300000\n")
        self.briefs(5)
        self.ctx = 185000
        self.assertIn("/synapse:checkpoint", self.dispatch())
        self.briefs(1)
        self.assertEqual(self.lines, [])
        self.resume()
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_an_old_checkpoint_does_not_close_the_ask(self):
        self.config("[nudge]\ncontext_window = 300000\n")
        self.resume(datetime(2026, 1, 1).astimezone())
        self.ctx = 185000
        self.briefs(8)
        self.assertEqual(self.lines, [])
        self.handin()                                    # the next turn
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_waits_after_the_stop_gates_ask(self):
        self.config("[nudge]\ncontext_window = 300000\n")
        self.briefs(5)
        self.ctx = 185000
        self.assertIn("/synapse:checkpoint", self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}))
        self.handin()                                    # the context line is spent, and its turn is over
        self.assertIn("/synapse:checkpoint", self.hook("Stop", gate, last_assistant_message="Done."))
        self.briefs(1)
        self.assertEqual(self.lines, [])
        self.resume()
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_a_compaction_ends_the_wait_in_the_same_turn(self):
        self.config("[nudge]\ncontext_window = 300000\n")
        self.briefs(5)
        self.ctx = 185000
        self.briefs(2)
        self.assertEqual(self.lines, [])
        self.start("compact")
        self.ctx = 110000
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_waits_after_the_idle_line(self):
        self.briefs(5)
        with mock.patch("continuation.resume_time_line", return_value="Synapse: idle 2 h"):
            self.prompt()
        self.briefs(1)
        self.assertEqual(self.lines, [])
        self.prompt()
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)


class SettingTests(Lead):
    def test_thresholds_and_switches(self):
        for text, model, ctx, at in (
                ("deputy = false", FABLE, 250000, None), ("deputy_after_fable = 0", FABLE, 250000, None),
                ("deputy_after_fable = 2", FABLE, 100000, 3), ("deputy_after_opus = 0", OPUS, 250000, None),
                ("deputy_after_opus = 0", SONNET, 250000, None), ("deputy = false", SONNET, 250000, None),
                ("deputy_after_opus = 0", FABLE, 100000, 6), ("deputy_min_context = 0", FABLE, 1, 6),
                ("deputy_after_opus = 3\ndeputy_min_context = 0", OPUS, 0, 4),
                ("deputy_min_context = 50000", OPUS, 50000, 11), ("calls = 0\ncontext_window = 0", FABLE, 100000, 6)):
            with self.subTest(text=text, model=model):
                self.fresh_home()
                self.config(f"[nudge]\n{text}\n")
                self.model, self.ctx, self.lines, first = model, ctx, [], None
                for n in range(1, 21):
                    self.dispatch()
                    first = first or (n if self.lines else None)
                self.assertEqual(first, at)

    def test_silent_when_no_deputy_could_work(self):
        for text in ("[agents]\ndelegate = false\n", "[agents]\ndeputy_dispatches = 0\n"):
            self.config(text)
            self.briefs(8)
            self.assertEqual(self.lines, [], text)
        self.config("")
        with mock.patch.dict(os.environ, CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH="1"):
            self.briefs(8)
        self.assertEqual(self.lines, [])
        self.briefs(1)
        self.assertEqual(len(self.lines), 1)

    def test_a_bad_value_is_an_error(self):
        for bad in ("deputy = 1", "deputy_after_fable = -1", "deputy_after_opus = true", 'deputy_min_context = "100k"'):
            self.config(f"[nudge]\n{bad}\n")
            with self.assertRaises(SystemExit, msg=bad):
                paths.settings()

    def test_template_and_defaults_agree(self):
        s = paths.settings(cwd=self.dir)
        for key, value in (("deputy", True), ("deputy_after_fable", 5), ("deputy_after_opus", 10),
                           ("deputy_min_context", 100000)):
            self.assertEqual(s[f"nudge_{key}"], value)
            self.assertIn(f"# {key} = {str(value).lower()}", paths.CONFIG_TEMPLATE)


class LineTests(Lead):
    def test_the_lines_are_one_short_advice(self):
        for line in (nudge.DEPUTY_LINE, nudge.SWITCH_LINE):
            text = line.format(n=11)
            self.assertNotIn("\n", text)
            self.assertLess(len(text), 260)
            self.assertTrue(text.startswith("Synapse: this session has now briefed 11 implementers itself."))
        self.assertIn("advice for you, not news for the user", nudge.DEPUTY_LINE)   # the relay rule
        self.assertIn("if not, carry on", nudge.DEPUTY_LINE)
        self.assertIn("Tell the user that once", nudge.SWITCH_LINE)

    def test_an_error_leaves_the_other_lines_alone(self):
        for error in (PermissionError, RuntimeError):
            self.fresh_home()
            self.config("[nudge]\ncontext_window = 150000\n")
            with mock.patch.object(gate, "is_role", side_effect=error):
                self.assertIn("/synapse:checkpoint", self.hook(
                    "PostToolUse", tool_name="Agent", tool_input={"subagent_type": "synapse:implementer"}))

    def test_parallel_hooks_print_it_once(self):
        """Two hooks of one wave can both find no marker; the one that then claims it prints."""
        def other_hook_claims(*_):
            gate._claim(self.home / "state" / "context-s1.deputy-line")
            return False
        self.briefs(5)
        with mock.patch.object(nudge, "checkpoint_open", side_effect=other_hook_claims) as last_check:
            self.briefs(1)
        self.assertTrue(last_check.called)
        self.assertEqual(self.lines, [])

    def test_through_the_real_hook_command(self):
        self.config("[nudge]\ndeputy_after_fable = 1\n")
        self.hook("PostToolUse", tool_name="Read")       # writes the transcript
        ev = {"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "Agent",
              "transcript_path": str(self.tr), "tool_input": {"subagent_type": " Synapse:Implementer", "prompt": "p"}}
        out = [run(ev, self.home).stdout.decode() for _ in range(3)]
        self.assertEqual([SUGGESTS in x for x in out], [False, True, False])


if __name__ == "__main__":
    unittest.main()
