"""
nudge.py — hook-time reminders for the main session (1-6), the reviewer's helper line (7) and a
long-lived role's context cap (8), in one process.

  synapse nudge --hook   # PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart

1. Dispatch nudge. Counts consecutive hands-on tool calls (Bash, PowerShell,
   Edit, Write, MultiEdit, NotebookEdit) made by the main session, one byte per
   call in a per-session file. At the budget ([nudge] calls in config.toml,
   default 5; 0 turns it off), and again at twice and four times that, it adds
   one line telling the main session to brief the rest to a role. Synapse's own
   CLI calls and edits under .claude-work/ are not counted. A dispatch (Agent,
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
   the hook) it reads the transcript tail and, at 60%
   and 90% of the window (from [nudge] context_window; unset: Claude Code's
   auto-compact point when its settings set a window, else 300000 for 1M-window
   models and 150000 for older ones, by model name, lowered by the smallest
   auto-compaction seen in the session; 0 turns 2 and 3 off),
   adds one line naming /synapse:checkpoint (advisory; gate.py's Stop gate
   blocks to ask for it). At most 3 times per session; re-armed when the
   context drops below 60% (after a compaction).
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

Stdlib only: no Ollama, no database, no venv. It must never block: it always
exits 0, never prints a decision, and on any error prints nothing.
"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

HANDS_ON = {"Bash", "PowerShell", "Edit", "Write", "MultiEdit", "NotebookEdit"}
DISPATCH = {"Agent", "Task"}
STALE_S = 24 * 3600
BINDING_STALE_S = 7 * 24 * 3600
CONTEXT_STALE_S = 7 * 24 * 3600  # the state file is only written on a change
SHELLS = {"Bash", "PowerShell"}
DIGEST = ("Synapse: a step over about five tool calls or three files is a brief for a role, "
          "not work for this session. The Stop hook checks your final message.")
PLANNING_DIRS = ("/.claude-work/", "\\.claude-work\\")


def exempt(tool: str, tool_input) -> bool:
    """Synapse's own CLI calls and planning-file edits do not count."""
    if not isinstance(tool_input, dict):
        return False
    if tool in SHELLS:
        cmd = tool_input.get("command")
        if isinstance(cmd, str):
            cmd = cmd.strip()
            return cmd == "synapse" or cmd.startswith("synapse ")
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
    own_ctx = paths.context_state(sid).stem
    for f in state.glob("context-*"):
        try:
            if f.name.split(".")[0] != own_ctx \
                    and now - f.stat().st_mtime > CONTEXT_STALE_S:
                f.unlink()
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


def digest_line(paths) -> str:
    try:
        return DIGEST if paths.settings()["nudge_digest"] else ""
    except BaseException:
        return ""


def effort_start(paths, sid: str, data: dict) -> str:
    """SessionStart: claim a /clear handoff, bind an unbound session to the only open
    effort (effort.auto_bind, never over an existing binding), then the index. Never raises."""
    try:
        cwd = data.get("cwd")
        root = paths.work_root(Path(cwd)) if isinstance(cwd, str) and cwd else None
        if root is None or not paths.efforts_dir(root).is_dir():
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


def stale_line(paths, sid: str, data: dict) -> str:
    try:
        if not paths.effort_state(sid).exists():
            return ""
        import effort
        effort.touch(sid)
        cwd = data.get("cwd")
        return effort.stale_notice(sid, cwd) if isinstance(cwd, str) and cwd else ""
    except Exception:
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


def emit(event: str, *lines: str) -> str:
    text = "\n".join(x for x in lines if x)
    if not text:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def handle(data: dict) -> str:
    sid = data.get("session_id")
    event = data.get("hook_event_name")
    if not isinstance(sid, str) or not sid or not any(c.isalnum() for c in sid):
        return ""
    import paths
    import continuation
    if event in ("PostToolUse", "PostToolUseFailure"):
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
        return emit(event, first, second)
    elif event == "UserPromptSubmit":
        import prompts
        if prompts.is_machine(data.get("prompt")):
            return emit(event, stale_line(paths, sid, data))
        reset(paths, sid, keep_named=True)   # the user was already told what runs
        return emit(event, digest_line(paths),
                    continuation.resume_time_line(paths, data, sid),
                    stale_line(paths, sid, data))
    elif event == "SessionStart":
        prune(paths, sid)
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
