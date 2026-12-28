#!/usr/bin/env python3
"""
usage-report.py — cost and behavior of multi-agent work, per week, from
Claude Code transcripts.

  python3 tools/usage-report.py [--project GLOB_OR_PATH]... [--week-start "fri 05:00"]
                                [--since WHEN] [--until WHEN] [--json]

It reads every session under ~/.claude/projects (or $CLAUDE_CONFIG_DIR/projects),
<project>/<session>.jsonl, and its sub-agents, <session>/subagents/**/*.jsonl
with their .meta.json. The line schema is undocumented: a line that does not
parse is skipped and counted. context-cost.py looks at one session in detail;
this tool sums many.

How it counts:
  request     one API response, keyed on message.id across all files: a response
              is written as several entries, and a fork's file repeats its parent's
  cost        list prices from PRICES below. 5-minute and 1-hour cache writes are
              priced apart when the transcript records the split, else as 5-minute.
              "all 5m" reprices every write at the 5-minute rate, for comparison.
              A model that is not in the table is reported as not priced.
              Only calls the transcripts record are in it: the call that writes a
              compaction summary, other side calls of the app and web-search fees
              are not, so the real cost is somewhat higher
  weighted    input + 1.25 x cache write + 0.1 x cache read + 5 x output tokens
  bucket      by local time. A request counts in its own bucket; a sub-agent's row
              counts whole in the bucket where it started. Agents that started
              before --since are left out of the per-agent tables, not of the cost.
              "days" shows how much of a bucket the range and today cover; do not
              compare a partial week with a full one. Claude Code deletes old
              transcripts (cleanupPeriodDays), so an old week can be incomplete.
              Where the clocks go back, set no week start inside the repeated hour
  trigger     what started the main-session turn. A Stop-hook block and a
              compaction continue the turn they interrupt; a message that arrives
              in the middle of a turn does not start one. "Another notice" is
              mostly the app's: a side session's report, a reminder, a CI event.
              A session that another session started opens with a brief
  waiting     a final message of one line with wait wording (English) in its first
              300 characters, unless it waits for the user. A wording match: read
              the trend, not the single count. A message a Stop hook sent back is
              not final
  no change   a final message that is only "No change.", the ending Synapse's rules
              give a routine hand-in. Counted apart from the waiting lines; it
              neither extends nor breaks a run of them. Each one is still a turn,
              so compare "waiting or no change" between weeks
  long-lived  a sub-agent with 3 or more inbound messages (its brief not counted)
              or 3 or more hand-backs; --long-lived changes the number. An agent
              that never calls the hand-back tool counts each end of turn as one

It prints numbers, Claude model names and agent types. Project names, paths,
prompts and agent descriptions stay out. An agent type from outside Claude Code
and Synapse prints as custom-<hash>, a model that is not Claude's as
model-<hash>, the same in every run; --show-names prints the names. It writes nothing.
"""

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _sibling(name):
    """Load a script from this folder whose file name has a hyphen."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cc = _sibling("context-cost")

# USD per million tokens: input, 5-minute cache write, 1-hour cache write, cache read, output.
PRICES_AS_OF = "2026-12-22"
PRICES_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICES = {
    "fable-5-2": (8, 10, 16, 0.20, 40),
    "mythos-5-2": (8, 10, 16, 0.20, 40),
    "fable-5-1": (10, 12.5, 20, 0.25, 50),
    "mythos-5-1": (10, 12.5, 20, 0.25, 50),
    "fable-5": (10, 12.5, 20, 1, 50),
    "mythos-5": (10, 12.5, 20, 1, 50),
    "opus-5-6": (4, 5, 8, 0.20, 20),
    "opus-5-5": (4, 5, 8, 0.20, 20),
    "opus-5": (5, 6.25, 10, 0.50, 25),
    "opus-4-8": (5, 6.25, 10, 0.50, 25),
    "opus-4-7": (5, 6.25, 10, 0.50, 25),
    "opus-4-6": (5, 6.25, 10, 0.50, 25),
    "opus-4-5": (5, 6.25, 10, 0.50, 25),
    "opus-4-1": (15, 18.75, 30, 1.50, 75),
    "opus-4": (15, 18.75, 30, 1.50, 75),
    "sonnet-5-6": (2, 2.5, 4, 0.10, 10),
    "sonnet-5-5": (2, 2.5, 4, 0.10, 10),
    "sonnet-5": (2, 2.5, 4, 0.20, 10),
    "sonnet-4-6": (3, 3.75, 6, 0.30, 15),
    "sonnet-4-5": (3, 3.75, 6, 0.30, 15),
    "sonnet-4": (3, 3.75, 6, 0.30, 15),
    "haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "haiku-4-5": (1, 1.25, 2, 0.10, 5),
}
# Models whose price depends on the prompt length (all input tokens): limit, prices above it.
LONG_PROMPT = {"haiku-5-5": (100_000, (0.50, 0.625, 1, 0.05, 2.50))}
FAST_MODELS = {"fable-5-2", "mythos-5-2", "opus-5-6", "opus-5-5", "opus-5"}  # fast mode: 2x every price
FAST, US_ONLY = 2.0, 1.1  # US_ONLY: inference_geo "us"

W_INPUT, W_WRITE, W_READ, W_OUTPUT = 1, 1.25, 0.1, 5
MODEL_ID = re.compile(r"^(?:[a-z]{2,6}\.)?(?:anthropic\.)?claude-(fable|mythos|opus|sonnet|haiku)-(\d{1,2})"
                      r"(?:-(\d{1,2}))?(?:[-@]\d{8})?(?:-v\d+(?::\d+)?)?(?:\[1m\])?$")
CLAUDE_ID = re.compile(r"^(?:(?:us|us-gov|eu|apac|global|jp|au)\.)?(?:anthropic\.)?claude"
                       r"(?:[-@.:](?:\d+|v\d+|fable|mythos|opus|sonnet|haiku|instant|preview|latest|default))+(?:\[1m\])?$")
BUILTIN_TYPES = {"general-purpose", "claude", "Explore", "Plan", "fork", "claude-code-guide",
                 "statusline-setup", "output-style-setup", "web-fetch", "unknown"}
OUR_TYPE = re.compile(r"^synapse:[a-z-]{1,40}$")
DISPATCH = {"Agent", "Task"}
HANDBACK = "SubagentHandback"
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
TIERS = (("main", "main"), ("sub", "sub-agent"))
TRIGGERS = (("person", "a person"), ("peer", "a peer message"), ("brief", "the brief of a started session"),
            ("task", "a task notification"), ("notice", "another notice"), ("unknown", "not known"))
RANK = {k: i for i, (k, _) in enumerate(TRIGGERS)}  # several at once: a person wins, then a peer
ORIGINS = {"human": "person", "peer": "peer", "coordinator": "peer",
           "task-notification": "task", "task_notification": "task",
           "host_synthetic": "notice", "unclassified": None}
# How a message opens. The first group is read before the recorded origin.
OPENINGS_FIRST = (("Stop hook feedback", "stop"), ("[Request interrupted", "interrupt"),
                  ("<local-command-caveat>", "local"), ("<local-command-std", "local done"),
                  ("<command-name>", "command"), ("<command-message>", "command"))
OPENINGS = (("Another Claude session sent", "peer"), ("<cross-session-message", "peer"),
            ("<task-notification>", "task"), ("<bash-input>", "person"),
            ("Background (from the session", "notice"), ("Task (from the session", "notice"),
            ("<bash-std", None), ("Caveat:", None))
EVENT_TAG = re.compile(r"<(?:side-sessions-event|[a-z]+-monitor-event)\b")
REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.S)
SUMMARY = "This session is being continued"
BLOCKS = (("wait for an agent", "a dispatched agent is still running"),
          ("checkpoint", "the context is about"),
          ("emission contract", "Emission contract"),
          ("other Synapse", "Synapse"))
NUDGES = (("digest line", re.compile(r"Synapse: a step over about")),
          ("hands-on count", re.compile(r"Synapse: \d+ hands-on calls")),
          ("review shell count", re.compile(r"Synapse: \d+ shell calls")),
          ("context size", re.compile(r"Synapse: the context is about")),
          ("role context cap", re.compile(r"Synapse: your context is about")),
          ("deputy suggestion", re.compile(r"Synapse: this session has now briefed \d+ implementers itself\. If")),
          ("Opus suggestion", re.compile(r"Synapse: this session has now briefed \d+ implementers itself\. On Opus")),
          ("blocked recipient", re.compile(r"Synapse: \S+ is waiting for \d+ agents? it started")),
          ("idle cache", re.compile(r"Synapse: idle ")),
          ("name shape", re.compile(r"Synapse: name agents and sessions")),
          ("repeated name", re.compile(r"Synapse: an earlier agent or session")),
          ("recall hint", re.compile(r"Synapse recall \(automatic\)")),
          ("other Synapse", re.compile(r"Synapse")))
NUDGE_EVENTS = {"UserPromptSubmit", "PostToolUse", "PostToolUseFailure"}
WAITING = re.compile(r"\b(?:a?waiting|(?:waits?|await(?:s)?)\s+(?:for|on|until)|standing\s+by|on\s+hold|holding\s+(?:for|until)"
                     r"|still\s+(?:running|working|going|in\s+progress|in\s+flight|out))\b", re.I)
FOR_USER = re.compile(r"\b(?:a?waiting|waits?)\s+(?:(?:for|on)\s+)?(?:your?|the\s+user(?:['\u2019]s)?)\b", re.I)
NO_CHANGE = re.compile(r"[\s*_`]*no\s+change[.!]?[\s*_`]*", re.I)
WAITING_HEAD = 300  # a longer line that waits only at its end is a report


# --- reading -----------------------------------------------------------------

def _when(v):
    iso = cc._time(v)
    when = datetime.fromisoformat(iso) if iso else None
    return when if when and 2000 <= when.year < 2100 else None  # outside it, local time can fail


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b if isinstance(b, str) else b["text"] for b in content
                         if isinstance(b, str) or (isinstance(b, dict) and isinstance(b.get("text"), str)))
    return ""


def _blocks(content, kind):
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] \
        if isinstance(content, list) else []


def _dict(v):
    return v if isinstance(v, dict) else {}


def model_key(model):
    """The PRICES key of a model id, or None for an id this tool does not know."""
    m = MODEL_ID.match(model) if isinstance(model, str) else None
    if not m:
        return None
    key = "-".join(p for p in m.groups() if p and p != "0")
    return key if key in PRICES else None


def masked(prefix, name):
    """A stable stand-in for a name that could identify a project."""
    return f"{prefix}-{hashlib.sha256(name.encode('utf-8', 'replace')).hexdigest()[:6]}"


def model_name(model, show=False):
    key = model_key(model)
    if key:
        return "claude-" + key
    if not isinstance(model, str) or not model:
        return "no model name"
    return model if show and cc.MODEL_OK.match(model) or CLAUDE_ID.match(model) else masked("model", model)


def message_kind(origin, turn_origin, text, meta):
    """A trigger, a kind from OPENINGS_FIRST, or None for text that starts nothing."""
    body = REMINDER.sub("", text).strip()
    for start, kind in OPENINGS_FIRST:
        if body.startswith(start):
            return kind
    for name in (_dict(origin).get("kind"), turn_origin):
        if isinstance(name, str) and name and name != "sdk":  # sdk: how it was sent, not by whom
            return ORIGINS.get(name, "notice")
    for start, kind in OPENINGS:
        if body.startswith(start):
            return kind
    if EVENT_TAG.match(body):
        return "notice"
    if not body:
        return "notice" if text.strip() and not meta else None  # meta: it only accompanies a message
    return None if meta else "person"


class Request:
    __slots__ = ("id", "time", "model", "input", "write_5m", "write_1h", "read", "output",
                 "fast", "us", "stop", "text", "tools", "own", "side")

    @property
    def write(self):
        return self.write_5m + self.write_1h

    @property
    def context(self):
        return self.input + self.write + self.read

    @property
    def weighted(self):
        return W_INPUT * self.input + W_WRITE * self.write + W_READ * self.read + W_OUTPUT * self.output

    def cost(self):
        """USD by part, or None when there is no price for this request."""
        key = model_key(self.model)
        if key is None or (self.fast and key not in FAST_MODELS):
            return None
        limit, above = LONG_PROMPT.get(key, (None, None))
        p_in, p_5m, p_1h, p_read, p_out = above if limit and self.context > limit else PRICES[key]
        k = (FAST if self.fast else 1) * (US_ONLY if self.us else 1) / 1e6
        c = {"input": k * p_in * self.input,
             "cache_write": k * (p_5m * self.write_5m + p_1h * self.write_1h),
             "cache_read": k * p_read * self.read,
             "output": k * p_out * self.output}
        c["total"] = sum(c.values())
        c["total_all_5m"] = c["total"] - k * (p_1h - p_5m) * self.write_1h
        return c


def _new_request(entry, when):
    got = cc._request(entry)
    if not got:
        return None
    mid, r = got
    usage = entry["message"]["usage"]
    q = Request()
    q.id, q.time, q.model = mid, when, entry["message"].get("model")
    q.input, q.read, q.output = r["input"], r["cache_read"], r["output"]
    q.write_1h = r["cache_write_1h"]
    # Written tokens the split does not cover count as 5-minute writes.
    q.write_5m = max(r["cache_write_5m"], cc._int(usage.get("cache_creation_input_tokens")) - q.write_1h)
    q.fast, q.us = usage.get("speed") == "fast", usage.get("inference_geo") == "us"
    q.stop, q.text, q.tools, q.own, q.side = None, "", [], True, entry.get("isSidechain") is True
    return q


class Reader:
    """Turns transcript files into ordered events. Message ids and entry uuids
    are remembered across files, so a repeated one is not counted twice."""

    def __init__(self):
        self.ids, self.uuids = set(), set()
        self.broken = self.unreadable = self.no_time = 0

    def _entries(self, path):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    if not raw.strip():
                        continue
                    try:
                        obj = json.loads(raw)
                    except (ValueError, RecursionError):
                        self.broken += 1
                        continue
                    if isinstance(obj, dict):
                        yield obj
                    else:
                        self.broken += 1
        except OSError:
            self.unreadable += 1

    def _fresh(self, e):
        u = e.get("uuid")
        if not isinstance(u, str) or not u:
            return True
        if u in self.uuids:
            return False
        self.uuids.add(u)
        return True

    def read(self, path, main):
        """[(event, time, value)]: request, message, queued, tool_error, compaction, block,
        nudge, and ended for the app's own error notice, which closes a turn without a response."""
        events, mine, last = [], {}, None
        for e in self._entries(path):
            kind = e.get("type")
            if kind not in ("assistant", "user", "system", "attachment"):
                continue
            when = last = _when(e.get("timestamp")) or last
            msg = _dict(e.get("message"))
            if kind == "assistant":
                if msg.get("model") == "<synthetic>":
                    events.append(("ended", when, None))
                    continue
                q = _new_request(e, when)
                if q is None:
                    continue
                if q.id in mine:  # another entry of the same response; the last usage stands
                    old = mine[q.id]
                    if q.output >= old.output:
                        for f in ("input", "write_5m", "write_1h", "read", "output"):
                            setattr(old, f, getattr(q, f))
                    q = old
                else:
                    q.own = q.id not in self.ids
                    self.ids.add(q.id)
                    mine[q.id] = q
                    events.append(("request", when, q))
                q.stop = msg.get("stop_reason") or q.stop
                q.text += _text(_blocks(msg.get("content"), "text")) + "\n"
                q.tools += _blocks(msg.get("content"), "tool_use")
                continue
            if not self._fresh(e) or (main and e.get("isSidechain") is True):
                continue
            if kind == "system":
                if e.get("subtype") == "compact_boundary":
                    events.append(("compaction", when, None))
            elif kind == "attachment":
                events += [(n, when, v) for n, v in self._attachment(_dict(e.get("attachment")))]
            else:
                results = _blocks(msg.get("content"), "tool_result")
                if results:
                    events += [("tool_error", when, _text(b.get("content"))[:200]) for b in results
                               if b.get("is_error") is True]
                    continue
                text = _text(msg.get("content"))
                if e.get("isCompactSummary") or text.startswith(SUMMARY):
                    continue
                what = message_kind(e.get("origin"), e.get("turnOrigin"), text, bool(e.get("isMeta")))
                if what:
                    events.append(("message", when, (what, text if what == "stop" else "")))
        self.no_time += sum(when is None for _, when, _ in events)
        return events

    @staticmethod
    def _attachment(a):
        kind, event = a.get("type"), str(a.get("hookEvent"))
        if kind == "queued_command":
            what = message_kind(a.get("origin"), None, _text(a.get("prompt")), bool(a.get("isMeta")))
            if what in RANK:
                yield "queued", what
        elif kind == "hook_blocking_error" and event in ("Stop", "SubagentStop"):
            b = a.get("blockingError")
            yield "block", b if isinstance(b, str) else str(_dict(b).get("blockingError") or "")
        elif kind == "hook_additional_context" and event in NUDGE_EVENTS:
            content = a.get("content")
            for text in content if isinstance(content, list) else [content]:
                for line in text.splitlines() if isinstance(text, str) else ():
                    name = next((n for n, rx in NUDGES if rx.match(line)), None)
                    if name:
                        yield "nudge", name


# --- counting ----------------------------------------------------------------

PARTS = ("input", "cache_write", "cache_read", "output", "total", "total_all_5m")


class Tally:
    """Requests, tokens and dollars of a group of requests."""

    def __init__(self):
        self.requests = self.unpriced = 0
        self.tokens, self.usd, self.weighted = Counter(), Counter(), 0.0

    def add(self, q, cost):
        self.requests += 1
        self.weighted += q.weighted
        self.tokens.update({"input": q.input, "cache_write_5m": q.write_5m, "cache_write_1h": q.write_1h,
                            "cache_read": q.read, "output": q.output})
        if cost is None:
            self.unpriced += 1
        else:
            self.usd.update(cost)

    def merge(self, other):
        self.requests += other.requests
        self.unpriced += other.unpriced
        self.weighted += other.weighted
        self.tokens.update(other.tokens)
        self.usd.update(other.usd)
        return self

    def data(self):
        return {"requests": self.requests, "unpriced_requests": self.unpriced,
                "tokens": {k: self.tokens[k] for k in ("input", "cache_write_5m", "cache_write_1h",
                                                       "cache_read", "output")},
                "weighted_tokens": round(self.weighted, 1),
                "usd": {k: round(self.usd[k], 6) for k in PARTS}
                if self.requests > self.unpriced or not self.requests else None}


class Bucket:
    def __init__(self):
        self.cost = defaultdict(Tally)        # (tier, model)
        self.projects = defaultdict(Tally)
        self.triggers = defaultdict(Tally)
        self.turns = Counter()
        self.mid_turn = Counter()
        self.after_block = Tally()
        self.compactions, self.denials, self.helper_denials = Counter(), Counter(), Counter()
        self.blocks, self.nudges = Counter(), Counter()
        self.finals = self.waiting = self.longest_wait = self.no_change = 0
        self.agents, self.sessions = [], set()
        self.calls = self.calls_without_agent = 0


class Agent:
    def __init__(self, project, session, meta):
        kind = meta.get("agentType")
        self.type = kind if isinstance(kind, str) and kind else "unknown"
        self.builtin = meta.get("isBuiltIn") is True
        self.call = meta.get("toolUseId") if isinstance(meta.get("toolUseId"), str) else None
        self.project, self.session = project, session
        self.description = meta.get("description") if isinstance(meta.get("description"), str) else ""
        self.start = self.end = self.first_context = None
        self.started_inside = True
        self.tally, self.models = Tally(), Counter()
        self.contexts = self.inbound = self.notices = self.handbacks = self.turns = self.compactions = 0
        self.overrode = None

    @property
    def model(self):
        return self.models.most_common(1)[0][0]

    @property
    def hours(self):
        return (self.end - self.start).total_seconds() / 3600

    @property
    def usd(self):
        return None if self.tally.unpriced else self.tally.usd["total"]


class Report:
    def __init__(self, options):
        self.o = options
        self.reader = Reader()
        self.buckets = defaultdict(Bucket)
        self.total = Bucket()
        self.calls = {}           # tool_use id -> (model passed, time)
        self.started_calls = set()
        self.agents = []
        self.projects = set()

    # buckets

    def bucket_start(self, when):
        """The local start of the bucket this time falls in (naive: a wall-clock label)."""
        if self.o.bucket == "all":
            return None
        day, hour, minute = self.o.week_start
        local = when.astimezone(self.o.tz).replace(tzinfo=None)
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if self.o.bucket == "week":
            start -= timedelta(days=(local.weekday() - day) % 7)
        if start > local:
            start -= timedelta(days=7 if self.o.bucket == "week" else 1)
        return start

    def into(self, when):
        """The buckets an event at this time counts in: its own and the total."""
        if when is None or (self.o.since and when < self.o.since) or (self.o.until and when >= self.o.until):
            return ()
        return self.buckets[self.bucket_start(when)], self.total

    # one file

    def charge(self, q, tier, project):
        cost = q.cost()
        into = self.into(q.time)
        for b in into:
            b.cost[tier, model_name(q.model, self.o.show_names)].add(q, cost)
            b.projects[project].add(q, cost)
        return into, cost

    def note_tools(self, q, when):
        for t in q.tools:
            if str(t.get("name")) in DISPATCH and isinstance(t.get("id"), str):
                self.calls[t["id"]] = (bool(_dict(t.get("input")).get("model")), when)

    def common(self, name, when, value, tier):
        """Events that count the same way in a main session and a sub-agent."""
        if name == "compaction":
            for b in self.into(when):
                b.compactions[tier] += 1
        elif name == "nudge":
            for b in self.into(when):
                b.nudges[value] += 1
        elif name == "tool_error" and "hook error" in value and "Synapse" in value:
            for b in self.into(when):
                (b.denials if "Synapse gate:" in value else b.helper_denials)[tier] += 1

    def count_blocks(self, events, tier):
        """Stop blocks: the hook's own records, or its feedback messages where those are missing."""
        hooks = [(w, v) for n, w, v in events if n == "block"]
        told = [(w, v[1]) for n, w, v in events if n == "message" and v[0] == "stop"]
        for when, text in hooks if len(hooks) >= len(told) else told:
            reason = next((n for n, mark in BLOCKS if mark in text), "another hook")
            for b in self.into(when):
                b.blocks[tier, reason] += 1

    def main_file(self, path, project):
        events = self.reader.read(path, main=True)
        self.count_blocks(events, "main")
        trigger, pending, open_turn, blocked = None, [], False, False
        finals, ended_final, local, skipped = [], False, False, False
        for name, when, value in events:
            if name == "message":
                kind = value[0]
                if kind not in ("local", "local done", "command"):
                    local = skipped = False
                if kind == "stop":
                    blocked = True
                    if ended_final:  # the message it sent back; a second hook's feedback finds none
                        finals.pop()
                        ended_final = False
                elif kind == "interrupt":
                    open_turn = False
                elif kind == "local":  # the next command runs in the app and starts no turn
                    local = True
                elif kind == "command":
                    pending += [] if local else ["command"]
                    local, skipped = False, local
                elif kind == "local done":  # the output of the last command, which was a local one
                    if not skipped and "command" in pending:
                        del pending[len(pending) - 1 - pending[::-1].index("command")]
                    local = skipped = False
                else:
                    pending.append("brief" if kind == "notice" and trigger is None and not pending else kind)
            elif name == "ended":
                open_turn = False
            elif name == "queued":
                if open_turn:
                    for b in self.into(when):
                        b.mid_turn[value] += 1
                else:
                    pending.append(value)
            elif name != "request":
                self.common(name, when, value, "main")
            elif value.side:  # older versions wrote sub-agents into the main file
                if value.own:
                    self.charge(value, "sub", project)
            else:
                q = value
                new_turn = bool(pending)
                if pending:
                    trigger = min(("person" if k == "command" else k for k in pending), key=RANK.get)
                    pending, blocked = [], False
                trigger = trigger or "unknown"
                if q.own:
                    self.note_tools(q, when)
                    into, cost = self.charge(q, "main", project)
                    for b in into:
                        b.sessions.add(str(path))
                        b.triggers[trigger].add(q, cost)
                        b.turns[trigger] += new_turn
                        if blocked:
                            b.after_block.add(q, cost)
                open_turn, ended_final = q.stop == "tool_use" or (q.stop is None and bool(q.tools)), False
                if not open_turn:
                    blocked = False
                    if q.own and q.stop == "end_turn" and q.text.strip():
                        finals.append((when, is_waiting(q.text), bool(NO_CHANGE.fullmatch(q.text))))
                        ended_final = True
        runs = Counter()
        for when, waiting, no_change in finals:
            for b in self.into(when):
                b.finals += 1
                b.waiting += waiting
                b.no_change += no_change
                if not no_change:
                    runs[id(b)] = runs[id(b)] + 1 if waiting else 0
                b.longest_wait = max(b.longest_wait, runs[id(b)])

    def agent_file(self, path, project, session):
        events = self.reader.read(path, main=False)
        self.count_blocks(events, "sub")
        a = Agent(project, session, read_meta(path))
        uses_tool = any(n == "request" and any(t.get("name") == HANDBACK for t in v.tools)
                        for n, _, v in events)
        # A fork's brief sits beside a tool result, where no message is read.
        briefed, wake, closed = a.type == "fork", True, True
        for name, when, value in events:
            if name in ("message", "queued"):
                kind = value[0] if name == "message" else value
                if kind not in RANK:
                    continue
                wake = wake or closed or name == "message"
                if name == "message" and not briefed and kind in ("person", "peer"):
                    briefed = True  # the brief itself
                elif kind in ("person", "peer"):
                    a.inbound += bool(self.into(when))
                else:
                    a.notices += bool(self.into(when))
            elif name != "request":
                self.common(name, when, value, "sub")
                a.compactions += name == "compaction" and bool(self.into(when))
                closed = closed or name == "ended"
            elif value.own:
                q = value
                self.note_tools(q, when)
                if a.start is None:
                    a.start, a.first_context = when, q.context
                    a.started_inside = not (self.o.since and when and when < self.o.since)
                into, cost = self.charge(q, "sub", project)
                new_turn, wake = wake, False
                back = sum(t.get("name") == HANDBACK for t in q.tools)
                ended = back or q.stop not in ("tool_use", None)
                closed = bool(ended) or (closed and not new_turn)
                if into:
                    a.end = when
                    a.tally.add(q, cost)
                    a.models[model_name(q.model, self.o.show_names)] += 1
                    a.contexts += q.context
                    a.turns += new_turn
                    a.handbacks += back if uses_tool else q.stop == "end_turn"
        if a.call:
            self.started_calls.add(a.call)
        if a.start and a.tally.requests:
            self.agents.append(a)

    # all files

    def run(self, folders):
        found = [self.transcripts(d) for d in folders]
        for d, (mains, _) in zip(folders, found):
            for path in mains:
                self.main_file(path, d.name)
        for d, (_, subs) in zip(folders, found):
            for path in subs:
                self.agent_file(path, d.name, session_of(path))
        for d, files in zip(folders, found):
            if any(files):
                self.projects.add(d.name)
        for a in self.agents:
            if a.call in self.calls:
                a.overrode = self.calls[a.call][0]
            if a.started_inside:
                for b in self.into(a.start):
                    b.agents.append(a)
        for call, (_, when) in self.calls.items():
            for b in self.into(when):
                b.calls += 1
                b.calls_without_agent += call not in self.started_calls
        return self

    def transcripts(self, folder):
        try:
            with os.scandir(folder):
                pass
            return transcripts(folder, self.o.since)
        except OSError:
            self.reader.unreadable += 1
            return [], []

    def days(self, start):
        """(days of this bucket that the range and the clock cover, days in it)."""
        if start is None:
            return None, None
        end = start + timedelta(days=7 if self.o.bucket == "week" else 1)
        a, z = (t.replace(tzinfo=self.o.tz) if self.o.tz else t.astimezone() for t in (start, end))
        first, last = max(a, self.o.since or a), min(z, self.o.until or z, now())
        # Rounded down, so that a bucket short of a few minutes does not read as whole.
        covered = max(0.0, (last - first) / (z - a)) * (end - start).days
        return math.floor(covered * 10 + 1e-6) / 10, (end - start).days


def now():
    return datetime.now(timezone.utc)


def is_waiting(text):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return len(lines) == 1 and bool(WAITING.search(lines[0][:WAITING_HEAD])) and not FOR_USER.search(lines[0])


def read_meta(path):
    try:
        with open(path.with_name(path.name[:-len(".jsonl")] + ".meta.json"), encoding="utf-8",
                  errors="replace") as fh:
            return _dict(json.load(fh))
    except (OSError, ValueError, RecursionError):
        return {}


def session_of(path):
    parts = path.parts
    return parts[len(parts) - 1 - parts[::-1].index("subagents") - 1]


def transcripts(folder, since):
    """(main files, sub-agent files) of one project folder. A file last written
    more than a day before --since holds nothing in the range."""
    def recent(p):
        try:
            return not since or p.stat().st_mtime >= since.timestamp() - 86400
        except OSError:
            return True
    mains = sorted(p for p in folder.glob("*.jsonl") if recent(p))
    subs = [p for p in folder.glob("*/subagents/**/*.jsonl") if p.name != "journal.jsonl" and recent(p)]
    return mains, sorted(subs, key=lambda p: (len(p.parts), str(p)))


# --- which projects ----------------------------------------------------------

def projects_root():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser() / "projects"


def folder_name(path):
    """Claude Code names a project's folder after its path, other characters as '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def select(root, wanted):
    """Project folders under root that match any --project value: a glob on the
    folder name, or a path, which also takes that project's worktrees."""
    try:
        folders = sorted(d for d in root.iterdir() if d.is_dir())
    except OSError:
        return []
    if not wanted:
        return folders
    keep = set()
    for w in wanted:
        if w.startswith(("~", ".")) or "/" in w or "\\" in w:
            path = os.path.expanduser(w)
            globs = [g for real in {os.path.abspath(path), os.path.realpath(path)}
                     for g in (folder_name(real), folder_name(real) + "--claude-worktrees-*")]
        else:
            globs = [w]
        keep.update(d for d in folders if any(fnmatch.fnmatchcase(d.name.lower(), g.lower()) for g in globs))
    return sorted(keep)


# --- output ------------------------------------------------------------------

def share(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def median(values):
    return statistics.median(values) if values else None


def _usd(values):
    known = [v for v in values if v is not None]
    return {"total": round(sum(known), 6), "mean": round(statistics.mean(known), 6),
            "median": round(median(known), 6), "agents_not_priced": len(values) - len(known)} \
        if known else {"total": None, "mean": None, "median": None, "agents_not_priced": len(values)}


def bucket_data(b, names, o):
    tiers = {t: Tally() for t, _ in TIERS}
    for (tier, _), t in b.cost.items():
        tiers[tier].merge(t)
    everything = Tally().merge(tiers["main"]).merge(tiers["sub"])
    groups, types = defaultdict(list), defaultdict(list)
    for a in b.agents:
        groups[names[a.type], a.model].append(a)
        types[names[a.type]].append(a)
    long_lived = sorted((a for a in b.agents if max(a.inbound, a.handbacks) >= o.long_lived),
                        key=lambda a: -a.tally.weighted)
    rows = []
    for a in long_lived:
        row = {"type": names[a.type], "model": a.model, "hours": round(a.hours, 2), "turns": a.turns,
               "requests": a.tally.requests, "inbound_messages": a.inbound, "notices": a.notices,
               "hand_backs": a.handbacks, "mean_context": round(a.contexts / a.tally.requests),
               "compactions": a.compactions, "usd": None if a.usd is None else round(a.usd, 6)}
        if o.show_names:
            row.update(project=a.project, session=a.session, description=a.description)
        rows.append(row)
    out = {
        "main_sessions": len(b.sessions),
        "sub_agents": len(b.agents),
        "cost": {"all": everything.data(), **{t: tiers[t].data() for t, _ in TIERS},
                 "by_model": [{"tier": t, "model": m, **v.data()} for (t, m), v in
                              sorted(b.cost.items(), key=lambda i: (i[0][0], -i[1].weighted))]},
        "main_share_weighted_pct": share(tiers["main"].weighted, everything.weighted),
        "not_priced": [{"model": m, "requests": v.unpriced} for m, v in sorted(merged_models(b).items())
                       if v.unpriced],
        "agent_types": [{"type": t, "agents": len(v), "median_first_request": median([a.first_context for a in v])}
                        for t, v in sorted(types.items(), key=lambda i: (-len(i[1]), i[0]))],
        "dispatches": [{"type": t, "model": m, "agents": len(v), "overrode_model": sum(a.overrode is True for a in v),
                        "override_not_known": sum(a.overrode is None for a in v), "usd": _usd([a.usd for a in v])}
                       for (t, m), v in sorted(groups.items(), key=lambda i: (-len(i[1]), i[0]))],
        "dispatch_calls": b.calls,
        "dispatch_calls_without_agent": b.calls_without_agent,
        "main_cost_by_trigger": [{"trigger": k, "turns": b.turns[k], "arrived_mid_turn": b.mid_turn[k],
                                  **b.triggers[k].data()} for k, _ in TRIGGERS
                                 if b.triggers[k].requests or b.mid_turn[k]],
        "main_cost_after_stop_block": b.after_block.data(),
        "compactions": {t: b.compactions[t] for t, _ in TIERS},
        "stop_blocks": [{"tier": t, "reason": r, "count": n} for (t, r), n in
                        sorted(b.blocks.items(), key=lambda i: (-i[1], i[0]))],
        "gate_denials": {t: b.denials[t] for t, _ in TIERS},
        "helper_denials": {t: b.helper_denials[t] for t, _ in TIERS},
        "nudges": {n: b.nudges[n] for n, _ in NUDGES if b.nudges[n]},
        "final_messages": {"count": b.finals, "waiting_lines": b.waiting,
                           "waiting_pct": share(b.waiting, b.finals), "longest_run": b.longest_wait,
                           "no_change": b.no_change,
                           "waiting_or_no_change_pct": share(b.waiting + b.no_change, b.finals)},
        "long_lived": {"agents": len(rows), "share_of_agent_weighted_pct":
                       share(sum(a.tally.weighted for a in long_lived), sum(a.tally.weighted for a in b.agents)),
                       "rows": rows},
    }
    if o.show_names:
        out["projects"] = [{"project": p, **v.data()} for p, v in
                           sorted(b.projects.items(), key=lambda i: -i[1].weighted)]
    return out


def merged_models(b):
    out = defaultdict(Tally)
    for (_, m), t in b.cost.items():
        out[m].merge(t)
    return out


def type_names(agents, show):
    """What each agent type prints as: its name, or a stand-in when that name could
    identify a project (it comes from outside Claude Code and Synapse)."""
    known = {a.type for a in agents if show or a.builtin or a.type in BUILTIN_TYPES or OUR_TYPE.match(a.type)}
    return {a.type: a.type if a.type in known else masked("custom", a.type) for a in agents}


def build(report):
    o = report.o
    names = type_names(report.agents, o.show_names)
    buckets = []
    for start in sorted(report.buckets, key=lambda s: s or datetime.min):
        data = bucket_data(report.buckets[start], names, o)
        covered, days = report.days(start)
        buckets.append({"start": start.isoformat(timespec="minutes") if start else None,
                        "days": days, "days_covered": covered, **data})
    day, hour, minute = o.week_start
    return {
        "bucket": o.bucket, "week_start": f"{DAYS[day][:3]} {hour:02d}:{minute:02d}",
        "since": o.since.isoformat() if o.since else None, "until": o.until.isoformat() if o.until else None,
        "prices_as_of": PRICES_AS_OF, "prices_source": PRICES_SOURCE,
        "project_folders": len(report.projects),
        "skipped": {"broken_lines": report.reader.broken, "unreadable_files": report.reader.unreadable,
                    "events_without_time": report.reader.no_time},
        "agents_started_before_range": sum(not a.started_inside for a in report.agents),
        "long_lived_min": o.long_lived,
        "buckets": buckets, "total": bucket_data(report.total, names, o),
    }


def money(v):
    return "not priced" if v is None else "<0.01" if 0 < v < 0.005 else f"{v:,.2f}"


def size(v):
    return "-" if v is None else f"{v / 1000:,.1f}k"


def table(head, rows, indent="  "):
    """Left-align the leading text columns (heads that end in '<'), right-align the rest."""
    left = [h.endswith("<") for h in head]
    cells = [[h.rstrip("<") for h in head]] + [[str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(head))]
    return [(indent + "  ".join(c.ljust(w) if lf else c.rjust(w) for c, w, lf in zip(r, widths, left))).rstrip()
            for r in cells]


def _cost_row(label, model, t):
    u = t["usd"]
    parts = [money(u[k]) if u else "-" for k in PARTS[:4]]
    return [label, model, f"{t['requests']:,}", *parts, money(u and u["total"]), money(u and u["total_all_5m"])]


def render_bucket(title, b, top):
    out = ["", f"== {title} ==", "", "Cost by tier and model, USD"]
    rows = []
    for tier, label in TIERS:
        rows += [_cost_row(label, m["model"], m) for m in b["cost"]["by_model"] if m["tier"] == tier]
        if b["cost"][tier]["requests"]:
            rows.append(_cost_row(label, "all", b["cost"][tier]))
    rows.append(_cost_row("all", "all", b["cost"]["all"]))
    out += table(["tier<", "model<", "requests", "input", "cache write", "cache read", "output", "total",
                  "all 5m"], rows)
    for m in b["not_priced"]:
        out.append(f"  NOT PRICED: {m['model']}, {m['requests']:,} requests; the dollar figures leave them out")
    out.append(f"  main session's share in weighted tokens: {b['main_share_weighted_pct']}%")

    if b["dispatches"]:
        out += ["", f"Dispatches: {b['sub_agents']} sub-agents started ({b['dispatch_calls']} calls, "
                    f"{b['dispatch_calls_without_agent']} without a transcript)"]
        rows = [[d["type"], d["model"], d["agents"],
                 f"{d['overrode_model']}" + (f" (+{d['override_not_known']}?)" if d["override_not_known"] else ""),
                 money(d["usd"]["total"]), money(d["usd"]["mean"]), money(d["usd"]["median"])
                 + (f" ({d['usd']['agents_not_priced']} agents not priced)"
                    if d["usd"]["agents_not_priced"] and d["usd"]["total"] is not None else "")]
                for d in b["dispatches"]]
        out += table(["type<", "model<", "agents", "call set model", "total", "mean", "median"], rows)
        out += ["", "First request, median tokens"]
        out += table(["type<", "agents", "tokens"],
                     [[t["type"], t["agents"], size(t["median_first_request"])] for t in b["agent_types"]])

    if b["main_cost_by_trigger"]:
        labels, whole = dict(TRIGGERS), b["cost"]["main"]
        out += ["", "Main-session cost by what started the turn, USD"]
        rows = [[labels[t["trigger"]], t["turns"], t["arrived_mid_turn"], f"{t['requests']:,}",
                 money(t["usd"] and t["usd"]["total"]),
                 f"{share(t['weighted_tokens'], whole['weighted_tokens'])}%"] for t in b["main_cost_by_trigger"]]
        out += table(["trigger<", "turns", "came mid-turn", "requests", "total", "weighted share"], rows)
        after = b["main_cost_after_stop_block"]
        out.append(f"  of it, after a Stop block: {after['requests']} requests, "
                   f"{money(after['usd'] and after['usd']['total'])}")

    def by_tier(d):
        return f"{sum(d.values())} (main {d['main']}, sub-agent {d['sub']})"

    out += ["", "Hooks and compactions", f"  compactions: {by_tier(b['compactions'])}"]
    label = dict(TIERS)
    out.append(f"  Stop blocks: {sum(s['count'] for s in b['stop_blocks'])}" + "".join(
        f"\n    {s['reason']} ({label[s['tier']]}): {s['count']}" for s in b["stop_blocks"]))
    out.append(f"  gate denials: {by_tier(b['gate_denials'])}; helper denials: {by_tier(b['helper_denials'])}")
    out.append(f"  nudges: {sum(b['nudges'].values())}" + "".join(
        f"\n    {n}: {c}" for n, c in b["nudges"].items()))
    f = b["final_messages"]
    out.append(f"  waiting lines: {f['waiting_lines']} of {f['count']} final messages ({f['waiting_pct']}%), "
               f"longest run {f['longest_run']}; no-change endings: {f['no_change']} "
               f"(waiting or no change: {f['waiting_or_no_change_pct']}%)")

    lived = b["long_lived"]
    if lived["rows"]:
        shown = lived["rows"][:top]
        out += ["", f"Long-lived sub-agents: {lived['agents']}, {lived['share_of_agent_weighted_pct']}% of "
                    f"sub-agent weighted tokens" + (f"; the {top} with the most weighted tokens" if lived["agents"] > top else "")]
        named = "description" in lived["rows"][0]
        rows = [[r["type"], r["model"], f"{r['hours']:.1f}", r["turns"], r["requests"], r["inbound_messages"],
                 r["notices"], r["hand_backs"], size(r["mean_context"]), money(r["usd"]),
                 *([f"{r['session'][:8]} {' '.join(r['description'].split())[:60]}"] if named else [])] for r in shown]
        out += table(["type<", "model<", "hours", "turns", "requests", "inbound", "notices", "hand-backs",
                      "mean context", "total", *(["session and description<"] if named else [])], rows)
    if "projects" in b:
        out += ["", "Projects, USD"]
        out += table(["project<", "requests", "total"], [[p["project"], f"{p['requests']:,}",
                                                          money(p["usd"] and p["usd"]["total"])] for p in b["projects"]])
    return out


def render(data, top):
    kind = {"week": f"weeks from {data['week_start']}, local time", "all": "one bucket",
            "day": f"days from {data['week_start'].split()[1]}, local time"}[data["bucket"]]
    total = data["total"]
    out = [f"Usage report: {kind}. List prices as of {data['prices_as_of']}.",
           f"{data['project_folders']} project folders, {total['main_sessions']} main sessions, "
           f"{total['sub_agents']} sub-agents."]
    if data["since"] or data["until"]:
        out.append(f"Range: {data['since'] or 'start'} to {data['until'] or 'now'}. "
                   f"{data['agents_started_before_range']} sub-agents started earlier (cost only).")
    s = data["skipped"]
    if any(s.values()):
        out.append(f"Skipped: {s['broken_lines']} broken lines, {s['unreadable_files']} unreadable files, "
                   f"{s['events_without_time']} events without a time.")
    names = [(b["start"].replace("T", " ") if b["start"] else "all") for b in data["buckets"]]
    rows = []
    for name, b in [*zip(names, data["buckets"]), *([("total", total)] if len(names) > 1 else [])]:
        costs = [b["cost"][k] for k in ("main", "sub", "all")]
        whole = b.get("days") is None or b["days_covered"] >= b["days"]
        rows.append([name, "" if b.get("days") is None else b["days"] if whole else
                     f"{b['days_covered']} of {b['days']}",
                     *(money(c["usd"] and c["usd"]["total"]) + "*" * bool(c["usd"] and c["unpriced_requests"])
                       for c in costs), money(costs[2]["usd"] and costs[2]["usd"]["total_all_5m"]),
                     f"{b['main_share_weighted_pct']}%", b["sub_agents"], sum(b["compactions"].values()),
                     sum(x["count"] for x in b["stop_blocks"]), f"{b['final_messages']['waiting_pct']}%"])
    out += [""] + table(["bucket<", "days", "main USD", "sub-agent USD", "total USD", "all 5m USD",
                         "main weighted", "agents", "compactions", "Stop blocks", "waiting"], rows, indent="")
    if total["not_priced"]:
        out.append("* Some requests have no price and are left out; see NOT PRICED below.")
    for name, b in zip(names, data["buckets"]):
        title = name if name == "all" else f"{data['bucket']} from {name}"
        if b["days"] and b["days_covered"] < b["days"]:
            title += f", partial: {b['days_covered']} of {b['days']} days"
        out += render_bucket(title, b, top)
    return "\n".join(out) + "\n"


# --- command line ------------------------------------------------------------

def week_start(text):
    m = re.fullmatch(r"\s*([a-z]{3,9})(?:\s+(\d{1,2})(?::(\d{2}))?)?\s*", text.lower())
    day = next((i for i, d in enumerate(DAYS) if m and d.startswith(m[1])), None)
    hour, minute = (int(m[2] or 0), int(m[3] or 0)) if m else (0, 0)
    if day is None or hour > 23 or minute > 59:
        raise argparse.ArgumentTypeError("use a day and an optional time, such as 'fri 05:00'")
    return day, hour, minute


def moment(text):
    try:
        t = datetime.fromisoformat(text)
        return (t if t.tzinfo else t.astimezone()).astimezone(timezone.utc)  # no zone: local time
    except (ValueError, OSError, OverflowError):
        raise argparse.ArgumentTypeError("use a date or a time, such as 2026-01-31 or 2026-01-31T05:00") from None


def positive(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("use a whole number above 0")
    return int(text)


def parser():
    ap = argparse.ArgumentParser(description="Cost and behavior of multi-agent work, per week, from Claude Code "
                                             "transcripts. Prints numbers only; it reads files and writes none.")
    ap.add_argument("--project", action="append", metavar="GLOB_OR_PATH",
                    help="only these projects: a glob on the folder name under projects/ ('*my-app*'), or the "
                         "project's path, which also takes its .claude/worktrees; repeatable. Write a "
                         "value that starts with '-' as --project=-value")
    ap.add_argument("--since", type=moment, metavar="WHEN", help="from this date or time, local unless it has a zone")
    ap.add_argument("--until", type=moment, metavar="WHEN", help="up to this date or time, not including it")
    ap.add_argument("--bucket", choices=("week", "day", "all"), default="week", help="time bucket (default: week)")
    ap.add_argument("--week-start", type=week_start, default=(0, 0, 0), metavar="'DAY HH:MM'",
                    help="when a week starts, local time (default: 'mon 00:00'); a day starts at the same hour")
    ap.add_argument("--long-lived", type=positive, default=3, metavar="N",
                    help="inbound messages or hand-backs that make a sub-agent long-lived (default: 3)")
    ap.add_argument("--top", type=positive, default=10, metavar="N",
                    help="long-lived sub-agents to list in the text report (default: 10)")
    ap.add_argument("--show-names", action="store_true",
                    help="add project names, session ids, agent descriptions and custom agent types")
    ap.add_argument("--root", type=Path, metavar="DIR", help="the projects folder, if it is not Claude Code's own")
    ap.add_argument("--json", action="store_true", help="print JSON")
    return ap


def main(argv=None):
    # Windows Python writes pipes in the ANSI code page; force UTF-8 output.
    for stream, errors in ((sys.stdout, "replace"), (sys.stderr, "backslashreplace")):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=errors)
    o = parser().parse_args(argv)
    o.tz = None  # the machine's local time; tests set a fixed zone
    root = o.root.expanduser() if o.root else projects_root()
    if not root.is_dir():
        print("error: no projects folder found; pass it with --root", file=sys.stderr)
        return 1
    folders = select(root, o.project)
    if not folders:
        print("error: no readable project folder matches", file=sys.stderr)
        return 1
    data = build(Report(o).run(folders))
    if not data["total"]["cost"]["all"]["requests"]:
        print("note: no requests found in this range", file=sys.stderr)
    if o.json:
        print(json.dumps(data, indent=1))
    else:
        sys.stdout.write(render(data, o.top))
    return 0


if __name__ == "__main__":
    sys.exit(main())
