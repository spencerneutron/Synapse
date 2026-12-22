"""Tests for tools/usage-report.py. Expected numbers are worked out by hand."""

import importlib.util
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from helpers import LIB  # noqa: F401  (sets up sys.path)

import nudge as hook

TOOL = Path(__file__).resolve().parent.parent / "tools" / "usage-report.py"
_spec = importlib.util.spec_from_file_location("usage_report", TOOL)
ur = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ur)

OPUS = "claude-opus-5-5"      # USD/M: input 4, 5m write 5, 1h write 8, read 0.20, output 20
HAIKU = "claude-haiku-4-5"    # USD/M: input 1, 5m write 1.25, 1h write 2, read 0.10, output 5
HAIKU55 = "claude-haiku-5-5"
WAIT = "Waiting on the reviewer's report."
_ids = itertools.count(1)


def at(hhmm, day=7):
    return f"2026-01-{day:02d}T{hhmm}:00Z"


def entry(kind, ts, **extra):
    return {"type": kind, "uuid": f"u{next(_ids)}", "timestamp": ts, **extra}


def asst(mid=None, ts=None, model=OPUS, i=0, w=0, r=0, o=0, split=None, stop="end_turn",
         text="ok", tools=(), extra=None):
    """split: (5-minute, 1-hour) written tokens."""
    usage = {"input_tokens": i, "cache_creation_input_tokens": w, "cache_read_input_tokens": r,
             "output_tokens": o, "speed": "standard", "inference_geo": "global", **(extra or {})}
    if split:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": split[0], "ephemeral_1h_input_tokens": split[1]}
    content = ([{"type": "text", "text": text}] if text else []) + list(tools)
    return entry("assistant", ts or at("12:00"), message={
        "id": mid or f"m{next(_ids)}", "model": model, "stop_reason": "tool_use" if tools else stop,
        "usage": usage, "content": content})


def tool(name, tid=None, **inp):
    return {"type": "tool_use", "id": tid or f"toolu_{next(_ids)}", "name": name, "input": inp}


def user(content="go", ts=None, origin=None, meta=False, **extra):
    if origin:
        extra["origin"] = {"kind": origin}
    return entry("user", ts or at("12:00"), isMeta=meta, message={"content": content}, **extra)


def result(text, error=True):
    return user([{"type": "tool_result", "is_error": error, "content": text}])


def attachment(body):
    return entry("attachment", at("12:00"), attachment=body)


def queued(origin, prompt="note"):
    return attachment({"type": "queued_command", "prompt": prompt, "origin": {"kind": origin}, "isMeta": True})


def hook_record(reason, event="Stop"):
    return attachment({"type": "hook_blocking_error", "hookEvent": event,
                       "blockingError": {"blockingError": reason}})


def feedback(reason):
    return user("Stop hook feedback: " + reason, meta=True)


def nudge(line, event="PostToolUse"):
    return attachment({"type": "hook_additional_context", "hookEvent": event, "content": [line]})


def compaction():
    return [entry("system", at("12:00"), subtype="compact_boundary"),
            user("This session is being continued from a previous conversation.", isCompactSummary=True)]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "projects"
        self.root.mkdir()

    def write(self, path, entries, raw=b""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes("".join(json.dumps(e) + "\n" for e in entries).encode("utf-8") + raw)
        return path

    def session(self, entries, sid="s1", project="proj", **kw):
        return self.write(self.root / project / f"{sid}.jsonl", entries, **kw)

    def agent(self, aid, entries, kind="synapse:scout", call=None, sid="s1", project="proj", desc="d"):
        folder = self.root / project / sid / "subagents"
        self.write(folder / f"agent-{aid}.jsonl", entries)
        meta = {"agentType": kind, "model": "x", "description": desc, "spawnDepth": 1,
                "toolUseId": call or f"toolu_{aid}", "isBuiltIn": False}
        (folder / f"agent-{aid}.meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def report(self, *args, root=None, tz=timezone.utc):
        o = ur.parser().parse_args(list(args))
        o.tz = tz
        return ur.build(ur.Report(o).run(ur.select(root or self.root, o.project)))

    def total(self, *args, **kw):
        return self.report(*args, **kw)["total"]

    def usd(self, got, **expected):
        for part, value in expected.items():
            self.assertAlmostEqual(got[part], value, places=6, msg=part)


class CostTests(Case):
    def test_cost_parts_and_weighted_share(self):
        self.session([asst(i=1000, w=3000, r=100_000, o=500, split=(1000, 2000))])
        self.agent("a", [asst(model=HAIKU, i=2000, w=4000, r=10_000, o=1000)])  # no split: all 5m
        t = self.total()
        # main: 1000*4; 1000*5 + 2000*8; 100000*0.2; 500*20; all 5m reprices the write as 3000*5
        self.usd(t["cost"]["main"]["usd"], input=0.004, cache_write=0.021, cache_read=0.02, output=0.01,
                 total=0.055, total_all_5m=0.049)
        # sub: 2000*1; 4000*1.25; 10000*0.1; 1000*5
        self.usd(t["cost"]["sub"]["usd"], input=0.002, cache_write=0.005, cache_read=0.001, output=0.005,
                 total=0.013, total_all_5m=0.013)
        self.usd(t["cost"]["all"]["usd"], input=0.006, cache_write=0.026, cache_read=0.021, output=0.015,
                 total=0.068, total_all_5m=0.062)
        # main 1000 + 3750 + 10000 + 2500 = 17250; sub 2000 + 5000 + 1000 + 5000 = 13000
        self.assertEqual(t["cost"]["all"]["weighted_tokens"], 30250)
        self.assertEqual(t["main_share_weighted_pct"], 57.0)  # 17250 / 30250

    def test_message_id_counted_once_across_entries_and_forks(self):
        first = [asst("m1", i=10, o=out) for out in (5, 40, 90)]
        self.session(first)
        self.agent("fork", first + [asst("s1", i=10, o=7)], kind="fork")
        cost = self.total()["cost"]
        self.assertEqual(cost["main"]["requests"], 1)
        self.assertEqual(cost["sub"]["requests"], 1)
        self.assertEqual(cost["all"]["tokens"]["output"], 97)  # 90 + 7
        self.assertEqual(cost["all"]["tokens"]["input"], 20)

    def one(self, **kw):
        self.session([asst(**kw)])
        return self.total()["cost"]["all"]

    def test_haiku_55_long_prompt_limit(self):
        # exactly 100,000 prompt: 10000*0.10 + 20000*0.125 + 70000*0.01 + 1000*0.50 = 4700
        low = self.one(model=HAIKU55, i=10_000, w=20_000, r=70_000, o=1000)
        self.usd(low["usd"], total=0.0047)
        # 100,001: 10000*0.50 + 20000*0.625 + 70001*0.05 + 1000*2.50 = 23500.05
        high = self.one(model=HAIKU55, i=10_000, w=20_000, r=70_001, o=1000)
        self.usd(high["usd"], total=0.023500)

    def test_fast_and_us_multipliers(self):
        fast, us = {"speed": "fast"}, {"inference_geo": "us"}
        # base: 1000*4 + 1000*20 = 24000
        for extra, want in ((fast, 0.048), (us, 0.0264), ({**fast, **us}, 0.0528)):
            self.usd(self.one(i=1000, o=1000, extra=extra)["usd"], total=want)
        no_fast = self.one(model="claude-sonnet-5-6", i=1000, extra=fast)
        self.assertIsNone(no_fast["usd"])
        self.assertEqual(no_fast["unpriced_requests"], 1)

    def test_model_ids(self):
        known = {"claude-haiku-4-5-20251001": "haiku-4-5", "claude-opus-4-20250514": "opus-4",
                 "claude-opus-5-5[1m]": "opus-5-5", "us.anthropic.claude-sonnet-4-5-20250929-v1:0": "sonnet-4-5",
                 "claude-opus-4-1@20250805": "opus-4-1"}
        for model, key in known.items():
            self.assertEqual(ur.model_key(model), key, model)
        for model in ("claude-opus-9-9", "claude-3-5-sonnet-20241022", "gpt-x"):
            self.assertIsNone(ur.model_key(model), model)

    def test_unknown_model_is_not_priced(self):
        self.session([asst(i=100), asst(model="claude-opus-9-9", i=100, o=10),
                      asst(model="claude-opus-9-9", i=100, o=10), asst(model="gpt-x", i=100, o=10),
                      asst(model="<synthetic>", i=999)])
        data = self.report()
        t = data["total"]
        self.assertEqual(t["not_priced"], [{"model": "claude-opus-9-9", "requests": 2},
                                           {"model": ur.masked("model", "gpt-x"), "requests": 1}])
        by_model = {m["model"]: m for m in t["cost"]["by_model"]}
        self.assertEqual(sorted(by_model), ["claude-opus-5-5", "claude-opus-9-9", ur.masked("model", "gpt-x")])
        self.assertIsNone(by_model["claude-opus-9-9"]["usd"])
        self.assertIsNone(by_model[ur.masked("model", "gpt-x")]["usd"])
        self.assertEqual(t["cost"]["all"]["requests"], 4)
        self.assertEqual(t["cost"]["all"]["weighted_tokens"], 550)  # 100 + 3 * (100 + 5*10)
        self.usd(t["cost"]["all"]["usd"], total=0.0004)  # the priced 100 input tokens only
        self.assertIn("NOT PRICED: claude-opus-9-9, 2 requests", ur.render(data, 10))

    def test_price_table_cache_multipliers(self):
        rows = [*ur.PRICES.items(), *((k, v[1]) for k, v in ur.LONG_PROMPT.items())]
        for name, (p_in, p_5m, p_1h, _, _) in rows:
            self.assertAlmostEqual(p_5m, 1.25 * p_in, msg=name)
            self.assertAlmostEqual(p_1h, 2 * p_in, msg=name)


class BucketTests(Case):
    PLUS2 = timezone(timedelta(hours=2))  # Friday 9 January 05:00 local is 03:00Z

    def starts(self, data):
        return [(b["start"], b["cost"]["all"]["requests"]) for b in data["buckets"]]

    def test_week_day_and_all(self):
        self.session([asst(ts=at("02:59", 9), i=1), asst(ts=at("03:00", 9), i=1)])
        week = self.report("--week-start", "fri 05:00", tz=self.PLUS2)
        self.assertEqual(self.starts(week), [("2026-01-02T05:00", 1), ("2026-01-09T05:00", 1)])
        day = self.report("--week-start", "fri 05:00", "--bucket", "day", tz=self.PLUS2)
        self.assertEqual(self.starts(day), [("2026-01-08T05:00", 1), ("2026-01-09T05:00", 1)])
        self.assertEqual(self.starts(self.report("--bucket", "all", tz=self.PLUS2)), [(None, 2)])

    def test_since_inclusive_until_exclusive(self):
        self.session([asst(ts=at("10:00"), o=1), asst(ts=at("11:00"), o=2), asst(ts=at("12:00"), o=4)])
        cost = self.total("--since", "2026-01-07T11:00+00:00", "--until", "2026-01-07T12:00+00:00")["cost"]["all"]
        self.assertEqual((cost["requests"], cost["tokens"]["output"]), (1, 2))

    def test_agent_started_before_since_is_cost_only(self):
        self.session([asst(ts=at("11:00"))])
        self.agent("a", [asst(ts=at("10:00"), i=1000), asst(ts=at("11:30"), i=1000)])
        data = self.report("--since", "2026-01-07T11:00+00:00")
        t = data["total"]
        self.assertEqual(t["cost"]["sub"]["requests"], 1)
        self.usd(t["cost"]["sub"]["usd"], total=0.004)
        self.assertEqual((t["sub_agents"], t["agent_types"], t["dispatches"]), (0, [], []))
        self.assertEqual(data["agents_started_before_range"], 1)

    def test_agent_row_stays_in_its_start_bucket(self):
        self.agent("a", [asst(ts=at("02:59", 9), i=1000), asst(ts=at("03:00", 9), i=1000)])
        one, two = self.report("--week-start", "fri 05:00", tz=self.PLUS2)["buckets"]
        self.assertEqual((one["sub_agents"], two["sub_agents"]), (1, 0))
        self.usd(one["cost"]["sub"]["usd"], total=0.004)
        self.usd(two["cost"]["sub"]["usd"], total=0.004)
        self.usd(one["dispatches"][0]["usd"], total=0.008)
        self.assertEqual(two["dispatches"], [])


class DispatchTests(Case):
    def test_counts_costs_overrides_and_first_requests(self):
        calls = [tool("Agent", "toolu_1", subagent_type="synapse:scout", model="haiku", prompt="p"),
                 tool("Agent", "toolu_2", subagent_type="synapse:scout", prompt="p"),
                 tool("Task", "toolu_3", subagent_type="synapse:scout", prompt="p"),
                 tool("Agent", "toolu_4", subagent_type="synapse:scout", prompt="p")]  # no transcript
        self.session([asst(tools=calls)])
        self.agent("1", [asst(model=HAIKU, i=1000), asst(model=HAIKU, i=5000)])
        self.agent("2", [asst(model=HAIKU, i=2000)])
        self.agent("3", [asst(model=HAIKU, i=3000)])
        self.agent("9", [asst(i=1000)], kind="synapse:verifier", call="toolu_none")
        t = self.total()
        scout, verifier = t["dispatches"]
        self.assertEqual((scout["type"], scout["model"], scout["agents"]), ("synapse:scout", "claude-haiku-4-5", 3))
        # agent costs 0.006, 0.002, 0.003
        self.usd(scout["usd"], total=0.011, mean=0.003667, median=0.003)
        self.assertEqual((scout["overrode_model"], scout["override_not_known"]), (1, 0))
        self.assertEqual((verifier["type"], verifier["model"], verifier["agents"]),
                         ("synapse:verifier", "claude-opus-5-5", 1))
        self.assertEqual((verifier["overrode_model"], verifier["override_not_known"]), (0, 1))
        first = {a["type"]: a["median_first_request"] for a in t["agent_types"]}
        self.assertEqual(first, {"synapse:scout": 2000, "synapse:verifier": 1000})  # 1000, 2000, 3000
        self.assertEqual((t["dispatch_calls"], t["dispatch_calls_without_agent"]), (4, 1))


class TriggerTests(Case):
    def test_triggers_and_their_cost(self):
        def a(thousands, **kw):  # costs 0.004 per thousand
            return asst(i=thousands * 1000, **kw)

        self.session([
            user("opening", turnOrigin="host_synthetic"), a(1),                     # brief
            user("hi", origin="human"), a(2),                                       # person
            user("done", origin="task-notification"), user("msg", origin="peer"),
            a(3),                                                                   # peer beats task
            user("done", origin="task-notification"), a(4, stop="tool_use"),        # task
            *compaction(), a(1),                                                    # still task
            user("reminder", turnOrigin="host_synthetic"), a(5),                    # notice
            user("done", origin="task-notification"), user("m", origin="peer"), user("me", origin="human"),
            a(6, stop="tool_use"), queued("peer"), a(7),                            # person
            user("again", origin="human"), a(1),                                    # person
            hook_record("Synapse: keep going"), feedback("Synapse: keep going"), a(2),  # same turn
        ])
        t = self.total()
        rows = {r["trigger"]: r for r in t["main_cost_by_trigger"]}
        #           turns, requests, arrived mid-turn, USD
        want = {"brief": (1, 1, 0, 0.004), "person": (3, 5, 0, 0.072),  # 0.008+0.024+0.028+0.004+0.008
                "peer": (1, 1, 1, 0.012), "task": (1, 2, 0, 0.020), "notice": (1, 1, 0, 0.020)}
        self.assertEqual(sorted(rows), sorted(want))
        for name, (turns, requests, mid, usd) in want.items():
            r = rows[name]
            self.assertEqual((r["turns"], r["requests"], r["arrived_mid_turn"]), (turns, requests, mid), name)
            self.usd(r["usd"], total=usd)
        self.usd(t["cost"]["main"]["usd"], total=0.128)  # the five rows add up to this
        self.assertEqual(t["main_cost_after_stop_block"]["requests"], 1)
        self.usd(t["main_cost_after_stop_block"]["usd"], total=0.008)


class HookTests(Case):
    def test_compactions_and_stop_blocks(self):
        reasons = ["Synapse: a dispatched agent is still running. Wait for it.",
                   "Synapse: the context is about 150k. Checkpoint.",
                   "Emission contract: the final message is too long.", "lint failed"]
        self.session([user(), *compaction(), asst(),
                      *[e for r in reasons for e in (hook_record(r), feedback(r), asst())]])
        self.session([user(), asst(), feedback(reasons[3]), asst()], sid="s2")  # no hook record
        self.agent("a", [user(), *compaction(), *compaction(), asst()])
        t = self.total()
        self.assertEqual(t["compactions"], {"main": 1, "sub": 2})
        got = {(b["tier"], b["reason"]): b["count"] for b in t["stop_blocks"]}
        self.assertEqual(got, {("main", "wait for an agent"): 1, ("main", "checkpoint"): 1,
                               ("main", "emission contract"): 1, ("main", "another hook"): 2})

    def test_denials_and_nudges(self):
        gate = "PreToolUse:Bash hook error: Synapse gate: 5 hands-on calls in this step."
        self.session([
            asst(), result(gate), result(gate),
            result(gate, error=False),  # ordinary output that quotes the text
            result("grep failed: lib/synapse/gate.py: Synapse gate: {n}"),  # an error, not from a hook
            result("PreToolUse:Agent hook error: Synapse: helper limit reached (6 dispatches)."),
            nudge("Synapse: a step over about five tool calls belongs in a sub-agent.", "UserPromptSubmit"),
            nudge("Synapse: a step over about five tool calls belongs in a sub-agent."),
            nudge("Synapse: 8 hands-on calls in this step."),
            nudge("Synapse: 9 shell calls in this review."),
            nudge("Synapse: the context is about 150k."),
            nudge("Synapse: idle 70 minutes."),
            nudge(hook.DEPUTY_LINE.format(n=6)), nudge(hook.SWITCH_LINE.format(n=11)),
            nudge("Synapse recall (automatic): a note", "UserPromptSubmit"),
            nudge("Synapse: idle 70 minutes.", "SessionStart"),  # not a nudge event
        ])
        self.agent("a", [asst(), result(gate)])
        t = self.total()
        self.assertEqual(t["gate_denials"], {"main": 2, "sub": 1})
        self.assertEqual(t["helper_denials"], {"main": 1, "sub": 0})
        self.assertEqual(t["nudges"], {"digest line": 2, "hands-on count": 1, "review shell count": 1,
                                       "context size": 1, "idle cache": 1, "recall hint": 1,
                                       "deputy suggestion": 1, "Opus suggestion": 1})


class WordingTests(unittest.TestCase):
    def test_hook_wording_matches_its_source(self):
        """Reword a hook message and this fails: update BLOCKS or NUDGES in usage-report.py too."""
        root = TOOL.parent.parent
        source = "".join((root / f).read_text(encoding="utf-8") for f in (
            "lib/synapse/gate.py", "lib/synapse/nudge.py", "lib/synapse/continuation.py",
            "lib/synapse/hint.py", "lib/synapse/recall.py", "hooks/emission_check.py", "hooks/emission_patterns.json"))
        for _, mark in ur.BLOCKS:
            self.assertIn(mark, source)
        for mark in ("Synapse gate:", "Synapse: a step over about", "} hands-on calls", "} shell calls",
                     "Synapse: the context is about", "Synapse: idle ", "Synapse recall (automatic)"):
            self.assertIn(mark, source)


class WaitingTests(Case):
    def finals(self, entries):
        self.session(entries)
        return self.total()["final_messages"]

    def test_waiting_lines_and_longest_run(self):
        def turn(text):
            return [user("next", origin="human"), asst(text=text)]

        texts = [WAIT, WAIT, "Waiting on the scout.\nThe first half is done.", WAIT,
                 "Waiting for your answer.", "All 12 tests pass.", WAIT, WAIT, WAIT]
        entries = [e for text in texts for e in turn(text)]
        entries += turn(WAIT) + [hook_record("lint"), feedback("lint"), asst(text="Report: done.")]
        # 10 final messages (the sent-back one is out); lines 1, 2, 4, 7, 8, 9 wait
        self.assertEqual(self.finals(entries),
                         {"count": 10, "waiting_lines": 6, "waiting_pct": 60.0, "longest_run": 3,
                          "no_change": 0, "waiting_or_no_change_pct": 60.0})

    def test_message_sent_back_by_two_hooks(self):
        entries = [user("a", origin="human"), asst(text="All done."),
                   user("b", origin="human"), asst(text=WAIT),
                   hook_record("lint"), hook_record("format"), feedback("lint"), feedback("format"),
                   asst(text="Report: done.")]
        # only WAIT was sent back: "All done." and "Report: done." are final
        self.assertEqual(self.finals(entries)["count"], 2)


class LongLivedTests(Case):
    def build_agents(self):
        def back(hhmm, thousands):
            return asst(ts=at(hhmm), i=thousands * 1000, tools=[tool("SubagentHandback", message="m")], text="")

        self.agent("a", [user("brief"), back("10:00", 1),
                         user("more", origin="peer"), back("10:30", 2),
                         queued("coordinator"), back("11:00", 3),
                         asst(ts=at("12:30"), i=6000)])
        self.agent("b", [user("brief"), asst(i=1000), user("more", origin="peer"), asst(i=1000),
                         user("more", origin="peer"), asst(i=1000)])
        self.agent("c", [user("brief"), asst(i=1000), user("more", origin="peer"), asst(i=1000)])

    def test_rows(self):
        self.build_agents()
        lived = self.total()["long_lived"]
        self.assertEqual(lived["agents"], 2)
        a, b = lived["rows"]
        keys = ("inbound_messages", "hand_backs", "turns", "requests", "hours", "mean_context")
        # a: end_turn not a hand-back (it has the tool); 10:00 to 12:30; (1+2+3+6)k / 4
        self.assertEqual([a[k] for k in keys], [2, 3, 3, 4, 2.5, 3000])
        self.assertEqual([b[k] for k in keys], [2, 3, 3, 3, 0.0, 1000])  # b: end_turns are its hand-backs
        self.assertEqual(lived["share_of_agent_weighted_pct"], 88.2)  # (12000 + 3000) / 17000

    def test_threshold(self):
        self.build_agents()
        self.assertEqual(self.total("--long-lived", "2")["long_lived"]["agents"], 3)
        self.assertEqual(self.total("--long-lived", "4")["long_lived"]["agents"], 0)


class PrivacyTests(Case):
    PROJECT, DESC, TYPE = "-x-PLANTED-PROJECT", "PLANTED-DESC", "PLANTED-TYPE-deploy"
    NEVER = ("PLANTED-PROMPT", "PLANTED-TEXT", "PLANTED-INPUT")

    def outputs(self, *args):
        p = self.PROJECT
        call = tool("Agent", "toolu_a", subagent_type=self.TYPE, prompt="PLANTED-INPUT")
        self.session([user("PLANTED-PROMPT"), asst(text="PLANTED-TEXT", tools=[call]),
                      asst(tools=[tool("Bash", command="PLANTED-INPUT")]),
                      result("PreToolUse:Bash hook error: Synapse gate: PLANTED-INPUT"),
                      nudge("Synapse: idle PLANTED-TEXT"), queued("peer", "PLANTED-PROMPT"),
                      asst(text="Waiting on PLANTED-TEXT."), hook_record("PLANTED-TEXT"),
                      feedback("PLANTED-TEXT"), asst(text="PLANTED-TEXT")], project=p)
        self.agent("a", [user("PLANTED-PROMPT"), *[asst(text="PLANTED-TEXT", i=1) for _ in range(3)]],
                   kind=self.TYPE, desc=self.DESC, project=p)
        data = self.report(*args)
        return ur.render(data, 10), json.dumps(data)

    def test_default_output_has_no_names_or_text(self):
        for out in self.outputs():
            self.assertNotIn("PLANTED", out)
            self.assertRegex(out, r"\bcustom-[0-9a-f]{6}\b")

    def test_show_names_adds_names_but_no_message_text(self):
        for out in self.outputs("--show-names"):
            for name in (self.PROJECT, self.DESC, self.TYPE):
                self.assertIn(name, out)
            for text in self.NEVER:
                self.assertNotIn(text, out)


class ReviewRegressionTests(Case):
    """One test per defect that the adversarial review confirmed."""

    def triggers(self, entries, **kw):
        self.session(entries, **kw)
        return {t["trigger"]: t["turns"] for t in self.total()["main_cost_by_trigger"]}

    def test_a_partial_bucket_says_so(self):
        # Mondays: 2026-01-05 and 2026-01-12.
        self.session([asst(ts=at("12:00", 6), i=1), asst(ts=at("12:00", 13), i=1)])
        with mock.patch.object(ur, "now", lambda: datetime(2026, 1, 14, 12, tzinfo=timezone.utc)):
            data = self.report("--since", "2026-01-06T00:00+00:00")
        # first week from Tuesday: 6 of 7; second up to Wednesday noon: 2.5 of 7
        self.assertEqual([(b["days_covered"], b["days"]) for b in data["buckets"]], [(6.0, 7), (2.5, 7)])
        text = ur.render(data, 10)
        self.assertIn("2.5 of 7", text)
        self.assertIn("week from 2026-01-12 00:00, partial: 2.5 of 7 days", text)
        for until, days in (("2026-01-14T12:00+00:00", 2.5), ("2026-01-18T23:00+00:00", 6.9), ("2026-01-19T00:00+00:00", 7)):
            self.assertEqual(self.report("--until", until)["buckets"][1]["days_covered"], days, until)

    def test_local_command_starts_no_turn(self):
        peer = user("Another Claude session sent a message: x", meta=True, origin="peer")
        local = [user("<local-command-caveat>c</local-command-caveat>", meta=True),
                 user("<command-name>/model</command-name>"), user("<local-command-stdout>s</local-command-stdout>")]
        for lead in (local, local[1:]):
            self.assertEqual(self.triggers([*lead, peer, asst()]), {"peer": 1})
        self.assertEqual(self.triggers([*local[:2], peer, asst()]), {"peer": 1})  # a command without output
        skill = user("<command-name>/synapse:recall</command-name>")
        self.assertEqual(self.triggers([skill, asst()]), {"person": 1})
        self.assertEqual(self.triggers([skill, *local, asst()]), {"person": 1})  # only /model is dropped
        shell = user("<bash-input>ls</bash-input>")
        self.assertEqual(self.triggers([local[0], shell, asst(), skill, asst()]), {"person": 2})

    def test_sdk_prompts_are_read_by_their_text(self):
        got = self.triggers([user("do it", turnOrigin="sdk"), asst(),
                             user("<cross-session-message from='x'>hi</cross-session-message>", turnOrigin="sdk"), asst()])
        self.assertEqual(got, {"person": 1, "peer": 1})
        for opening in ("Background (from the session that started this one): x", "Task (from the session y): x"):
            self.assertEqual(self.triggers([user(opening, turnOrigin="sdk"), asst()]), {"brief": 1})

    def test_a_reminder_beside_a_message_is_not_a_trigger(self):
        got = self.triggers([user("go", origin="human"), asst(),
                             user("<system-reminder>r</system-reminder>", meta=True), asst()])
        self.assertEqual(got, {"person": 1})

    def test_a_message_or_an_interrupt_ends_an_open_turn(self):
        go, call = user("go", origin="human"), asst(tools=[tool("Bash")])
        self.assertEqual(self.triggers([go, call, user("m", origin="peer", meta=True), asst()]), {"person": 1, "peer": 1})
        got = self.triggers([go, asst(tools=[tool("Bash")]), user("[Request interrupted by user]"), queued("peer"), asst()])
        self.assertEqual(got, {"person": 1, "peer": 1})

    def test_agent_turns(self):
        def call():
            return asst(tools=[tool("Bash")])
        self.agent("a", [user("brief"), call(),                       # turn 1, left open
                         user("m", origin="peer", meta=True), call(),  # a message of its own: turn 2
                         queued("peer"), call(),                       # queued into the open turn
                         asst(model="<synthetic>"), queued("peer"), asst()])  # after an API error: turn 3
        row = self.total()["long_lived"]["rows"][0]
        self.assertEqual((row["turns"], row["inbound_messages"], row["requests"]), (3, 3, 4))

    def test_older_and_repeated_entries(self):
        repeated = compaction()
        self.session([user("go"), asst(i=10), {**asst(i=5), "isSidechain": True}, *repeated, *repeated,
                      asst(w=1000, split=(100, 200))])  # 700 written tokens outside the split: 5-minute
        self.write(self.root / "proj" / "s1" / "subagents" / "workflows" / "r1" / "journal.jsonl", [asst(i=99)])
        self.write(self.root / "proj" / "s1" / "subagents" / "workflows" / "r1" / "agent-w.jsonl", [asst(i=7)])
        t = self.total()
        self.assertEqual(t["cost"]["sub"]["tokens"]["input"], 12)  # 5 in the main file + 7
        self.assertEqual(t["compactions"], {"main": 1, "sub": 0})
        self.usd(t["cost"]["main"]["usd"], cache_write=0.0056)  # 800 * 5 + 200 * 8 = 5600

    def test_an_api_error_ends_the_turn(self):
        call = asst(tools=[tool("Bash")])
        got = self.triggers([user("go", origin="human"), call, result("x", error=False),
                             asst(model="<synthetic>"), queued("task-notification"), asst()])
        self.assertEqual(got, {"person": 1, "task": 1})

    def test_only_the_message_sent_back_is_dropped(self):
        block = feedback("Synapse: a dispatched agent is still running.")
        self.session([user("go"), asst(text="First."), user("more"), asst(text=""), block, asst(text="Second.")])
        self.assertEqual(self.total()["final_messages"]["count"], 2)

    def test_two_text_blocks_are_two_lines(self):
        report, wait = asst("m1", text="Here is the report."), asst("m1", text=WAIT)
        self.session([user("go"), report, wait])
        self.assertEqual(self.total()["final_messages"]["waiting_lines"], 0)

    def test_no_change_endings_are_counted_apart(self):
        entries = [user("go", origin="human")]
        for text in (WAIT, "No change.", WAIT, "**No change**", "No change to the parser."):
            entries += [asst(text=text), user("next", origin="peer")]
        self.session(entries)
        got = self.total()["final_messages"]
        self.assertEqual((got["count"], got["waiting_lines"], got["longest_run"], got["no_change"]), (5, 2, 2, 2))
        self.assertEqual((got["waiting_pct"], got["waiting_or_no_change_pct"]), (40.0, 80.0))

    def test_wait_wording(self):
        for text in (WAIT, "Still waiting for the merge.", "The verifier is still running.",
                     "Waiting on " + ", ".join(["one more agent's report"] * 30) + "."):
            self.assertTrue(ur.is_waiting(text), text)
        for text in ("I fixed the wait loop.", "Waiting for the user's decision.", "Waiting for your answer.",
                     "Done. " * 60 + "Waiting on the agent."):
            self.assertFalse(ur.is_waiting(text), text)

    def test_fork_messages_are_all_inbound(self):
        turns = [e for n in range(3) for e in (user("note", origin="coordinator", meta=True), asst())]
        self.agent("f", turns, kind="fork")
        self.assertEqual(self.total()["long_lived"]["rows"][0]["inbound_messages"], 3)

    def test_wrong_types_do_not_stop_the_report(self):
        odd = [[], {}, 5, None, "x", [1], {"a": 1}]
        entries = [asst(i=10)]
        for v in odd:
            entries += [user("x", origin=None, turnOrigin=v), {**user("x"), "origin": v}, user(v),
                        attachment(v), attachment({"type": v, "hookEvent": v}), queued(v, prompt=v),
                        attachment({"type": "hook_additional_context", "hookEvent": v, "content": v}),
                        attachment({"type": "hook_additional_context", "hookEvent": "PostToolUse", "content": v}),
                        attachment({"type": "hook_blocking_error", "hookEvent": "Stop", "blockingError": v}),
                        asst(tools=[{"type": "tool_use", "id": v, "name": v, "input": v}]),
                        asst(tools=[{"type": "tool_use", "id": v, "name": "Agent", "input": v}]),
                        asst(model=v), asst(extra={"input_tokens": v, "speed": v, "cache_creation": v}),
                        {**asst(), "message": v}, {**user("x"), "message": v, "uuid": v}]
        for ts in ("0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00Z", 5, None, "x"):
            entries.append(asst(ts="x") | {"timestamp": ts})
        for n in (float("inf"), float("nan"), 10 ** 400, -5):
            entries.append(asst(extra={"input_tokens": n, "output_tokens": n}))
        self.session(entries)
        self.assertGreater(self.report(tz=timezone(timedelta(hours=-5)))["total"]["cost"]["main"]["requests"], 0)
        for n, v in enumerate(odd):
            self.agent(f"a{n}", [user("brief"), asst(i=1)])
            meta = self.root / "proj" / "s1" / "subagents" / f"agent-a{n}.meta.json"
            meta.write_text(json.dumps({k: v for k in ("agentType", "toolUseId", "description", "isBuiltIn")}),
                            encoding="utf-8")
        data = self.report("--show-names")
        ur.render(data, 10)
        self.assertEqual(data["total"]["sub_agents"], len(odd))
        self.assertEqual(data["total"]["cost"]["main"]["tokens"]["input"], 10 + 5)  # the one valid odd value is 5

    def test_masked_names_are_stable_and_shown_on_request(self):
        def names(*args):
            t = self.total(*args)
            return {d["type"] for d in t["dispatches"]}, {m["model"] for m in t["not_priced"]}
        self.agent("a", [asst(model="acme-secret-model")], kind="acme-deployer")
        first = names()
        self.agent("b", [asst()], kind="zeta")
        self.agent("c", [asst()], kind="zeta")
        second = names()
        self.assertLess(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertNotIn("acme", repr(second))
        self.assertNotIn("acme", ur.model_name("acme.claude-opus-9-9"))
        self.assertEqual(ur.model_name("us.anthropic.claude-opus-9-9"), "us.anthropic.claude-opus-9-9")
        self.assertEqual(names("--show-names"), ({"acme-deployer", "zeta"}, {"acme-secret-model"}))

    def test_missing_prices_are_marked_in_the_text(self):
        self.agent("a", [asst(i=1000)])
        self.agent("b", [asst("x1", i=1000), asst("x2", model="claude-opus-9-9", i=1000), asst("x3", i=1000)])
        text = ur.render(self.report(), 10)
        self.assertIn("(1 agents not priced)", text)
        self.assertRegex(text, r"0\.01\*")  # 3 priced requests of 1000 * 4 / 1M = 0.012
        self.assertIn("* Some requests have no price", text)

    def test_a_folder_that_cannot_be_listed_is_counted(self):
        self.session([asst()])
        real = os.scandir

        def deny(path="."):
            if Path(path).name == "proj":
                raise PermissionError("no")
            return real(path)
        with mock.patch.object(ur.os, "scandir", deny):
            data = self.report()
        self.assertEqual(data["skipped"]["unreadable_files"], 1)


class RobustnessTests(Case):
    def test_bad_lines_meta_and_empty_file(self):
        good = json.dumps(asst(i=1)).encode("utf-8").replace(b'"ok"', b'"o\xff"')  # still JSON
        self.session([], raw=b'{"type": \n[1, 2]\n"text"\n\xff\xfe\x00junk\n' + good + b"\n")
        self.session([], sid="empty")
        sub = self.root / "proj" / "s1" / "subagents"
        self.write(sub / "agent-nometa.jsonl", [asst(i=1)])
        self.write(sub / "agent-badmeta.jsonl", [asst(i=1)])
        (sub / "agent-badmeta.meta.json").write_bytes(b"{not json\xff")
        self.write(sub / "agent-empty.jsonl", [])
        data = self.report()
        self.assertEqual(data["skipped"]["broken_lines"], 4)
        self.assertEqual(data["total"]["cost"]["all"]["requests"], 3)
        self.assertEqual([(t["type"], t["agents"]) for t in data["total"]["agent_types"]], [("unknown", 2)])

    def names(self, *wanted):
        return [d.name for d in ur.select(self.root, list(wanted))]

    def test_project_filter(self):
        path = os.path.join(self.tmp.name, "my.app")
        os.mkdir(path)
        own = ur.folder_name(os.path.realpath(path))
        for name in (own, own + "--claude-worktrees-x", own + "-other", "alpha-one", "beta-two", "gamma"):
            (self.root / name).mkdir()
        self.assertEqual(self.names("*one"), ["alpha-one"])
        self.assertEqual(self.names("*one", "beta*"), ["alpha-one", "beta-two"])
        self.assertEqual(self.names(path), sorted([own, own + "--claude-worktrees-x"]))

    def run_tool(self, *args, env=None):
        return subprocess.run([sys.executable, str(TOOL), "--root", str(self.root), *args],
                              capture_output=True, env=env)

    def test_no_match_is_an_error(self):
        self.session([asst(i=1)])
        p = self.run_tool("--project", "nothing-like-this")
        self.assertEqual((p.returncode, p.stdout), (1, b""))

    def test_utf8_output_under_a_cp1252_pipe(self):
        desc = "Prüfung – β"
        self.agent("a", [user("brief"), *[asst(i=1) for _ in range(3)]], desc=desc)
        env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
        env.pop("PYTHONUTF8", None)
        p = self.run_tool("--show-names", "--bucket", "all", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(desc, p.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
