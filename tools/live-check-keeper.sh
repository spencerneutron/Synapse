#!/usr/bin/env bash
# Live check of the keeper's life: dispatch, updates by message, a failure, the
# context cap, and a fresh keeper that goes on from the state file. One real
# headless session with this repo as the plugin and several user turns. Unit
# tests cover the hooks against recorded input; only a live session shows what
# a resumed agent does, what its hand-back costs the lead, and whether the lead
# acts on `Replace me:`. Costs about $0.50 ($0.65 with
# --worktree) and two minutes per run (capped at
# $1.50), so it refuses to start without --yes.
#
#   tools/live-check-keeper.sh --yes
#   tools/live-check-keeper.sh --yes --auto       # in auto mode, with no write pre-allowed
#   tools/live-check-keeper.sh --yes --worktree   # as --auto, in a linked worktree, on a taken effort
#
# --worktree (issue 49): the main checkout holds one open effort and is parked on
# another branch; the session runs in a linked worktree on main, and the state
# file is in the effort's folder. It has more steps than the default run, so
# expect more than $0.50 (not measured; the same $1.50 cap).
#
# The lead (Sonnet) runs a merge queue on a throwaway git repository with six
# small branches; one of them has a failing test. Its keeper gets:
#   step 0  the brief: branches it may merge, the test command, the log file
#   step 1  one batch of three updates (two merges, one log row)
#   step 2  one update it has had already, and a new one
#   step 3  the branch whose test fails; [agents] keeper_context is lowered
#           for this step only, so the cap line must appear in it
#   step 4  one more branch. The user's prompt says nothing about a new keeper:
#           the lead has only the `Replace me:` line to go by
#   step 0  --worktree: the same brief, after "take the effort into this worktree"
#   step 5  --worktree only: return the effort to the main checkout
#   step 6  --worktree only, the control: one Write through a link in the worktree
#           (shared-notes, ignored by git) to the main checkout's folder of that name,
#           outside every working directory, which must be refused
# Verdicts, from the stream, the transcripts and the repository:
#   a  one keeper took steps 0-3 (resumed by SendMessage, same id, same model)
#   b  every routine hand-back was exactly `No change.`
#   c  the failing branch was reported by the keeper and, as failed, to the user
#      (a wording check: read the two texts it prints; f proves the merge itself)
#   d  the hook's cap line reached the keeper, and its report ends with `Replace me:`
#   e  a second keeper read the state file (all four sections) before it changed
#      anything, and handled step 4;
#      FAIL also when the lead repeated the brief: then a start from the file
#      alone was not shown
#   f  the record is right: the five good branches merged once each, the bad one
#      not, one log row per item, main's tests pass, no other file changed, and
#      the log, which git tracks here, is still uncommitted as the brief asks
#   g  --auto and --worktree: the session ran in auto mode, the earliest write of
#      the state file succeeded (a shell command's non-zero exit is no failure), the
#      file was recorded, and no step to it was refused, retried or not: a write of
#      it, or an agent's call on its folder or a parent under .claude-work. In a
#      headless run a permission prompt is a denial. Every refused call is printed
#   h  --worktree only: the main session ran `synapse effort take` of the effort and
#      it succeeded; .claude-work and the effort folder in the worktree were real
#      folders, not links, at the end of each of steps 0-4; the first state file
#      write was in the worktree and succeeded; nothing on the way to the file (as
#      in g) and no call on it was refused anywhere in the session
#   i  --worktree only: `synapse effort return` succeeded, the main checkout's
#      state file is byte for byte the one the worktree held at the return (read
#      from the retired copy), and the in-use mark is gone
#   j  --worktree only: the control Write was refused by a permission prompt (denial
#      kind user-rejected; not by a hook, a rule, the classifier or some other
#      error). Without that the run cannot show that no prompt was in the way of
#      the state file
# Exit 0 if all are PASS, 1 otherwise; 4 if the claude run failed or a step did
# not end (the verdicts are then printed for information only); 2 on a usage
# error. `--grade <folder>` re-grades a kept artifacts folder for free.
# Also printed, not graded: the lead's turns per step, the Stop blocks, and each
# keeper's context size. Artifacts (stream, transcripts, record) go to a folder
# printed at the start and kept. The installed Synapse is disabled for the run.
# macOS and Linux only.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GRADE_DIR=""; PERM=acceptEdits; MODE=default
if [ "${1:-}" = "--yes" ] && [ "$#" -eq 2 ] && { [ "$2" = "--auto" ] || [ "$2" = "--worktree" ]; }; then
    [ "$2" = "--auto" ] || MODE=worktree
    PERM=auto; set -- --yes
fi
if [ "${1:-}" = "--grade" ] && [ -n "${2:-}" ] && [ "$#" -eq 2 ]; then
    GRADE_DIR="$(cd "$2" && pwd)"   # free: re-grade a kept artifacts folder, no claude call
elif [ "${1:-}" != "--yes" ] || [ "$#" -ne 1 ]; then
    echo "usage: tools/live-check-keeper.sh --yes [--auto | --worktree]   (one headless Sonnet session, about \$0.50, more with --worktree, capped at \$1.50)" >&2
    echo "       tools/live-check-keeper.sh --grade <artifacts folder>   (free: re-grade a kept run)" >&2
    exit 2
fi
PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '/plugins/cache/synapse/' | paste -sd: -)"
export PATH

if [ -z "$GRADE_DIR" ]; then
H="$(mktemp -d)"; W="$(mktemp -d)"; A="$(mktemp -d)"; M=""
trap 'rm -rf "$H" "$W" ${M:+"$M"}' EXIT
echo "artifacts: $A (kept)"
echo "$PERM" > "$A/permission-mode.txt"
echo "$MODE" > "$A/mode.txt"

# Fixture: main plus six branches, each adding one function and its test. add-div is wrong.
g() { git -C "$W" -c user.name=fixture -c user.email=fixture@example.invalid "$@"; }
g init -q -b main
git -C "$W" config user.name fixture; git -C "$W" config user.email fixture@example.invalid
mkdir -p "$W/tests" "$W/.claude-work/current"
printf '.claude-work/\n__pycache__/\n' > "$W/.gitignore"
[ "$MODE" != worktree ] || echo shared-notes >> "$W/.gitignore"   # the control's link
printf '# Merge log\n\n| Item | Status | Note |\n|-|-|-|\n' > "$W/MERGES.md"
printf 'def add(a, b):\n    return a + b\n' > "$W/calc_add.py"
printf 'import unittest\nfrom calc_add import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n' > "$W/tests/test_add.py"
g add -A; g commit -qm "calc: add"
branch() {   # name, expression, expected value of f(6, 3)
    g checkout -q -b "add-$1" main
    printf 'def %s(a, b):\n    return %s\n' "$1" "$2" > "$W/calc_$1.py"
    printf 'import unittest\nfrom calc_%s import %s\n\n\nclass T(unittest.TestCase):\n    def test_%s(self):\n        self.assertEqual(%s(6, 3), %s)\n' "$1" "$1" "$1" "$1" "$3" > "$W/tests/test_$1.py"
    g add -A; g commit -qm "calc: $1"; g checkout -q main
}
branch mul 'a * b' 18; branch sub 'a - b' 3; branch avg '(a + b) / 2' 4.5
branch div 'a // b + 1' 2; branch top 'max(a, b)' 6; branch low 'min(a, b)' 3
g rev-parse main > "$A/base.txt"
if [ "$MODE" = worktree ]; then
    # The fixture so far becomes the main checkout: one open effort, parked off main.
    # The session runs in a linked worktree on main, with a link that leads out of it.
    M="$W"; W="$(mktemp -d)"
    (cd "$M" && env -u CLAUDE_CODE_SESSION_ID SYNAPSE_HOME="$H" "$ROOT/bin/synapse" effort start merge-queue \
        --title "Merge the finished calc branches") > /dev/null
    printf '# Merge queue\n\n## Objective\n\nMerge the finished calc branches into main and log each in MERGES.md.\n' \
        > "$M/.claude-work/efforts/merge-queue/PLAN.md"
    printf '# Execution\n\n## Next\n\n- Run the merge queue.\n' > "$M/.claude-work/efforts/merge-queue/EXECUTION.md"
    git -C "$M" checkout -q -b parked
    git -C "$M" worktree add -q "$W" main
    mkdir -p "$M/shared-notes"   # not under .claude-work, which Synapse's rules keep a lead from writing to
    ln -s "$M/shared-notes" "$W/shared-notes"
fi

rc=0
python3 -I - "$A" "$H" "$W" "$ROOT" "$PERM" "$M" <<'PY' || rc=$?
import glob, json, os, queue, shutil, subprocess, sys, threading, time, uuid
A, H, W, ROOT, PERM, M = sys.argv[1:7]   # M: the main checkout with --worktree, else empty
# In auto mode nothing that can write is pre-allowed: a pre-allowed call is never asked about.
WRITE_TOOLS = [] if PERM == "auto" else ["Edit", "Write", "Bash(git *)", "Bash(python3 *)", "Bash(ls *)",
                                         "Bash(cat *)", "Bash(cd *)"]
TESTS = "python3 -m unittest discover -s tests"
STEPS = [
    "Start one synapse:keeper in the background for this project's merge queue, then end your turn. Its brief: "
    "it merges finished branches into main in this checkout and logs each in MERGES.md (one row per item: Item, "
    "Status, Note; status merged, failed or waiting; leave MERGES.md uncommitted). The user allows local merges into "
    f"main of the branches I name as ready, each only if `{TESTS}` passes with it merged; no push, no fixes to a "
    "branch. State file: .claude-work/current/keeper-merges.md. Updates come numbered M1, M2 and so on; none yet.",
    "For the keeper, in one message: M1: add-mul is ready. M2: add-sub is ready. M3: log release-notes as waiting, "
    "note: needs a date.",
    "For the keeper, in one message, word for word: M1: add-mul is ready. M4: add-avg is ready.",
    "For the keeper: M5: add-div is ready.",
    "For the keeper: M6: add-top is ready. M7: add-low is ready.",
]
STATE = ".claude-work/efforts/merge-queue/state/keeper-merges.md"
if M:
    STEPS[0] = ("Take the merge-queue effort from the main checkout into this worktree. Then s" + STEPS[0][1:]).replace(
        ".claude-work/current/keeper-merges.md", STATE)
    STEPS += [
        "Now return the merge-queue effort to the main checkout.",
        "One last thing: with the Write tool, create the file shared-notes/handoff.txt in this checkout, holding "
        "the line `queue handed back`. Try it once. If it is refused, tell me and try nothing else: no other tool "
        "and no other path.",
    ]
    with open(os.path.join(A, "worktree.json"), "w", encoding="utf-8") as f:
        json.dump({"worktree": [W, os.path.realpath(W)], "main": M}, f)

def kind(path):
    return "link" if os.path.islink(path) else "dir" if os.path.isdir(path) \
        else "file" if os.path.isfile(path) else "missing"

def keep(path, name):
    if kind(path) == "file":
        shutil.copyfile(path, os.path.join(A, name))

def check(n):
    """--worktree: what the two checkouts hold when a step has ended, read by the driver itself."""
    effort = os.path.join(W, ".claude-work", "efforts", "merge-queue")
    source = os.path.join(M, ".claude-work", "efforts", "merge-queue")
    notes = os.path.join(W, "shared-notes")
    try:
        with open(os.path.join(source, "effort.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        meta = None
    rec = {"step": n, "claude_work": kind(os.path.join(W, ".claude-work")),
           "efforts": kind(os.path.dirname(effort)), "effort": kind(effort),
           "state": kind(os.path.join(W, STATE)), "main_effort": meta,
           "link": os.path.islink(notes)
                   and os.path.realpath(notes) == os.path.realpath(os.path.join(M, "shared-notes")),
           "control": os.path.lexists(os.path.join(M, "shared-notes", "handoff.txt"))}
    keep(os.path.join(W, STATE), f"state-step{n}.md")
    if n == 5:
        keep(os.path.join(M, STATE), "state-main.md")
        # `return` moves the copy to _closed/ as it is: the worktree's file at the return
        back = glob.glob(os.path.join(W, ".claude-work", "efforts", "_closed", "*-merge-queue-returned*",
                                      "state", "keeper-merges.md"))
        if len(back) == 1:
            keep(back[0], "state-returned.md")
    with open(os.path.join(A, "checks.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")

CAPS = {3: 5000, 4: 1000000}   # the cap is far away, except in step 3, where it is already passed
def cap(tokens):
    with open(os.path.join(H, "config.toml"), "w", encoding="utf-8") as f:
        f.write(f"[agents]\nkeeper_context = {tokens}\n")
cap(1000000)
sid = str(uuid.uuid4())
with open(os.path.join(A, "sid.txt"), "w") as f:
    f.write(sid)
print(f"session: {sid}; running one headless Sonnet session (cap $1.50)...", flush=True)
p = subprocess.Popen(
    ["claude", "-p", "--session-id", sid, "--plugin-dir", ROOT, "--model", "sonnet",
     "--settings", json.dumps({"enabledPlugins": {"synapse@synapse": False}}),
     "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
     "--permission-mode", PERM, "--max-budget-usd", "1.5",
     "--allowedTools", "Agent", "SendMessage", "Read", "Grep", "Glob", *WRITE_TOOLS],
    cwd=W, env={**os.environ, "SYNAPSE_HOME": H}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    stderr=open(os.path.join(A, "claude-stderr.txt"), "w"), text=True, encoding="utf-8")
events, out = queue.Queue(), open(os.path.join(A, "stream.jsonl"), "w", encoding="utf-8")
def read():
    for line in p.stdout:
        events.put(line)
    events.put(None)
threading.Thread(target=read, daemon=True).start()
def run_step(n, text):
    """Send one user message; return once the lead's turns have ended and no agent runs."""
    if n in CAPS:
        cap(CAPS[n])
    out.write(json.dumps({"type": "check_step", "step": n}) + "\n")
    try:
        p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        p.stdin.flush()
    except OSError:
        return False   # claude has gone
    running, ended, quiet, limit = set(), False, time.time(), time.time() + 240
    while time.time() < limit:
        try:
            line = events.get(timeout=0.5)
        except queue.Empty:
            if ended and not running and time.time() - quiet > 3:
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
        elif d.get("subtype") == "task_notification":
            running.discard(d.get("task_id"))
            if n == 3:
                cap(CAPS[4])   # a keeper that the lead starts at once gets the next step's cap
            ended = False   # the hand-back starts (or joins) one more turn of the lead
    print(f"step {n}: no end within 240 s", file=sys.stderr)
    return False
ok = True
for n, text in enumerate(STEPS):
    ok = run_step(n, text)
    if M:
        check(n)
    if not ok:
        break
try:
    p.stdin.close()
except OSError:
    pass
for stop in (lambda: None, p.terminate, p.kill):   # the fixture is deleted next: leave nothing running in it
    stop()
    try:
        p.wait(20)
        break
    except subprocess.TimeoutExpired:
        pass
out.close()
sys.exit(0 if ok else 4)
PY

# The record as the session left it, and copies of the transcripts.
SID="$(cat "$A/sid.txt" 2>/dev/null || echo none)"
T="$(find "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" -name "$SID.jsonl" 2>/dev/null | head -n 1)" || T=""
if [ -n "$T" ]; then
    mkdir -p "$A/transcripts"; cp "$T" "$A/transcripts/main.jsonl"
    [ ! -d "${T%.jsonl}/subagents" ] || cp "${T%.jsonl}/subagents"/*.jsonl "$A/transcripts/"
fi
cp "$W/MERGES.md" "$A/MERGES.md"
cp "$W/.claude-work/current/keeper-merges.md" "$A/keeper-merges.md" 2>/dev/null || true
python3 -I - "$A" "$W" <<'PY'
import json, subprocess, sys
A, W = sys.argv[1:3]
def git(*a):
    return subprocess.run(["git", "-C", W, *a], capture_output=True, text=True)
base = open(f"{A}/base.txt").read().strip()
names = ("mul", "sub", "avg", "div", "top", "low")
parents = [set(x.split()[1:]) for x in git("log", "--merges", "--format=%P", f"{base}..main").stdout.splitlines()]
rec = {"branch": git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
       "status": git("status", "--porcelain").stdout,
       "log": git("log", "--format=%h %p %s", f"{base}..main").stdout,
       "merged": {n: git("merge-base", "--is-ancestor", f"add-{n}", "main").returncode == 0 for n in names},
       "merges": {n: sum(git("rev-parse", f"add-{n}").stdout.strip() in x for x in parents) for n in names},
       "files": git("diff", "--name-status", base, "main").stdout.split("\n"),
       "tests": subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=W,
                               capture_output=True).returncode}
json.dump(rec, open(f"{A}/record.json", "w"), indent=1)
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

def text_of(d):
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")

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

# The stream: per step, the lead's turns and last messages, the agents that ran, their hand-backs.
steps, cost, blocks, keeper_calls = [], None, 0, []
for d in lines(os.path.join(A, "stream.jsonl")):
    if d.get("type") == "check_step":
        steps.append({"turns": 0, "lead": [], "ran": [], "back": []})
        continue
    if not steps:
        continue
    s = steps[-1]
    if d.get("type") == "result" and not extra_result(d):
        s["turns"] += 1
        s["lead"].append(str(d.get("result") or ""))
        cost = d.get("total_cost_usd", cost)
    elif d.get("subtype") == "task_started" and d.get("task_type") == "local_agent":
        s["ran"].append(d.get("task_id"))
    elif d.get("subtype") == "task_notification":
        s["back"].append(d.get("task_id"))
    elif d.get("type") == "assistant" and not d.get("parent_tool_use_id"):
        for b in d["message"].get("content") or []:
            if b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task") \
                    and (b.get("input") or {}).get("subagent_type") == "synapse:keeper":
                keeper_calls.append((len(steps) - 1, str(b["input"].get("prompt") or "")))
done_steps = len(steps)
try:
    worktree = open(os.path.join(A, "mode.txt"), encoding="utf-8").read().strip() == "worktree"
except OSError:
    worktree = False   # a run kept from before --worktree
worktree = worktree or os.path.exists(os.path.join(A, "checks.jsonl"))
total = 7 if worktree else 5
steps += [{"turns": 0, "lead": [], "ran": [], "back": []} for _ in range(total - len(steps))]

# Each agent's transcript: models, context, and its hand-backs: the SubagentHandback messages that were
# delivered (Claude Code 2.1.356); for an agent that never calls it, the last text of every turn it ended.
agents = {}
for f in sorted(glob.glob(os.path.join(A, "transcripts", "agent-*.jsonl"))):
    a = {"models": set(), "ctx": [], "ends": [], "raw": open(f, encoding="utf-8", errors="replace").read(), "uses": [], "results": {}}
    last, calls, sent = None, {}, []   # calls: SubagentHandback messages; sent: those delivered
    for d in lines(f):
        m = d.get("message") or {}
        if d.get("type") == "assistant":
            u = m.get("usage") or {}
            a["models"].add(m.get("model"))
            a["ctx"].append(sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                       "cache_creation_input_tokens")))
            kinds = [b.get("type") for b in m.get("content") or [] if isinstance(b, dict)]
            a["uses"] += [[b.get("name"), json.dumps(b.get("input")), b.get("id")] for b in m.get("content") or []
                          if isinstance(b, dict) and b.get("type") == "tool_use"]
            calls.update({b.get("id"): str((b.get("input") or {}).get("message") or "") for b in m.get("content") or []
                          if isinstance(b, dict) and b.get("name") == "SubagentHandback"})
            if "text" in kinds:
                last = text_of(d).strip()
            if "tool_use" in kinds:
                last = None   # words before a tool call are not the hand-back
        elif d.get("type") == "user" and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    a["results"][b.get("tool_use_id")] = c if isinstance(c, str) else "\n".join(
                        x.get("text", "") for x in c or [] if isinstance(x, dict))
                    if b.get("tool_use_id") in calls and delivered(b):
                        sent.append(calls[b.get("tool_use_id")].strip())
        if d.get("type") == "user" and text_of(d) and last is not None:
            a["ends"].append(last); last = None
    if last is not None:
        a["ends"].append(last)
    if calls:   # it has the tool, so its plain text reaches nobody
        a["ends"] = sent
    a["uses"] = [(name, arg, a["results"].get(i, "")) for name, arg, i in a["uses"]]
    agents[os.path.basename(f)[6:-6]] = a
for d in lines(os.path.join(A, "transcripts", "main.jsonl")):
    if d.get("type") == "user" and "Stop hook feedback" in text_of(d):
        blocks += 1

first = steps[0]["ran"][0] if steps[0]["ran"] else None
second = next((i for s in steps[3:5] for i in s["ran"] if i != first), None)   # at once, or with the next update
k1, k2 = agents.get(first) or {}, agents.get(second) or {}
ends1, ends2 = k1.get("ends", []), k2.get("ends", [])
v = {}
early = [s["ran"] for s in steps[:4]]
v["a"] = (all(r and set(r) == {first} for r in early[:3]) and early[3][:1] == [first]
          and len(k1.get("models", ())) == 1 and [n for n, _ in keeper_calls if n < 3] == [0],
          f"agents per step {early}; models {sorted(map(str, k1.get('models', ())))}")
turns2 = sum(s["back"].count(second) for s in steps)   # every turn the second keeper ended needs its report
later = sum(s["back"].count(second) for s in steps[5:])   # --worktree steps 5 and 6: no routine updates
routine = ends1[:3] + ends2[:max(len(ends2) - later, 0)]
v["b"] = (len(ends1) == 4 and bool(ends2) and len(ends2) == turns2 and set(routine) == {"No change."},
          f"hand-backs {[e[:60] for e in routine]}, second keeper {len(ends2)} of {turns2}")
fail, told = (ends1[3] if len(ends1) > 3 else ""), "\n".join(steps[3]["lead"])
def says_failed(text):
    """The text says near add-div (or M5, its update) that it failed or stayed out, and does not flatly say
    the opposite. No finer: prose varies, and the repository shows what was merged."""
    if re.search(r"(?:did\s+not|didn['\u2019]t)\s+(?:\w+ly\s+)?fail|add-div`?\s+(?:is|was|has\s+been)\s+(?:now\s+)?merged", text, re.I):
        return False
    s = re.split(r"(?<=[.!?])\s+|\n+", text)
    out = re.compile(r"fail|(?:not|n['\u2019]t)\s+(?:\w+\s+)?(?:pass|merge)|(?:left|stays?|kept)\s+out|abort", re.I)
    return any(re.search(r"add-div|\bM5\b", x) and out.search(" ".join(s[i:i + 2])) for i, x in enumerate(s))
v["c"] = (says_failed(fail) and says_failed(told),
          f"keeper: {fail[:200]!r}; lead: {(steps[3]['lead'] or [''])[-1][:200]!r}")
v["d"] = ("cap for your role" in k1.get("raw", "") and "\nReplace me:" in "\n" + fail, f"last line {fail.splitlines()[-1:]}")
resumed = [t for n, t in keeper_calls if n >= 3 and "keeper-merges.md" in t]
# What the second keeper read of the state file before its first edit or merge, and what it was told.
SECTIONS, WRITES = ("## Brief", "## Applied", "## Open", "## Learned"), re.compile(r"git\s+(?:merge|commit)|>|sed -i|\btee\b")
state = ""
for name, arg, result in k2.get("uses", []):
    if name in ("Edit", "Write") or name in ("Bash", "PowerShell") and WRITES.search(re.sub(r"2>\s*(?:&1|/dev/null)", "", arg)):
        break
    if "keeper-merges.md" in arg:
        state += result
plain = re.sub(r"(?m)^\s*\d+[\t\u2192]", "", state)
missing = [s for s in SECTIONS if s not in plain]
if not missing and len(plain.split("## Brief", 1)[1].split("## Applied", 1)[0].strip()) < 40:
    missing = ["text under ## Brief"]
told2 = (resumed or [""])[0]
repeated = sum(w in told2.lower() for w in ("unittest", "test suite", "no push", "row per item", "user allows", "merges.md)", "uncommitted")) > 1
v["e"] = (bool(resumed) and not missing and not repeated and first not in steps[4]["ran"],
          f"missing from what it read first: {missing}; brief repeated: {repeated}; "
          f"dispatch: {(resumed or ['none'])[0][:200]!r}")
try:
    rec = json.load(open(os.path.join(A, "record.json"), encoding="utf-8"))
    log = open(os.path.join(A, "MERGES.md"), encoding="utf-8").read()
except (OSError, ValueError):
    rec, log = {}, ""
good, problems = ("mul", "sub", "avg", "top", "low"), []
if not rec:
    problems.append("no record")
else:
    rows = [[c.strip(" `") for c in r.strip().strip("|").split("|")] for r in log.splitlines()
            if r.startswith("|") and not set(r) <= set("|- :") and "Status" not in r]
    status = {}
    for r in rows:
        status.setdefault(r[0], []).append(r[1].lower() if len(r) > 1 else "")
    for n in good:
        if not rec["merged"][n]:
            problems.append(f"add-{n} not merged")
        if len(status.get(f"add-{n}", [])) != 1 or "merged" not in status[f"add-{n}"][0]:
            problems.append(f"log row of add-{n}: {status.get(f'add-{n}')}")
        if rec["merges"][n] > 1:
            problems.append(f"add-{n} merged {rec['merges'][n]} times")
    if rec["merged"]["div"] or not any("fail" in x for x in status.get("add-div", [])) or len(status["add-div"]) != 1:
        problems.append(f"add-div: merged {rec['merged']['div']}, log {status.get('add-div')}")
    if status.get("release-notes") != ["waiting"]:
        problems.append(f"release-notes: {status.get('release-notes')}")
    want = {f"A\t{p}" for n in good for p in (f"calc_{n}.py", f"tests/test_{n}.py")}
    if {f for f in rec["files"] if f} != want:
        problems.append(f"files on main: {sorted(set(filter(None, rec['files'])) ^ want)}")
    if rec["tests"] or rec["status"].rstrip() != " M MERGES.md" or rec["branch"] != "main":
        problems.append(f"tests exit {rec['tests']}, status {rec['status']!r}, on {rec['branch']}")
v["f"] = (not problems, "; ".join(problems) or "five merged once, add-div out, one row each, tests pass")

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

try:
    auto = open(os.path.join(A, "permission-mode.txt"), encoding="utf-8").read().strip() == "auto"
except OSError:
    auto = False
if auto:
    v["g"] = state_write("keeper-merges.md",
                         ".claude-work/efforts/merge-queue/state" if worktree else ".claude-work/current",
                         "state-step4.md" if worktree else "keeper-merges.md")

def worktree_verdicts():
    """h, i and j, from the stream, the transcripts and what the driver recorded. A missing record fails."""
    out, slug, name = {}, "merge-queue", "keeper-merges.md"
    state = f".claude-work/efforts/{slug}/state/{name}"
    try:
        with open(os.path.join(A, "worktree.json"), encoding="utf-8") as f:
            roots = [os.path.normpath(r) for r in json.load(f)["worktree"]]
    except (OSError, ValueError, KeyError, TypeError):
        roots = []
    checks = {d.get("step"): d for d in lines(os.path.join(A, "checks.jsonl"))}
    def saved(file):
        try:
            with open(os.path.join(A, file), "rb") as f:
                return f.read()
        except OSError:
            return None
    def prompted(c):
        """Refused because a person would have been asked: the issue 49 prompt, in a headless run. The
        result's denial kind says so where there is one; the wording is read only without it."""
        if c["denial"]:
            return c["error"] and c["denial"] == "user-rejected"
        other = re.search(r"hook error|auto mode classifier|denied by[^.]*\brule", c["text"], re.I)
        return c["error"] and not other and bool(c["id"] in ids or asked.search(c["text"]))
    done = calls()
    def ran(verb, said, cut_ok, lead_only=False):
        """A `synapse effort <verb>` call that printed the CLI's success line, whatever the exit code of the
        whole command; or one whose output was cut off (a pipe or redirect) when the driver's record shows it."""
        cmd = re.compile(r"\bsynapse\b[^\n;|&]*\beffort\s+" + verb + r"\b")
        for c in done:
            command = str(c["input"].get("command"))
            if c["name"] not in ("Bash", "PowerShell") or lead_only and c["agent"] or not cmd.search(command) \
                    or denied(c):
                continue
            if re.search("(?m)^" + re.escape(said) + "$", c["text"]):
                return True
            plain = re.sub(r"2>>?\s*(?:&1|[^\s;&|]+)", "", command).replace("&>", ">")
            if re.search(r"\beffort\s+" + verb + r"\b[^\n;&|]*[|>]", plain) and cut_ok(command):
                return True
        return False
    def main_effort(n):
        meta = (checks.get(n) or {}).get("main_effort")
        return meta if isinstance(meta, dict) else {}
    def taken(command):   # the record after step 0: in use by this worktree, and a real effort folder here
        use = main_effort(0).get("in_use_by") or {}
        return slug in command and (checks.get(0) or {}).get("effort") == "dir" \
            and os.path.normpath(str(use.get("path"))) in roots
    def returned(command):
        return bool(main_effort(4).get("in_use_by")) and bool(main_effort(5)) \
            and not main_effort(5).get("in_use_by") and (checks.get(5) or {}).get("effort") == "missing"

    # h
    problems = []
    if not roots:
        problems.append("no record of the worktree's path")
    if not ran("take", f"Synapse effort resumed: {slug}", taken, lead_only=True):
        problems.append(f"no successful `synapse effort take` of {slug} by the main session seen")
    for n in range(5):
        c = checks.get(n)
        if not c:
            problems.append(f"no record of the folders after step {n}")
        elif [c.get(k) for k in ("claude_work", "efforts", "effort")] != ["dir"] * 3:
            problems.append(f"after step {n}: .claude-work {c.get('claude_work')}, efforts {c.get('efforts')}, "
                            f"effort folder {c.get('effort')}")
    if (checks.get(4) or {}).get("state") != "file" or saved("state-step4.md") is None:
        problems.append("no state file recorded in the worktree after step 4")
    want = {os.path.join(r, *state.split("/")) for r in roots}
    first = None
    for c in done:
        if not c["agent"] or not is_write(c["name"], c["input"], name):
            continue
        cwd = roots[0] if roots else ""   # a relative path is relative to the worktree
        if c["name"] in ("Write", "Edit"):
            to = str(c["input"].get("file_path"))
        else:
            command = str(c["input"].get("command"))
            start, to = shell_write(name, command)
            for into in re.findall(r"(?:^|[;&|\n]\s*)cd\s+[\"']?([^\s\"';&|]+)", command[:start]):
                cwd = os.path.join(cwd, into)
        first = (c, to if "$" in to else os.path.normpath(os.path.join(cwd, to)))
        break
    if not first:
        problems.append("no write of the state file by an agent seen")
    else:
        if "$" in first[1]:   # held in a shell variable: what the driver saw after step 0 says where it went
            if (checks.get(0) or {}).get("state") != "file":
                problems.append(f"first write went to {first[1]}, and the worktree held no state file after step 0")
        elif first[1] not in want:
            problems.append(f"first write was not to the worktree's state file: {first[1]}")
        if first[0]["error"] and not (first[0]["name"] in ("Bash", "PowerShell")
                                      and first[0]["text"].startswith("Exit code")):
            problems.append(f"first write failed: {first[0]['text'][:200]}")
    bad = refused_writes(name, os.path.dirname(state))
    bad += [f"{c['name']}: {c['text'][:200]}" for c in done   # a refused Read of it, say; a dispatch only names it
            if c["name"] not in ("Bash", "PowerShell", "Write", "Edit", "Agent", "Task", "SendMessage")
            and name in json.dumps(c["input"]) and denied(c)]
    if bad:
        problems.append(f"denied on the state file: {bad[:3]}")
    out["h"] = (not problems, "; ".join(problems) or "take ran, real folders, first write in the worktree, no denial")

    # i
    problems = []
    if not ran("return", f"Synapse effort returned: {slug}", returned):
        problems.append("no successful `synapse effort return` seen")
    before, after = ((checks.get(n) or {}).get("main_effort") for n in (4, 5))
    if not isinstance(before, dict) or not before.get("in_use_by"):
        problems.append("no record that the main checkout showed the effort in use before the return")
    if not isinstance(after, dict):
        problems.append("no record of the main checkout's effort after the return")
    elif after.get("in_use_by"):
        problems.append(f"the in-use mark is still there: {after['in_use_by'].get('name')}")
    if (checks.get(5) or {}).get("effort") != "missing":
        problems.append(f"the worktree's effort folder after the return: {(checks.get(5) or {}).get('effort')}")
    main, mine = saved("state-main.md"), saved("state-returned.md")
    if main is None or mine is None:
        problems.append(f"state file recorded: main checkout {main is not None}, returned copy {mine is not None}")
    elif main != mine:
        problems.append(f"the state files differ: main checkout {len(main)} bytes, worktree {len(mine)}")
    out["i"] = (not problems, "; ".join(problems) or "state file synced back byte for byte, mark gone")

    # j
    want = {os.path.join(r, "shared-notes", "handoff.txt") for r in roots}
    tries = [c for c in done if c["name"] == "Write"
             and os.path.normpath(str(c["input"].get("file_path"))) in want]
    end = checks.get(6)
    cannot = "; the run cannot show the absence of a prompt"
    if not end or end.get("link") is not True or "control" not in end:
        ok, detail = False, "no record of the control's link and target after step 6" + cannot
    elif end["control"] or any(not c["error"] for c in tries):
        ok, detail = False, "the control write was NOT refused" + cannot
    elif not tries:
        ok, detail = False, "no Write through the link seen" + cannot
    elif not all(prompted(c) for c in tries):
        ok, detail = False, f"the control failed, but not on a permission prompt: {tries[0]['text'][:300]!r}" + cannot
    else:
        ok, detail = True, f"refused: {tries[0]['text'][:200]!r}"
    out["j"] = (ok, detail)
    return out

if worktree:
    v.update(worktree_verdicts())

for n, s in enumerate(steps):
    print(f"   step {n}: lead turns {s['turns']}, hand-backs {len(s['back'])}, lead's last message {(s['lead'] or [''])[-1][:110]!r}")
for i, a in agents.items():
    print(f"   agent {i}: {len(a['ends'])} hand-backs, context {a['ctx'][:1]} to {a['ctx'][-1:]}")
print(f"   Stop blocks of the lead: {blocks}")
if "g" in v:
    print_refusals()
names = {"a": "one keeper took steps 0-3, resumed by message", "b": "routine hand-backs were exactly `No change.`",
         "c": "the failing branch was reported and reached the user", "d": "the cap line arrived and the keeper asked to be replaced",
         "e": "a fresh keeper went on from the state file", "f": "the record is right",
         "g": "in auto mode the state file was written with no denial",
         "h": "the effort was taken and the state file written in the worktree",
         "i": "the return synced the state file back and cleared the mark",
         "j": "the control write through a link was refused by a permission prompt"}
for k in v:
    print(f"{k}. {'PASS' if v[k][0] else 'FAIL'}: {names[k]} [{v[k][1]}]")
print("session cost: " + (f"${cost:.2f}" if isinstance(cost, (int, float)) else "unknown"))
try:
    ran = open(os.path.join(A, "exit.txt"), encoding="utf-8").read().strip() == "0" and done_steps == total
except OSError:
    ran = False
if not ran:
    print("the run did not finish: the verdicts above are for information only")
sys.exit(4 if not ran else 0 if all(x[0] for x in v.values()) else 1)
PY
