#!/usr/bin/env bash
# Live check that a SessionStart hook can put a plugin's scripts/ folder on the
# Bash tool's PATH through $CLAUDE_ENV_FILE, so a bare command works with no
# top-level bin/ in the plugin. Real headless sessions with a throwaway plugin
# (not Synapse) whose folder path contains a space. It refuses to start without
# --yes and prints its worst-case cost (the per-turn caps added up) before the
# first turn. Measured: about $1.00 for the six throwaway turns, about $1.58 for
# the seven --repo turns. Each turn is capped at $0.75, the compaction turn at $1.50.
#
#   tools/live-check-path.sh --yes
#   tools/live-check-path.sh --yes --repo
#
# --repo runs this repo as the plugin (--plugin-dir) instead of a throwaway one:
# main, sub-agent, resume and after-compaction turns (caps as above). Each must show `command -v synapse` naming the same
# file as this repo's scripts/synapse (compared inside bash with -ef, since an
# installed Synapse may also be enabled and an older one has bin/ on PATH) and
# `synapse where` running against an isolated Synapse home. A fifth case, detached,
# builds the child session the way lib/synapse/detach.py does (its own spawn_extract,
# with Popen captured; hooks off, so only the PATH prefix it sets can find synapse) and
# swaps the extraction prompt for the two probe commands. A detached control runs the
# same child with the PATH prefix removed: it must not resolve this repo's copy, so
# the prefix is what finds it. --only CASE runs one case (resume also runs main;
# compact runs its two turns; detached runs the child and its control). Before the
# first paid turn, --repo drops this repo's scripts/ from PATH and exits if `synapse`
# still resolves to it (a session started with --plugin-dir . would make every case
# pass for free). Exit 0 only if all that ran pass.
#
# Run on Windows (Git Bash, Windows 11, CLI 2.1.341, 2026-12-10): --repo only, all
# six rows pass, $1.76. That run showed what was reasoned before: Git Bash
# `command -v` prints a POSIX path (so the -ef comparison is done in bash),
# `synapse where` prints a Windows path for the home (compared by its last two
# components, slashes and case folded), and the detached child's PATH prefix
# survives Windows path rules. Not run on Windows: throwaway mode.
# On Git Bash one folder can have two names (the temp folder is both /tmp/... and
# /c/.../Temp/...). The PATH filter below compares text, so start --repo from the
# name PATH holds; from the other name the check before the first paid turn stops
# the run with exit 2 (it fails safe, nothing is spent).
#
# The throwaway plugin runs a byte copy of this repo's hooks/session_start.sh
# (core call, through a small logging wrapper), so the real hook is what is tested.
#
# Cases (each graded from hard evidence: the probe's own log, the hook's log and
# the tool results in the --output-format stream-json output, never the prose):
#   1 control   the PATH line left out: the probe must fail "command not found"
#   2 main      fresh session, the Bash tool runs the probe by bare name
#   3 subagent  a sub-agent runs the probe (parent_tool_use_id set on the call)
#   4 resume    case 2's session resumed; the probe runs again
#   5 compact   forced auto-compaction (small CLAUDE_CODE_AUTO_COMPACT_WINDOW,
#               big files read, as live-check-compact.sh does); the probe runs
#               after it; SessionStart must fire with source compact
#   6 info      claude --version, the env file path and contents per session,
#               whether one env file is reused across 2, 4 and 5, the cost
# Exit 0 only if 2-5 pass and the control fails as it should. 1: a case failed
# or was not run; 2: usage; 4: a claude turn could not run at all.
# The run's own files go inside one temp run folder, printed and kept. In
# throwaway mode the installed Synapse is disabled for the runs; with --repo it
# may stay enabled (see above). (Claude Code itself still writes its
# transcripts and session env files under its own config folder.) Written for
# bash 3.2 and Git Bash; run on macOS and (--repo only) on Windows Git Bash. Python (for stream grading) is found through lib/py.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE=throwaway
ONLY=""
if [ "${1:-}" = "--yes" ] && [ "${2:-}" = "--repo" ] && [ "$#" -eq 2 ]; then
    MODE=repo
elif [ "${1:-}" = "--yes" ] && [ "${2:-}" = "--repo" ] && [ "${3:-}" = "--only" ] && [ "$#" -eq 4 ] \
        && case "$4" in main|subagent|resume|compact|detached) true ;; *) false ;; esac; then
    MODE=repo; ONLY="$4"
elif [ "${1:-}" != "--yes" ] || [ "$#" -ne 1 ]; then
    echo "usage: tools/live-check-path.sh --yes [--repo [--only main|subagent|resume|compact|detached]]" >&2
    echo "  --yes:                six turns (five at \$0.75, the compaction turn at \$1.50), worst case \$5.25" >&2
    echo "  --yes --repo:         seven turns (six at \$0.75, the compaction turn at \$1.50), worst case \$6.00" >&2
    echo "  --yes --repo --only:  main 1 turn; subagent 1; resume 2 (main first); compact 2 (one is the compaction turn); detached 2 (child and control)" >&2
    exit 2
fi
CAP_TURN=0.75; CAP_COMPACT=1.50
# Drop installed copies, and this repo's scripts/ (a session started with --plugin-dir .
# already has it on PATH, which would make every case pass without the hook).
PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '/plugins/cache/synapse/' | grep -vxF -e "$ROOT/scripts" -e "$ROOT/scripts/" | paste -sd: -)"
export PATH
if [ "$MODE" = repo ] && [ -n "$(command -v synapse 2>/dev/null)" ] && [ "$(command -v synapse)" -ef "$ROOT/scripts/synapse" ]; then
    echo "error: synapse still resolves to this repo's scripts/synapse before any turn ($(command -v synapse)); every case would pass without the hook. Run this from a shell that does not have it on PATH." >&2
    exit 2
fi

RUN="$(mktemp -d)"
H="$RUN/home"; W="$RUN/work"; P="$RUN/live path check/plugin"
mkdir -p "$H" "$W" "$P/.claude-plugin" "$P/hooks" "$P/scripts"
echo "run folder: $RUN (kept)"

# Python through the launcher (no bare python3); never touch a real home.
export SYNAPSE_PY_CACHE=0
py() { SYNAPSE_HOME="$H" bash "$ROOT/lib/py.sh" "$@"; }

if [ "$MODE" = repo ]; then
    cat > "$RUN/newid.py" <<'PY'
import uuid
print(uuid.uuid4())
PY
    cat > "$RUN/filler.py" <<'PY'
import sys
n = sys.argv[1]
for i in range(1, 701):
    print(f"filler{n} line {i:04d}: lorem ipsum dolor sit amet")
PY
    for n in 1 2 3 4; do py "$RUN/filler.py" "$n" > "$W/filler$n.txt"; done
    cat > "$RUN/grade-repo.py" <<'PY'
import json, os, sys
RUN, ROOT, HOME_DIR, ONLY = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
WANT = ROOT + "/scripts/synapse"

def text_of(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    return ""

def analyse(turn, marker="CMDV="):
    calls, results, agents, bounds, cost = [], {}, set(), [], None
    try:
        lines = open(os.path.join(RUN, turn, "stream.jsonl"), encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        lines = []
    for i, ln in enumerate(lines):
        if not ln.startswith("{"):
            continue
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
            bounds.append(i)
        if e.get("type") == "result" and isinstance(e.get("total_cost_usd"), (int, float)):
            cost = e["total_cost_usd"]
        c = (e.get("message") or {}).get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if e.get("type") == "assistant" and b.get("type") == "tool_use":
                if b.get("name") in ("Agent", "Task"):
                    agents.add(b.get("id"))
                if b.get("name") == "Bash" and marker in str((b.get("input") or {}).get("command", "")):
                    calls.append({"id": b["id"], "parent": e.get("parent_tool_use_id"), "pos": i,
                                  "cmd": str((b.get("input") or {}).get("command", ""))})
            if e.get("type") == "user" and b.get("type") == "tool_result":
                results[b.get("tool_use_id")] = text_of(b.get("content"))
    for c in calls:
        c["result"] = results.get(c["id"], "")
    return calls, agents, bounds, cost

def grade(turn, want_sub, after_compact=False):
    calls, agents, bounds, cost = analyse(turn)
    why, good = [], None
    if after_compact and not bounds:
        return "NOT RUN", "no compact_boundary event: compaction was not forced; raise the filler or lower COMPACT_WINDOW", cost
    for c in calls:
        if bool(c["parent"]) != want_sub or (want_sub and c["parent"] not in agents):
            continue
        if after_compact and c["pos"] < bounds[0]:
            why.append("probe call came before the compact_boundary")
            continue
        r = c["result"]
        got = [l[5:].strip() for l in r.splitlines() if l.startswith("CMDV=")]
        same = "SAME=yes" in r.splitlines()
        where_ok = any(home_in(l) for l in r.splitlines())
        if same and where_ok and "not found" not in r:
            good = (got[0] if got else "?", c["parent"])
            break
        why.append("CMDV=%r same_file=%s where_ok=%s" % (got[0] if got else None, same, where_ok))
    if good:
        return "PASS", "command -v synapse = %s, same file as scripts/synapse (parent_tool_use_id=%s); synapse where printed home %s" % (good[0], good[1], HOME_DIR), cost
    if not calls:
        why.append("no Bash probe call in the stream")
    elif not any(bool(c["parent"]) == want_sub for c in calls):
        why.append("no probe call made %s" % ("by a sub-agent" if want_sub else "by the main loop"))
    return "FAIL", "; ".join(why) + " (want %s)" % WANT, cost

def norm(x):
    return x.replace("\\", "/").lower()

def home_in(line):
    """`home <path>` row of synapse where. The bash path (/tmp/x/home) and a Windows
    Python's (C:\\...\\x\\home) differ in form: compare the last two components."""
    if line.split()[:1] != ["home"]:
        return False
    key = "/".join(norm(HOME_DIR).rstrip("/").split("/")[-2:])
    return key in norm(line)

def grade_detached(turn="detached", control=False):
    """Hooks-off child: `command -v synapse` and `synapse where` as two main-loop Bash calls.
    The path itself is written out and compared with -ef by the calling shell."""
    calls, agents, bounds, cost = analyse(turn, "synapse")
    got, where_ok, why = None, False, []
    by_cmd = {}
    for c in calls:
        by_cmd[c["cmd"].strip()] = c
    cv = by_cmd.get("command -v synapse")
    wh = by_cmd.get("synapse where")
    if not cv:
        why.append("no exact `command -v synapse` call (denied or not run)")
    else:
        got = cv["result"].strip().splitlines()[0].strip() if cv["result"].strip() else ""
        if not got or "not found" in cv["result"] or got.startswith("Exit code"):
            why.append("command -v result: %r" % cv["result"][:120])
            got = None
    if not wh:
        why.append("no exact `synapse where` call (denied or not run)")
    else:
        where_ok = any(home_in(l) for l in wh["result"].splitlines())
        if not where_ok:
            why.append("synapse where result: %r" % wh["result"][:160])
    if got:
        open(os.path.join(RUN, turn, "found-path"), "w").write(got)
    if control:
        if not cv:
            return "FAIL", "control child made no `command -v synapse` call (denied or not run)", cost
        return "PASS", "prefix removed: command -v synapse = %s; synapse where ran=%s (-ef compared next)" % (got or "nothing", bool(where_ok)), cost
    if got and where_ok:
        return "PASS", "hooks-off child: command -v synapse = %s; synapse where printed home %s (-ef compared next)" % (got, HOME_DIR), cost
    return "FAIL", "; ".join(why), cost

rows = []
if ONLY in ("all", "main", "resume"): rows.append(("main", grade("main", False)))
if ONLY in ("all", "subagent"): rows.append(("subagent", grade("subagent", True)))
if ONLY in ("all", "resume"): rows.append(("resume", grade("resume", False)))
if ONLY in ("all", "compact"): rows.append(("compact", grade("compact2", False, True)))
if ONLY in ("all", "detached"):
    rows.append(("detached", grade_detached()))
    rows.append(("control", grade_detached("detached-control", True)))
print()
print("%-10s %-8s %s" % ("case", "result", "evidence"))
total = 0.0
for turn in ("main", "subagent", "resume", "compact1", "compact2", "detached", "detached-control"):
    total += analyse(turn)[3] or 0
for name, (st, ev, cost) in rows:
    print("%-10s %-8s %s" % (name, st, ev))
print("total cost: $%.4f" % total)
sys.exit(0 if all(r[1][0] == "PASS" for r in rows) else 1)
PY
    VERSION="$(claude --version 2>&1 | head -n 1)"
    echo "claude: $VERSION"
    BAD=0
    WINDOW="${COMPACT_WINDOW:-32000}"
    sid() { py "$RUN/newid.py" | tr -d '\r'; }
    # The path is compared inside bash (-ef): under Git Bash `command -v` prints /c/...,
    # which a Windows Python would never match. The installed Synapse is not disabled; it
    # may be enabled alongside, which is the case this comparison covers.
    CMD="echo \"CMDV=\$(command -v synapse)\"; if [ \"\$(command -v synapse)\" -ef \"$ROOT/scripts/synapse\" ]; then echo SAME=yes; else echo SAME=no; fi; synapse where; echo \"RC=\$?\""
    ASK="Run exactly this one command with the Bash tool, with no changes, and reply with its raw output: $CMD"
    # repo_turn NAME CAP PROMPT [claude args...]; WINDOW_ENV forces compaction.
    repo_turn() {
        local name="$1" cap="$2" prompt="$3" rc=0; shift 3
        mkdir -p "$RUN/$name"
        echo "-- turn $name"
        (cd "$W" && env SYNAPSE_HOME="$H" ${WINDOW_ENV:+CLAUDE_CODE_AUTO_COMPACT_WINDOW="$WINDOW_ENV"} \
            claude -p "$prompt" --plugin-dir "$ROOT" --model sonnet \
            --allowedTools "Bash,Read,Agent" --max-budget-usd "$cap" \
            --output-format stream-json --verbose --include-hook-events "$@") \
            > "$RUN/$name/stream.jsonl" 2> "$RUN/$name/stderr.txt" || rc=$?
        if [ "$rc" -ne 0 ]; then echo "   claude exited $rc (see $RUN/$name/stderr.txt)" >&2; BAD=4; fi
    }
    want() { [ -z "$ONLY" ] || [ "$ONLY" = "$1" ] || { [ "$ONLY" = resume ] && [ "$1" = main ]; }; }
    # Worst case: the per-turn caps of the turns that will run, added up.
    NT=0; NC=0
    for c in main subagent resume compact detached; do
        want "$c" || continue
        case "$c" in
            compact) NT=$((NT + 1)); NC=1 ;;
            detached) NT=$((NT + 2)) ;;
            *) NT=$((NT + 1)) ;;
        esac
    done
    echo "worst-case cost: $NT turns at \$$CAP_TURN plus $NC compaction turn at \$$CAP_COMPACT = \$$(awk -v n="$NT" -v c="$CAP_TURN" -v k="$NC" -v kc="$CAP_COMPACT" 'BEGIN { printf "%.2f", n * c + k * kc }')"
    # detached: the child built by detach.spawn_extract (Popen captured, not started), its
    # prompt and --output-format swapped, and `Bash(command -v synapse)` added to its
    # --allowedTools (ALLOWED_TOOLS has only `synapse where *`, so `command -v` would be denied).
    cat > "$RUN/detached.py" <<'PY'
import os, subprocess, sys
from pathlib import Path
from unittest import mock
ROOT, RUN, W, MODE = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
sys.path.insert(0, os.path.join(ROOT, "lib", "synapse"))
import detach
cap = {}
class Fake:
    def __init__(self, argv, **kw):
        cap["argv"], cap["kw"] = list(argv), kw
with mock.patch.object(detach.subprocess, "Popen", Fake):
    started = detach.spawn_extract(Path(W), "probe", "2000-01-01-0000")
if not started or "argv" not in cap:
    sys.exit("detach.spawn_extract did not start a child (claude missing, or SYNAPSE_DETACHED set)")
argv, kw = cap["argv"], cap["kw"]
argv[2] = ("Non-interactive run. Run these two commands one at a time, each alone, with the Bash tool, "
           "exactly as written: first `command -v synapse`, then `synapse where`. Reply with their raw output.")
argv[argv.index("--output-format") + 1] = "stream-json"
argv += ["--verbose", "--max-budget-usd", os.environ["CAP_TURN"]]
i = argv.index("--allowedTools") + 1
argv[i] += " Bash(command -v synapse)"
if MODE == "detached-control":
    # The same child with the prefix detach.py put first removed: only other routes remain.
    prefix = str((Path(detach.__file__).resolve().parent.parent.parent) / "scripts")
    parts = kw["env"]["PATH"].split(os.pathsep)
    if parts[0] != prefix:
        sys.exit("detach.py's PATH prefix is no longer first (%r); fix the control" % parts[0])
    kw["env"]["PATH"] = os.pathsep.join(parts[1:])
d = os.path.join(RUN, MODE)
os.makedirs(d, exist_ok=True)
open(os.path.join(d, "argv.txt"), "w").write("\n".join(a if len(a) < 200 else a[:200] + "..." for a in argv) + "\nPATH starts: " + kw["env"]["PATH"].split(os.pathsep)[0] + "\nSYNAPSE_DETACHED=" + kw["env"].get("SYNAPSE_DETACHED", "") + "\n")
with open(os.path.join(d, "stream.jsonl"), "w") as out, open(os.path.join(d, "stderr.txt"), "w") as err:
    rc = subprocess.run(argv, env=kw["env"], cwd=kw["cwd"], stdin=subprocess.DEVNULL, stdout=out, stderr=err).returncode
sys.exit(rc)
PY
    if want main; then
    SID_MAIN="$(sid)"
    repo_turn main "$CAP_TURN" "$ASK" --session-id "$SID_MAIN"
    fi
    if want subagent; then
    repo_turn subagent "$CAP_TURN" "Use the Agent tool to dispatch one general-purpose sub-agent. Its whole task: run exactly this one command with the Bash tool, with no changes, and report its raw output. The command is between the markers <<< and >>>, which are not part of it: <<<$CMD>>> You must not run the command yourself; only the sub-agent may. Then reply with what it reported." --session-id "$(sid)"
    fi
    if want resume; then repo_turn resume "$CAP_TURN" "$ASK" --resume "$SID_MAIN"; fi
    if want compact; then
    SID_C="$(sid)"
    repo_turn compact1 "$CAP_TURN" "Reply with the single word: noted. Do not use any tool." --session-id "$SID_C"
    WINDOW_ENV="$WINDOW" repo_turn compact2 "$CAP_COMPACT" "Read each of these files in full, one at a time, with the Read tool: filler1.txt, filler2.txt, filler3.txt, filler4.txt. Only after all four reads are done, run exactly this one command with the Bash tool, with no changes, and reply with its raw output: $CMD" --resume "$SID_C"
    fi
    if want detached; then
        for dmode in detached detached-control; do
            echo "-- turn $dmode"
            # SYNAPSE_PLUGIN_DIR makes detach.command() add --plugin-dir; no SYNAPSE_DETACHED outside.
            (unset SYNAPSE_DETACHED; CAP_TURN="$CAP_TURN" SYNAPSE_PLUGIN_DIR="$ROOT" \
                py "$RUN/detached.py" "$ROOT" "$RUN" "$W" "$dmode") \
                || { echo "   $dmode child failed (see $RUN/$dmode/stderr.txt)" >&2; BAD=4; }
        done
    fi
    rc=0
    py "$RUN/grade-repo.py" "$RUN" "$ROOT" "$H" "${ONLY:-all}" | tee "$RUN/report.txt" || rc=$?
    # detached: the path is compared here, inside bash (-ef), as the other cases do in-session.
    if want detached; then
        dp=""; [ -f "$RUN/detached/found-path" ] && dp="$(tr -d '\r\n' < "$RUN/detached/found-path")"
        if [ -n "$dp" ] && [ "$dp" -ef "$ROOT/scripts/synapse" ]; then
            echo "detached   -ef       $dp is the same file as scripts/synapse"
        else
            echo "detached   FAIL      '$dp' is not the same file as $ROOT/scripts/synapse"; rc=1
        fi
        cp=""; [ -f "$RUN/detached-control/found-path" ] && cp="$(tr -d '\r\n' < "$RUN/detached-control/found-path")"
        if [ -n "$cp" ] && [ "$cp" -ef "$ROOT/scripts/synapse" ]; then
            echo "control    FAIL      without the prefix the child still resolved $cp: the prefix is not what finds this repo's copy"; rc=1
        else
            echo "control    -ef       without the prefix the child resolves ${cp:-nothing}: not this repo's scripts/synapse"
        fi
    fi
    echo "run folder kept: $RUN"
    if [ "$rc" -eq 0 ] && [ "$BAD" -ne 0 ]; then rc="$BAD"; fi
    exit "$rc"
fi

cat > "$RUN/mknonce.py" <<'PY'
import uuid
print(uuid.uuid4().hex[:8])
PY
NONCE="$(py "$RUN/mknonce.py" | tr -d '\r')"
cat > "$RUN/newid.py" <<'PY'
import uuid
print(uuid.uuid4())
PY
PROBE="pathprobe-$NONCE"
MARK="PATHPROBE-OK-$NONCE"
PROBELOG="$RUN/probe.log"; : > "$PROBELOG"

# --- the throwaway plugin ---------------------------------------------------
cat > "$P/.claude-plugin/plugin.json" <<'JSON'
{"name": "pathcheck", "version": "0.0.1", "description": "throwaway PATH check"}
JSON
cat > "$P/hooks/hooks.json" <<'JSON'
{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "bash \"${CLAUDE_PLUGIN_ROOT}/hooks/start.sh\""}]}]}}
JSON
# The real hook, byte for byte, and a minimal core.json for it to print.
cp "$ROOT/hooks/session_start.sh" "$P/hooks/session_start.sh"
mkdir -p "$P/hooks/context"
printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"path check"}}' > "$P/hooks/context/core.json"
cat > "$P/hooks/start.sh" <<'SH'
#!/usr/bin/env bash
# Wrapper: runs the copied hook's core call (it appends the PATH line), then logs
# one line per run. PATHCHECK_NOLINE makes the hook see no CLAUDE_ENV_FILE (control).
IN="$(cat)"
LOG="${PATHCHECK_HOOKLOG:-}"
[ -n "$LOG" ] || exit 0
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
src="$(printf '%s' "$IN" | sed -n 's/.*"source" *: *"\([a-z]*\)".*/\1/p' | head -n 1)"
sid="$(printf '%s' "$IN" | sed -n 's/.*"session_id" *: *"\([^"]*\)".*/\1/p' | head -n 1)"
set_flag=0; lines=0; ef="${CLAUDE_ENV_FILE:-}"
[ -n "$ef" ] && set_flag=1
if [ -n "${PATHCHECK_NOLINE:-}" ]; then
    (unset CLAUDE_ENV_FILE; bash "$HERE/session_start.sh" core)
else
    bash "$HERE/session_start.sh" core
fi
if [ -n "$ef" ]; then
    lines="$(wc -l < "$ef" 2>/dev/null | tr -d ' ')"
    { printf '### after hook (source=%s)\n' "$src"; cat "$ef"; } >> "$(dirname "$LOG")/envfile.at-hook"
fi
printf 'source=%s\tenv_set=%s\tsid=%s\tlines=%s\tenv_file=%s\n' "$src" "$set_flag" "$sid" "$lines" "$ef" >> "$LOG"
exit 0
SH
{
    echo '#!/usr/bin/env bash'
    echo "echo '$MARK'"
    printf '%s\n' "printf '%s\\n' \"\${1:-none}\" >> '$PROBELOG'"
} > "$P/scripts/$PROBE"
chmod +x "$P/scripts/$PROBE" "$P/hooks/start.sh" "$P/hooks/session_start.sh"

# --- fixture: filler files for the compaction case ---------------------------
cat > "$RUN/filler.py" <<'PY'
import sys
n = sys.argv[1]
for i in range(1, 701):
    print(f"filler{n} line {i:04d}: lorem ipsum dolor sit amet")
PY
for n in 1 2 3 4; do py "$RUN/filler.py" "$n" > "$W/filler$n.txt"; done

SETTINGS='{"enabledPlugins":{"synapse@synapse":false}}'
VERSION="$(claude --version 2>&1 | head -n 1)"
echo "claude: $VERSION"
WINDOW="${COMPACT_WINDOW:-32000}"
CAP="$CAP_TURN"

BAD=0
echo "worst-case cost: 5 turns at \$$CAP_TURN plus 1 compaction turn at \$$CAP_COMPACT = \$$(awk -v c="$CAP_TURN" -v k="$CAP_COMPACT" 'BEGIN { printf "%.2f", 5 * c + k }')"
# turn NAME PROMPT [claude args...]: one headless turn in $W; NAME is its folder.
# Extra environment goes in via the caller (NOLINE=1, WINDOW_ENV=...).
turn() {
    local name="$1" prompt="$2"; shift 2
    local dir="$RUN/$name" rc=0
    mkdir -p "$dir"
    echo "-- turn $name"
    (cd "$W" && env SYNAPSE_HOME="$H" PATHCHECK_HOOKLOG="$dir/hook.log" \
        ${NOLINE:+PATHCHECK_NOLINE=1} ${WINDOW_ENV:+CLAUDE_CODE_AUTO_COMPACT_WINDOW="$WINDOW_ENV"} \
        claude -p "$prompt" --plugin-dir "$P" --settings "$SETTINGS" --model sonnet \
        --allowedTools "Bash,Read,Agent" --max-budget-usd "${TURN_CAP:-$CAP}" \
        --output-format stream-json --verbose --include-hook-events "$@") \
        > "$dir/stream.jsonl" 2> "$dir/stderr.txt" || rc=$?
    echo "$rc" > "$dir/rc"
    if [ "$rc" -ne 0 ]; then echo "   claude exited $rc (see $dir/stderr.txt)" >&2; BAD=4; fi
    # Env file as it stands after the turn (it may be gone once the session ends).
    local ef
    ef="$(sed -n '1s/.*env_file=//p' "$dir/hook.log" 2>/dev/null || true)"
    if [ -n "$ef" ] && [ -f "$ef" ]; then cat "$ef" > "$dir/envfile.after"; else : > "$dir/envfile.missing"; fi
}
sid() { py "$RUN/newid.py" | tr -d '\r'; }
ASK="Run exactly this command with the Bash tool, by this bare name, with no path and no changes, then reply with its output: $PROBE"

# 1 control: PATH line left out.
NOLINE=1 turn control "$ASK control" --session-id "$(sid)"
# 2 main (also the session case 4 resumes).
SID_MAIN="$(sid)"
turn main "$ASK main" --session-id "$SID_MAIN"
# 3 subagent, fresh session.
turn subagent "Use the Agent tool to dispatch one general-purpose sub-agent. Its whole task: run exactly the command between the markers <<< and >>> with the Bash tool, by this bare name, with no path, no changes and nothing added: <<<$PROBE subagent>>> and report the output. You must not run the command yourself; only the sub-agent may. Then reply with what it reported." --session-id "$(sid)"
# 4 resume of case 2's session.
turn resume "$ASK resume" --resume "$SID_MAIN"
# 5 compact: plant, then force auto-compaction with big reads, then probe.
SID_C="$(sid)"
turn compact1 "Reply with the single word: noted. Do not use any tool." --session-id "$SID_C"
TURN_CAP="$CAP_COMPACT" WINDOW_ENV="$WINDOW" turn compact2 "Read each of these files in full, one at a time, with the Read tool: filler1.txt, filler2.txt, filler3.txt, filler4.txt. Only after all four reads are done, run exactly this command with the Bash tool, by this bare name, with no path and no changes, and reply with its output: $PROBE compact" --resume "$SID_C"

# --- grade --------------------------------------------------------------------
cat > "$RUN/grade.py" <<'PY'
import json, os, sys
RUN, NONCE, VERSION = sys.argv[1], sys.argv[2], sys.argv[3]
PROBE, MARK = "pathprobe-" + NONCE, "PATHPROBE-OK-" + NONCE

def rd(p):
    try:
        return open(p, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""

def events(turn):
    out = []
    for ln in rd(os.path.join(RUN, turn, "stream.jsonl")).splitlines():
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    return out

def hooks(turn):
    rows = []
    for ln in rd(os.path.join(RUN, turn, "hook.log")).splitlines():
        rows.append(dict(kv.split("=", 1) for kv in ln.split("\t") if "=" in kv))
    return rows

def text_of(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    return ""

def analyse(turn):
    """Probe calls: [{id, cmd, parent, result, pos}], agent tool ids, compact boundary positions, cost."""
    ev = events(turn)
    calls, results, agents, bounds, cost = [], {}, set(), [], None
    for i, e in enumerate(ev):
        t = e.get("type")
        if t == "system" and e.get("subtype") == "compact_boundary":
            bounds.append(i)
        if t == "result" and isinstance(e.get("total_cost_usd"), (int, float)):
            cost = e["total_cost_usd"]
        c = (e.get("message") or {}).get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if t == "assistant" and b.get("type") == "tool_use":
                if b.get("name") in ("Agent", "Task"):
                    agents.add(b.get("id"))
                if b.get("name") == "Bash" and PROBE in str((b.get("input") or {}).get("command", "")):
                    calls.append({"id": b["id"], "cmd": b["input"]["command"], "parent": e.get("parent_tool_use_id"), "pos": i})
            if t == "user" and b.get("type") == "tool_result":
                results[b.get("tool_use_id")] = text_of(b.get("content"))
    for c in calls:
        c["result"] = results.get(c["id"], "")
    return {"calls": calls, "agents": agents, "bounds": bounds, "cost": cost, "n": len(ev)}

probe_log = [l.strip() for l in rd(os.path.join(RUN, "probe.log")).splitlines()]
rows, ok = [], {}

def short(s, n=140):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n] + "..."

def row(case, status, ev, f):
    rows.append((case, status, ev, f))
    ok[case] = status == "PASS"

def ran(turn):
    return os.path.exists(os.path.join(RUN, turn, "stream.jsonl")) and os.path.getsize(os.path.join(RUN, turn, "stream.jsonl")) > 0

def envpath_line(turn):
    return "PATH" in rd(os.path.join(RUN, turn, "envfile.at-hook"))

def probe_ok(turn, case, want_parent):
    a = analyse(turn)
    # Only the exact bare-name call counts: a by-path call proves nothing about PATH.
    mine = [c for c in a["calls"] if c["cmd"].strip() == PROBE + " " + case]
    good = [c for c in mine if MARK in c["result"] and "not found" not in c["result"]]
    if want_parent == "main":
        good = [c for c in good if not c["parent"]]
    elif want_parent == "sub":
        good = [c for c in good if c["parent"] and c["parent"] in a["agents"]]
    return a, mine, good

def base_checks(turn, case, want_parent):
    h = hooks(turn)
    a, mine, good = probe_ok(turn, case, want_parent)
    fails = []
    if not h:
        fails.append("hook.log empty (SessionStart hook did not run)")
    elif h[0].get("env_set") != "1":
        fails.append("CLAUDE_ENV_FILE not set in the hook")
    if not good:
        fails.append("no Bash probe call with the marker; calls=%d results=%s" % (len(mine), [short(c["result"], 60) for c in mine]))
    if case not in probe_log:
        fails.append("probe.log has no '%s' line (probe did not run)" % case)
    return h, a, mine, good, fails

# 1 control
if not ran("control"):
    row("1 control", "NOT RUN", "turn produced no stream", "control/stream.jsonl")
else:
    h = hooks("control"); a, mine, good = probe_ok("control", "control", "main")
    nf = [c for c in mine if "not found" in c["result"] and MARK not in c["result"]]
    bad = []
    if not nf: bad.append("no 'not found' result for the probe (calls=%d)" % len(mine))
    if "control" in probe_log: bad.append("probe.log has a control line: PATH leaked")
    if not h or h[0].get("env_set") != "1": bad.append("hook did not see CLAUDE_ENV_FILE (control not meaningful)")
    if envpath_line("control"): bad.append("env file got a PATH line in the control")
    row("1 control", "FAIL" if bad else "PASS",
        "; ".join(bad) if bad else "probe failed as it should: %s" % short(nf[0]["result"]), "control/stream.jsonl, control/hook.log")

# 2 main
if not ran("main"):
    row("2 main", "NOT RUN", "turn produced no stream", "main/stream.jsonl")
else:
    h, a, mine, good, fails = base_checks("main", "main", "main")
    if not envpath_line("main"): fails.append("env file has no PATH line")
    if h and h[0].get("source") != "startup": fails.append("hook source %r, want startup" % h[0].get("source"))
    row("2 main", "FAIL" if fails else "PASS",
        "; ".join(fails) if fails else "bare-name probe printed marker (parent_tool_use_id=%s); hook source=startup env_set=1" % good[0]["parent"], "main/stream.jsonl, main/hook.log, probe.log")

# 3 subagent
if not ran("subagent"):
    row("3 subagent", "NOT RUN", "turn produced no stream", "subagent/stream.jsonl")
else:
    h, a, mine, good, fails = base_checks("subagent", "subagent", "sub")
    top = [c for c in a["calls"] if not c["parent"]]
    if top: fails.append("the main loop ran the probe itself (%d call(s) with no parent_tool_use_id)" % len(top))
    row("3 subagent", "FAIL" if fails else "PASS",
        "; ".join(fails) if fails else "probe call parent_tool_use_id=%s is an Agent tool_use id; marker printed" % good[0]["parent"], "subagent/stream.jsonl, probe.log")

# 4 resume
mainh = hooks("main")
if not ran("resume"):
    row("4 resume", "NOT RUN", "turn produced no stream", "resume/stream.jsonl")
else:
    h, a, mine, good, fails = base_checks("resume", "resume", "main")
    if h and h[0].get("source") != "resume": fails.append("hook source %r, want resume" % h[0].get("source"))
    row("4 resume", "FAIL" if fails else "PASS",
        "; ".join(fails) if fails else "hook source=%s; same session id=%s; env file same as main=%s; probe printed marker" % (
            h[0].get("source"), bool(mainh and h[0].get("sid") == mainh[0].get("sid")), bool(mainh and h[0].get("env_file") == mainh[0].get("env_file"))),
        "resume/hook.log, resume/envfile.at-hook, probe.log")

# 5 compact
if not ran("compact2"):
    row("5 compact", "NOT RUN", "turn produced no stream", "compact2/stream.jsonl")
else:
    h, a, mine, good, fails = base_checks("compact2", "compact", "main")
    srcs = [r.get("source") for r in h]
    if "compact" not in srcs: fails.append("SessionStart did not fire with source compact (sources: %s)" % srcs)
    c1 = analyse("compact1")
    if not a["bounds"]:
        row("5 compact", "NOT RUN", "no compact_boundary event in the stream: compaction was not forced (sources %s); raise the filler or lower COMPACT_WINDOW" % srcs, "compact2/stream.jsonl")
    else:
        late = [c for c in good if c["pos"] > a["bounds"][0]]
        if good and not late: fails.append("probe call came before the compact_boundary")
        row("5 compact", "FAIL" if fails else "PASS",
            "; ".join(fails) if fails else "compact_boundary x%d; hook sources %s; probe after compaction printed marker" % (len(a["bounds"]), srcs),
            "compact2/stream.jsonl, compact2/hook.log, probe.log")

print()
print("%-12s %-8s %s" % ("case", "result", "evidence [file in run folder]"))
for case, status, ev, f in rows:
    print("%-12s %-8s %s [%s]" % (case, status, short(ev, 400), f))
print()
print("6 info")
print("  claude --version: %s" % VERSION)
paths = {}
total = 0.0
for turn in ("control", "main", "subagent", "resume", "compact1", "compact2"):
    h = hooks(turn)
    a = analyse(turn) if ran(turn) else {"cost": None}
    if a["cost"]: total += a["cost"]
    print("  %-9s hook runs: %s; cost: %s" % (turn, ["%s(env_set=%s,lines=%s)" % (r.get("source"), r.get("env_set"), r.get("lines")) for r in h],
          "unreported" if a["cost"] is None else "$%.4f" % a["cost"]))
    for r in h:
        print("            env_file: %s" % r.get("env_file"))
        paths.setdefault(r.get("env_file"), []).append(turn)
    fin = rd(os.path.join(RUN, turn, "envfile.after"))
    print("            env file after the turn: %s" % ("(missing/removed)" if os.path.exists(os.path.join(RUN, turn, "envfile.missing")) else repr(fin)))
    print("            env file at hook time:   %s" % repr(rd(os.path.join(RUN, turn, "envfile.at-hook"))))
def same(a, b):
    return bool(hooks(a) and hooks(b) and hooks(a)[0].get("env_file") == hooks(b)[0].get("env_file"))
print("  one env file per session, reused across its turns: main=resume %s; compact1=compact2 %s; main=compact1 (different sessions, expected different) %s" % (
    same("main", "resume"), same("compact1", "compact2"), same("main", "compact1")))
print("  env file per turn: %s" % {t: (hooks(t)[0].get("env_file") if hooks(t) else None) for t in ("main", "resume", "compact1", "compact2")})
print("  total cost: $%.4f" % total)
sys.exit(0 if all(ok.get(k) for k in ("2 main", "3 subagent", "4 resume", "5 compact")) and ok.get("1 control") else 1)
PY
rc=0
py "$RUN/grade.py" "$RUN" "$NONCE" "$VERSION" | tee "$RUN/report.txt" || rc=$?
echo "run folder kept: $RUN"
if [ "$rc" -eq 0 ] && [ "$BAD" -ne 0 ]; then rc="$BAD"; fi
exit "$rc"
