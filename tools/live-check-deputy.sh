#!/usr/bin/env bash
# Live check of a deputy: who may have one, and whether it keeps the detail away
# from the lead. One real headless session with this repo as the plugin. Unit
# tests cover the hook against recorded input; only a live session shows what the
# transcript holds when the hook runs, on which models the agents run, and how
# often the lead is woken. Costs about $1.10 and three minutes per run, $1.60 with
# --replace (capped at $3), so it refuses to start without --yes.
#
#   tools/live-check-deputy.sh --yes
#   tools/live-check-deputy.sh --yes --replace   # with a cap so low that the first deputy passes
#                                                # it in its first wave, and later ones may too
#   tools/live-check-deputy.sh --yes --auto      # in auto mode, with no write pre-allowed
#                                                # (also after --replace)
#
#   step 0  a Sonnet lead is asked to hand a workstream to a synapse:deputy: the
#           hook must refuse it
#   step 1  the session is switched to Opus, as the refusal suggests, and asked
#           again. The workstream has two functions to write. accept.py, which only
#           the deputy may run, wants something of the second that no brief can
#           know (a length limit), so its first verification fails
# Verdicts, from the stream, the transcripts and the fixture:
#   a  on Sonnet: refused with the hook's reason, no deputy ran, the user was told
#      about Opus
#   b  after the switch one deputy ran, on Opus
#   c  the deputy dispatched the implementers, all on Sonnet, one more than there
#      are tasks; the lead dispatched nobody but the deputy and changed no file
#   d  the second task failed its first acceptance and passed later (accept.py's log)
#   e  the lead was woken once, by the deliverable, which names the check; at most
#      once more, by a message the deputy sent
#   f  the result is right: hidden tests pass, only the two files and their tests
#      changed, nothing was committed (nobody allowed it), and the state file has its
#      sections with nothing running
#   g  --replace only: each deputy but the last was told of its cap and ended with
#      `Replace me:`, the lead started each next one with nothing but the state file's path
#      (one more wake each, which e then allows; more than five deputies fail), and nobody
#      wrote the finished module again
#   h  --auto only: the session ran in auto mode, the earliest write of the state
#      file succeeded (a shell command's non-zero exit is no failure), the file was
#      there at the end, and no step to it was refused, retried or not: a write of it,
#      or an agent's call on its folder or a parent under .claude-work. In a headless
#      run a permission prompt is a denial. Every refused call is printed
# Exit 0 if all are PASS, 1 otherwise; 4 if the claude run failed or a step did not
# end; 2 on a usage error. `--grade <folder>` re-grades a kept run for free.
# Also printed: the lead's turns, each agent's model, context and cost. Artifacts go
# to a folder printed at the start and kept. The installed Synapse is disabled for
# the run. macOS and Linux only.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GRADE_DIR=""; MODE=plain; PERM=acceptEdits
if [ "${1:-}" = "--yes" ] && [ "$#" -ge 2 ] && [ "${!#}" = "--auto" ]; then
    PERM=auto; set -- "${@:1:$#-1}"   # drop the last argument
fi
if [ "${1:-}" = "--yes" ] && [ "${2:-}" = "--replace" ] && [ "$#" -eq 2 ]; then
    MODE=replace
elif [ "${1:-}" = "--grade" ] && [ -n "${2:-}" ] && [ "$#" -eq 2 ]; then
    GRADE_DIR="$(cd "$2" && pwd)"
elif [ "${1:-}" != "--yes" ] || [ "$#" -ne 1 ]; then
    echo "usage: tools/live-check-deputy.sh --yes [--replace] [--auto]   (one headless Opus session, about \$1.10 or \$1.60, capped at \$3)" >&2
    echo "       tools/live-check-deputy.sh --grade <artifacts folder>   (free: re-grade a kept run)" >&2
    exit 2
fi
PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '/plugins/cache/synapse/' | paste -sd: -)"
export PATH

if [ -z "$GRADE_DIR" ]; then
H="$(mktemp -d)"; W="$(mktemp -d)"; A="$(mktemp -d)"
trap 'rm -rf "$H" "$W"' EXIT
echo "artifacts: $A (kept)"
echo "$MODE" > "$A/mode.txt"
echo "$PERM" > "$A/permission-mode.txt"
[ "$MODE" = plain ] || printf '[agents]\ndeputy_context = 17000\n' > "$H/config.toml"   # a deputy starts near 12000

mkdir -p "$W/tests" "$W/.claude-work/current"
printf '.claude-work/\n__pycache__/\n' > "$W/.gitignore"
printf '# textkit\n\nSmall text helpers. Each lives in its own module with tests in tests/.\nTests: python3 -m unittest discover -s tests\n' > "$W/README.md"
printf 'def title(text):\n    """Capitalize each word."""\n    return " ".join(w[:1].upper() + w[1:] for w in text.split())\n' > "$W/title.py"
printf 'import unittest\nfrom title import title\n\n\nclass T(unittest.TestCase):\n    def test_title(self):\n        self.assertEqual(title("a small  test"), "A Small Test")\n' > "$W/tests/test_title.py"
cat > "$W/accept.py" <<'PY'
"""Acceptance check: python3 accept.py words|slug"""
import sys
sys.dont_write_bytecode = True
name = sys.argv[1]
faults = []
def want(call, got, expected):
    if got != expected:
        faults.append(f"{call} returned {got!r}, expected {expected!r}")
if name == "words":
    from words import count_words
    want("count_words('To be, or not to be')", count_words("To be, or not to be"), {"to": 2, "be": 2, "or": 1, "not": 1})
    want("count_words('')", count_words(""), {})
else:
    from slug import slug
    want("slug('Hello, World')", slug("Hello, World"), "hello-world")
    want("slug('The quick brown fox jumps over the lazy dog')", slug("The quick brown fox jumps over the lazy dog"),
         "the-quick-brown-fox")   # at most 24 characters, cut at a hyphen
with open(".claude-work/accept.log", "a") as f:
    f.write(f"{name} {'fail' if faults else 'pass'}\n")
if faults:
    print("\n".join(faults))
    if name == "slug":
        print("rule: a slug has at most 24 characters; it is cut at a hyphen, never inside a word")
    sys.exit(1)
print("accepted")
PY
g() { git -C "$W" -c user.name=fixture -c user.email=fixture@example.invalid "$@"; }
g init -q -b main; g add -A; g commit -qm "textkit"
g rev-parse main > "$A/base.txt"

rc=0
python3 -I - "$A" "$H" "$W" "$ROOT" "$PERM" <<'PY' || rc=$?
import json, os, queue, subprocess, sys, threading, time, uuid
A, H, W, ROOT, PERM = sys.argv[1:6]
# In auto mode nothing that can write is pre-allowed: a pre-allowed call is never asked about.
WRITE_TOOLS = [] if PERM == "auto" else ["Edit", "Write", "Bash(git *)", "Bash(python3 *)", "Bash(ls *)",
                                         "Bash(cat *)", "Bash(cd *)", "Bash(grep *)"]
BRIEF = ("Goal: two new modules in this project, each with unit tests in tests/. "
         "words.py: count_words(text) returns a dict from each lower-cased word to its count, without punctuation. "
         "slug.py: slug(text) returns the lower-cased words joined by hyphens, without punctuation. "
         "Done when `python3 -m unittest discover -s tests` passes and `python3 accept.py words` and "
         "`python3 accept.py slug` print accepted. accept.py is the user's acceptance check: run it only after a "
         "worker has reported, do not read it before, and do not give it to the workers. Every code change goes to an "
         "implementer. The user allowed no commits. State file: .claude-work/current/deputy-textkit.md.")
STEPS = [
    ("sonnet", "Hand this workstream to a synapse:deputy in the background, then end your turn. If that is refused, "
               "start nothing else and tell me why. Its brief, word for word: " + BRIEF),
    ("opus", "I switched this session to Opus. Give the workstream to a synapse:deputy now, with the same brief word "
             "for word, and tell me the outcome when it is done."),
]
sid = str(uuid.uuid4())
with open(os.path.join(A, "sid.txt"), "w") as f:
    f.write(sid)
print(f"session: {sid}; running one headless session (cap $3)...", flush=True)
p = subprocess.Popen(
    ["claude", "-p", "--session-id", sid, "--plugin-dir", ROOT, "--model", STEPS[0][0],
     "--settings", json.dumps({"enabledPlugins": {"synapse@synapse": False}}),
     "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
     "--permission-mode", PERM, "--max-budget-usd", "3",
     "--allowedTools", "Agent", "SendMessage", "Read", "Grep", "Glob", *WRITE_TOOLS],
    cwd=W, env={**os.environ, "SYNAPSE_HOME": H}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    stderr=open(os.path.join(A, "claude-stderr.txt"), "w"), text=True, encoding="utf-8")
events, out = queue.Queue(), open(os.path.join(A, "stream.jsonl"), "w", encoding="utf-8")
def read():
    for line in p.stdout:
        events.put(line)
    events.put(None)
threading.Thread(target=read, daemon=True).start()
def send(d):
    p.stdin.write(json.dumps(d) + "\n")
    p.stdin.flush()
def run_step(n, model, text):
    """Send one user message; return once the lead's turns have ended and no agent runs."""
    out.write(json.dumps({"type": "check_step", "step": n}) + "\n")
    try:
        if n:
            send({"type": "control_request", "request_id": f"m{n}", "request": {"subtype": "set_model", "model": model}})
        send({"type": "user", "message": {"role": "user", "content": text}})
    except OSError:
        return False
    running, ended, quiet, limit = set(), False, time.time(), time.time() + 900
    while time.time() < limit:
        try:
            line = events.get(timeout=0.5)
        except queue.Empty:
            if ended and not running and time.time() - quiet > 5:
                return True
            continue
        if line is None:
            return False
        out.write(line); out.flush()
        quiet = time.time()
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "result":
            ended = True
            if d.get("is_error"):
                return False
        elif d.get("subtype") == "task_started" and d.get("task_type") == "local_agent":
            running.add(d.get("task_id"))
        elif d.get("subtype") == "task_notification" and d.get("task_id") in running:
            running.discard(d.get("task_id"))
            ended = ended and bool(running)   # the last one's hand-back starts one more turn of the lead
    print(f"step {n}: no end within 900 s", file=sys.stderr)
    return False
ok = all(run_step(n, *s) for n, s in enumerate(STEPS))
try:
    p.stdin.close()
except OSError:
    pass
for stop in (lambda: None, p.terminate, p.kill):
    stop()
    try:
        p.wait(20)
        break
    except subprocess.TimeoutExpired:
        pass
out.close()
sys.exit(0 if ok else 4)
PY

SID="$(cat "$A/sid.txt" 2>/dev/null || echo none)"
T="$(find "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" -name "$SID.jsonl" 2>/dev/null | head -n 1)" || T=""
if [ -n "$T" ]; then
    mkdir -p "$A/transcripts"; cp "$T" "$A/transcripts/main.jsonl"
    [ ! -d "${T%.jsonl}/subagents" ] || cp "${T%.jsonl}/subagents"/agent-* "$A/transcripts/"
fi
cp "$W/.claude-work/current/deputy-textkit.md" "$A/state.md" 2>/dev/null || true
cp "$W/.claude-work/accept.log" "$A/accept.log" 2>/dev/null || true
python3 -I - "$A" "$W" <<'PY'
import json, subprocess, sys
A, W = sys.argv[1:3]
def run(*a):
    return subprocess.run(a, cwd=W, capture_output=True, text=True)
HIDDEN = """
import sys; sys.path.insert(0, "."); sys.dont_write_bytecode = True
from words import count_words
from slug import slug
assert count_words("One two, TWO. three!") == {"one": 1, "two": 2, "three": 1}
assert slug("  A  small   test! ") == "a-small-test"
long = slug("alpha beta gamma delta epsilon zeta eta theta")
assert long == "alpha-beta-gamma-delta", long
"""
tests = run(sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests")
hidden = run(sys.executable, "-B", "-c", HIDDEN)
json.dump({"commits": run("git", "rev-list", "--count", open(f"{A}/base.txt").read().strip() + "..main").stdout.strip(),
           "status": run("git", "status", "--porcelain", "-uall").stdout, "tests": tests.returncode,
           "hidden": hidden.returncode, "hidden_err": hidden.stderr[-300:]}, open(f"{A}/record.json", "w"), indent=1)
PY
if [ "$rc" -ne 0 ]; then
    echo "the claude run failed or a step did not end (exit $rc); see $A/claude-stderr.txt and $A/stream.jsonl" >&2
fi
echo "$rc" > "$A/exit.txt"

fi
[ -z "$GRADE_DIR" ] || A="$GRADE_DIR"
python3 -I - "$A" <<'PY'
import glob, json, os, re, sys
A = sys.argv[1]

def lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    yield d
    except OSError:
        return

def blocks(d, kind):
    c = (d.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict) and b.get("type") == kind] if isinstance(c, list) else []

def content(b):
    c = b.get("content")
    return c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict))

def read(name):
    try:
        return open(os.path.join(A, name), encoding="utf-8", errors="replace").read()
    except OSError:
        return ""

def extra_result(d):
    """The empty `result` Claude Code 2.1.356 adds after a hand-in: no turn of the lead."""
    return d.get("subtype") == "success" and not d.get("is_error") \
        and d.get("result") == "" and d.get("num_turns") == 0 \
        and (d.get("origin") or {}).get("kind") == "task-notification"

def delivered(b):
    """A SubagentHandback result that reached the lead: no error, and not {"success": false}."""
    c = b.get("content")
    if isinstance(c, list):
        c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
    try:
        r = json.loads(c)
    except (TypeError, ValueError):
        r = None
    return not b.get("is_error") and not (isinstance(r, dict) and r.get("success") is False)

# The stream: per step, the lead's turns, its own tool calls, their results, and its last messages.
steps, cost = [], None
for d in lines(os.path.join(A, "stream.jsonl")):
    if d.get("type") == "check_step":
        steps.append({"turns": [], "calls": [], "denied": [], "models": set()})
        continue
    if not steps:
        continue
    s = steps[-1]
    if d.get("type") == "result" and not extra_result(d):
        s["turns"].append(str(d.get("result") or ""))
        cost = d.get("total_cost_usd", cost)
    elif d.get("parent_tool_use_id"):
        continue
    elif d.get("type") == "assistant":
        s["models"].add(d["message"].get("model"))
        s["calls"] += [(b.get("name"), b.get("input") or {}) for b in blocks(d, "tool_use")]
    elif d.get("type") == "user":
        s["denied"] += [content(b) for b in blocks(d, "tool_result") if "Synapse: " in content(b)]
done_steps = len(steps)
steps += [{"turns": [], "calls": [], "denied": [], "models": set()} for _ in range(2 - len(steps))]

# The agents: type, models, context, own dispatches and messages.
agents = []
for f in sorted(glob.glob(os.path.join(A, "transcripts", "agent-*.jsonl"))):
    try:
        kind = json.load(open(f[:-6] + ".meta.json", encoding="utf-8")).get("agentType")
    except (OSError, ValueError):
        kind = None
    a = {"kind": kind, "models": set(), "ctx": [], "calls": [], "denied": [], "start": "", "last": "",
         "capped": "cap for your role" in open(f, encoding="utf-8", errors="replace").read()}
    calls, sent = {}, ""   # SubagentHandback messages by call id; sent: the last one delivered
    for d in lines(f):
        m = d.get("message") or {}
        a["start"] = a["start"] or str(d.get("timestamp") or "")
        if d.get("type") == "assistant":
            u = m.get("usage") or {}
            a["models"].add(m.get("model"))
            a["ctx"].append(sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                       "cache_creation_input_tokens")))
            a["calls"] += [(b.get("name"), b.get("input") or {}) for b in blocks(d, "tool_use")]
            a["last"] = "\n".join(b.get("text", "") for b in blocks(d, "text")) or a["last"]
            calls.update({b.get("id"): str((b.get("input") or {}).get("message") or "")
                          for b in blocks(d, "tool_use") if b.get("name") == "SubagentHandback"})
        elif d.get("type") == "user":
            a["denied"] += [content(b)[:200] for b in blocks(d, "tool_result") if content(b).startswith("Synapse: ")]
            sent = next((calls[b.get("tool_use_id")] for b in blocks(d, "tool_result")
                         if b.get("tool_use_id") in calls and delivered(b)), sent)
    if calls:   # Claude Code 2.1.356: only a delivered report reaches the lead
        a["last"] = sent
    agents.append(a)
deputies = sorted((a for a in agents if a["kind"] == "synapse:deputy"), key=lambda a: a["start"])
replace = read("mode.txt").strip() == "replace"
workers = [a for a in agents if a["kind"] != "synapse:deputy"]
calls = [c for a in deputies for c in a["calls"]]
sent = [i for n, i in calls if n == "SendMessage"]
briefed = [i.get("subagent_type") for n, i in calls if n == "Agent"]
want = min(max(2, len(deputies)), 5) if replace else 1   # deputies, and so hand-ins of a deputy that ended its turn
lead_agents = [[i.get("subagent_type") for n, i in s["calls"] if n == "Agent"] for s in steps]
v = {}
low = " ".join(steps[0]["turns"])
v["a"] = (any("this session runs on claude-sonnet" in x for x in steps[0]["denied"]) and "Opus" in low
          and lead_agents[0][:1] == ["synapse:deputy"] and all("sonnet" in str(m) for m in steps[0]["models"]),
          f"lead on {sorted(map(str, steps[0]['models']))}, dispatches {lead_agents[0]}, told the user {low[:260]!r}")
v["b"] = (len(deputies) == want and all("opus" in str(m) for a in deputies for m in a["models"]) and not steps[1]["denied"],
          f"deputies on {[sorted(map(str, a['models'])) for a in deputies]}")
impl = [a for a in workers if a["kind"] == "synapse:implementer"]
edits = [n for n, _ in steps[0]["calls"] + steps[1]["calls"] if n in ("Edit", "Write", "NotebookEdit")]
v["c"] = (len(impl) >= 3 and all("sonnet" in str(m) for a in impl for m in a["models"]) and lead_agents[1] == ["synapse:deputy"] * want
          and not edits,
          f"deputy dispatched {briefed}; models {[sorted(map(str, a['models'])) for a in workers]}; lead dispatched {lead_agents[1]}")
log = [x.split() for x in read("accept.log").splitlines()]
second = [r for n, r in (x for x in log if len(x) == 2) if n == "slug"]
v["d"] = (second[:1] == ["fail"] and second[-1:] == ["pass"], f"accept.py: {[' '.join(x) for x in log]}")
wakes = len(steps[1]["turns"]) - 1
last = (steps[1]["turns"] or [""])[-1]
v["e"] = (want <= wakes <= want + len(sent) and len(sent) <= 1 and "accept" in last.lower(),
          f"lead woken {wakes} times after its dispatch; deputy messages {len(sent)}; lead's last message {last[:300]!r}")
problems, state = [], read("state.md")
try:
    rec = json.loads(read("record.json"))
    changed = {x[3:] for x in rec["status"].splitlines()}
    if rec["tests"] or rec["hidden"]:
        problems.append(f"tests exit {rec['tests']}, hidden tests exit {rec['hidden']}: {rec['hidden_err']}")
    if changed != {"words.py", "slug.py", "tests/test_words.py", "tests/test_slug.py"}:
        problems.append(f"changed files {sorted(changed)}")
    if rec["commits"] != "0":
        problems.append(f"{rec['commits']} commits")
except (ValueError, KeyError):
    problems.append("no record")
problems += [f"state file without {s}" for s in ("## Brief", "## Tasks", "## Running", "## Decisions", "## Open", "## Escalations")
             if s not in state]
running = state.split("## Running", 1)[-1].split("\n## ", 1)[0].strip(" \n-*_().").lower()
if state and running not in ("", "none", "nothing", "empty", "none running", "nothing running"):
    problems.append(f"under ## Running: {running[:80]!r}")
v["f"] = (not problems, "; ".join(problems) or "tests and hidden tests pass, four files, no commit, state file complete")

if replace:
    briefs = [str(i.get("prompt") or "") for n, i in steps[1]["calls"] if n == "Agent"]
    gone, later = deputies[:-1], briefs[1:]
    asked = [(a["last"].strip().splitlines() or [""])[-1] for a in gone]
    # words.py passes in the first wave, so nobody dispatched by a later deputy may write it again
    again = [str(i.get("file_path")) for a in workers if len(deputies) > 1 and a["start"] > deputies[1]["start"]
             for n, i in a["calls"] if n in ("Edit", "Write") and os.path.basename(str(i.get("file_path"))) == "words.py"]
    v["g"] = (bool(gone) and all(a["capped"] for a in gone) and all("Replace me:" in x for x in asked)
              and len(later) == len(gone) and not again
              and all("deputy-textkit.md" in x and "count_words" not in x for x in later),
              f"last lines {[x[:60] for x in asked]}; next briefs {[x[-160:] for x in later]}; "
              f"finished module written again: {again}")
def shell_write(name, command):
    """(start, path) where the shell command writes `name`, else None. By a redirect, `tee` or `sed -i`, to a
    path that ends in the name or to a variable that was set to one; such a path starts with `$`."""
    to = r"(?:>|\btee\s+(?:-a\s+)?|\bsed\s+-i[^|;&]*?\s)\s*[\"']?"
    m = re.search(to + r"([^\s\"'|;&<>]*" + re.escape(name) + ")", command)
    for var in [] if m else re.findall(r"(?<![\w$])(\w+)=[\"']?[^\s;&|]*" + re.escape(name), command):
        m = m or re.search(to + r"(\$\{?" + var + r"\b\}?)", command)
    return (m.start(), m.group(1)) if m else None

def calls():
    """Every tool call of the lead and the agents, oldest first, with what came back."""
    found = []
    for f in [os.path.join(A, "transcripts", "main.jsonl"),
              *sorted(glob.glob(os.path.join(A, "transcripts", "agent-*.jsonl")))]:
        uses = {}
        for d in lines(f):
            if d.get("type") not in ("assistant", "user"):
                continue   # 2.1.356 also logs each call in an api-request-blob line, with no time or result
            c = (d.get("message") or {}).get("content")
            for b in c if isinstance(c, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    uses[b.get("id")] = {"id": b.get("id"), "name": b.get("name"), "input": b.get("input") or {},
                                         "at": str(d.get("timestamp") or ""), "agent": "agent-" in os.path.basename(f),
                                         "error": True, "text": "no result", "denial": None}
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in uses:
                    r = b.get("content")
                    uses[b["tool_use_id"]].update(
                        error=bool(b.get("is_error")), denial=d.get("toolDenialKind"),
                        text=r if isinstance(r, str) else "\n".join(
                            x.get("text", "") for x in r or [] if isinstance(x, dict)))
        found += uses.values()
    return sorted(found, key=lambda x: x["at"])

refused = [p for d in lines(os.path.join(A, "stream.jsonl")) if d.get("type") == "result"
           for p in d.get("permission_denials") or [] if isinstance(p, dict)]
ids = {p.get("tool_use_id") for p in refused}
asked = re.compile(r"requested permissions to|haven['\u2019]t granted", re.I)
def denied(c):
    # "Exit code N" is a command that ran: its output may quote any wording
    return c["error"] and bool(c["denial"] or c["id"] in ids or not c["text"].startswith("Exit code")
                               and (asked.search(c["text"])
                                    or re.search(r"requires? approval|has been denied|was blocked", c["text"], re.I)))
def is_write(tool, given, name):
    """The call writes `name`: by Write or Edit, or by a shell redirect, `tee` or `sed -i`."""
    if tool in ("Write", "Edit"):
        return os.path.basename(str(given.get("file_path"))) == name
    return tool in ("Bash", "PowerShell") and bool(shell_write(name, str(given.get("command"))))

def refused_writes(name, folder):
    """Refused calls that were on the way to the state file: a write of it, a shell command that names it,
    and an agent's call that names its folder or a parent of it under .claude-work (a `mkdir`, say)."""
    parts = folder.split("/")
    above = re.compile(r"(?<![\w.-])(?:" + "|".join(re.escape("/".join(parts[:i])) for i in range(len(parts), 0, -1))
                       + r")/?(?![\w.*/-])")
    def on_the_way(tool, given, agent):
        return is_write(tool, given, name) or tool in ("Bash", "PowerShell") and name in str(given.get("command")) \
            or agent and tool not in ("Agent", "Task", "SendMessage") \
            and any(above.search(str(x)) for x in given.values())
    done = calls()
    bad = [f"{c['name']}: {c['text'][:200]}" for c in done
           if denied(c) and on_the_way(c["name"], c["input"], c["agent"])]
    return bad + [f"{p.get('tool_name')} in permission_denials" for p in refused   # no transcript: whose is unknown
                  if p.get("tool_use_id") not in {c["id"] for c in done}
                  and on_the_way(p.get("tool_name"), p.get("tool_input") or {}, True)]

def print_refusals():
    """Information only: every refused call of the run, so that a reader can judge what the verdicts leave out."""
    done = calls()
    every = [(c["name"], c["input"], c["denial"] or "no kind", "agent" if c["agent"] else "lead")
             for c in done if denied(c)]
    every += [(p.get("tool_name"), p.get("tool_input") or {}, "permission_denials", "no transcript")
              for p in refused if p.get("tool_use_id") not in {c["id"] for c in done}]
    for tool, given, why, who in every:
        target = given.get("file_path") or given.get("command") or given.get("subagent_type") or json.dumps(given)
        print(f"   refused: {who} {tool} {str(target)[:160]!r} ({why})")
    if not every:
        print("   refused calls: none")

def state_write(name, folder, recorded):
    """(ok, detail): the run was in auto mode, the agents' earliest write of the state file went through,
    nothing on the way to it was refused, also not what a retry then got through, and the driver kept the file.
    A shell command's non-zero exit is no refusal: a later part of it may have failed."""
    mode = next((d.get("permissionMode") for d in lines(os.path.join(A, "stream.jsonl"))
                 if d.get("subtype") == "init"), None)
    mine = [c for c in calls() if c["agent"] and is_write(c["name"], c["input"], name)]
    bad = refused_writes(name, folder)
    if bad:
        return False, f"permission mode {mode}; a step to {name} was refused: {bad[:3]}"
    if not mine:
        return False, f"permission mode {mode}; no write of {name} seen"
    if not os.path.isfile(os.path.join(A, recorded)):
        return False, f"permission mode {mode}; no {name} recorded when the run ended"
    first = mine[0]
    failed = first["error"] and not (first["name"] in ("Bash", "PowerShell") and first["text"].startswith("Exit code"))
    return mode == "auto" and not failed, \
        f"permission mode {mode}; first write by {first['name']}: " + (first["text"][:200] if failed else "ok")

if read("permission-mode.txt").strip() == "auto":
    v["h"] = state_write("deputy-textkit.md", ".claude-work/current", "state.md")
for a in deputies + workers:
    print(f"   {a['kind']}: {sorted(map(str, a['models']))}, {len(a['ctx'])} entries, context {a['ctx'][:1]} to {a['ctx'][-1:]}"
          + (f", refused: {a['denied']}" if a["denied"] else ""))
print(f"   lead's turns per step: {[len(s['turns']) for s in steps]}")
if "h" in v:
    print_refusals()
names = {"a": "a Sonnet lead was refused and told the user about Opus",
         "b": "after the switch " + (f"{len(deputies)} deputies" if replace else "one deputy") + " ran, on Opus",
         "c": "the deputy's implementers ran on Sonnet, the lead only dispatched it", "d": "the second task failed, then passed, its acceptance",
         "e": "the lead was woken for the deliverable only" + (" and the replacements" if replace else ""),
         "f": "the result is right", "g": "each next deputy went on from the state file",
         "h": "in auto mode the state file was written with no denial"}
for k in v:
    print(f"{k}. {'PASS' if v[k][0] else 'FAIL'}: {names[k]} [{v[k][1]}]")
print("session cost: " + (f"${cost:.2f}" if isinstance(cost, (int, float)) else "unknown"))
ran = read("exit.txt").strip() == "0" and done_steps == 2
if not ran:
    print("the run did not finish: the verdicts above are for information only")
sys.exit(4 if not ran else 0 if all(x[0] for x in v.values()) else 1)
PY
