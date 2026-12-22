#!/usr/bin/env python3
"""
gate.py — hook gates for the main session (1-3), a guard on the role agents' dispatches (4) and
one on who may have a synapse:deputy (5), where a reminder line was not enough.

  synapse gate --hook   # PreToolUse (Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell|Agent|Task|
                        # SendMessage), Stop

1. Cost-aware deny (PreToolUse). When the hands-on count of the current step
   (the nudge's count: reset by a dispatch or a person's prompt) has reached
   [nudge] calls (default 5), twice or four times that, and the context is at
   least [gate] min_context of the window (default 0.5; the window from
   continuation.window_for), the next hands-on call is denied once with a
   reason that names the cost and the role to brief. The retried call is
   allowed: a speed bump, not a wall. A hand-in does not start a new step, so a
   session that runs on hand-ins alone is denied at most three times, then not
   again until a dispatch, a person's prompt or a SessionStart. Synapse CLI calls, .claude-work/ edits,
   and git commit, git push and gh pr commands are never denied. Below
   min_context the nudge's PostToolUse line runs instead.
2. Stop-forced checkpoint (Stop). When the context is at or above 60% of the
   window and EXECUTION.md's ## Resume has not been written since the context
   reached that mark, block the stop once asking for /synapse:checkpoint. At
   most once at 60% and once at 90% per session; never when stop_hook_active
   is true; below 90% only when the session's planning folder exists.
3. Wait for agents (Stop, after 2). When the Stop input's background_tasks
   lists a sub-agent still running, block once asking the session
   to rewrite its message with every result kept and one line naming what it waits
   for, then verify the report when it resumes. A person's prompt, a dispatch (Agent, Task) or a
   SessionStart re-arms it; a hand-in (prompts.is_machine) and a SendMessage to an
   agent do not. Once a message has named the wait (marker gate.named, which a
   person's prompt keeps and a dispatch or a SessionStart clears), the user knows
   what runs: only a message that opens with Done, Fixed, Merged and the like, or
   whose first sentence says everything is finished, is asked then, so a relayed
   result, an answer, a question and the "No change." ending of a routine hand-in
   draw no second message. While only side roles (SIDE_ROLES: synapse:keeper) run, the
   same holds before the wait is named: a keeper reports a failure on its own, so an
   ordinary answer is no early stop. A message that says something is merged or landed
   may be about the keeper's own queue and is asked then, named wait or not
   (claims_merged, another wording heuristic).
   Known limits: one ask between re-arms, so a later claim passes; other finished
   wording ("Implemented and tested.") passes once the wait is named; a message that
   only looks like a wait counts as naming it. Before that, the ask is
   skipped when the final message (last_assistant_message) does not open by calling
   the work finished (Done, Fixed, Finished, Shipped, Complete, Merged, Pushed) and
   one sentence of its prose names both a wait and an agent, a role, or its report or findings
   (or says it is waiting on "its report" or "them" right after a sentence that names the agent).
   Backtick code spans, fences and `>` lines are not read as prose (a role
   named in a code span still counts as the agent); negated waits do not
   count. A wording heuristic. [gate] wait_for_agents switches it.
4. Spawn guard (PreToolUse on Agent, Task). A role sub-agent (agent_type starting
   synapse:) may dispatch only its helpers: synapse:reviewer a synapse:scout or
   synapse:verifier, synapse:implementer a synapse:scout, synapse:deputy any of the five wave
   roles (see 5), any other role none.
   The dispatch is denied, with a reason for the sub-agent, when [agents]
   delegate is false, when the helper is not the role's, when it sets model, or
   when the agent has already made [agents] max_helpers (default 6; a deputy:
   deputy_dispatches, default 30) allowed dispatches (0 denies all). A call is governed by its agent_type alone: an
   agent_id that is missing or falsy (0, "") is still governed, keyed by a hash
   of repr(agent_id); a call with no agent_type (the main session) and other
   plugins' agents are never touched (a main thread started with `claude --agent
   synapse:<role>` may carry agent_type and is then governed like that role). A usable session id is not needed for the
   pair and model checks; without one only the cap count is skipped. A denied
   dispatch does not count toward the cap, and a deny writes nothing, except that
   a dispatch denied by the cap during a parallel wave has already appended its
   byte, so the file can hold more bytes than max_helpers; the extra bytes
   count against a cap raised later. When a pair or model deny is due
   but delegation is off, the config is invalid or the cap is spent, that
   reason is returned instead (a corrected retry would be denied anyway); the
   call is denied either way. Allowed dispatches are counted in
   nudge-<sid>.helpers-<agent_id>, one byte each. The count is of dispatches
   this hook allowed, not of ones that started; it lasts the calling agent's
   lifetime (a resumed agent keeps a spent cap); agent ids that cut to the same
   [A-Za-z0-9_-] name share one cap; when the count cannot be written the
   dispatch is allowed (a hook never blocks on an I/O error). A config that
   paths.settings() rejects (an invalid value in a table it validates, or a file
   that does not parse) denies every helper dispatch (delegation falls back to
   off); that is what "invalid config" means in this module. On POSIX the
   cap holds under parallel dispatches (the count is an O_APPEND write); on
   Windows appends are not atomic, so a parallel wave can exceed the cap.

5. Deputy guard (PreToolUse on Agent, Task, SendMessage). A synapse:deputy runs a workstream on
   Opus for a lead that decides on Opus or Fable. Its dispatch is denied when a sub-agent
   makes it, when it sets a model other than "opus" or any isolation (its state file belongs in
   the lead's planning folder), when the model that
   made the call is below Opus, and when that model cannot be told. The last case is the one
   place where this module fails closed for the main session: a wrong deny costs one
   retry or a wave briefed without a deputy, a wrong allow breaks the rule. The model
   is the hook input's `model` (Claude Code 2.1.345 and later), else the transcript entry
   that holds this very tool call. That entry is written about 0.1 s after the hook starts
   (seen live, 2.1.314), so the hook waits for it, up to MODEL_WAIT_S; the newest entry
   before it is no answer, because after a /model switch it still names the old model.
   Inside a deputy, a worker's dispatch is denied as in 4, and also when the lead's newest
   answer came from a model below Opus. That covers a lead that was switched down
   meanwhile and a deputy that no Agent call started (a skill with `agent: synapse:deputy`;
   one that a workflow script starts has no Agent tool and stops by its own rule, seen
   live). When that model cannot be told, the dispatch passes only if the first check has
   allowed a deputy in this session (marker context-<sid>.deputy). It is
   denied with run_in_background, because a headless Claude Code sends such a worker's result to
   the lead instead of the deputy, and with isolation "remote". `model` is allowed only as "opus" for a
   synapse:implementer whose brief has a "Why Opus:" line with the reason. A deputy's
   SendMessage may go only to "main": a worker resumed by message runs in the background
   and outside the dispatch count.
   Known limits: a deputy already at work is not stopped by a switch, only its next
   dispatch is; a skill or command that runs one turn of the session on another model counts as that
   model for the turn, so on Opus it can start a deputy from a lower session, and on Haiku it stops
   the dispatches of one at work; without a Python the hooks do not run at all, and a hook that Claude Code stops
   at its timeout (10 s in hooks.json) lets the call pass, which is why MODEL_WAIT_S is well below it.

[gate] enabled, min_context, checkpoint and wait_for_agents switch gates 1-3; [agents]
delegate, max_helpers and deputy_dispatches switch 4 and 5. A project's .synapse.toml may override the [gate]
keys; [agents] is read from the home config.toml only. paths.settings()
validates its tables together, so an invalid [agents] value silences the hooks that
need a setting to act (gates 1-3 among them), like any other value it rejects or a
config file that does not parse (doctor reports it). State sits next to
context-<sid>.json: context-<sid>.gate.<n> (cleared with the count) and
context-<sid>.ckpt.<level>, each claimed with O_EXCL so parallel hooks act once, and
context-<sid>.deputy (5).
Stdlib only. Gates 1-3 never raise: on any error they print nothing, which allows the
call or the stop. The exceptions are gate 4, which denies helper dispatch on an
invalid config, and gate 5, which denies a deputy when its own check fails (input that is
no JSON object never reaches it).
"""

import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

SHELLS = {"Bash", "PowerShell"}
DISPATCH = {"Agent", "Task"}
DEPUTY = "synapse:deputy"
# Who may dispatch whom: a role sub-agent's helpers. Claude Code allows three layers below the main
# session: deputy, then implementer or reviewer, then scout or verifier.
HELPERS = {"synapse:reviewer": ("synapse:scout", "synapse:verifier"),
           "synapse:implementer": ("synapse:scout",),
           DEPUTY: ("synapse:implementer", "synapse:verifier", "synapse:reviewer",
                    "synapse:researcher", "synapse:scout")}
# The setting that holds a role's dispatch limit, where it is not max_helpers.
LIMITS = {DEPUTY: "agents_deputy_dispatches"}
# Model families by name, highest first (see tier), and what a deputy's lead may run on.
_TIERS = tuple((name, re.compile(rf"(?<![a-z])(?:{families})(?![a-z])", re.I)) for name, families in
               (("fable", "fable|mythos"), ("opus", "opus"), ("below", "sonnet|haiku|instant")))
FRONTIER = ("fable", "opus")
MODEL_WAIT_S = 3.0   # for the transcript entry of the call; the hook's own timeout is 10 s
# The line with the reason; a bare <placeholder> is none.
_WHY_OPUS = re.compile(r"^[ \t>*_+#`\d.)-]*why opus[ \t*_`]*:[ \t*_`:]*(?!<[^>\n]*>[ \t*_`.]*$)[^\s*_`:][^\n]{14,}",
                       re.I | re.M)
# Roles beside the session's own work: while only these run, an ordinary message need not name the
# wait, but one about merges, which can be a keeper's unfinished work, must (see 3).
SIDE_ROLES = ("synapse:keeper",)
_MERGED = re.compile(r"(?:\b(?:is|are|was|were|has|have|got)|['\u2019](?:s|re|ve))\s+"
                     r"(?:(?!(?:not|never|being|to)\b)\w+\s+){0,2}(?:merged|landed)\b"
                     r"|\b(?:merging|merge\s+queue)\s+is\s+(?!not\b)", re.I)
# Wording heuristic, English only: the wait-for-agents ask is skipped when the message does not
# open by calling the work finished and one sentence of its prose names both a wait and an agent,
# a role, or its report or findings. Backtick code spans, fences and `>` lines are not read as prose.
# Not the session's own statement: fenced code, quoted lines, inline code, negated waits.
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_QUOTE = re.compile(r"^[ \t]*>[^\n]*", re.M)
_INLINE = re.compile(r"`[^`\n]*`")
_NEGATED = re.compile(
    r"(?:\b(?:not|never|without|no\s+longer|rather\s+than|instead\s+of|no\s+(?:need|reason)\s+to)|n['\u2019]t)"
    r"(?:\s+(?:need|have)\s+to)?\s+a?wait\w*", re.I)
# A message that opens by calling the work finished is asked whatever else it says.
_DONE_LEAD = re.compile(r"[\s*_#>-]*(?:all\s+)?(?:done|fixed|finished|shipped|completed?|merged|pushed)\b", re.I)
# The first sentence says the whole work is finished ("Everything is done", "I've finished ..."). Not a
# part that finished ("The parser slice is done"), a negation, a condition or what an agent says.
_ALL_DONE = re.compile(
    r"\b(?:everything(?:['\u2019]s|\s+is)"
    r"|(?:all(?:\s+[\w-]+){0,2}|(?:the|this)\s+(?:task|work|job|project))\s+(?:is|are))"
    r"\s+(?:now\s+)?(?:done|completed?|finished|merged|shipped)\b"
    r"|\bit['\u2019]s\s+all\s+done\b|^\W*we['\u2019]re\s+(?:all\s+)?(?:done|finished)\b"
    r"|^\W*(?:task|work|job)\s+(?:done|completed?|finished)\b"
    r"|^\W*I(?:['\u2019]ve|\s+have)\s+finished\b(?!\s+\w+ing\b)", re.I)
_HEDGED = re.compile(r"\b(?:not|once|when|until|after|before|if|unless|says?|said|reports?|reported)\b", re.I)
_HEADING = re.compile(r"(?:\s*#{1,6}[ \t][^\n]*\n)+")
# Sentence ends: .!? (and closers) before a space, a blank line, a list or table line.
_SENTENCE = re.compile(r"[.!?][\"')\]*_\u201d\u2019]*\s+|\n\s*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)]|\|)[ \t])")
# Who is awaited: a sub-agent, a role, or what it hands back ("review" not in its pull-request senses).
_AGENT = re.compile(
    r"\b(?:sub-?agents?|agents?|scouts?|implementers?|verifiers?|researchers?|reviewers?|extractors?|keepers?|deput(?:y|ies)"
    r"|reports?|findings"
    r"|(?<!\byour\s)(?<!\bfor\s)(?<!\bawaiting\s)(?<!\bpending\s)(?<!\bcode\s)(?<!\bto\s)(?<!\bon\s)(?<!\ba\s)"
    r"(?<!\bPR\s)(?<!\bmy\s)review(?!\s+comments?))\b", re.I)
_DONE = r"(?:is|are|['\u2019]s)\s+(?:done|finished|back|in)"
# The wait itself: waiting, still running, or resuming when it hands back.
_HOLD = re.compile(
    r"\b(?:a?wait(?:s|ing)?|pending|blocked\s+on|on\s+hold|holding\s+(?:for|until)|paused\s+until"
    r"|standing\s+by|check\s+back|resum(?:e|es|ing)|in\s+flight|in\s+the\s+background)\b"
    r"|\bstill\s+(?:[\w-]+ing|in\s+progress|out)\b"
    r"|\b(?:is|are|['\u2019]re)\s+(?:now\s+|currently\s+)?(?:running|working|going)\b"
    r"|\b(?:has|have)(?:n['\u2019]t|\s+not)\s+(?:yet\s+)?(?:reported|finished|returned|come\s+back|replied)\b"
    r"|\b(?:when|once|until|after|while|as\s+soon\s+as|upon)\b.{0,120}?"
    r"(?:\b(?:reports(?=\s*(?:$|[,;:.!?)]|back\b|and\b|or\b|then\b))|report\s+back|returns?|finish(?:es)?"
    r"|lands?|arrives?|comes?\s+(?:back|in)|hands?\s+back|completes?|completion|repl(?:y|ies)"
    r"|(?:has|have)\s+(?:reported|finished|returned))\b|" + _DONE + r"\b)",
    re.I)
# "I've started the reviewer. I'm waiting on its report.": the agent is named one sentence earlier.
_ROLE = re.compile(r"\b(?:sub-?agents?|agents?|scouts?|implementers?|verifiers?|researchers?|reviewers?"
                   r"|extractors?|keepers?|deput(?:y|ies))\b(?!['\u2019])", re.I)
_HOLD_ITS = re.compile(r"\b(?:waiting\s+(?:on|for)|awaiting)\s+(?:them\b|(?:its|their)\s+(?:[\w-]+\s+){0,2}"
                       r"(?:reports?|findings|results?|updates?|messages?|repl(?:y|ies))\b)", re.I)
# git commit / git push / gh pr, after any leading `cd DIR &&` or `git add ... &&`
LEAD = re.compile(r"^(?:cd\s+[^&;|]+|git(?:\s+-C\s+\S+)?\s+add\b[^&;|]*)\s*(?:&&|;)\s*")
SHIP = re.compile(r"^(?:git(?:\s+-C\s+\S+)?\s+(?:commit|push)\b|gh\s+pr\b)")
CHECKPOINT_SLACK_S = 60   # the stamp has minute resolution

DENY = ("Synapse gate: {n} hands-on calls in this step at about {ctx} context (each call here "
        "costs about {cost} base-equivalent). Brief the rest of this step to synapse:implementer "
        "(goal, files, failing command, done condition, attempt limit) or synapse:scout / "
        "synapse:researcher for searches, then read the report. This gate lifts after a dispatch "
        "or on the user's next prompt.")
WAIT = ("Synapse: a dispatched agent is still running. Rewrite your message: keep every result, "
        "answer, failure and question in it, and add one line naming what you are waiting for (only that "
        "line if there is nothing else; shorten a long report to its outcome and where the details are). "
        "The agent's report or the user's next message resumes you. Name the wait once: a later routine "
        "hand-in gets the whole message `No change.` Verify the report before calling the work done.")
CHECKPOINT = ("Synapse: the context is about {ctx} tokens. Run /synapse:checkpoint now (rewrite "
              "## Resume in EXECUTION.md, append to NOTES.md, `synapse checkpoint --stamp`), then "
              "finish your message.")


def shipping(cmd: str) -> bool:
    """A git commit, git push or gh pr command (optionally after cd / git add)."""
    cmd = cmd.strip()
    while (m := LEAD.match(cmd)):
        cmd = cmd[m.end():]
    return bool(SHIP.match(cmd))


def _k(tokens: float) -> str:
    return f"{round(tokens / 1000)}k"


def _marker(paths, sid: str, name: str) -> Path:
    p = paths.context_state(sid)
    return p.with_name(f"{p.stem}.{name}")


def _claim(path: Path) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return True
    except FileExistsError:
        return False


def clear(paths, sid: str, keep_named: bool = False) -> None:
    """Re-arm the deny gate and the wait ask (called with the nudge's count reset). keep_named, on a
    person's prompt: that the wait has been named still holds until a dispatch or a SessionStart."""
    p = paths.context_state(sid)
    for f in p.parent.glob(f"{p.stem}.gate.*"):
        if keep_named and f.name.endswith(".gate.named"):
            continue
        try:
            f.unlink()
        except OSError:
            pass


def thresholds(n: int) -> tuple:
    return (n, 2 * n, 4 * n)


def count_now(paths, sid: str) -> int:
    try:
        return paths.nudge_state(sid).stat().st_size
    except OSError:
        return 0


def context_now(paths, sid: str, data: dict, s: dict, scanned=None):
    """(context tokens, window): 0 when unknown; window 0 when the context lines are off.
    scanned: the (usage, observed) a Stop-hook scan already made, to skip a second read."""
    import continuation
    explicit = s["context_window"]
    if explicit == 0:
        u, window = (scanned or continuation.scan(data.get("transcript_path")))[0], 0
    else:
        u, observed = scanned or continuation.scan(data.get("transcript_path"), explicit is None)
        window, _ = continuation.window_for(paths, sid, u, observed)
    return (u["context"] if u else 0), window


def above(s: dict, ctx: int, window: int) -> bool:
    m = s["gate_min_context"]
    return m <= 0 or (bool(window) and ctx >= window * m)


def applies(paths, sid: str, data: dict) -> bool:
    """True when the deny gate, not the nudge's line, handles this step's threshold."""
    s = paths.settings()
    if not s["gate_enabled"] or s["nudge_calls"] == 0:
        return False
    ctx, window = context_now(paths, sid, data, s)
    return above(s, ctx, window)


def _deny(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                              "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


ALONE = "Do the work yourself."
DEPUTY_STOPS = "Do not do the workers' work yourself: write your state file and report this as a blocker."
CONFIG_INVALID = "Synapse: the Synapse config is invalid, so helper dispatch is off. " + ALONE
DELEGATE_OFF = "Synapse: delegation is off in config ([agents] delegate = false). " + ALONE


HELPERS_FULL = "Synapse: helper limit reached ({limit} dispatches). Finish the work yourself."
DEPUTY_FULL = ("Synapse: dispatch limit reached ({limit} for one deputy). Start no more work: wait for workers "
               "that still run, record their results, write your state file and end your report with the "
               "`Replace me:` line.")
DEPUTY_NONE = "Synapse: [agents] deputy_dispatches is 0, so no deputy may dispatch. " + DEPUTY_STOPS


def _full(kind, limit: int) -> str:
    if kind == DEPUTY and limit == 0:
        return DEPUTY_NONE   # a replacement could dispatch nobody either
    return (DEPUTY_FULL if kind == DEPUTY else HELPERS_FULL).format(limit=limit)


def _closed(paths, sid, aid, kind=None):
    """(reason, count file, limit) when no helper dispatch can succeed now: the config is invalid,
    delegation is off, or the cap is spent (0 included). ("", file, limit) when one may; file is
    None without a usable session id (the count is skipped). Writes nothing."""
    try:
        s = paths.settings()
    except (SystemExit, Exception):
        return CONFIG_INVALID, None, 0
    if not s["agents_delegate"]:
        return DELEGATE_OFF, None, 0
    limit = s[LIMITS.get(kind, "agents_max_helpers")]
    full = _full(kind, limit)
    if limit == 0:
        return full, None, 0
    if sid is None:
        return "", None, limit
    import nudge
    f = nudge.agent_file(paths, sid, aid, "helpers")
    try:
        if f.stat().st_size >= limit:
            return full, f, limit
    except OSError:
        pass
    return "", f, limit


def spawn_guard(paths, sid, data: dict) -> str:
    """Deny a Synapse role agent's dispatch that is not one of its helpers (see 4 above).
    sid is None when the session id is unusable: the cap count is then skipped."""
    kind, ti = data.get("agent_type"), data.get("tool_input")
    if not isinstance(kind, str) or not kind.startswith("synapse:"):
        return ""
    aid = data.get("agent_id")
    ti = ti if isinstance(ti, dict) else {}
    allowed = HELPERS.get(kind, ())
    if not allowed:
        return _deny(f"Synapse: {kind} dispatches no sub-agents. Do the work yourself.")
    bad = ""
    if not isinstance(ti.get("subagent_type"), str) or ti["subagent_type"] not in allowed:
        bad = (f"Synapse: {kind} may dispatch only {' and '.join(allowed)}. "
               + ("Give the task to one of them." if kind == DEPUTY else "Do the rest yourself."))
    elif kind == DEPUTY:
        try:
            bad = worker_fault(paths, sid, data, ti)
        except Exception:
            bad = LEAD_GONE.format(state=UNTOLD)
    elif ti.get("model"):
        bad = "Synapse: drop the model parameter; a helper runs on its own model."
    reason, f, limit = _closed(paths, sid, aid, kind)
    if kind == DEPUTY:
        reason = reason.replace(ALONE, DEPUTY_STOPS)
    if reason or bad:
        return _deny(reason or bad)
    if f is None:
        return ""
    import nudge
    # O_APPEND returns this call's own count on POSIX, so a parallel dispatch past the limit
    # sees a count above it. Not so on Windows (UCRT seeks then writes): a wave can exceed it.
    try:
        if nudge.bump(f) > limit:
            return _deny(_full(kind, limit))
        return ""
    except OSError:
        return ""


def is_role(name, role: str) -> bool:
    """Claude Code finds an agent whatever the case and the spaces around its name (seen live), so
    the comparison drops everything but letters and digits."""
    def plain(s):
        return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())
    return isinstance(name, str) and plain(name) == plain(role)


def tier(model) -> str:
    """"fable" (Fable, Mythos), "opus", "below" (Sonnet, Haiku), or "" for a model name that tells
    none of them, or one of the first two and "below". A name with both of the first two is "opus"."""
    found = [name for name, rx in _TIERS if isinstance(model, str) and rx.search(model)]
    return "" if not found or len(found) > 1 and "below" in found else found[-1]


def caller_model(data: dict) -> str:
    """The model that made this main-session call, or "" (see 5). The hook input's own field when it
    names a known family, else the transcript entry with this call's id, once it is written."""
    given = data.get("model")
    if tier(given):
        return given
    import continuation
    path, call, end = data.get("transcript_path"), data.get("tool_use_id"), time.monotonic() + MODEL_WAIT_S
    while isinstance(path, str) and isinstance(call, str) and call:
        model = continuation.model_of_call(path, call)
        if model:
            return model
        if time.monotonic() >= end:
            break
        time.sleep(0.1)
    return given if isinstance(given, str) else ""


ONLY_MAIN = ("Synapse: only the main session may dispatch a synapse:deputy. Report that the work needs one "
             "instead.")
DEPUTY_MODEL = "Synapse: a synapse:deputy runs on Opus. Drop the model parameter."
DEPUTY_PLACE = ("Synapse: a synapse:deputy works in this session's checkout, where its state file outlives it. "
                "Drop the isolation parameter; its workers can have worktrees.")
DEPUTY_OFF = ("Synapse: a synapse:deputy could dispatch nobody: the Synapse config is invalid, or [agents] "
              "delegate is false or deputy_dispatches is 0. Brief the roles directly.")
BRIEF_DIRECTLY = "Brief synapse:implementer, synapse:verifier and the other roles directly"
SWITCH = (", and tell the user once that a deputy becomes possible when they switch this session to Opus "
          "(/model opus).")
LEAD_BELOW = ("Synapse: a synapse:deputy needs an Opus or Fable lead, and this session runs on {model}. "
              + BRIEF_DIRECTLY)
UNTOLD = "has a model that could not be told"
LEAD_GONE = ("Synapse: a deputy works only for an Opus or Fable lead that started it with an Agent call, and "
             "the lead session {state}. " + DEPUTY_STOPS)
LEAD_UNKNOWN = ("Synapse: a synapse:deputy needs an Opus or Fable lead, and this session's model could not be "
                "told{model}. Try the same call once more. If it is refused again: " + BRIEF_DIRECTLY + ".")


def claim_switch(paths, sid) -> bool:
    """True for the one Synapse line of this session that may suggest a switch to Opus: a refusal
    here or the nudge's line about a long run of briefs (nudge.deputy_line)."""
    return _claim(_marker(paths, sid, "switch"))


def deputy_works(paths) -> bool:
    """False when a deputy could dispatch nobody even under an Opus lead: the config refuses it, or
    Claude Code allows one layer of agents. The suggestions ask this; the guard itself reads the config only."""
    return not _closed(paths, None, None, DEPUTY)[0] \
        and os.environ.get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH", "").strip() != "1"


def _switch_tip(paths, sid) -> str:
    """The end of LEAD_BELOW: with the suggestion once per session, and only when it is true."""
    if not deputy_works(paths):
        return "."
    try:
        return SWITCH if sid is None or claim_switch(paths, sid) else "."
    except OSError:
        return SWITCH


def deputy_guard(paths, sid, data: dict, ti: dict) -> str:
    """Deny a dispatch of synapse:deputy that the main session does not make on Opus or above (see 5)."""
    if data.get("agent_id"):
        return _deny(ONLY_MAIN)
    model = ti.get("model")
    if model and not (isinstance(model, str) and model.strip().lower() == "opus"):
        return _deny(DEPUTY_MODEL)
    if ti.get("isolation"):
        return _deny(DEPUTY_PLACE)
    lead = caller_model(data)
    if tier(lead) not in FRONTIER:
        if tier(lead) == "below":
            return _deny(LEAD_BELOW.format(model=lead) + _switch_tip(paths, sid))
        return _deny(LEAD_UNKNOWN.format(model=f" (it reads {lead[:60]!r})" if lead else ""))
    if _closed(paths, None, None, DEPUTY)[0]:
        return _deny(DEPUTY_OFF)
    if sid is not None:
        try:
            mark = _marker(paths, sid, "deputy")
            if not _claim(mark):
                os.utime(mark)   # old state files are pruned by age
        except OSError:
            pass   # read only when the lead's model cannot be told
    return ""


def worker_fault(paths, sid, data: dict, ti: dict) -> str:
    """Why a deputy may not make this dispatch of one of its helpers, or ""."""
    import continuation
    lead = continuation.newest_model(data.get("transcript_path"))
    if tier(lead) == "below":
        return LEAD_GONE.format(state=f"now runs on {lead}")
    if not tier(lead) and not (sid is not None and _marker(paths, sid, "deputy").exists()):
        return LEAD_GONE.format(state=UNTOLD)
    if str(ti.get("run_in_background") or "").strip().lower() not in ("", "false"):
        return ("Synapse: set run_in_background to false or drop it; the result could go to the lead instead "
                "of you. Agent calls in one message run in parallel without it.")
    if ti.get("isolation") == "remote":
        return "Synapse: a deputy's worker runs on this machine. Drop isolation \"remote\"."
    model = ti.get("model")
    if not model:
        return ""
    if ti["subagent_type"] != "synapse:implementer" or not isinstance(model, str) \
            or model.strip().lower() != "opus":
        return ("Synapse: drop the model parameter; a worker runs on its own model. The one exception is "
                "model \"opus\" for a synapse:implementer.")
    if not (isinstance(ti.get("prompt"), str) and _WHY_OPUS.search(ti["prompt"])):
        return ("Synapse: an implementer on Opus needs a line in its brief that starts with \"Why Opus:\" and "
                "gives the concrete reason on the same line, in 15 characters or more, such as the two failed "
                "verifications. Add it, or drop model.")
    return ""


def message_guard(data: dict) -> str:
    """Deny a deputy's message to anyone but the lead (see 5)."""
    ti = data.get("tool_input")
    to = ti.get("to") if isinstance(ti, dict) else None
    if data.get("agent_type") != DEPUTY or isinstance(to, str) and to.strip().lower() == "main":
        return ""
    return _deny("Synapse: a deputy messages only \"main\". Do not resume a worker by message: dispatch a new "
                 "one with the failure and what was tried.")


def pre_tool(paths, sid: str, data: dict) -> str:
    if data.get("tool_name") == "SendMessage":
        return message_guard(data)
    if data.get("tool_name") in DISPATCH:
        ti = data.get("tool_input")
        if isinstance(ti, dict) and is_role(ti.get("subagent_type"), DEPUTY):
            try:
                out = deputy_guard(paths, sid, data, ti)
            except (SystemExit, Exception):
                out = _deny(LEAD_UNKNOWN.format(model=""))
            if out:
                return out
        return spawn_guard(paths, sid, data)
    if sid is None:
        return ""
    if data.get("agent_id"):
        return ""
    import nudge
    tool, ti = data.get("tool_name"), data.get("tool_input")
    if tool not in nudge.HANDS_ON or nudge.exempt(tool, ti):
        return ""
    if tool in SHELLS and isinstance(ti, dict) and isinstance(ti.get("command"), str) \
            and shipping(ti["command"]):
        return ""
    s = paths.settings()
    n = s["nudge_calls"]
    if not s["gate_enabled"] or n == 0:
        return ""
    count = count_now(paths, sid)
    due = [t for t in thresholds(n) if count >= t and not _marker(paths, sid, f"gate.{t}").exists()]
    if not due:
        return ""
    ctx, window = context_now(paths, sid, data, s)
    if not above(s, ctx, window):
        return ""
    won = [t for t in due if _claim(_marker(paths, sid, f"gate.{t}"))]
    if not won:
        return ""
    return _deny(DENY.format(n=count, ctx=_k(ctx), cost=_k(ctx * 0.1)))


def running_agents(data: dict) -> list:
    """The agent_type of every sub-agent the Stop input's background_tasks lists as running.
    The field (Claude Code docs, 2026-11) lists in-flight tasks: type "subagent"
    with agent_type, status such as "running". It says nothing about which turn
    started a task, so any running sub-agent counts. A long-lived agent that is idle between
    messages is not in the list (seen live, 2.1.314)."""
    tasks = data.get("background_tasks")
    if not isinstance(tasks, list):
        return []
    return [t.get("agent_type") for t in tasks if isinstance(t, dict) and t.get("type") == "subagent"
            and str(t.get("status", "running")).lower() in ("running", "pending", "in_progress")]


def capture_artifacts(paths, data: dict, s: dict, sid=None):
    """Record the Artifacts this turn published in ARTIFACTS.md, in the one transcript
    scan the Stop hook makes. Returns that scan's (usage, observed) for context_now, or
    None when the scan did not happen. Prints nothing and never raises."""
    try:
        import artifacts
        import continuation
        explicit = s["context_window"]
        turn = []
        scanned = continuation.scan(data.get("transcript_path"), explicit is None, turn)
        try:
            items = artifacts.from_turn(turn)
            urls = artifacts.from_message(data.get("last_assistant_message"), turn)
            known = {u for u, _ in items}
            items += [(u, None) for u in urls if u not in known]
            if items:
                cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
                artifacts.record(paths.find_work_dir(Path(cwd), session_id=sid), items)
        except Exception:
            pass
        return scanned
    except Exception:
        return None


def stop(paths, sid: str, data: dict) -> str:
    if data.get("agent_id"):
        return ""
    s = paths.settings()
    scanned = capture_artifacts(paths, data, s, sid) if s["extract_artifacts"] else None
    try:   # also when this message was drawn by a block, or the checkpoint ask holds it
        if s["gate_wait_for_agents"] and running_agents(data) and says_waiting(data):
            _claim(_marker(paths, sid, "gate.named"))
    except OSError:
        pass
    if data.get("stop_hook_active"):
        return ""
    out = checkpoint_ask(paths, sid, data, s, scanned)
    if out:
        import nudge
        nudge.checkpoint_asked(paths, sid)
    return out or wait_ask(paths, sid, data, s)


def waiting_text(msg: str) -> bool:
    """True when the message does not open as a finished-work report and one sentence of its
    prose names both a wait and an agent, a role, or its report or findings, or says it is waiting
    on "its report" or "them" right after a sentence that names the agent."""
    if _DONE_LEAD.match(msg):
        return False
    text = _NEGATED.sub(" ", _QUOTE.sub(" ", _FENCE.sub(" ", msg)))
    named_before = False
    for s in _SENTENCE.split(text):
        s = " ".join(s.split())
        if not s:
            continue
        words, plain = s.replace("`", ""), _INLINE.sub(" ", s)
        if _AGENT.search(words) and _HOLD.search(plain) or named_before and _HOLD_ITS.search(plain):
            return True
        named_before = bool(_ROLE.search(words))
    return False


def says_waiting(data: dict) -> bool:
    """True when the final message (last_assistant_message) does not open by calling the work
    finished and one sentence of its prose names both a wait and an agent, a role, or its report
    or findings. Code spans, fences and `>` lines are not prose (a role in a code span still
    counts as the agent); negated waits do not count. A wording heuristic."""
    msg = data.get("last_assistant_message")
    return isinstance(msg, str) and waiting_text(msg)


def claims_finished(msg: str) -> bool:
    """True when the message opens by calling the work finished, or its first sentence says that
    everything is. A wording heuristic, English only."""
    if _DONE_LEAD.match(msg):
        return True
    heading = _HEADING.match(msg)
    first = _SENTENCE.split(msg[heading.end() if heading else 0:].strip(), maxsplit=1)[0]
    m = _ALL_DONE.search(first)
    return bool(m) and not _HEDGED.search(first[:m.start()])


def claims_merged(msg: str) -> bool:
    """True when a sentence of the message's prose says that something is merged or has landed, and
    not under a condition ("once it is merged"). A wording heuristic, English only."""
    text = _INLINE.sub(" x ", _QUOTE.sub(" ", _FENCE.sub(" ", msg)))
    return any((m := _MERGED.search(s)) and not _HEDGED.search(s[:m.start()])
               for s in _SENTENCE.split(text) if s)


def wait_ask(paths, sid: str, data: dict, s: dict) -> str:
    """Block once (the marker is cleared with the count) while a sub-agent runs, unless an
    earlier message named the wait (gate.named, claimed in stop), or, while only SIDE_ROLES run, this
    one is not claims_merged, and this one is not claims_finished, or says_waiting: the message does not open by calling the work
    finished and one sentence of its prose names both a wait and an agent, a role, or its report or
    findings. A wording heuristic."""
    running = running_agents(data)
    if not s["gate_wait_for_agents"] or not running:
        return ""
    if says_waiting(data):
        return ""
    msg = data.get("last_assistant_message")
    if isinstance(msg, str) and not claims_finished(msg):
        if all(k in SIDE_ROLES for k in running):
            if not claims_merged(msg):
                return ""
        elif _marker(paths, sid, "gate.named").exists():
            return ""
    if not _claim(_marker(paths, sid, "gate.wait")):
        return ""
    return json.dumps({"decision": "block", "reason": WAIT})


def checkpoint_ask(paths, sid: str, data: dict, s: dict, scanned=None) -> str:
    import continuation
    if not s["gate_checkpoint"]:
        return ""
    ctx, window = context_now(paths, sid, data, s, scanned)
    if not window or not ctx:
        return ""
    state = paths.context_state(sid)
    if ctx < window * continuation.LOW:
        continuation.uncross(state)
        return ""
    level = "high" if ctx >= window * continuation.HIGH else "low"
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    work = paths.find_work_dir(Path(cwd), session_id=sid)
    if level == "low" and not work.is_dir():
        return ""
    if _marker(paths, sid, f"ckpt.{level}").exists():
        return ""
    since = continuation.cross(state, level)
    written = continuation.resume_written(work / "EXECUTION.md")
    if written is not None and written.timestamp() + CHECKPOINT_SLACK_S >= since:
        return ""
    if not _claim(_marker(paths, sid, f"ckpt.{level}")):
        return ""
    if level == "high":
        _claim(_marker(paths, sid, "ckpt.low"))   # 90% first: the 60% ask is moot
    return json.dumps({"decision": "block", "reason": CHECKPOINT.format(ctx=_k(ctx))})


def handle(data: dict) -> str:
    sid = data.get("session_id")
    if not isinstance(sid, str) or not sid or not any(c.isalnum() for c in sid):
        sid = None
    import paths
    event = data.get("hook_event_name")
    if event == "PreToolUse" and (sid or data.get("tool_name") in DISPATCH | {"SendMessage"}):
        return pre_tool(paths, sid, data)
    if sid is None:
        return ""
    if event == "Stop":
        return stop(paths, sid, data)
    return ""


def main(argv: list[str]) -> int:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if "--hook" not in argv:
            print(__doc__.strip())
            return 0
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "null")
        except Exception:
            return 0
        if not isinstance(data, dict):
            return 0
        cwd = data.get("cwd")
        try:
            if isinstance(cwd, str) and os.path.isdir(cwd):
                os.chdir(cwd)   # a project's .synapse.toml applies
        except (OSError, ValueError):
            pass   # the checks still run, with the home config alone
        out = handle(data)
        if out:
            print(out)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
