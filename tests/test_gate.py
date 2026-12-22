import json
import hashlib
import multiprocessing
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta

from helpers import LIB, ROOT  # noqa: F401  (sets up sys.path and SYNAPSE_HOME)
from test_continuation import Base, usage_entry, write
from test_agents import frontmatter, tool_set
from test_hooks import BASH
from test_nudge import CLI, PY_SH, bind_session, make_effort
from test_prompts import AGENT, MACHINE, TASK

import checkpoint
import gate
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REASON_5 = ("Synapse gate: 5 hands-on calls in this step at about 270k context (each call here "
            "costs about 27k base-equivalent). Brief the rest of this step to synapse:implementer "
            "(goal, files, failing command, done condition, attempt limit) or synapse:scout / "
            "synapse:researcher for searches, then read the report. This gate lifts after a "
            "dispatch or on the user's next prompt.")
CKPT = ("Synapse: the context is about {} tokens. Run /synapse:checkpoint now (rewrite ## Resume "
        "in EXECUTION.md, append to NOTES.md, `synapse checkpoint --stamp`), then finish your "
        "message.")
WINDOW = "[nudge]\ncontext_window = 300000\n"
BIG = 270400


def run_gate(stdin, home, cwd=None, **env):
    data = stdin if isinstance(stdin, bytes) else json.dumps(stdin).encode()
    e = dict(os.environ, SYNAPSE_HOME=str(home), SYNAPSE_OPTIONAL="1", **env)
    cmd = [BASH, str(PY_SH), str(CLI), "gate", "--hook"] if BASH else \
        [sys.executable, str(CLI), "gate", "--hook"]
    return subprocess.run(cmd, input=data, capture_output=True, env=e, cwd=cwd)


def spawn_worker(args):
    """One process of the stress test: one guard call per round, all processes at the same moment."""
    home, rounds, t0, step = args
    os.environ["SYNAPSE_HOME"] = home
    if str(LIB) not in sys.path:
        sys.path.insert(0, str(LIB))
    import gate as g
    import paths
    out = []
    for r in range(rounds):
        time.sleep(max(0.0, t0 + r * step - time.time()))
        data = {"agent_id": f"r{r}", "agent_type": "synapse:reviewer",
                "tool_input": {"subagent_type": "synapse:scout", "prompt": "p"}}
        out.append(g.spawn_guard(paths, "s1", data))
    return out


class GateBase(Base):
    def setUp(self):
        super().setUp()
        self.proj = self.dir / "proj"
        self.proj.mkdir()
        self.config(WINDOW)

    def count_file(self, sid="s1"):
        return self.home / "state" / f"nudge-{sid}.count"

    def set_count(self, n, sid="s1"):
        f = self.count_file(sid)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"." * n)

    def gate(self, event="PreToolUse", ctx=BIG, tool="Bash", ti=None, sid="s1", cwd=True, **extra):
        if ctx is not None:
            write(self.tr, [usage_entry(ctx)])
        ev = {"session_id": sid, "hook_event_name": event, "transcript_path": str(self.tr), **extra}
        if event == "PreToolUse":
            ev.update(tool_name=tool, tool_input={"command": "make"} if ti is None else ti)
        if cwd is True:
            ev["cwd"] = str(self.proj)
        r = run_gate(ev, self.home, cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = r.stdout.decode().strip()
        return json.loads(text) if text else None

    def denied(self, **kw):
        out = self.gate(**kw)
        if out is not None:
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        return out is not None

    def nudge(self, event, ctx=BIG, tool="Bash", sid="s1", ti=None, **extra):
        write(self.tr, [usage_entry(ctx)])
        return self.send({"session_id": sid, "hook_event_name": event, "tool_name": tool,
                          "tool_input": {"command": "make"} if ti is None else ti,
                          "transcript_path": str(self.tr), **extra})


class SpawnGuardTests(GateBase):
    def spawn(self, kind="synapse:reviewer", to="synapse:scout", aid="a1", tool="Agent", sid="s1", **ti):
        if to is not None:
            ti["subagent_type"] = to
        extra = {} if kind is None else {"agent_type": kind}
        if aid is not None:
            extra["agent_id"] = aid
        return self.gate(tool=tool, ti={"prompt": "p", "description": "d", **ti}, sid=sid, **extra)

    def reason(self, **kw):
        out = self.spawn(**kw)
        self.assertIsNotNone(out)
        self.assertEqual(set(out), {"hookSpecificOutput"})
        h = out["hookSpecificOutput"]
        self.assertEqual((h["hookEventName"], h["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertTrue(h["permissionDecisionReason"].startswith("Synapse: "))
        self.assertNotIn("\u2014", h["permissionDecisionReason"])
        return h["permissionDecisionReason"]

    def test_main_session_and_other_agents_untouched(self):
        self.assertIsNone(self.spawn(aid=None, kind=None, to="general-purpose"))
        self.assertIsNone(self.spawn(kind=None, to="general-purpose"))
        self.assertIsNone(self.spawn(kind="other:thing", to="general-purpose"))
        self.assertIsNone(self.spawn(kind="Explore", to="general-purpose"))
        self.assertFalse(list((self.home / "state").glob("nudge-*")))

    def test_allowed_helpers(self):
        self.assertIsNone(self.spawn("synapse:reviewer", "synapse:scout"))
        self.assertIsNone(self.spawn("synapse:reviewer", "synapse:verifier"))
        self.assertIsNone(self.spawn("synapse:implementer", "synapse:scout"))

    def test_denied_targets(self):
        self.assertIn("synapse:scout and synapse:verifier", self.reason(to="general-purpose"))
        self.assertIn("synapse:scout and synapse:verifier", self.reason(to=None))
        self.assertIn("synapse:scout and synapse:verifier", self.reason(to="synapse:reviewer"))
        self.assertIn("only synapse:scout.", self.reason(kind="synapse:implementer", to="synapse:verifier"))
        for kind in ("synapse:scout", "synapse:verifier", "synapse:researcher", "synapse:keeper"):
            self.assertIn("dispatches no sub-agents", self.reason(kind=kind, to="synapse:scout"))

    def test_task_name_is_the_same(self):
        self.assertIsNone(self.spawn(tool="Task"))
        self.reason(tool="Task", to="general-purpose")

    def test_model_denied(self):
        self.assertIn("drop the model parameter", self.reason(model="opus"))
        self.assertIsNone(self.spawn(model=""))

    def test_cap_and_denials_do_not_consume(self):
        for _ in range(6):
            self.assertIsNone(self.spawn())
        self.assertIn("helper limit reached (6", self.reason())
        self.assertIsNone(self.spawn(aid="a2"))   # per agent
        self.setUp()
        for _ in range(3):
            self.reason(to="general-purpose")
            self.reason(model="opus")
        self.assertFalse(list((self.home / "state").glob("nudge-s1.helpers-*")))
        for _ in range(6):
            self.assertIsNone(self.spawn())
        self.assertEqual((self.home / "state" / "nudge-s1.helpers-a1").stat().st_size, 6)
        self.reason()
        self.assertEqual((self.home / "state" / "nudge-s1.helpers-a1").stat().st_size, 6)

    def test_settings(self):
        self.config(WINDOW + "[agents]\ndelegate = false\n")
        self.assertIn("[agents] delegate = false", self.reason())
        self.config(WINDOW + "[agents]\nmax_helpers = 0\n")
        self.assertIn("helper limit reached", self.reason())
        self.config(WINDOW + "[agents]\nmax_helpers = 2\n")
        self.assertIsNone(self.spawn())
        self.assertIsNone(self.spawn())
        self.assertIn("helper limit reached (2", self.reason())

    CONFIG_INVALID = ("Synapse: the Synapse config is invalid, so helper dispatch is off. "
                      "Do the work yourself.")

    def bad_configs(self):
        yield "max_helpers=-1", WINDOW + "[agents]\nmax_helpers = -1\n", None
        yield "unrelated key", WINDOW + "[agents]\ndelegate = false\n[recall]\nmin_score = 2\n", None
        yield "syntax", "[agents\n", None
        yield "project toml", WINDOW, "[gate]\nmin_context = 5\n"
        yield "string bool", WINDOW + '[agents]\ndelegate = "false"\n', None

    def test_bad_config_denies_every_dispatch_of_a_role_with_helpers(self):
        for name, cfg, project in self.bad_configs():
            with self.subTest(name):
                self.setUp()
                self.config(cfg)
                if project:
                    (self.proj / ".synapse.toml").write_text(project)
                # the config reason replaces the pair and model reasons: a retry would be denied
                self.assertEqual(self.reason(to="general-purpose"), self.CONFIG_INVALID)
                self.assertEqual(self.reason(model="opus"), self.CONFIG_INVALID)
                self.assertEqual(self.reason(), self.CONFIG_INVALID)
                self.assertEqual(self.reason(kind="synapse:implementer"), self.CONFIG_INVALID)
                # a role with no helpers keeps its own reason
                self.assertIn("dispatches no sub-agents", self.reason(kind="synapse:scout"))
                self.assertFalse(list((self.home / "state").glob("nudge-s1.helpers-*")))
                # the main session and other plugins' agents print nothing
                self.assertIsNone(self.spawn(aid=None, kind=None, to="general-purpose"))
                self.assertIsNone(self.spawn(kind="other:thing", to="general-purpose"))

    def test_closed_reason_wins_over_pair_and_model_reasons(self):
        cases = [("delegate off", "[agents]\ndelegate = false\n", "[agents] delegate = false"),
                 ("max_helpers 0", "[agents]\nmax_helpers = 0\n", "helper limit reached (0"),
                 ("both", "[agents]\ndelegate = false\nmax_helpers = 0\n", "[agents] delegate = false")]
        for name, cfg, want in cases:
            with self.subTest(name):
                self.setUp()
                self.config(WINDOW + cfg)
                for kw in (dict(to="general-purpose"), dict(to=None), dict(model="opus"),
                           dict(kind="synapse:implementer", to="synapse:verifier"), dict()):
                    self.assertIn(want, self.reason(**kw), kw)
                self.assertIn("dispatches no sub-agents", self.reason(kind="synapse:scout"))
                self.assertFalse(list((self.home / "state").glob("nudge-s1.helpers-*")))

    def test_spent_cap_reason_wins_only_for_the_spent_agent(self):
        self.config(WINDOW + "[agents]\nmax_helpers = 2\n")
        self.assertIsNone(self.spawn())
        self.assertIsNone(self.spawn())
        self.assertIn("helper limit reached (2", self.reason(to="general-purpose"))
        self.assertIn("helper limit reached (2", self.reason(model="opus"))
        self.assertIn("synapse:scout and synapse:verifier", self.reason(aid="a2", to="general-purpose"))
        self.assertIn("drop the model parameter", self.reason(aid="a2", model="opus"))
        self.assertEqual((self.home / "state" / "nudge-s1.helpers-a1").stat().st_size, 2)
        self.assertFalse((self.home / "state" / "nudge-s1.helpers-a2").exists())

    def test_bad_config_silences_the_hands_on_gate_as_before(self):
        # the existing convention for any config error, an [agents] value included: the hook is silent
        self.config(WINDOW + "[agents]\nmax_helpers = -1\n")
        self.set_count(5)
        self.assertIsNone(self.gate())

    def test_falsy_and_missing_agent_ids_are_governed(self):
        for aid in (0, "", False, None):
            with self.subTest(aid=aid):
                self.setUp()
                state = self.home / "state"
                self.assertIn("synapse:scout and synapse:verifier", self.reason(aid=aid, to="general-purpose"))
                self.assertIn("drop the model parameter", self.reason(aid=aid, model="opus"))
                for _ in range(6):
                    self.assertIsNone(self.spawn(aid=aid))
                self.assertIn("helper limit reached (6", self.reason(aid=aid))
                h = hashlib.sha256(repr(aid).encode()).hexdigest()[:16]
                self.assertEqual((state / f"nudge-s1.helpers-h-{h}").stat().st_size, 6)

    def test_agent_id_null_is_governed_like_missing(self):
        out = self.gate(tool="Agent", agent_id=None, agent_type="synapse:reviewer",
                        ti={"subagent_type": "general-purpose", "prompt": "p"})
        self.assertIsNotNone(out)

    def test_main_session_real_input_prints_and_writes_nothing(self):
        # verified live: neither agent_id nor agent_type present
        for ti in ({"subagent_type": "general-purpose", "prompt": "p"},
                   {"subagent_type": "general-purpose", "prompt": "p", "model": "opus"}):
            self.assertIsNone(self.gate(tool="Agent", ti=ti))
        self.assertIsNone(self.gate(tool="Agent", agent_id=None,
                                    ti={"subagent_type": "general-purpose", "prompt": "p"}))
        self.assertFalse(list((self.home / "state").glob("nudge-*")))

    def test_unusable_session_id_still_checks_pair_and_model(self):
        for sid in ("", "///", "--", 5, None):
            with self.subTest(sid=sid):
                self.setUp()
                ev = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "agent_id": "a1",
                      "agent_type": "synapse:reviewer", "cwd": str(self.proj)}
                if sid is not None:
                    ev["session_id"] = sid

                def call(**ti):
                    r = run_gate({**ev, "tool_input": {"prompt": "p", **ti}}, self.home, cwd=self.dir)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    t = r.stdout.decode().strip()
                    return json.loads(t)["hookSpecificOutput"]["permissionDecisionReason"] if t else None

                self.assertIn("synapse:scout and synapse:verifier", call(subagent_type="general-purpose"))
                self.assertIn("drop the model parameter", call(subagent_type="synapse:scout", model="opus"))
                for _ in range(10):   # no file can be named, so no cap: allowed, nothing written
                    self.assertIsNone(call(subagent_type="synapse:scout"))
                self.assertFalse(list((self.home / "state").glob("nudge-*")))
                self.config(WINDOW + "[agents]\ndelegate = false\n")
                self.assertIn("delegation is off", call(subagent_type="synapse:scout"))
                self.config(WINDOW + "[agents]\nmax_helpers = 0\n")
                self.assertIn("helper limit reached (0", call(subagent_type="synapse:scout"))
                # the main session and other hooks stay silent without a session id
                for tool, ti in (("Bash", {"command": "make"}),
                                 ("Agent", {"subagent_type": "general-purpose"})):
                    r = run_gate({"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "",
                                  "tool_input": ti}, self.home, cwd=self.dir)
                    self.assertEqual(r.stdout, b"")

    def test_hostile_agent_id(self):
        state = self.home / "state"
        self.assertIsNone(self.spawn(aid="../../x"))
        self.assertEqual((state / "nudge-s1.helpers-x").stat().st_size, 1)
        self.assertIsNone(self.spawn(aid="x" * 500))
        long = [f for f in state.iterdir() if f.name.startswith("nudge-s1.helpers-xx")]
        self.assertEqual([len(f.name) - len("nudge-s1.helpers-") for f in long], [64])
        self.assertIsNone(self.spawn(aid="a/b\\c"))
        self.assertEqual((state / "nudge-s1.helpers-abc").stat().st_size, 1)
        inside = {f for f in state.iterdir()}
        outside = [f for f in self.dir.rglob("*") if f.is_file() and f.parent != state
                   and f.name not in ("config.toml", "t.jsonl")
                   and f != self.home / "launcher-cache"]   # the hook launcher's own cache (lib/py.sh)
        self.assertEqual(outside, [])
        self.assertEqual(len(inside), 3)
        self.assertFalse((self.dir / "x").exists())

    def test_ids_with_nothing_usable_are_capped_by_hash(self):
        for aid in (7, True, "///", "\u00e9\u00e8"):
            with self.subTest(aid=aid):
                self.setUp()
                state = self.home / "state"
                for _ in range(6):
                    self.assertIsNone(self.spawn(aid=aid))
                self.assertIn("helper limit reached (6", self.reason(aid=aid))
                h = hashlib.sha256(repr(aid).encode()).hexdigest()[:16]
                self.assertEqual((state / f"nudge-s1.helpers-h-{h}").stat().st_size, 6)
        self.assertIsNone(self.spawn(aid=8))   # another id has its own cap

    def test_implementer_cap(self):
        for _ in range(6):
            self.assertIsNone(self.spawn("synapse:implementer"))
        self.assertIn("helper limit reached (6", self.reason(kind="synapse:implementer"))

    def test_agent_type_variants_are_not_synapses(self):
        for kind in ("reviewer", "Synapse:reviewer", "other:reviewer", None, 5, ["synapse:reviewer"]):
            with self.subTest(kind=kind):
                self.assertIsNone(self.spawn(kind=kind, to="general-purpose"))
        self.assertFalse(list((self.home / "state").glob("nudge-*")))

    def test_main_session_dispatch_leaves_the_hands_on_state(self):
        self.set_count(5)
        marker = self.home / "state" / "nudge-s1.gate.5"
        marker.write_bytes(b"x")
        before = {f.name: f.read_bytes() for f in (self.home / "state").iterdir()}
        self.assertIsNone(self.gate(tool="Agent", ti={"prompt": "p", "subagent_type": "general-purpose"}))
        self.assertEqual({f.name: f.read_bytes() for f in (self.home / "state").iterdir()}, before)

    @unittest.skipIf(sys.platform == "win32",
                     "UCRT emulates O_APPEND as seek-then-write, so counts may race; a parallel wave can exceed the cap")
    def test_twelve_parallel_dispatches_allow_exactly_six(self):
        ev = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Agent",
              "agent_id": "a1", "agent_type": "synapse:reviewer", "cwd": str(self.proj),
              "tool_input": {"subagent_type": "synapse:scout", "prompt": "p"}}
        with ThreadPoolExecutor(12) as ex:
            runs = list(ex.map(lambda _: run_gate(ev, self.home, cwd=self.dir), range(12)))
        outs = [r.stdout.decode().strip() for r in runs]
        self.assertTrue(all(r.returncode == 0 for r in runs))
        self.assertEqual(sum(1 for o in outs if not o), 6)
        self.assertEqual(sum(1 for o in outs if "helper limit reached" in o), 6)

    @unittest.skipIf(sys.platform == "win32", "UCRT emulates O_APPEND as seek-then-write")
    def test_stress_parallel_guard_calls_allow_exactly_the_cap(self):
        workers, rounds, step = 16, 25, 0.15
        t0 = time.time() + 4   # the processes import first, then wait for the same moment
        with multiprocessing.get_context("spawn").Pool(workers) as pool:
            got = pool.map(spawn_worker, [(str(self.home), rounds, t0, step)] * workers)
        for r in range(rounds):
            outs = [g[r] for g in got]
            self.assertEqual(sum(1 for o in outs if not o), 6, f"round {r}")
            self.assertEqual(sum(1 for o in outs if "helper limit reached" in o), workers - 6, f"round {r}")

    def test_helpers_are_leaves_by_the_agent_files(self):
        agents = ROOT / "agents"
        self.assertFalse(set(gate.HELPERS) & {h for v in gate.HELPERS.values() for h in v})

        def can_dispatch(role):
            fields, _ = frontmatter(agents / f"{role}.md")
            tools = tool_set(fields.get("tools"))
            off = tool_set(fields.get("disallowedTools")) or set()
            if tools is not None:
                return bool({"Agent", "Task"} & tools)
            return not ({"Agent", "Task"} & off)

        for kind, helpers in gate.HELPERS.items():
            self.assertTrue(can_dispatch(kind.split(":")[1]), kind)
            for h in helpers:
                fields, _ = frontmatter(agents / f"{h.split(':')[1]}.md")
                self.assertIsNotNone(tool_set(fields.get("tools")), h)
                self.assertFalse(can_dispatch(h.split(":")[1]), h)
        keys = {k.split(":")[1] for k in gate.HELPERS}
        for f in sorted(agents.glob("*.md")):
            if f.stem not in keys:
                self.assertFalse(can_dispatch(f.stem), f.name)

    def test_hooks_json_registers_agent_matcher(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        agent = [h for h in hooks if h.get("matcher") == "Agent|Task"]
        self.assertEqual(len(agent), 1)
        shell = [h for h in hooks if h.get("matcher", "").startswith("Edit|")][0]
        self.assertEqual(agent[0]["hooks"], shell["hooks"])


class PreToolTests(GateBase):
    def test_threshold_crossings(self):
        for n in range(5):
            self.set_count(n)
            self.assertFalse(self.denied(), n)
        self.set_count(5)
        self.assertTrue(self.denied())
        self.assertFalse(self.denied())   # the retry
        for n in (6, 7, 8, 9):
            self.set_count(n)
            self.assertFalse(self.denied(), n)
        for n in (10, 20):
            self.set_count(n)
            self.assertTrue(self.denied(), n)
            self.assertFalse(self.denied(), n)

    def test_dispatch_and_prompt_reset_and_rearm(self):
        for event, tool in (("PostToolUse", "Agent"), ("UserPromptSubmit", "")):
            with self.subTest(event=event):
                self.setUp()
                self.set_count(5)
                self.assertTrue(self.denied())
                self.assertTrue(list((self.home / "state").glob("context-s1.gate.*")))
                self.nudge(event, tool=tool)
                self.assertFalse(self.count_file().exists())
                self.assertFalse(list((self.home / "state").glob("context-s1.gate.*")))
                self.set_count(4)
                self.assertFalse(self.denied())
                self.set_count(5)
                self.assertTrue(self.denied())

    def test_long_run_of_hand_ins_denies_three_times_and_never_blocks(self):
        """One hands-on call per hand-in, no dispatch: denied once at 5, 10 and 20 calls, every
        retry goes through, nothing after; then a dispatch starts a new step."""
        denied = []
        for i in range(1, 31):
            self.nudge("UserPromptSubmit", prompt=TASK if i % 2 else AGENT)
            if self.denied():
                denied.append(self.count_file().stat().st_size)
                self.assertFalse(self.denied())   # the retry
            self.nudge("PostToolUse")
        self.assertEqual(denied, [5, 10, 20])
        self.nudge("PostToolUse", tool="Agent")
        self.assertFalse(self.count_file().exists())
        self.assertFalse(self.denied())

    def test_session_start_clears_the_markers_with_the_count(self):
        """After a compaction the count starts again, so the denies must too, with only hand-ins."""
        self.set_count(20)
        self.assertTrue(self.denied())   # claims 5, 10 and 20 at once
        self.nudge("SessionStart", source="compact", cwd=str(self.proj))
        self.assertFalse(self.count_file().exists())
        self.nudge("UserPromptSubmit", prompt=TASK)
        self.set_count(5)
        self.assertTrue(self.denied())
        self.assertFalse(self.denied())

    def test_pruning_another_sessions_count_clears_its_markers(self):
        self.set_count(5, sid="idle")
        self.set_count(5, sid="busy")
        self.assertTrue(self.denied(sid="idle") and self.denied(sid="busy"))
        old = time.time() - 25 * 3600
        os.utime(self.count_file("idle"), (old, old))
        self.nudge("SessionStart", source="startup", cwd=str(self.proj))
        self.assertFalse(self.count_file("idle").exists())
        self.set_count(5, sid="idle")
        self.assertTrue(self.denied(sid="idle"))
        self.assertFalse(self.denied(sid="busy"))   # still counting: its markers stay

    def test_dispatch_resets_through_real_counting(self):
        for _ in range(5):
            self.nudge("PostToolUse", ctx=10000)
        self.assertEqual(self.count_file().stat().st_size, 5)
        self.assertTrue(self.denied())

    def test_min_context(self):
        self.set_count(5)
        self.assertFalse(self.denied(ctx=100000))
        self.config(WINDOW + "[gate]\nmin_context = 0\n")
        self.assertTrue(self.denied(ctx=100000))
        self.config(WINDOW)
        self.setUp()
        self.set_count(5)
        self.assertTrue(self.denied(ctx=160000))

    def test_nudge_line_below_min_context_only(self):
        for _ in range(5):
            out = self.nudge("PostToolUse", ctx=100000)
        self.assertIn("hands-on calls in a row", out["additionalContext"])
        self.setUp()
        for _ in range(5):
            out = self.nudge("PostToolUse", ctx=160000)
        self.assertIsNone(out)

    def test_switches_off(self):
        self.set_count(5)
        self.config(WINDOW + "[gate]\nenabled = false\n")
        self.assertFalse(self.denied())
        self.config(WINDOW + "[nudge]\ncalls = 0\n")   # context_window overridden below
        self.config("[nudge]\ncontext_window = 300000\ncalls = 0\n")
        self.assertFalse(self.denied())

    def test_exemptions_never_denied_and_do_not_consume(self):
        self.set_count(5)
        heredoc = 'git add -A && git commit -m "$(cat <<\'EOF\'\nmsg; with && inside\nEOF\n)"'
        exempt = [("Bash", {"command": "synapse where"}),
                  ("Edit", {"file_path": "/x/.claude-work/current/PLAN.md"}),
                  ("Bash", {"command": "git commit -m x"}),
                  ("Bash", {"command": heredoc}),
                  ("Bash", {"command": "git -C /x push"}),
                  ("Bash", {"command": "cd /x && git push origin b"}),
                  ("Bash", {"command": "gh pr create --title t"})]
        for tool, ti in exempt:
            self.assertFalse(self.denied(tool=tool, ti=ti), ti)
        self.assertTrue(self.denied())   # threshold still due

    def test_chained_commit_is_not_exempt(self):
        self.set_count(5)
        self.assertTrue(self.denied(ti={"command": "pytest && git commit -m x"}))

    def test_shipping(self):
        for cmd in ("git commit -m x", "git push", "git -C /x push", "cd /x && git push origin b",
                    "gh pr create", "git add . && git commit -m x", "git -C /r add a; git commit"):
            self.assertTrue(gate.shipping(cmd), cmd)
        for cmd in ("pytest && git commit -m x", "git status", "make", "echo git commit",
                    "git log", "gh issue list"):
            self.assertFalse(gate.shipping(cmd), cmd)

    def test_reason_and_shape(self):
        self.set_count(5)
        out = self.gate()
        self.assertEqual(out, {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": REASON_5}})

    def test_other_tools_and_subagents_and_garbage(self):
        self.set_count(5)
        for tool in ("Agent", "Task", "Read", "Grep"):
            self.assertIsNone(self.gate(tool=tool, ti={}), tool)
        self.assertIsNone(self.gate(agent_id="a1"))
        for junk in (b"", b"not json", b"[1,2]", b"null"):
            r = run_gate(junk, self.home, cwd=self.dir)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, b""), junk)
        self.assertTrue(self.denied())   # nothing above consumed the threshold

    def test_project_override(self):
        self.config("[nudge]\ncontext_window = 300000\n")
        (self.proj / ".synapse.toml").write_text("[gate]\nmin_context = 0\n")
        self.set_count(5)
        self.assertFalse(self.denied(ctx=10000, cwd=False))
        self.assertTrue(self.denied(ctx=10000))


class StopTests(GateBase):
    def setUp(self):
        super().setUp()
        self.config("[nudge]\ncontext_window = 100000\n")
        self.work = self.proj / ".claude-work" / "current"

    def stop(self, ctx, **kw):
        return self.gate(event="Stop", ctx=ctx, **kw)

    def block(self, ctx):
        return {"decision": "block", "reason": CKPT.format(f"{round(ctx / 1000)}k")}

    def state(self):
        f = self.home / "state" / "context-s1.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def resume(self, stamp=True, ago=None):
        self.work.mkdir(parents=True, exist_ok=True)
        s = ""
        if stamp:
            when = datetime.now() - (ago or timedelta())
            s = f"Checkpoint written: {checkpoint.stamp_text(when)}\n"
        (self.work / "EXECUTION.md").write_text(f"# Exec\n\n## Resume\n{s}Next: x\n")

    def test_levels_once_each(self):
        self.work.mkdir(parents=True)
        self.assertIsNone(self.stop(50000))
        self.assertEqual(self.stop(65000), self.block(65000))
        self.assertIsNone(self.stop(70000))
        self.assertEqual(self.stop(92000), self.block(92000))
        self.assertIsNone(self.stop(95000))

    def test_stop_hook_active(self):
        self.work.mkdir(parents=True)
        self.assertIsNone(self.stop(65000, stop_hook_active=True))
        self.assertEqual(self.stop(65000), self.block(65000))   # not consumed

    def test_without_work_dir(self):
        self.assertIsNone(self.stop(65000))
        self.assertEqual(self.stop(92000), self.block(92000))

    def test_resume_written_after_crossing(self):
        self.work.mkdir(parents=True)
        self.nudge("PostToolUse", ctx=65000, ti={"command": "make"})
        if not (self.state().get("crossed") or {}).get("low"):
            (self.home / "state").mkdir(exist_ok=True)
            (self.home / "state" / "context-s1.json").write_text(
                json.dumps({"crossed": {"low": datetime.now().timestamp() - 5}}))
        self.resume()
        self.assertIsNone(self.stop(66000))

    def test_resume_older_than_crossing(self):
        self.work.mkdir(parents=True)
        self.resume(ago=timedelta(hours=2))
        self.assertEqual(self.stop(65000), self.block(65000))

    def test_unstamped_resume_uses_mtime(self):
        self.resume(stamp=False)
        (self.home / "state").mkdir(exist_ok=True)
        (self.home / "state" / "context-s1.json").write_text(
            json.dumps({"crossed": {"low": datetime.now().timestamp() - 600}}))
        self.assertIsNone(self.stop(65000))

    def test_dropping_below_clears_crossing(self):
        self.work.mkdir(parents=True)
        self.assertEqual(self.stop(65000), self.block(65000))
        self.assertTrue(self.state().get("crossed"))
        self.assertIsNone(self.stop(50000))
        self.assertFalse(self.state().get("crossed"))

    def test_switches_off(self):
        self.work.mkdir(parents=True)
        self.config("[nudge]\ncontext_window = 100000\n[gate]\ncheckpoint = false\n")
        self.assertIsNone(self.stop(65000))
        self.assertIsNone(self.stop(95000))
        self.config("[nudge]\ncontext_window = 0\n")
        self.assertIsNone(self.stop(65000))


if __name__ == "__main__":
    unittest.main()


WAIT = ("Synapse: a dispatched agent is still running. Rewrite your message: keep every result, "
        "answer, failure and question in it, and add one line naming what you are waiting for (only that "
        "line if there is nothing else; shorten a long report to its outcome and where the details are). "
        "The agent's report or the user's next message resumes you. Name the wait once: a later routine "
        "hand-in gets the whole message `No change.` Verify the report before calling the work done.")
RUNNING = [{"id": "a1", "type": "subagent", "status": "running", "agent_type": "synapse:implementer",
            "description": "fix loop"}]


class EffortFolderTests(GateBase):
    def setUp(self):
        super().setUp()
        self.config("[nudge]\ncontext_window = 100000\n")
        self.eff = make_effort(self.proj, "alpha")
        bind_session(self.home, "s1", self.proj, "alpha")
        self.cur = self.proj / ".claude-work" / "current"

    def test_resume_in_effort_satisfies_the_ask(self):
        self.assertEqual(self.gate(event="Stop", ctx=65000),
                         {"decision": "block", "reason": CKPT.format("65k")})
        (self.home / "state" / "context-s1.ckpt.low").unlink()
        (self.eff / "EXECUTION.md").write_text(
            f"# E\n\n## Resume\nCheckpoint written: {checkpoint.stamp_text(datetime.now())}\nNext: x\n")
        self.assertIsNone(self.gate(event="Stop", ctx=66000))

    def test_resume_in_current_does_not_satisfy_a_bound_session(self):
        self.cur.mkdir(parents=True)
        (self.cur / "EXECUTION.md").write_text(
            f"# E\n\n## Resume\nCheckpoint written: {checkpoint.stamp_text(datetime.now())}\nNext: x\n")
        self.assertIsNotNone(self.gate(event="Stop", ctx=65000))

    def test_low_level_needs_the_effort_folder_not_current(self):
        # bound: the effort folder exists, so the 60% ask fires although current/ does not
        self.assertFalse(self.cur.exists())
        self.assertIsNotNone(self.gate(event="Stop", ctx=65000))

    def test_artifacts_land_in_the_effort_folder(self):
        FIXTURE = Path(__file__).resolve().parent / "artifacts-sample.jsonl"
        self.tr.write_bytes(FIXTURE.read_bytes())
        r = run_gate({"session_id": "s1", "hook_event_name": "Stop", "transcript_path": str(self.tr),
                      "cwd": str(self.proj)}, self.home, cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.eff / "ARTIFACTS.md").is_file())
        self.assertFalse(self.cur.exists())

    def test_unbound_session_still_uses_current(self):
        FIXTURE = Path(__file__).resolve().parent / "artifacts-sample.jsonl"
        self.tr.write_bytes(FIXTURE.read_bytes())
        run_gate({"session_id": "s2", "hook_event_name": "Stop", "transcript_path": str(self.tr),
                  "cwd": str(self.proj)}, self.home, cwd=self.dir)
        self.assertTrue((self.cur / "ARTIFACTS.md").is_file())
        self.assertFalse((self.eff / "ARTIFACTS.md").exists())


class WaitTests(GateBase):
    """Stop: block once while background_tasks lists a running sub-agent; a person's prompt or a
    dispatch re-arms it, a hand-in does not."""

    def setUp(self):
        super().setUp()
        self.config("[nudge]\ncontext_window = 1000000\n")   # keep the checkpoint ask out of the way

    def stop(self, tasks, **kw):
        return self.gate(event="Stop", ctx=10000, background_tasks=tasks, **kw)

    def test_running_subagent_blocks_once_per_prompt(self):
        self.assertEqual(self.stop(RUNNING), {"decision": "block", "reason": WAIT})
        self.assertIsNone(self.stop(RUNNING))
        self.nudge("UserPromptSubmit", ctx=10000)        # a new prompt re-arms it
        self.assertEqual(self.stop(RUNNING), {"decision": "block", "reason": WAIT})

    def test_session_start_rearms_without_a_count_file(self):
        """A session that only dispatches has a spent wait marker and no count."""
        self.nudge("PostToolUse", ctx=10000, tool="Agent")
        self.assertIsNotNone(self.stop(RUNNING))
        self.assertFalse(self.count_file().exists())
        self.assertIsNone(self.stop(RUNNING))
        self.nudge("SessionStart", ctx=10000, source="compact", cwd=str(self.proj))
        self.assertIsNotNone(self.stop(RUNNING))

    def test_a_run_of_hand_ins_draws_one_block(self):
        blocks = 0
        for text in list(MACHINE.values()) * 2:
            blocks += self.stop(RUNNING, last_assistant_message="Two of the five parts are in.") is not None
            self.nudge("UserPromptSubmit", ctx=10000, prompt=text)
        self.assertEqual(blocks, 1)
        self.nudge("PostToolUse", ctx=10000, tool="Agent")   # a new dispatch: a new thing to wait for
        self.assertIsNotNone(self.stop(RUNNING))
        self.nudge("UserPromptSubmit", ctx=10000, prompt="how is it going?")
        self.assertIsNotNone(self.stop(RUNNING))

    KEEPER = {"id": "k1", "type": "subagent", "status": "running", "description": "Tracker",
              "agent_type": "synapse:keeper"}

    def test_a_running_keeper_alone_draws_no_ask_for_an_ordinary_message(self):
        for text in ("The table has 5 rows.", "No change.", "Which of the two should I merge?",
                     "The parser change is in and passes its 12 tests.",
                     "The header uses merged cells, so the export drops column B.",
                     "PR 12 is not merged yet; it needs your review.", "`git log --merged` lists them.",
                     "The landed cost column is price plus freight.", "It isn't merged.",
                     "Once the branches are merged I will tag the release."):
            with self.subTest(text=text):
                self.assertIsNone(self.stop([self.KEEPER], last_assistant_message=text))
        self.assertFalse(list((self.home / "state").glob("*.gate.wait")))   # the ask is still unspent

    def test_a_claim_of_finished_work_is_asked_while_a_keeper_runs(self):
        for text in ("Done: all four branches are merged.", "Everything is done.",
                     "The three branches are merged into main.", "add-mul and add-sub are merged; main is green.",
                     "All ready branches have landed and the tests pass.", "Merging is complete.",
                     "The merge queue is empty and everything passed."):
            with self.subTest(text=text):
                self.nudge("UserPromptSubmit", ctx=10000)
                self.assertIsNotNone(self.stop([self.KEEPER], last_assistant_message=text))
                # A named wait does not switch this off: a keeper can work for hours after it.
                self.assertIsNone(self.stop([self.KEEPER], last_assistant_message="Waiting on the keeper's merges."))
        self.nudge("UserPromptSubmit", ctx=10000)
        self.assertTrue(list((self.home / "state").glob("*.gate.named")))
        self.assertIsNone(self.stop([self.KEEPER], last_assistant_message="The table has 5 rows."))

    def test_a_keeper_beside_another_agent_changes_nothing(self):
        self.assertIsNotNone(self.stop([self.KEEPER] + RUNNING, last_assistant_message="The table has 5 rows."))

    def test_a_keeper_that_is_idle_or_has_no_type_or_message(self):
        self.assertIsNone(self.stop([], last_assistant_message="Done."))
        self.assertIsNone(self.stop([dict(self.KEEPER, status="completed")], last_assistant_message="Done."))
        self.assertIsNotNone(self.stop([self.KEEPER]))   # no message to judge: ask, as for any agent
        self.nudge("UserPromptSubmit", ctx=10000)
        self.assertIsNotNone(self.stop([dict(self.KEEPER, agent_type=["synapse:keeper"])],
                                       last_assistant_message="The table has 5 rows."))

    ROLES = ("agent", "sub-agent", "subagent", "scout", "implementer", "verifier", "researcher", "reviewer",
             "extractor", "keeper")
    PASS = [
        "Waiting on the scout's file list before I touch the parser.",
        "The verifier is still running; its report comes next.",
        "I will continue when the implementer reports.",
        "Two agents are working in the background on the docs and the tests.",
        "Both agents are running. Their results decide the next step.",
        "Awaiting the reviewer's findings.",
        "I've started the background tracker agent. I'm waiting on its updates.",
        "I launched the agent. I'm waiting for its row updates and its final report.",
        "Two scouts are out.\n\nWaiting for them.",
        "Blocked on the implementer's report.",
        "The scout hasn't reported yet; nothing else can start.",
        "The verifier hasn't come back yet.",
        "I'll write the notes once the v2.8.1 verifier reports.",
        "I'll verify the diff when\nthe implementer reports.",
        "I will fold the results in when the second implementer on the docs branch reports.",
        "I\u2019ll continue when the implementer\u2019s done.",
        "While the second implementer finishes, I'll draft the notes.",
        "Waiting on `synapse:verifier`.",
        "Still waiting on the report.",
        "Still waiting on the findings.",
        "The review is still running; I'll fold it in next.",
        "WAITING ON THE VERIFIER.",
        "The parser change is in and its tests pass.\n\n## Next for you\n\n- Open the settings page.\n- Pick the custom mode.\n\n"
        "The docs agent is still working on the guide; I'll read its report before I call this finished.",
        "Status line. " * 200 + "Waiting on the verifier's report.",
    ] + [f"Waiting on the {r}." for r in ROLES]
    BLOCK = [
        "All 412 tests pass and the PR is open.",
        "The fix is in place. Tests are still failing on Windows.",
        "PR 41 is open; CI is still running.",
        "The PR is open and waiting for your review.",
        "The PR is open. I'm waiting on its checks.",
        "The reviewer finished. The PR is open. I'm waiting on its checks.",
        "I briefed the scout. I'm not waiting for its report.",
        "The implementer's PR is open. I'm waiting on its checks.",
        "The reviewer's findings are fixed. CI is running on the PR; I'm waiting for it.",
        "The scout is back. Ana and Ben own row 4, and I'm waiting for their answer.",
        "The PR is open and waiting for review.",
        "PR 212 is open and awaiting review.",
        "The fix is pushed. One review comment is still pending.",
        "After the change, the parser returns None instead of raising.",
        "I started the dev server in the background.",
        "After reading the report I fixed the two findings; tests pass.",
        "After a report from QA came in I closed the ticket.",
        "After both reports came in I opened the PR.",
        "I did not wait for the reviewer; the PR is merged.",
        "I never wait for the reviewer on docs changes; the PR is merged.",
        "The PR is merged without waiting for the reviewer.",
        "I won't wait for the verifier; the PR is open.",
        "Rather than wait for the second reviewer, I merged the PR.",
        "The agent's patch is merged. The build is still running.",
        "**The reviewer's findings are fixed.** The build is still running.",
        "Summary:\n- The reviewer's findings are fixed\n- CI is still running\n- The PR is open",
        "## Reviewer findings\n\nAll fixed\n\nThe build is still running",
        "The reviewer's patch is still broken on Windows.",
        "After the reviewer's findings were all fixed in the parser, the tokenizer, the formatter, the command-line entry "
        "point, the documentation and the changelog, the nightly build finally completes.",
        "The deploy script is:\n\n```bash\nwait $PID  # for the agent\n```\n\nAll checks pass.",
        "`agent.wait()` now has a timeout.",
        "The hook's text was:\n\n> a dispatched agent is still running\n\nThe PR is open.",
        "Done. The implementer's fix is merged; I am still waiting on the reviewer.",
        "Fixed. The verifier is still running.",
        "**Done.** Waiting on the reviewer's findings.",
        "",
    ]

    def test_waiting_messages_pass(self):
        for msg in self.PASS:
            with self.subTest(msg=msg):
                self.nudge("UserPromptSubmit", ctx=10000)
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=msg))

    def test_other_messages_still_block(self):
        cases = [{"last_assistant_message": m} for m in self.BLOCK] + [{"last_assistant_message": 5}, {}]
        for kw in cases:
            with self.subTest(kw=kw):
                self.nudge("UserPromptSubmit", ctx=10000)
                self.assertEqual(self.stop(RUNNING, **kw), {"decision": "block", "reason": WAIT})

    def test_pass_does_not_claim_marker(self):
        self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
        self.assertEqual(self.stop(RUNNING, last_assistant_message="Done. The PR is open."),
                         {"decision": "block", "reason": WAIT})

    HAND_IN_ENDINGS = ("No change.", "Row 4 has two owners in the sources, Ana and Ben. Which one is right?",
                       "The migration is merged; 14 tests pass.")

    def test_hand_in_endings_pass_once_the_wait_is_named(self):
        for msg in self.HAND_IN_ENDINGS:
            with self.subTest(msg=msg):
                self.nudge("PostToolUse", ctx=10000, tool="Agent")
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
                for text in MACHINE.values():
                    self.nudge("UserPromptSubmit", ctx=10000, prompt=text)
                    self.assertIsNone(self.stop(RUNNING, last_assistant_message=msg))
        # it spends nothing: a claim of finished work is still asked about
        self.assertIsNotNone(self.stop(RUNNING, last_assistant_message="Done. The PR is open."))

    def test_no_change_does_not_replace_the_first_waiting_line(self):
        rearms = (("PostToolUse", {"tool": "Agent"}),
                  ("SessionStart", {"source": "compact", "cwd": str(self.proj)}))
        for event, kw in rearms:
            with self.subTest(event=event):
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
                self.nudge(event, ctx=10000, **kw)
                self.assertEqual(self.stop(RUNNING, last_assistant_message="No change."),
                                 {"decision": "block", "reason": WAIT})
                self.assertIsNone(self.stop(RUNNING, last_assistant_message="No change."))   # asked once

    def test_the_ask_does_not_cost_a_question_its_place(self):
        # -p output and a session's relayed report carry only the last message
        self.assertIn("keep every result, answer, failure and question", gate.WAIT)

    def test_claims_that_everything_is_finished_are_asked_after_the_wait_is_named(self):
        claims = ("Everything is done; the PR is open.", "Everything's finished.", "All work is complete.",
                  "All three slices are now merged.", "The work is done.", "Task complete.",
                  "I've finished the migration.", "It's all done.", "We're done.", "## Result\nEverything is done.",
                  "**All of it is done.** The PR is open.")
        for msg in claims:
            with self.subTest(msg=msg):
                self.nudge("PostToolUse", ctx=10000, tool="Agent")
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
                self.assertEqual(self.stop(RUNNING, last_assistant_message=msg),
                                 {"decision": "block", "reason": WAIT})
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=msg))   # one ask between re-arms

    def test_an_answer_to_the_user_is_not_sent_back_once_the_wait_is_named(self):
        self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
        for question in ("what port?", "and the host?"):
            self.nudge("UserPromptSubmit", ctx=10000, prompt=question)
            self.assertIsNone(self.stop(RUNNING, last_assistant_message="Port 8080, from `config.py:12`."))
        # the prompt still re-arms the ask itself
        for _ in range(2):
            self.assertIsNotNone(self.stop(RUNNING, last_assistant_message="Done. The PR is open."))
            self.nudge("UserPromptSubmit", ctx=10000, prompt="is it?")

    def test_a_part_that_finished_is_not_a_claim_of_finished_work(self):
        self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0]))
        for msg in ("The parser slice is done; 14 tests pass.", "Slice two is merged.",
                    "The scout found nothing. After the merge everything is done.",
                    "Not everything is done: slice 3 is left.", "Once everything is done I will merge.",
                    "I've finished reading the report: two findings need you.",
                    "All rows from Ana are merged; Ben's are open.",
                    "The scout says the task is complete, but its count is wrong."):
            with self.subTest(msg=msg):
                self.assertIsNone(self.stop(RUNNING, last_assistant_message=msg))

    def test_a_wait_named_in_a_message_another_ask_holds_counts(self):
        self.config("[nudge]\ncontext_window = 10000\n")
        out = self.stop(RUNNING, last_assistant_message=self.PASS[0])
        self.assertIn("/synapse:checkpoint", out["reason"])
        self.assertIsNone(self.stop(RUNNING, last_assistant_message="No change."))

    def test_the_line_a_block_drew_counts(self):
        self.assertIsNone(self.stop(RUNNING, last_assistant_message=self.PASS[0], stop_hook_active=True))
        self.assertIsNone(self.stop(RUNNING, last_assistant_message="No change."))

    def test_checkpoint_ask_comes_first_for_waiting_message(self):
        self.config("[nudge]\ncontext_window = 10000\n")
        out = self.stop(RUNNING, last_assistant_message=self.PASS[0])
        self.assertIn("/synapse:checkpoint", out["reason"])

    def test_finished_shell_or_no_tasks_pass(self):
        self.assertIsNone(self.stop([dict(RUNNING[0], status="completed")]))
        self.assertIsNone(self.stop([{"id": "b1", "type": "shell", "status": "running",
                                      "command": "tail -f x"}]))
        self.assertIsNone(self.stop([]))
        self.assertIsNone(self.gate(event="Stop", ctx=10000))   # field absent
        self.assertIsNone(self.stop("garbage"))

    def test_stop_hook_active_and_switch(self):
        self.assertIsNone(self.stop(RUNNING, stop_hook_active=True))
        self.config("[nudge]\ncontext_window = 1000000\n[gate]\nwait_for_agents = false\n")
        self.assertIsNone(self.stop(RUNNING))

    def test_checkpoint_ask_comes_first(self):
        self.config("[nudge]\ncontext_window = 10000\n")   # 10k of 10k: the 90% ask is due
        out = self.stop(RUNNING)
        self.assertIn("/synapse:checkpoint", out["reason"])
