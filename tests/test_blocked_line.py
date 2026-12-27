"""The line for a message sent to an agent that is blocked on its own workers (nudge.py, 10)."""

import json
import unittest

from helpers import ROOT  # noqa: F401  (sets up sys.path and SYNAPSE_HOME)
from test_continuation import Base, write

import nudge
import paths

LEAD = "a0123456789abcdef"


def answer(mid, *calls, name="Agent", description="build it"):
    """The entries of one assistant answer: one per tool_use, all with the same message id."""
    return [json.dumps({"type": "assistant", "isSidechain": True, "message": {"id": mid, "content": [
        {"type": "tool_use", "id": c, "name": name, "input": {"description": description, "prompt": "p"}}]}})
        for c in calls]


def result(call, text="done"):
    return json.dumps({"type": "user", "isSidechain": True, "message": {"content": [
        {"type": "tool_result", "tool_use_id": call, "content": text}]}})


class BlockedLine(Base):
    def setUp(self):
        super().setUp()
        self.subagents = self.tr.with_suffix("") / "subagents"
        self.subagents.mkdir(parents=True)

    def agent(self, lines, aid=LEAD):
        write(self.subagents / f"agent-{aid}.jsonl", lines)

    def worker(self, aid, call, kind="synapse:implementer", description="edit docs"):
        meta = {"agentType": kind, "toolUseId": call}
        if description is not None:
            meta["description"] = description
        (self.subagents / f"agent-{aid}.meta.json").write_text(json.dumps(meta), "utf-8")

    def event(self, to=LEAD, response=None, **extra):
        response = {"success": True, "pin": {"id": to}} if response is None else response
        return {"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "SendMessage",
                "transcript_path": str(self.tr), "tool_input": {"to": to, "message": "m"},
                "tool_response": response, **extra}

    def line(self, **kw):
        """In process: handle() is what the hook prints."""
        out = nudge.handle(self.event(**kw))
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def two_open(self):
        self.agent(answer("m1", "t1", "t2"))
        self.worker("w1", "t1")
        self.worker("w2", "t2", "synapse:verifier", "check docs")

    def test_two_open_calls(self):
        self.two_open()
        self.assertEqual(self.line(), (
            f"Synapse: {LEAD} is waiting for 2 agents it started and reads your message only when they have "
            "returned. Do not count it as received. If it changes work running now, send it to the worker doing that "
            "work as well (one that has finished would start again): w1 (synapse:implementer: edit docs), w2 (synapse:verifier: check docs)."))

    def test_one_of_two_returned(self):
        self.two_open()
        lines = answer("m1", "t1", "t2")
        self.agent([lines[0], result("t1"), lines[1]])
        line = self.line()
        self.assertIn("for 1 agent it started and reads your message only when it has returned.", line)
        self.assertIn("would start again): w2 (synapse:verifier: check docs).", line)
        self.assertNotIn("w1", line)

    def test_all_returned_and_launched_at_once(self):
        for text in ("done", "Async agent launched successfully."):
            with self.subTest(text=text):
                self.two_open()
                self.agent(answer("m1", "t1", "t2") + [result("t1", text), result("t2", text)])
                self.assertEqual(self.line(), "")

    def test_an_orphaned_call_of_an_earlier_answer(self):
        self.two_open()
        self.agent(answer("m0", "t1") + answer("m1", "t2"))
        line = self.line()
        self.assertIn("for 1 agent ", line)
        self.assertNotIn("w1", line)
        self.agent(answer("m0", "t1") + answer("m1", "t9", name="Bash"))
        self.assertEqual(self.line(), "")

    def test_other_entries_and_broken_lines_are_passed_over(self):
        self.two_open()
        noise = [json.dumps({"type": t, "note": "assistant tool_result"}) for t in ("attachment", "progress", "system")]
        noise += ['{"type":"assistant","message', "[1, \"assistant\"]", '{"type":"user","message":"tool_result"}']
        a, b = answer("m1", "t1", "t2")
        self.agent([a, *noise, b, *noise])
        self.assertIn("for 2 agents ", self.line())

    def test_response_shapes(self):
        self.two_open()
        pinned = {"success": True, "pin": {"id": LEAD}}
        self.assertIn("for 2 agents", self.line(response=json.dumps(pinned)))
        self.assertIn(f"Synapse: {LEAD} is", self.line(to="the-lead", response=pinned))   # a name with a pin
        self.assertIn("for 2 agents", self.line(response="queued, not JSON"))             # tool_input.to
        self.assertIn("for 2 agents", self.line(response={"success": True}))
        resumed = dict(pinned, resumedAgentId=LEAD)
        self.assertEqual(self.line(response=resumed), "")
        self.assertEqual(self.line(response=json.dumps(resumed)), "")
        self.assertIn("for 2 agents", self.line(response=[{"type": "text", "text": json.dumps(pinned)}]))

    def test_targets_with_no_line(self):
        self.two_open()
        outside = self.tr.with_suffix("") / "x.jsonl"
        write(outside, answer("m1", "t1"))
        for to in ("a999", "the-lead", "main", "../x", "subagents/../x", "", None, 7):
            with self.subTest(to=to):
                self.assertEqual(self.line(to=to, response={}), "")
        self.assertEqual(self.line(transcript_path=None), "")

    def test_a_sub_agent_sender(self):
        self.two_open()
        self.assertEqual(self.line(agent_id="d1", agent_type="synapse:deputy"), "")

    def test_a_deputy_at_its_cap_that_messages_main_gets_the_cap_line(self):
        self.two_open()
        write(self.subagents / "agent-d1.jsonl", [json.dumps({"type": "assistant", "isSidechain": True, "message": {
            "model": "claude-opus-5-6", "usage": {"input_tokens": 500000}}})])
        line = self.line(to="main", response={"success": True}, agent_id="d1", agent_type="synapse:deputy")
        self.assertIn("cap for your role", line)
        self.assertNotIn("is waiting for", line)

    def test_workers_are_listed_in_call_order(self):
        for together in (False, True):
            with self.subTest(one_entry=together):
                lines = answer("m1", "t2", "t1")
                if together:
                    first, second = (json.loads(x) for x in lines)
                    first["message"]["content"] += second["message"]["content"]
                    lines = [json.dumps(first)]
                self.agent(lines)
                self.worker("w1", "t1")
                self.worker("w2", "t2")
                self.assertRegex(self.line(), r": w2 \(.*, w1 \(")

    def test_task_as_the_call_name_and_an_answer_without_an_id(self):
        self.agent(answer("m1", "t1", name="Task"))
        self.assertIn("for 1 agent ", self.line())
        entry = json.loads(answer("m1", "t2")[0])
        del entry["message"]["id"]
        self.agent(answer("m1", "t1") + [json.dumps(entry)])
        self.worker("w1", "t1")
        self.worker("w2", "t2")
        line = self.line()   # without an id the newest entry counts alone
        self.assertIn("for 1 agent ", line)
        self.assertIn("w2 (", line)
        self.assertNotIn("w1", line)

    def test_a_round_that_died(self):
        def said(content, **extra):
            return json.dumps({"type": "user", "isSidechain": True, "message": {"content": content}, **extra})
        ends = (said([{"type": "text", "text": "[Request interrupted by user]"}]), said("go on"),
                said("go on", isMeta=True, origin={"kind": "coordinator"}))
        for end in ends:
            with self.subTest(end=end):
                self.agent(answer("m1", "t1") + [end])
                self.assertEqual(self.line(), "")
                self.agent(answer("m1", "t1") + [end] + answer("m2", "t2"))   # the next round is open
                self.assertIn("for 1 agent ", self.line())
        # text beside a result is part of the round
        self.agent(answer("m1", "t1", "t2") + [said([{"type": "tool_result", "tool_use_id": "t1"},
                                                     {"type": "text", "text": "note"}])])
        self.assertIn("for 1 agent ", self.line())
        # Claude Code's own note, written while a round is open
        self.agent(answer("m1", "t1") + [said("note", isMeta=True)])
        self.assertIn("for 1 agent ", self.line())

    def test_workers_that_cannot_be_named(self):
        self.agent(answer("m1", "t1", "t2", description="from the call"))
        line = self.line()
        self.assertTrue(line.endswith("Do not count it as received."), line)
        self.worker("w1", "t1", description=None)
        (self.subagents / "agent-w2.meta.json").write_text("{broken", "utf-8")
        self.assertIn("would start again): w1 (synapse:implementer) and 1 more.", self.line())

    def test_more_than_four_workers_and_the_caps(self):
        calls = [f"t{i}" for i in range(16)]
        self.agent(answer("m1", *calls))
        for i, c in enumerate(calls):
            self.worker(f"a{i:016d}", c, "k" * 60, description="two\nlines " + "long " * 40)
        line = self.line()
        self.assertIn("for 16 agents ", line)
        self.assertTrue(line.endswith(" and 12 more."), line)
        self.assertNotIn("\n", line)
        self.assertEqual(line.count(f"({'k' * 37}...: two lines "), 4)
        self.assertLessEqual(len(line), 800)
        self.assertLessEqual(len(line.split(" If it changes")[0]), 260)

    def test_an_error_prints_nothing(self):
        self.agent(answer("m1", "t1"))
        (self.subagents / f"agent-{LEAD}.jsonl").unlink()
        (self.subagents / f"agent-{LEAD}.jsonl").mkdir()
        self.assertEqual(self.line(), "")

    def test_it_leaves_the_counts_alone(self):
        self.two_open()
        count = paths.nudge_state("s1")
        count.parent.mkdir(parents=True, exist_ok=True)
        count.write_bytes(b"...")
        self.addCleanup(count.unlink)
        self.line()
        self.assertEqual(count.read_bytes(), b"...")

    def test_through_the_real_hook_command(self):
        self.two_open()
        out = self.send(self.event())
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn("is waiting for 2 agents it started", out["additionalContext"])
        self.assertIsNone(self.send(self.event(to="main", response={})))


if __name__ == "__main__":
    unittest.main()
