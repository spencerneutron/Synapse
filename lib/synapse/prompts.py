"""
prompts.py — who wrote a UserPromptSubmit prompt: a person, or the machine?

Hand-ins from sub-agents, background tasks and other sessions wake a session as
prompts, and the hook input carries no field that says so: only the text tells.
is_machine() is the one place that reads it (nudge.py uses it).

Shapes checked against captured hook inputs (Claude Code 2.1.314 and 2.1.354) and
real transcripts, 2026-12:
- One or more event blocks and nothing else: <task-notification>,
  <agent-message> (a sub-agent), <cross-session-message> (another session),
  <side-sessions-event>, <ci-monitor-event>.
- The transcript puts "Another Claude session sent a message:" before the two
  message blocks and one closing paragraph after; the hook gets them bare. Both
  forms match.
- <system-reminder> blocks may come first, and say nothing about the author: the
  desktop app puts one before events and before a person's own words alike. A
  person who sends only an image arrives as the reminder alone.

So a prompt is the machine's only when every part of it is an event block or a
reminder, with at least one event. Anything else, an unknown block or an
unclosed tag included, is a person's: a wrong "person" costs one spare line, a
wrong "machine" hides a person's prompt from the hooks.

Stdlib only; never raises.
"""

import re

_REMINDER = re.compile(r"\s*<system-reminder>.*?</system-reminder>\s*", re.S)
_EVENT = re.compile(
    r"\s*<(task-notification|agent-message|cross-session-message|side-sessions-event|ci-monitor-event)"
    r"(?:\s[^>]*)?>.*?</\1>\s*", re.S)
# What the transcript puts around messages: a lead line and a closing one-line paragraph.
_LEAD = re.compile(r"\s*Another Claude session sent a message[^\n<]*:\s*(?=<(?:agent|cross-session)-message\b)")
_CLOSING = ("This came from another Claude session", 'That "other Claude session" is')


def is_machine(prompt) -> bool:
    """True when the prompt is made only of machine event blocks (and any reminders)."""
    if not isinstance(prompt, str):
        return False
    lead = _LEAD.match(prompt)
    if lead:
        prompt = prompt[lead.end():].rstrip()
        body, _, last = prompt.rpartition("\n")
        if last.startswith(_CLOSING):
            prompt = body
    pos, events = 0, 0
    while pos < len(prompt):
        m = _REMINDER.match(prompt, pos)
        if not m:
            m = _EVENT.match(prompt, pos)
            if not m:
                return False
            events += 1
        pos = m.end()
    return events > 0
