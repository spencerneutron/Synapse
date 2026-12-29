"""
nudge.py — hook-time reminders for the main session (1-6, 9-12), the reviewer's helper line (7) and a
long-lived role's context cap (8), in one process.

  synapse nudge --hook   # PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart

1. Dispatch nudge. Counts consecutive hands-on tool calls (Bash, PowerShell,
   Edit, Write, MultiEdit, NotebookEdit) made by the main session, one byte per
   call in a per-session file. At the budget ([nudge] calls in config.toml,
   default 5; 0 turns it off), and again at twice and four times that, it adds
   one line telling the main session to brief the rest to a role. Synapse's own
   CLI calls, edits under .claude-work/ and shell commands that only read or write
   files there (planning_only) are not counted. A dispatch (Agent,
   Task) or a person's prompt resets the count (and re-arms gate.py's deny and
   wait ask); a machine prompt (prompts.is_machine: a hand-in from a sub-agent, a
   background task or another session) does not. Only a dispatch and SessionStart
   clear the marker that the wait has been named. SessionStart (also after a
   compaction) starts the count and those markers afresh. Calls made inside a
   sub-agent (hook input has agent_id) are ignored, except by 7 and 8.
   When the context is at or above [gate] min_context, gate.py denies the next
   call instead and this line is not printed.
2. Context nudge. After each matched tool call (Bash, PowerShell, Edit, Write,
   MultiEdit, NotebookEdit, Agent, Task; Read, Grep and MCP calls do not run
   the hook, except for the one in 11) it reads the transcript tail and, at 60%
   and 90% of the window (from [nudge] context_window; unset: Claude Code's
   auto-compact point when its settings set a window, else 300000 for 1M-window
   models and 150000 for older ones, by model name, lowered by the smallest
   auto-compaction seen in the session; 0 turns 2 and 3 off),
   adds one line naming /synapse:checkpoint (advisory; gate.py's Stop gate
   blocks to ask for it). At most 3 times per session; re-armed when the
   context drops below 60% (after a compaction). The main session's SendMessage runs the hook
   only for 10 and draws no context line.
3. Prompt digest. On a person's prompt, one line (under 200 characters) saying
   a step over about five tool calls or three files is a brief for a role, and
   that the Stop hook checks the final message. [nudge] digest = false turns it
   off. It comes before the resume-time line.
4. Resume-time line. On a person's prompt, if the last request was longer ago
   than the prompt cache lives and the context is at least 60% of the window, says
   what the request will rewrite. Its advice is for someone who stepped away, so
   a machine prompt does not draw it.
5. Resume pointer. At SessionStart after /compact or /clear, points at the
   ## Resume section of EXECUTION.md (pointers only).
6. Efforts. In a project with .claude-work/efforts/, SessionStart prints the
   index of efforts before the resume pointer (after /clear, a session that
   ended with /clear a moment ago hands its effort over). A session with no
   binding is put on the project's only open effort when `current/` holds no
   planning files (effort.auto_bind; it never replaces a binding). Any prompt, a
   machine's too, marks the session's binding active and says so once when its
   effort was closed (the session must not go on writing to a closed folder).
   A write to an open effort's PLAN.md, EXECUTION.md or NOTES.md binds a
   session that is on none. Every step is silent on error.
7. Reviewer helper nudge. Inside a synapse:reviewer sub-agent (agent_type), when
   [agents] delegate is true and max_helpers and [nudge] calls are above 0, it
   counts that agent's own Bash and PowerShell calls (Synapse CLI calls
   excepted) in nudge-<sid>.shells-<agent_id>. At twice and four times
   [nudge] calls it adds one line suggesting synapse:scout or synapse:verifier;
   the agent's own dispatch (Agent, Task) resets the count. Other sub-agents get
   no line. gate.py's spawn guard bounds what the reviewer may dispatch.
8. Context cap of a long-lived role. An agent cannot see how large its own
   context is. Inside a role listed in CAPS (synapse:keeper, synapse:deputy), after
   each matched tool call, it reads the newest usage in that agent's own transcript; at the
   cap ([agents] keeper_context, default 60000 tokens, or deputy_context, default
   120000; 0 = off), and again at
   each further quarter of it (at least CAP_STEP), it adds one line telling the
   agent to write its state file and ask to be replaced; below the cap (after a
   compaction) the line is armed again. The transcript's place beside the session's
   is Claude Code's undocumented layout: when it is not there, no line, and the
   fallback is the keeper's own count of messages, or gate.py's limit of a deputy's dispatches.
9. Deputy line. A lead that briefs more and more implementers itself may be running a workstream
   that a synapse:deputy should have. Every successful dispatch of a synapse:implementer by the
   main session is counted (context-<sid>.briefs, one byte each). On the first one past
   [nudge] deputy_after_fable (default 5, Fable or Mythos) or deputy_after_opus (default 10), and at
   deputy_min_context tokens of context (default 100000) or more, it adds one line, once per
   session. A lead below Opus may have no deputy: past the Opus numbers it is
   told, once, that the user could switch, unless gate.py's refusal has said so already (marker
   context-<sid>.switch). A model that cannot be told gets nothing. Silent when gate.py has allowed
   a deputy in this session (context-<sid>.deputy), when none could dispatch anybody, and while a
   checkpoint that Synapse asked for in this turn is not written (context-<sid>.asked, cleared by
   any prompt and by SessionStart): it then waits for a later brief. deputy = false turns it off, 0 for one of the two leads.
   A hook sees dispatches, not workstreams. So a long session of small unrelated tasks, or one wide
   wave with nothing after it, can draw the line, which is why it is worded as a condition. It
   misses fix rounds sent to a finished implementer with SendMessage, briefs to a general-purpose
   agent, and what the lead does itself. Verifiers and reviewers are not counted: a small change
   that is reviewed often is no workstream. Nor are hand-ins: whether a result arrives as one
   depends on where the session runs, and it names no role.
10. Blocked recipient. In the desktop app and headless an agent's own Agent calls block it, so a
   message to it is read only when they have all returned, though the sender is told it is queued
   for the next tool round. After the main session's SendMessage to an agent whose own transcript
   (see 8) shows Agent calls in its newest answer with no result yet, one line says so and names
   those workers, from their agent-<id>.meta.json. It holds for every role. A resumed agent, a
   name that is no agent id and a missing file get nothing. In the terminal such calls return at
   once by default, with a result, so there is no line. A SendMessage is neither a hands-on call
   nor a dispatch and draws no other line in the main session.
11. Names. After the main session's Agent or Task call (its description) or the desktop app's
   start_session (its title), two lines suggest a name the user can tell apart,
   `<workstream>: <objective>`; each comes once per session, one per call at most. The first:
   the name lacks that shape (loosely: a colon and a space, or a full-width colon, text on both
   sides, and before it a word of three letters, of two without a digit, or a CJK character). The second: an earlier call of this session had the same name, ignoring
   case and spacing. Only a successful start counts; a session that is only offered or proposed does
   not. Names are kept as hashes in context-<sid>.named-*, NAMES_KEPT at most. [nudge] names = false
   turns both off. Nothing is denied or rewritten. start_session is neither a hands-on call nor a
   dispatch.
12. Effort in the title. On a person's prompt in a session on an open effort, the effort's name goes
   in front of the session's title (hookSpecificOutput.sessionTitle): `shipper api overhaul: Fix
   the retry logic`, the name cut at a word to TITLE_WIDTH characters. The title is the hook
   input's session_title. The command line passes that only for a name someone set, so without it
   the last ai-title line in the tail of the transcript is taken. Once per binding: the binding
   file then holds `titled`, and nothing else is read for it again. context-<sid>.title remembers
   the effort and the name the title carries for it, and is kept TITLE_STALE_S, longer than the
   session's other files. A change of effort replaces that name; within the same session, a title
   that no longer starts with it was renamed by the user or the app and is left alone, as is one
   taken up again for the same effort. A fork or /clear starts a new session. A title that
   already names the effort (before its `: `, or as a whole) is not prefixed. With no memory of
   the session, only another effort's name exactly as written here is replaced. With no title yet
   it waits, TITLE_TRIES prompts per effort at most. [nudge] title = false turns it off. No text
   for the model.

Stdlib only: no Ollama, no database, no venv. It must never block: it always
exits 0, never prints a decision, and on any error prints nothing.
"""

import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

HANDS_ON = {"Bash", "PowerShell", "Edit", "Write", "MultiEdit", "NotebookEdit"}
DISPATCH = {"Agent", "Task"}
START_SESSION = "mcp__ccd_session__start_session"
STALE_S = 24 * 3600
BINDING_STALE_S = 7 * 24 * 3600
CONTEXT_STALE_S = 7 * 24 * 3600  # the state file is only written on a change
TITLE_STALE_S = 90 * 24 * 3600   # the title marker: without it a resumed session is prefixed again
SHELLS = {"Bash", "PowerShell"}
DIGEST = ("Synapse: a step over about five tool calls or three files is a brief for a role, "
          "not work for this session. The Stop hook checks your final message.")
PLANNING_DIRS = ("/.claude-work/", "\\.claude-work\\")


# A shell command is read just far enough to tell whether planning files are all it touches.
# This is a nudge, not a security control: whatever is not plainly that is counted.
_BASH_TOKEN = re.compile(
    r"""(?P<space>(?:[ \t\r]|\\\r?\n)+)|(?P<comment>\#[^\n]*)
    |(?P<single>'[^']*')|(?P<double>"[^"\\]*(?:\\.[^"\\]*)*")
    |(?P<dup>\d*[<>]&[\d-])|(?P<heredoc><<-?(?!<))|(?P<redirect>&>>?|\d*>>?\|?|<(?![<(]))
    |(?P<sep>&&|\|\||[;|\n])
    |(?P<word>(?:[^\s'"\\;|&<>()]|\\[^\n])+)|(?P<other>.)""", re.X | re.S)
_PS_TOKEN = re.compile(
    r"""(?P<space>(?:[ \t\r]|`\r?\n)+)|(?P<comment>\#[^\n]*)
    |(?P<here>@(?P<q>['"])\r?\n(?:.*?\n)??(?P=q)@)|(?P<open>@['"]\r?\n)
    |(?P<single>'[^']*')|(?P<double>"[^"`]*(?:`.[^"`]*)*")
    |(?P<dup>[\d*]?>&\d)|(?P<redirect>[\d*]?>>?|<)
    |(?P<sep>&&|\|\||[;|\n])
    |(?P<word>[^\s'"`;|&<>()]+)|(?P<other>.)""", re.X | re.S)
_DATE = re.compile(r"\$\(date(?: [^()`$;|&<>\n]*)?\)")
_LONGEST = 64000   # a longer command is counted unread: some shapes take quadratic time
_NOWHERE = {"/dev/null", "$null", "nul"}
_HARMLESS = {"cd", "echo", "printf", "true", "date", "pwd", "synapse"}
_FILTERS = {"cut", "tr"}   # in a pipe: they cannot write a file
_PS_HARMLESS = {"set-location", "write-output", "write-host"}
_FILE_TOOLS = {"cat", "head", "tail", "wc", "ls", "tee", "touch", "mkdir", "grep", "sed"}
_PS_PATH = {"-path", "-literalpath", "-filepath"}
_PS_VALUE = {"-value", "-encoding", "-tail", "-totalcount", "-head", "-pattern", "-context", "-inputobject"}
_PS_SWITCH = {"-raw", "-nonewline", "-force", "-append", "-simplematch", "-casesensitive", "-noclobber"}
# cmdlet or alias -> how many leading positional arguments are not a path, and how many are
_PS_TOOLS = {"set-content": (0, 1), "sc": (0, 1), "add-content": (0, 1), "ac": (0, 1),
             "out-file": (0, 1), "tee-object": (0, 1), "get-content": (0, 9), "gc": (0, 9),
             "type": (0, 9), "select-string": (1, 9)}
_PYTHON = re.compile(r"(?:python[\d.]*|py)\Z")
# Outside an inline script's strings and comments: signs of work that names no path.
_OTHER_WORK = re.compile(r"\bos\.(?:system|popen|exec|spawn|remove|unlink|rmdir)|\.unlink\b"
                         r"|\b(?:subprocess|shutil|pytest|urllib|requests)\b")
# An unclosed quote runs to the end of its line (triple: of the text), so no start is retried.
_STRINGS = re.compile(
    r"""(?P<comment>\#[^\n]*)
    |(?P<str>\"""[^"\\]*(?:(?:\\.?|"(?!""))[^"\\]*)*(?:\"""|\Z)
       |\'''[^'\\]*(?:(?:\\.?|'(?!''))[^'\\]*)*(?:\'''|\Z)
       |"[^"\\\n]*(?:\\.?[^"\\\n]*)*"? |'[^'\\\n]*(?:\\.?[^'\\\n]*)*'?)""", re.X | re.S)
_PATHLIKE = re.compile(r"""(?:[A-Za-z]:[\\/]|(?:~|\.{1,2})?/[\w.-]|[\w.-]+/[\w.-])
    |.*\.(?:py|pyi|js|jsx|ts|tsx|md|json|jsonl|toml|ya?ml|txt|sh|ps1|html|css|go|rs|c|h|cpp|java|rb
           |sql|cfg|ini|lock|xml|csv)\Z""", re.X)
# A .md name without a folder, which a script may hold beside its planning folder.
_NOTE = re.compile(r"(?!(?:readme|changelog|claude|agents|install|contributing)\.)[^/\\]*\.md\Z", re.I)
_ASSIGN = re.compile(r"([A-Za-z_]\w*)=(.*)\Z", re.S)
_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|([A-Za-z_]\w*))")


def _planning(path: str) -> bool:
    """A .claude-work folder or a path in one: relative or absolute, either slash."""
    path = path.replace("\\", "/")
    return "/.claude-work/" in "/" + path + "/" and ".." not in path.split("/")


def _join(cwd: str, path: str) -> str:
    """path as seen from cwd, the folder a `cd` earlier in the command went to ("": not known)."""
    if not cwd or not path or path[0] in "/\\~$" or path[1:2] == ":":
        return path
    return cwd.rstrip("/\\") + "/" + path


def _runs(text: str, ps: bool) -> bool:
    """Unquoted or double-quoted text that runs a command of its own."""
    text = re.sub(r"`." if ps else r"\\.", "", text, flags=re.S)
    return "$(" in text or (not ps and "`" in text)


def _parse(cmd: str, ps: bool):
    """The simple commands of a shell line, or None when it holds anything else (a substitution, a
    background job) or does not close what it opens. A command is
    {words: [[text, quoted]], redirects: [(op, target)], stdin: heredoc body or None, piped};
    a subshell's commands stand between "(" and ")" (Bash only)."""
    token = _PS_TOKEN if ps else _BASH_TOKEN
    cmd = _DATE.sub("D", cmd)
    new = lambda piped=False: {"words": [], "redirects": [], "stdin": None, "piped": piped}
    cur, out, pending = new(), [], []
    glued, want, pos, depth = False, None, 0, 0   # want: the operator whose target is the next word
    while pos < len(cmd):
        m = token.match(cmd, pos)
        kind, text, pos = m.lastgroup, m.group(), m.end()
        if kind == "open" or kind == "other" and (ps or text not in "()"):
            return None
        if kind in ("word", "single", "double", "here"):
            quoted = kind != "word"
            body = text[1:-1] if kind in ("single", "double") else text
            if kind == "here":
                body, quoted_by = text[2:-2], text[1]
                if quoted_by == '"' and _runs(body, ps):
                    return None
            elif kind != "single" and _runs(body, ps):
                return None
            if glued:
                last = cur["words"][-1]
                last[0] += body
            else:
                cur["words"].append([body, quoted])
            glued = True
            continue
        glued = False
        if want and cur["words"] and want[1] < len(cur["words"]):
            word = cur["words"].pop()
            if want[0].startswith("<<"):
                pending.append((word[0].replace("\\", ""), word[1] or "\\" in word[0], want[0], cur))
            else:
                cur["redirects"].append((want[0], word[0]))
            want = None
        if kind == "other":   # a subshell's parenthesis
            depth += 1 if text == "(" else -1
            if want or depth < 0 or (text == "(" and (cur["words"] or cur["redirects"])):
                return None
            if cur["words"] or cur["redirects"]:
                out.append(cur)
                cur = new()
            out.append(text)
        elif kind in ("redirect", "heredoc"):
            if want:
                return None
            want = (text, len(cur["words"]))
        elif kind == "sep":
            if want:
                return None
            if text == "\n":
                for delim, literal, op, owner in pending:
                    lines = []
                    while True:
                        if pos >= len(cmd):
                            return None   # never closed
                        nl = cmd.find("\n", pos)
                        nl = len(cmd) if nl < 0 else nl
                        line, pos = cmd[pos:nl].rstrip("\r"), nl + 1
                        if (line.lstrip("\t") if op == "<<-" else line) == delim:
                            break
                        lines.append(line)
                    owner["stdin"] = "\n".join(lines)
                    if not literal and _runs(owner["stdin"], ps):
                        return None
                pending = []
            if cur["words"] or cur["redirects"]:
                out.append(cur)
                cur = new(text == "|")
            elif text == "|":
                cur["piped"] = True
    if want:
        if not cur["words"] or want[1] >= len(cur["words"]) or want[0].startswith("<<"):
            return None
        cur["redirects"].append((want[0], cur["words"].pop()[0]))
    if pending or depth:
        return None
    if cur["words"] or cur["redirects"]:
        out.append(cur)
    return out


def _script(code: str, args: list, cwd: str):
    """The files of an inline Python script, or None when it may do other work: it shows a sign
    of it (_OTHER_WORK), touches no planning path and runs in no planning folder, or holds a
    string that is a path outside one (a bare .md name may stand beside a folder string)."""
    literals = []

    def take(m):
        if m["str"]:
            q = 3 if m["str"][:3] in ('"' * 3, "'" * 3) else 1
            literals.append(m["str"][q:-q])
        return " "

    if _OTHER_WORK.search(_STRINGS.sub(take, code)):
        return None
    found = list(args)
    for text in literals:
        text = re.sub(r"\A\{\w+\}/", "", text)   # f"{folder}/NAME.md"
        if len(text) > 300 or len(text.split()) != 1:
            continue   # content, not a path
        if _planning(text):
            found.append(text)
        elif _PATHLIKE.match(text) and not _NOTE.match(text):
            if not _planning(_join(cwd, text)):
                return None
            found.append(_join(cwd, text))
    if not found and _planning(cwd):
        found.append(cwd)
    return found if any(_planning(_join(cwd, f)) for f in found) else None


def _ps_files(name: str, args: list):
    skip, take = _PS_TOOLS[name]
    paths, plain, i = [], [], 0
    while i < len(args):
        word, quoted = args[i]
        low = word.lower()
        if not quoted and low.startswith("-"):
            if low in _PS_PATH or low in _PS_VALUE:
                if i + 1 >= len(args):
                    return None
                if low in _PS_PATH:
                    paths.append(args[i + 1][0])
                if low == "-pattern":
                    skip = 0
                i += 1
            elif low not in _PS_SWITCH:
                return None
        else:
            plain.append(word)
        i += 1
    if not paths:
        paths = plain[skip:skip + take]
    return [p for w in paths for p in w.split(",") if p]


def _files(name: str, command: dict, ps: bool, cwd: str):
    """The files the command names, or None when that cannot be told or it may do other work."""
    args = command["words"][1:]
    if ps and name in _PS_TOOLS:
        return _ps_files(name, args)
    fed = command["piped"] or command["stdin"] is not None \
        or any(op.endswith("<") for op, _ in command["redirects"])
    texts = [w for w, _ in args]
    if _PYTHON.match(name):
        skip = 0
        while skip < len(texts) and re.match(r"-(?:[IBuEsSOqP]+|[XW])\Z", texts[skip]):
            skip += 2 if texts[skip] in ("-X", "-W") else 1
        texts = texts[skip:]
        if "-c" in texts:
            i = texts.index("-c")
            if i + 1 < len(texts) and all(t.startswith("-") for t in texts[:i]):
                return _script(texts[i + 1], texts[:i] + texts[i + 2:], cwd)
        elif command["stdin"] is not None:
            return _script(command["stdin"], texts[1:] if texts[:1] == ["-"] else texts, cwd)
        return None
    if name not in _FILE_TOOLS:
        return None
    valued = {"head": ("-n", "-c"), "tail": ("-n", "-c"), "grep": ("-e", "-m", "-A", "-B", "-C"),
              "sed": ("-e",)}.get(name, ())
    files, scripted, recursive, i = [], False, False, 0
    while i < len(args):
        word, quoted = args[i]
        if word.startswith("-") and len(word) > 1:
            if name in ("grep", "sed") and word.startswith(("-f", "--file")):
                return None
            recursive |= name == "grep" and (word == "--recursive" or bool(re.match(r"-\w*[rR]", word)))
            if word in valued:
                i += 1
                scripted |= word == "-e"
        elif word:   # not the empty suffix of BSD's `sed -i ''`
            files.append(word)
        i += 1
    if name in ("grep", "sed") and not scripted:
        files = files[1:]   # the pattern or the script
    if not files and (recursive or not (fed or (name == "tee"))):
        return None
    return files


def planning_only(cmd: str, ps: bool = False) -> bool:
    """True when a shell command only reads or writes planning files: every simple command in it
    is cd, echo, a literal assignment and the like, or a known file tool or inline script whose
    files all are planning files, with at least one planning file named. A literal `cd` and
    assignment hold for the commands after them. In doubt, on a command over _LONGEST characters
    and on any error, False."""
    try:
        if len(cmd) > _LONGEST or ".claude-work" not in cmd:
            return False
        named, cwd, env, outer = False, "", {}, []

        def expand(word):
            if ps or len(word) > 1000:
                return word
            return _VARIABLE.sub(lambda m: env.get(m[1] or m[2], m[0]), word)

        for command in _parse(cmd, ps) or []:
            if command == "(":
                outer.append((cwd, dict(env)))
                continue
            if command == ")":
                cwd, env = outer.pop()
                continue
            files = [expand(t) for _, t in command["redirects"] if t.lower() not in _NOWHERE]
            words = command["words"] = [[expand(w), q] for w, q in command["words"]]
            targets = [_join(cwd, f) for f in files]
            skip = 0   # NAME=value before a command is its environment
            while not ps and skip < len(words) - 1 and _ASSIGN.match(words[skip][0]):
                skip += 1
            words = command["words"] = words[skip:]
            if words:
                name, quoted = words[0]
                name = name.lower() if ps else name
                sets = [_ASSIGN.match(w) for w, _ in words]
                if ps and quoted and len(words) == 1:
                    pass   # a string sent down the pipeline
                elif quoted:
                    return False
                elif not ps and all(sets):
                    env.update((m[1], m[2]) for m in sets if len(m[2]) <= 1000)
                elif name == "cd" or ps and name == "set-location":
                    there = words[-1][0] if len(words) > 1 else ""
                    cwd = "" if there.startswith("-") else _join(cwd, there)
                elif not (name in _HARMLESS or ps and name in _PS_HARMLESS
                          or command["piped"] and name in _FILTERS):
                    found = _files(name, command, ps, cwd)
                    if found is None:
                        return False
                    targets += [_join(cwd, f) for f in found]
            if not all(map(_planning, targets)):
                return False
            named = named or bool(targets)
        return named
    except Exception:
        return False


def exempt(tool: str, tool_input) -> bool:
    """Synapse's own CLI calls and planning-file work do not count: an edit under .claude-work/,
    or a shell command that only reads or writes files there (planning_only)."""
    if not isinstance(tool_input, dict):
        return False
    if tool in SHELLS:
        cmd = tool_input.get("command")
        if isinstance(cmd, str):
            cmd = cmd.strip()
            return cmd == "synapse" or cmd.startswith("synapse ") or planning_only(cmd, tool == "PowerShell")
        return False
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    return isinstance(path, str) and any(d in path for d in PLANNING_DIRS)


def read_input() -> dict:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "null")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def rearm(paths, sid: str, keep_named: bool = False) -> None:
    try:
        import gate
        gate.clear(paths, sid, keep_named)
    except Exception:
        pass


def reset(paths, sid: str, keep_named: bool = False) -> None:
    try:
        paths.nudge_state(sid).unlink()
    except OSError:
        pass
    rearm(paths, sid, keep_named)


def prune(paths, sid: str) -> None:
    state = paths.nudge_state(sid).parent
    own = paths.nudge_state(sid)
    now = time.time()
    rearm(paths, sid)   # spent markers would silence the gate for the new count
    for f in state.glob("nudge-*"):
        try:
            if f == own or (now - f.stat().st_mtime > STALE_S
                            and not f.name.startswith((own.stem + ".helpers-",
                                                       own.stem + ".shells-"))):
                f.unlink()
                if f.suffix == ".count":
                    rearm(paths, f.stem[len("nudge-"):])
        except OSError:
            pass
    own_bind = paths.effort_state(sid)
    for f in state.glob("effort-*.json"):
        try:
            if f.name.startswith("effort-handoff-"):
                continue
            if f != own_bind and now - f.stat().st_mtime > BINDING_STALE_S:
                f.unlink()
        except OSError:
            pass
    for f in state.glob("effort-handoff-*"):
        try:
            if now - f.stat().st_mtime > STALE_S:
                f.unlink()
        except OSError:
            pass
    sessions = {}   # a session's files go together: a marker must not expire while its session works
    for f in state.glob("context-*"):
        try:
            sessions.setdefault(f.name.split(".")[0], []).append((f.stat().st_mtime, f))
        except OSError:
            pass
    sessions.pop(paths.context_state(sid).stem, None)
    for files in sessions.values():
        last = max(t for t, _ in files)
        if now - last > CONTEXT_STALE_S:
            for t, f in files:
                try:
                    if f.suffix != ".title" or now - last > TITLE_STALE_S:
                        f.unlink()
                    elif t != last:
                        os.utime(f, (last, last))   # its idle time is the session's, not its last write
                except OSError:
                    pass


def agent_file(paths, sid: str, aid, kind: str) -> Path:
    """State file of one sub-agent, beside the session's nudge state (pruned with it). The id is
    untrusted input: it is cut to [A-Za-z0-9_-], 64 characters; an id that is not a string or
    leaves nothing is keyed by a short hash, h-<hex>, so it still gets its own count."""
    safe = ""
    if isinstance(aid, str):
        safe = "".join(c for c in aid if (c.isascii() and c.isalnum()) or c in "-_")[:64]
    if not safe:
        safe = "h-" + hashlib.sha256(repr(aid).encode()).hexdigest()[:16]
    p = paths.nudge_state(sid)
    return p.with_name(f"{p.stem}.{kind}-{safe}")


def bump(path: Path) -> int:
    """Append one byte; the size after it (this call's own count, even under parallel hooks)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, b".")
        return os.lseek(fd, 0, os.SEEK_CUR)
    finally:
        os.close(fd)


REVIEWER = "synapse:reviewer"
HELPER_LINE = ("Synapse: {n} shell calls in a row in this review. If you have the Agent tool and "
               "sweeps or test runs remain, brief a helper that runs on a cheaper model than yours: "
               "synapse:scout (Haiku) for inventories and searches, synapse:verifier (Sonnet) for test "
               "runs. Keep the judgment here.")


def helper_line(paths, sid: str, data: dict) -> str:
    """Inside a synapse:reviewer: a line at 2x and 4x [nudge] calls shell calls with no dispatch."""
    if data.get("agent_type") != REVIEWER:
        return ""
    s = paths.settings()
    n = s["nudge_calls"]
    if not s["agents_delegate"] or n == 0 or s["agents_max_helpers"] == 0:
        return ""
    tool = data.get("tool_name")
    f = agent_file(paths, sid, data.get("agent_id"), "shells")
    if tool in DISPATCH:
        if data.get("hook_event_name") == "PostToolUse":   # a failed dispatch is not a dispatch
            try:
                f.unlink()
            except OSError:
                pass
    elif tool in SHELLS:
        if exempt(tool, data.get("tool_input")):
            return ""
        count = bump(f)
        if count in (2 * n, 4 * n):
            try:
                if agent_file(paths, sid, data.get("agent_id"), "helpers").stat().st_size \
                        >= s["agents_max_helpers"]:
                    return ""   # the guard would deny what the line suggests
            except OSError:
                pass
            return HELPER_LINE.format(n=count)
    return ""


# Roles that stay alive across many messages -> the setting that holds their context cap.
CAPS = {"synapse:keeper": "agents_keeper_context", "synapse:deputy": "agents_deputy_context"}
CAP_STEP = 5000   # tokens; a small cap must not draw a line on every call
CAP_LINE = ("Synapse: your context is about {ctx} tokens, at or past the {cap} cap for your role. Finish what is "
            "in hand, with any workers that still run, start nothing new, write your state file, and end your report "
            "with the `Replace me:` line.")


def agent_transcript(data: dict):
    """The calling sub-agent's own transcript, or None. The hook input names only the session's;
    Claude Code keeps an agent's beside it, in <session>/subagents/agent-<id>.jsonl."""
    main, aid = data.get("transcript_path"), data.get("agent_id")
    if not isinstance(main, str) or not isinstance(aid, str) or not aid \
            or not all((c.isascii() and c.isalnum()) or c in "-_" for c in aid):
        return None
    return str(Path(main).with_suffix("") / "subagents" / f"agent-{aid}.jsonl")


def cap_line(paths, sid: str, data: dict) -> str:
    """Inside a long-lived role: a line at its context cap and at each further quarter of it
    (at least CAP_STEP); armed again when the context is below the cap."""
    key = CAPS.get(data.get("agent_type")) if isinstance(data.get("agent_type"), str) else None
    if key is None:
        return ""
    cap = paths.settings()[key]
    if cap == 0:
        return ""
    import continuation
    u = continuation.last_usage(agent_transcript(data), sidechain=True)
    if u is None:
        return ""
    ctx, aid = u["context"], data.get("agent_id")
    if ctx < cap:
        told = agent_file(paths, sid, aid, "cap*")
        head, _, tail = told.name.partition("*")
        for f in told.parent.glob(told.name):
            if f.name[len(head):-len(tail)].isdigit():   # not an agent whose id ends in this one's
                try:
                    f.unlink()
                except OSError:
                    pass
        return ""
    import gate
    if not gate._claim(agent_file(paths, sid, aid, f"cap{(ctx - cap) // max(cap // 4, CAP_STEP)}")):
        return ""
    return CAP_LINE.format(ctx=continuation._k(ctx), cap=continuation._k(cap))


IMPLEMENTER = "synapse:implementer"
DEPUTY_LINE = ("Synapse: this session has now briefed {n} implementers itself. If one workstream still has several "
               "briefs or fix rounds ahead, hand the rest of it to one synapse:deputy; if not, carry on. This is "
               "advice for you, not news for the user.")
SWITCH_LINE = ("Synapse: this session has now briefed {n} implementers itself. On Opus (/model opus) it could hand "
               "such a workstream to a synapse:deputy. Tell the user that once, in one sentence, and carry on.")


def checkpoint_asked(paths, sid: str) -> None:
    """Note that Synapse asked for a checkpoint in this turn (cleared by checkpoint_moot)."""
    try:
        import gate
        f = gate._marker(paths, sid, "asked")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b".")
    except Exception:
        pass


def checkpoint_moot(paths, sid: str) -> None:
    """A new turn began, or the context is a new one (a compaction in the middle of a turn)."""
    try:
        import gate
        gate._marker(paths, sid, "asked").unlink()
    except Exception:
        pass


def checkpoint_open(paths, sid: str, data: dict) -> bool:
    """True when Synapse asked for a checkpoint in this turn and ## Resume was not written since."""
    import continuation
    import gate
    try:
        since = gate._marker(paths, sid, "asked").stat().st_mtime
    except OSError:
        return False
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    written = continuation.resume_written(paths.find_work_dir(Path(cwd), session_id=sid) / "EXECUTION.md")
    return written is None or written.timestamp() + gate.CHECKPOINT_SLACK_S < since


def deputy_line(paths, sid: str, data: dict) -> str:
    """After the main session's dispatch of an implementer: count it, and once per session, past the
    count set for this lead's model, one line that suggests a deputy (see 9)."""
    ti = data.get("tool_input")
    if data.get("tool_name") not in DISPATCH or data.get("hook_event_name") != "PostToolUse" \
            or not isinstance(ti, dict) or str(data.get("agent_type") or "").startswith("synapse:"):
        return ""   # the last: `claude --agent synapse:<role>`, which may have no deputy
    import continuation
    import gate
    if not gate.is_role(ti.get("subagent_type"), IMPLEMENTER):
        return ""
    count = bump(gate._marker(paths, sid, "briefs"))
    s = paths.settings()
    told = gate._marker(paths, sid, "deputy-line")
    if not s["nudge_deputy"] or told.exists() or gate._marker(paths, sid, "deputy").exists():
        return ""
    model = data.get("model")
    lead = gate.tier(model) or gate.tier(continuation.newest_model(data.get("transcript_path")))
    limit = s["nudge_deputy_after_fable" if lead == "fable" else "nudge_deputy_after_opus"]
    if not lead or limit == 0 or count <= limit:
        return ""
    u = continuation.last_usage(data.get("transcript_path"))
    if (u["context"] if u else 0) < s["nudge_deputy_min_context"]:
        return ""
    if not gate.deputy_works(paths) or checkpoint_open(paths, sid, data):
        return ""
    if lead not in gate.FRONTIER and not gate.claim_switch(paths, sid) or not gate._claim(told):
        return ""
    return (DEPUTY_LINE if lead in gate.FRONTIER else SWITCH_LINE).format(n=count)


BLOCKED_LINE = ("Synapse: {to} is waiting for {n} {agents} it started and reads your message only when {they} "
                "returned. Do not count it as received.")
WORKERS_LINE = (" If it changes work running now, send it to the worker doing that work as well "
                "(one that has finished would start again): {workers}.")
BLOCKED_NAMED = 4   # workers listed by name


def _clip(value, limit: int) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _workers(folder: Path, calls: list) -> list:
    """"<id> (<type>: <description>)" of the agents behind the open calls, in call order."""
    found = {}
    for f in folder.glob("agent-*.meta.json"):
        aid = f.name[len("agent-"):-len(".meta.json")]
        try:
            meta = json.loads(f.read_text("utf-8"))
            call = meta.get("toolUseId")
            if call not in calls or not re.fullmatch(r"[A-Za-z0-9_-]+", aid):
                continue
        except Exception:
            continue
        kind = _clip(meta.get("agentType"), 40) or "agent"
        what = _clip(meta.get("description"), 60)
        found[call] = f"{aid} ({kind}: {what})" if what else f"{aid} ({kind})"
    return [found[c] for c in calls if c in found]


def blocked_line(data: dict) -> str:
    """After the main session's SendMessage: a line when the recipient waits for its own workers (see 10)."""
    response = data.get("tool_response")
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            response = None
    response = response if isinstance(response, dict) else {}
    if "resumedAgentId" in response:
        return ""   # it was not running
    pin, ti = response.get("pin"), data.get("tool_input")
    to = pin.get("id") if isinstance(pin, dict) else None
    if not isinstance(to, str):
        to = ti.get("to") if isinstance(ti, dict) else None
    path = agent_transcript({"transcript_path": data.get("transcript_path"), "agent_id": to})
    if path is None or not os.path.isfile(path):
        return ""
    import continuation
    calls = continuation.open_agent_calls(path)
    if not calls:
        return ""
    n = len(calls)
    line = BLOCKED_LINE.format(to=to, n=n, agents="agent" if n == 1 else "agents",
                               they="it has" if n == 1 else "they have")
    named = _workers(Path(path).parent, calls)
    if named:
        listed = named[:BLOCKED_NAMED]
        more = f" and {n - len(listed)} more" if n > len(listed) else ""
        line += WORKERS_LINE.format(workers=", ".join(listed) + more)
    return line


def count_call(paths, sid: str) -> int:
    path = paths.nudge_state(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, b".")
        # With O_APPEND the write lands at the end, so the offset is this call's own count.
        return os.lseek(fd, 0, os.SEEK_CUR)
    finally:
        os.close(fd)


def dispatch_line(paths, sid: str, data: dict) -> str:
    tool = data.get("tool_name")
    if tool in DISPATCH:
        reset(paths, sid)
    elif tool in HANDS_ON:
        if exempt(tool, data.get("tool_input")):
            return ""
        n = paths.settings()["nudge_calls"]
        if n == 0:
            return ""
        count = count_call(paths, sid)
        if count in (n, 2 * n, 4 * n):
            try:
                import gate
                if gate.applies(paths, sid, data):
                    return ""   # above [gate] min_context the PreToolUse gate denies instead
            except Exception:
                pass
            return (f"Synapse: {count} hands-on calls in a row in the main session. "
                    "Brief the rest of this step to a role instead of continuing here: "
                    "synapse:implementer for changes or a fix loop (goal, files, failing "
                    "command, done condition, attempt limit), synapse:scout or "
                    "synapse:researcher for searches. Read its report.")
    return ""


NAME_LINE = ("Synapse: name agents and sessions `<workstream>: <objective>` in plain words (agents in `description`, "
             "sessions in `title`). Nothing to redo.")
REPEAT_LINE = ("Synapse: an earlier agent or session here has the same name. Number a repeat, for example "
               "`tool-load (2): deny rules`.")
NAMES_KEPT = 200   # per session; past it a new name is not remembered


_CJK = ("CJK ", "HIRAGANA ", "KATAKANA ", "HANGUL ")


def well_named(name: str) -> bool:
    """`<workstream>: <objective>`, judged loosely; letters of any language count."""
    parts = re.split(": |\uff1a ?", " ".join(unicodedata.normalize("NFC", name).split()), maxsplit=1)
    if len(parts) < 2 or not parts[1]:
        return False
    for word in parts[0].split():
        letters = sum(unicodedata.category(c)[0] in "LM" for c in word)
        if letters >= 3 or letters == 2 and not any(c.isdigit() for c in word) \
                or any(unicodedata.category(c) == "Lo" and unicodedata.name(c, "").startswith(_CJK) for c in word):
            return True
    return False


def name_line(paths, sid: str, data: dict) -> str:
    """After a successful start of an agent or a session by the main session (see 11)."""
    try:
        tool, ti = data.get("tool_name"), data.get("tool_input")
        if data.get("hook_event_name") != "PostToolUse" or not isinstance(ti, dict):
            return ""
        if tool in DISPATCH:
            name = ti.get("description")
        elif tool == START_SESSION and ti.get("initiation") in (None, "user_asked"):   # else only proposed
            name = ti.get("title")
        else:
            return ""
        if not isinstance(name, str) or not name.strip() or not paths.settings()["nudge_names"]:
            return ""
        import gate
        key = "".join(unicodedata.normalize("NFC", name).split()).casefold()
        kept = gate._marker(paths, sid, "named-" + hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:16])
        repeat = kept.exists()
        if not repeat:
            stem = paths.context_state(sid).stem
            if sum(1 for _ in kept.parent.glob(f"{stem}.named-*")) < NAMES_KEPT:
                repeat = not gate._claim(kept)   # parallel hooks: the second of two sees the first
        if not well_named(name) and gate._claim(gate._marker(paths, sid, "name-hint")):
            return NAME_LINE
        if repeat and gate._claim(gate._marker(paths, sid, "repeat-hint")):
            return REPEAT_LINE
    except BaseException:   # settings() exits on a bad config
        pass
    return ""


def digest_line(paths) -> str:
    try:
        return DIGEST if paths.settings()["nudge_digest"] else ""
    except BaseException:
        return ""


def effort_start(paths, sid: str, data: dict) -> str:
    """SessionStart: claim a /clear handoff, bind an unbound session to the only open
    effort (effort.auto_bind, never over an existing binding), then the index. A checkout
    with no planning folder gets only the other checkouts' efforts. Never raises."""
    try:
        cwd = data.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            return ""
        root = paths.work_root(Path(cwd))
        if root is None:
            git = paths.find_upwards(Path(cwd), ".git")
            if not git or not any(paths.efforts_dir(s).is_dir() for s in paths.sibling_roots(git.parent)):
                return ""
            import effort
            return effort.fresh_index_text(cwd)
        if not paths.efforts_dir(root).is_dir():
            return ""
        import effort   # only a project with efforts pays for the import
        if data.get("source") == "clear" and paths.bound_effort(root, sid) is None:
            slug = effort.handoff_claim(root, sid)
            if slug:
                effort.bind(sid, root, slug)
        if paths.bound_effort(root, sid) is None:
            effort.auto_bind(root, sid)
        return effort.index_text(root, sid)
    except Exception:
        return ""


def stale_line(paths, sid: str, data: dict, seen: dict | None = None) -> str:
    try:
        if not paths.effort_state(sid).exists():
            return ""
        import effort
        effort.touch(sid)
        cwd = data.get("cwd")
        return effort.stale_notice(sid, cwd, seen) if isinstance(cwd, str) and cwd else ""
    except Exception:
        return ""


TITLE_WIDTH = 24   # of the effort's name in a title
TITLE_TRIES = 3   # prompts without a title before it is given up


def title_prefix(slug: str) -> str:
    words = slug.replace("-", " ").split()
    name = words[0][:TITLE_WIDTH]
    for word in words[1:]:
        if len(name) + 1 + len(word) > TITLE_WIDTH:
            break
        name += " " + word
    return name + ": "


def _words(name: str) -> str:
    """A name as it is compared: case, hyphens, spacing and a trailing (n) do not count."""
    return re.sub(r" ?\(\d+\)$", "", " ".join(name.replace("-", " ").casefold().split()))


def _names(title: str, slugs, whole: bool = False) -> bool:
    """True when the text before the title's first `: ` (`whole`: all of a title without one) is
    the name of one of these efforts."""
    head, sep, _ = title.partition(": ")
    return bool(sep or whole) and _words(head) in {_words(x) for s in slugs for x in (s, title_prefix(s)[:-2])}


def transcript_title(path) -> str:
    """The newest generated name in the transcript's tail, or "": the command line passes
    session_title only for a name someone set. The reader stops at its TAIL_CAP."""
    if not isinstance(path, str):
        return ""
    import continuation
    try:
        for line in continuation._tail_lines(path):
            if b'"ai-title"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue   # being written
            if isinstance(e, dict) and e.get("type") == "ai-title":
                name = e["aiTitle"] if isinstance(e.get("aiTitle"), str) else ""
                return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", name).split())[:200]
    except (OSError, ValueError):
        pass
    return ""


def _effort_names(paths, root) -> set:
    """Every effort of this root, by folder name alone. A closed one's folder is an archive id:
    its date, -v<n> and a repeat's -<n> are taken off."""
    found = set()
    for folder, closed in ((paths.efforts_dir(root), False), (paths.closed_dir(root), True)):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if closed:
                name = re.sub(r"^\d{4}-\d\d-\d\d(-\d{4})?-|-v\d+$", "", name)
                found.add(re.sub(r"-\d+$", "", name))
            found.add(name)
    return {n for n in found if paths.valid_slug(n)}


def new_title(paths, root, slug: str, title: str, mark: dict) -> str:
    """The title for this effort, or "" to leave it as it is; `mark` is brought up to date. Its
    `prefix` is the name the title carries: `<name>: ` in front, or the whole title."""
    old = mark.get("prefix")
    old = old if isinstance(old, str) else ""
    mark["slug"] = slug
    front = old.endswith(": ")
    if old and not (title.startswith(old) if front else title == old):
        return ""   # renamed by the user or the app: left alone from here on
    rest = title[len(old):] if front else title
    if not old and not _names(rest, [slug]):   # no mark (a fork, /clear): another effort's name,
        for prefix in map(title_prefix, _effort_names(paths, root) if ": " in rest else ()):
            if rest.startswith(prefix):        # exactly as written here, makes way
                rest = rest[len(prefix):]
                break
    if _names(rest, [slug], whole=True):
        head, sep, _ = rest.partition(": ")
        mark["prefix"], new = head + sep, rest
    else:
        mark["prefix"] = title_prefix(slug)
        new = mark["prefix"] + rest
    return "" if new == title else new


def effort_title(paths, sid: str, data: dict, state: dict) -> str:
    """The session's new title, or "" (see 12). `state` is the binding stale_line read."""
    try:
        slug = state.get("slug")
        if not slug or state.get("titled") == slug:   # done: read nothing more
            return ""
        if not paths.settings()["nudge_title"]:
            return ""
        root = paths.work_root(Path(data["cwd"]))
        if not root or paths.bound_effort(root, sid) != slug:
            return ""
        import effort
        import gate
        marker = gate._marker(paths, sid, "title")
        try:
            mark = json.loads(marker.read_text("utf-8"))
        except FileNotFoundError:
            mark = {}
        if not isinstance(mark, dict):
            return ""
        before, new, done = dict(mark), "", True
        tries = mark.pop("tries", None)
        counted = mark.pop("tries_for", None)
        title = data.get("session_title")
        if not isinstance(title, str) or not title.strip():
            title = transcript_title(data.get("transcript_path"))
        if not title.strip():
            tries = tries + 1 if counted == slug and isinstance(tries, int) else 1
            done = tries >= TITLE_TRIES
            if not done:
                mark.update(tries=tries, tries_for=slug)
        elif mark.get("slug") != slug:   # else done for this effort before
            new = new_title(paths, root, slug, title, mark)
        # the marks first: a title that is not marked would be prefixed again
        if done or mark != before:   # done: rewritten unchanged too, so that prune sees it used
            effort._write_text(marker, json.dumps(mark))
        if done:
            try:
                f = paths.effort_state(sid)
                # A resume between this compare and the write is lost: accepted, closing it would cost
                # every prompt a read.
                if effort._json(f) == state:
                    effort._write_text(f, json.dumps({**state, "titled": slug}))
            except OSError:
                pass   # the marker is written: the title stands, and the next prompt only marks
        return new
    except BaseException:   # settings() exits on a bad config
        return ""


def bind_from_edit(paths, data: dict) -> None:
    try:
        inp = data.get("tool_input")
        inp = inp if isinstance(inp, dict) else {}
        p = inp.get("file_path") or inp.get("notebook_path")
        # cheap test first: false positives are fine, a miss is not
        if not isinstance(p, str) or paths.efforts_dir(".").name not in p:
            return
        import effort
        effort.hook_bind(data)
    except Exception:
        pass


def emit(event: str, *lines: str, title: str = "") -> str:
    out = {}
    text = "\n".join(x for x in lines if x)
    if text:
        out["additionalContext"] = text
    if title:
        out["sessionTitle"] = title
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, **out}}) if out else ""


def handle(data: dict) -> str:
    sid = data.get("session_id")
    event = data.get("hook_event_name")
    if not isinstance(sid, str) or not sid or not any(c.isalnum() for c in sid):
        return ""
    import paths
    import continuation
    if event in ("PostToolUse", "PostToolUseFailure"):
        if data.get("tool_name") == "SendMessage" and not data.get("agent_id"):
            try:   # no hands-on call and no dispatch: this line or nothing
                return emit(event, blocked_line(data))
            except Exception:
                return ""
        if event == "PostToolUse":
            bind_from_edit(paths, data)
        if data.get("agent_id"):
            try:
                return emit(event, helper_line(paths, sid, data), cap_line(paths, sid, data))
            except Exception:
                return ""
        first = dispatch_line(paths, sid, data)
        try:
            second = continuation.context_nudge(paths, sid, data)
        except Exception:
            second = ""
        if second:
            checkpoint_asked(paths, sid)
        try:
            third = deputy_line(paths, sid, data)
        except Exception:
            third = ""
        return emit(event, first, second, third, name_line(paths, sid, data))
    elif event == "UserPromptSubmit":
        import prompts
        checkpoint_moot(paths, sid)
        if prompts.is_machine(data.get("prompt")):
            return emit(event, stale_line(paths, sid, data))
        reset(paths, sid, keep_named=True)   # the user was already told what runs
        idle = continuation.resume_time_line(paths, data, sid)
        if idle:
            checkpoint_asked(paths, sid)
        bound = {}
        stale = stale_line(paths, sid, data, bound)
        return emit(event, digest_line(paths), idle, stale, title=effort_title(paths, sid, data, bound))
    elif event == "SessionStart":
        prune(paths, sid)
        checkpoint_moot(paths, sid)
        first = effort_start(paths, sid, data)
        try:
            second = continuation.resume_pointer(paths, data)
        except Exception:
            second = ""
        return emit(event, first, second)
    return ""


def main(argv: list[str]) -> int:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if "--hook" not in argv:
            print(__doc__.strip())
            return 0
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        data = read_input()
        cwd = data.get("cwd")
        if isinstance(cwd, str) and os.path.isdir(cwd):
            os.chdir(cwd)   # a project's .synapse.toml applies
        out = handle(data)
        if out:
            print(out)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
