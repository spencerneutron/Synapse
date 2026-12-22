"""
prompts.py — who wrote a UserPromptSubmit prompt: a person, or the machine?

Hand-ins from sub-agents, background tasks and other sessions wake a session as
prompts, and the hook input carries no field that says so: only the text tells.
is_machine() is the one place that reads it (nudge.py uses it); own_text() is
what is left of a person's prompt (hint.py searches with it).

Shapes checked against captured hook inputs (Claude Code 2.1.314 and 2.1.354) and
real transcripts, 2026-12:
- One or more event blocks and nothing else: <task-notification>,
  <agent-message> (a sub-agent), <cross-session-message> (another session),
  <side-sessions-event>, <ci-monitor-event>. <teammate-message> (agent teams) is
  read from the 2.1.314 build only.
- The transcript puts "Another Claude session sent a message:" before the
  message blocks and one closing paragraph after; the hook gets them bare. Both
  forms match.
- <system-reminder> blocks may come first, and say nothing about the author: the
  desktop app puts one before events and before a person's own words alike. A
  person who sends only an image arrives as the reminder alone.

So a prompt is the machine's only when every part of it is an event block or a
reminder, with at least one event. Anything else, an unknown block or an
unclosed tag included, is a person's: a wrong "person" costs one spare line, a
wrong "machine" hides a person's prompt from the hooks. Known limit: an event
whose body holds its own closing tag, or a line that starts with its own opening
tag, reads as a person's.

Stdlib only; never raises.
"""

import re

_REMINDER = re.compile(r"\s*<(system-reminder)>.*?</\1>\s*", re.S)
_EVENT = re.compile(
    r"\s*<(task-notification|agent-message|cross-session-message|teammate-message|side-sessions-event"
    r"|ci-monitor-event)(?:\s[^>]*)?>.*?</\1>\s*", re.S)
# What the transcript puts around messages: a lead line and a closing one-line paragraph.
_LEAD = re.compile(r"\s*Another Claude session sent a message[^\n<]*:\s*"
                   r"(?=<(?:agent|cross-session|teammate)-message\b)")
_CLOSING = re.compile(r"(?:This came from another Claude session|That \"other Claude session\" is)\b"
                      r"[^\n]*permission laundering\.[^\n]*")


def _block(pattern, text: str, pos: int):
    """The block at pos, or None. A second opening tag that starts a line means the first was
    never closed: the text between them may be a person's. (Not one inside a line: real CI
    events name their own tag there.)"""
    m = pattern.match(text, pos)
    return None if m and re.search(rf"\n[ \t]*<{m[1]}", m[0].strip()) else m


def own_text(prompt: str) -> str:
    """The prompt without the <system-reminder> blocks in front of it."""
    pos = 0
    while (m := _block(_REMINDER, prompt, pos)):
        pos = m.end()
    return prompt[pos:]


def is_machine(prompt) -> bool:
    """True when the prompt is made only of machine event blocks (and any reminders)."""
    if not isinstance(prompt, str):
        return False
    lead = _LEAD.match(prompt)
    if lead:
        prompt = prompt[lead.end():].rstrip()
        body, _, last = prompt.rpartition("\n")
        if _CLOSING.fullmatch(last):
            prompt = body
    pos, events = 0, 0
    while pos < len(prompt):
        m = _block(_REMINDER, prompt, pos)
        if not m:
            m = _block(_EVENT, prompt, pos)
            if not m:
                return False
            events += 1
        pos = m.end()
    return events > 0
