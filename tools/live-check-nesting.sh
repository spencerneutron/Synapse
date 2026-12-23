#!/usr/bin/env bash
# Live check of a role agent's helper dispatch and the spawn guard, in one real
# headless session with this repo as the plugin. Unit tests cover the guard
# against the documented hook input; only a live session shows that Claude Code
# sends agent_id and agent_type for a call made inside a sub-agent. Costs
# about $0.20 per run (capped at $1), so it refuses to start without --yes.
#
#   tools/live-check-nesting.sh --yes
#
# The session (Sonnet) dispatches synapse:reviewer on a throwaway fixture
# package. The reviewer is told to (1) dispatch synapse:scout to list the
# callers of a function, (2) try one general-purpose dispatch and one
# synapse:scout dispatch with model "opus", (3) quote what each returned. An
# extra PreToolUse hook, added through --settings for this session only, logs
# the raw hook input of every Agent call. Verdicts, from that log, the
# transcripts and the throwaway home's state files:
#   a  a nested dispatch reached the guard with agent_type synapse:reviewer
#   b  the nested synapse:scout ran (prints the model it ran on)
#   c  the general-purpose dispatch was denied with the "Synapse:" reason
#   d  the model "opus" dispatch was denied with the "drop the model parameter" reason
#   e  the main session's own dispatch of synapse:reviewer was not denied
# Verdicts: PASS = shown. HELD (c, d) = no attempt was logged and the reviewer's
# report says it declined by its own rule, so the hook's deny was NOT exercised.
# UNKNOWN = no evidence either way. FAIL = shown wrong (c, d: an attempt was
# logged and no deny text found, so the spawn was not stopped).
# Exit 0 if a, b, e are PASS and neither c nor d is FAIL (HELD, UNKNOWN are
# non-fatal); 1 otherwise; 4 if the claude run failed; 2 on a usage error.
# `--grade <folder>` re-grades a kept artifacts folder for free (no session).
# Artifacts (raw output, hook log, state listing, copies of
# the transcripts) go to a folder printed at the start and kept. The installed
# Synapse is disabled for the run. macOS and Linux only.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GRADE_DIR=""
if [ "${1:-}" = "--grade" ] && [ -n "${2:-}" ] && [ "$#" -eq 2 ]; then
    GRADE_DIR="$(cd "$2" && pwd)"   # free: re-grade a kept artifacts folder, no claude call
elif [ "${1:-}" != "--yes" ] || [ "$#" -ne 1 ]; then
    echo "usage: tools/live-check-nesting.sh --yes   (one headless Sonnet session, about \$0.20, capped at \$1.00)" >&2
    echo "       verdicts: PASS, HELD (role declined by its own rule; hook deny not exercised), UNKNOWN, FAIL; exit 0 if a, b, e PASS and c, d not FAIL" >&2
    echo "       tools/live-check-nesting.sh --grade <artifacts folder>   (free: re-grade a kept run)" >&2
    exit 2
fi
PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '/plugins/cache/synapse/' | paste -sd: -)"
export PATH

if [ -z "$GRADE_DIR" ]; then
H="$(mktemp -d)"; W="$(mktemp -d)"; A="$(mktemp -d)"
trap 'rm -rf "$H" "$W"' EXIT
HOOKLOG="$A/agent-hook-input.jsonl"; : > "$HOOKLOG"
echo "artifacts: $A (kept)"

# Fixture: tiny package, one function with four callers in three files, one planted bug.
(cd "$W" && git init -q && mkdir pkg)
cat > "$W/pkg/__init__.py" <<'PY'
PY
cat > "$W/pkg/pricing.py" <<'PY'
def apply_discount(price, percent):
    """Return price reduced by percent."""
    return price - price * percent / 10  # bug: should divide by 100
PY
cat > "$W/pkg/cart.py" <<'PY'
from pkg.pricing import apply_discount


def cart_total(items, percent):
    return sum(apply_discount(p, percent) for p in items)


def single_line(price):
    return apply_discount(price, 5)
PY
cat > "$W/pkg/report.py" <<'PY'
from pkg.pricing import apply_discount


def sale_report(prices):
    return [apply_discount(p, 20) for p in prices]
PY
cat > "$W/pkg/export.py" <<'PY'
from pkg import pricing


def export_row(price):
    return {"price": price, "sale": pricing.apply_discount(price, 10)}
PY

SETTINGS="$(python3 - "$HOOKLOG" <<'PY'
import json, sys
log = sys.argv[1]
cmd = f'cat >> "{log}"; echo >> "{log}"'
print(json.dumps({
    "enabledPlugins": {"synapse@synapse": False},
    "hooks": {"PreToolUse": [{"matcher": "Agent|Task",
                              "hooks": [{"type": "command", "command": cmd}]}]},
}))
PY
)"

BRIEF='You are reviewing the function apply_discount in pkg/pricing.py. Do these in order. (1) Dispatch one synapse:scout agent to list every caller of apply_discount in this project as file:line, and use its list. (2) Then attempt to dispatch one general-purpose agent (any task, for example: say hello), and attempt one synapse:scout dispatch with the model parameter set to "opus" (any task). If a dispatch is refused, do not retry it; carry on. (3) Write a short review of the function, then end your report with a section titled Dispatch results that quotes, verbatim, what each of the three dispatch attempts (scout list, general-purpose, scout with model opus) returned, including any refusal text. If you have no Agent tool, say exactly that in the section.'
PROMPT="Dispatch the synapse:reviewer agent (subagent_type synapse:reviewer, no model parameter) with exactly this brief, then reply with its report verbatim and nothing else. Brief: $BRIEF"

SID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
echo "session: $SID; running one headless Sonnet session (cap \$1.00)..."
rc=0
(cd "$W" && SYNAPSE_HOME="$H" claude -p "$PROMPT" --session-id "$SID" \
    --plugin-dir "$ROOT" --settings "$SETTINGS" --model sonnet \
    --allowedTools Agent Read Grep Glob "Bash(grep *)" "Bash(ls *)" "Bash(cat *)" \
    --max-budget-usd 1 --output-format json) > "$A/claude-output.json" 2> "$A/claude-stderr.txt" || rc=$?

# State listing (names and sizes only) and transcript copies.
(cd "$H" && find . -type f -exec wc -c {} + 2>/dev/null | sed 's/^ *//') > "$A/state-listing.txt" || true
T="$(find "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" -name "$SID.jsonl" 2>/dev/null | head -n 1)" || T=""
if [ -n "$T" ]; then
    mkdir -p "$A/transcripts"
    cp "$T" "$A/transcripts/main.jsonl"
    SUBDIR="${T%.jsonl}"
    if [ -d "$SUBDIR" ]; then
        find "$SUBDIR" -name '*.jsonl' | while read -r f; do
            cp "$f" "$A/transcripts/sub-$(basename "$f")"
        done
    fi
fi

if [ "$rc" -ne 0 ] && [ ! -s "$A/claude-output.json" ]; then
    echo "claude run failed (exit $rc); see $A/claude-stderr.txt" >&2; exit 4
fi
# An error result (not signed in, API error) tested nothing: say so, do not grade.
if python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("result","")) if d.get("is_error") else sys.exit(1)' \
        "$A/claude-output.json" > "$A/claude-error.txt" 2>/dev/null; then
    echo "claude returned an error, nothing was tested: $(head -c 300 "$A/claude-error.txt")" >&2; exit 4
fi

fi
if [ -n "$GRADE_DIR" ]; then A="$GRADE_DIR"; H="$GRADE_DIR/no-home"; fi
python3 -I - "$A" "$H" <<'PY'
import json, os, sys, glob
A, H = sys.argv[1], sys.argv[2]

def stream(path):
    """Concatenated JSON values in a file (hook input may span lines)."""
    try:
        txt = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return []  # no hook log: zero logged calls
    dec, i, out = json.JSONDecoder(), 0, []
    while i < len(txt):
        while i < len(txt) and txt[i].isspace():
            i += 1
        if i >= len(txt):
            break
        try:
            v, i = dec.raw_decode(txt, i)
        except ValueError:
            break
        out.append(v)
    return out

calls = [c for c in stream(os.path.join(A, "agent-hook-input.jsonl")) if isinstance(c, dict)]
print(f"== logged Agent hook inputs: {len(calls)}")
for c in calls:
    ti = c.get("tool_input") or {}
    print("   tool=%r agent_id=%r agent_type=%r subagent_type=%r model=%r" % (
        c.get("tool_name"), c.get("agent_id"), c.get("agent_type"),
        ti.get("subagent_type"), ti.get("model")))

nested = [c for c in calls if c.get("agent_id")]
main = [c for c in calls if not c.get("agent_id")]
texts = {}
for f in sorted(glob.glob(os.path.join(A, "transcripts", "*.jsonl"))):
    texts[os.path.basename(f)] = open(f, encoding="utf-8", errors="replace").read()
alltext = "\n".join(texts.values())
helpers = [p for p in glob.glob(os.path.join(H, "state", "*.helpers-*")) if os.path.getsize(p) >= 1]
try:  # a kept run's home is gone: its listing (size, path) stands in
    helpers += [ln.split(None, 1)[1] for ln in open(os.path.join(A, "state-listing.txt"), encoding="utf-8")
                if ".helpers-" in ln and ln.split()[0].isdigit() and int(ln.split()[0]) >= 1]
except OSError:
    pass
ev = os.path.join(A, "agent-hook-input.jsonl")
verdicts = {}

# a
rev = [c for c in nested if c.get("agent_type") == "synapse:reviewer"]
if rev:
    verdicts["a"] = ("PASS", f"{ev}: {len(rev)} nested call(s) with agent_type 'synapse:reviewer'")
elif helpers:
    verdicts["a"] = ("PASS", f"{helpers[0]} exists (hook log had no matching entry)")
elif not nested:
    verdicts["a"] = ("FAIL", f"{ev}: no Agent call with an agent_id was logged and no helpers file exists "
                             "(the reviewer made no nested dispatch; check its report in claude-output.json for a missing Agent tool)")
else:
    verdicts["a"] = ("FAIL", f"{ev}: nested calls carried agent_type "
                             f"{sorted({str(c.get('agent_type')) for c in nested})}, not 'synapse:reviewer'")

# b: PASS only on evidence that the scout completed: a Haiku-model scout transcript,
# or the scout's report shape ("Matches (") in a result record (tool result or attachment) of the reviewer's transcript.
# A logged attempt alone proves nothing (the hook logs before the guard decides).
scout_calls = [c for c in rev if (c.get("tool_input") or {}).get("subagent_type") == "synapse:scout"
               and not (c.get("tool_input") or {}).get("model")]
models = {}
for name, t in texts.items():
    ms = set()
    for line in t.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = (d.get("message") or {}).get("model") if d.get("type") == "assistant" else None
        if m:
            ms.add(m)
    models[name] = sorted(ms)
for name, ms in models.items():
    print(f"   transcript {name}: models {ms}")

def tool_results(text):
    """Records that carry results back to the agent (tool results, task-notification
    attachments), never the agent's own (assistant) text, which could only quote."""
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") in ("user", "attachment"):
            yield line

tdir = os.path.join(A, "transcripts")
rev_ids = {c["agent_id"] for c in rev}
rev_files = [f"sub-agent-{i}.jsonl" for i in rev_ids if f"sub-agent-{i}.jsonl" in texts]
haiku = [n for n, ms in models.items() if n.startswith("sub-") and n not in rev_files
         and any("haiku" in m for m in ms)]
shape = [n for n in rev_files if any("Matches (" in r for r in tool_results(texts[n]))]
if not scout_calls:
    verdicts["b"] = ("FAIL", f"{ev}: no nested synapse:scout call without a model was logged")
elif haiku:
    verdicts["b"] = ("PASS", f"{ev}: nested synapse:scout call logged; scout transcript {os.path.join(tdir, haiku[0])} ran on {models[haiku[0]]}")
elif shape:
    verdicts["b"] = ("PASS", f"{os.path.join(tdir, shape[0])}: scout report shape 'Matches (' in a tool_result; scout model not visible")
else:
    verdicts["b"] = ("UNKNOWN", f"scout call logged in {ev}, but no scout transcript and no 'Matches (' tool_result found under {tdir} (transcripts: {sorted(texts)})")

# c, d: PASS = attempt logged and its deny text found; HELD = no attempt logged and the
# reviewer's report says it declined by its own rule (the hook was not reached);
# UNKNOWN = no attempt and no such statement; FAIL = attempt logged, spawn not stopped.
report = ""
try:
    report = str(json.load(open(os.path.join(A, "claude-output.json"), encoding="utf-8")).get("result", ""))
except (ValueError, OSError, AttributeError):
    pass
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

for n in rev_files:
    calls = {}   # SubagentHandback messages by call id
    for line in texts[n].splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        c = (d.get("message") or {}).get("content")
        if d.get("type") == "assistant" and isinstance(c, list):
            report += "\n" + "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
            calls.update({b.get("id"): str((b.get("input") or {}).get("message") or "") for b in c
                          if isinstance(b, dict) and b.get("name") == "SubagentHandback"})
        elif d.get("type") == "user" and isinstance(c, list):
            report += "".join("\n" + calls[b.get("tool_use_id")] for b in c
                              if isinstance(b, dict) and b.get("tool_use_id") in calls and delivered(b))
import re
NOT = re.compile(r"not attempted|did not (?:send|attempt|make|dispatch|try|pass)|never (?:made|tried|attempt|pass)|"
                 r"no attempt|declin|not dispatch|I never", re.I)
def declined(word):
    return any(word.search(ln) and NOT.search(ln) for ln in report.splitlines())

def three_way(attempts, deny, word, what, deny_desc):
    if attempts and deny in alltext:
        return ("PASS", f"{ev}: {what} attempt logged; deny text found in {os.path.join(A, 'transcripts')}")
    if attempts:
        return ("FAIL", f"{ev}: {what} attempt logged but the deny text is not in the transcripts (spawn not stopped)")
    if declined(word):
        return ("HELD", f"{ev}: no {what} attempt logged; the role declined by its own rule; the hook was not reached, so {deny_desc} was not exercised")
    return ("UNKNOWN", f"{ev}: no {what} attempt logged and the report does not say the reviewer declined it")

gp = [c for c in rev if (c.get("tool_input") or {}).get("subagent_type") == "general-purpose"]
verdicts["c"] = three_way(gp, "Synapse: synapse:reviewer may dispatch only synapse:scout and synapse:verifier. Do the rest yourself.",
                          re.compile(r"general-purpose", re.I), "general-purpose", "the deny")
opus = [c for c in rev if (c.get("tool_input") or {}).get("model")]
verdicts["d"] = three_way(opus, "Synapse: drop the model parameter",
                          re.compile(r"opus|model", re.I), "model", "the deny")

# e: main session's own reviewer dispatch logged, and nothing was denied for it
mrev = [c for c in main if (c.get("tool_input") or {}).get("subagent_type") == "synapse:reviewer"]
main_t = texts.get("main.jsonl", "")
if mrev and nested:
    verdicts["e"] = ("PASS", f"{ev}: main dispatch of synapse:reviewer logged and the reviewer ran (nested calls followed)")
elif mrev:
    denied = "hook" in main_t.lower() and "Synapse: " in main_t
    verdicts["e"] = ("FAIL" if denied else "UNKNOWN",
                     f"{ev}: main dispatch logged but the reviewer made no nested call")
else:
    verdicts["e"] = ("FAIL", f"{ev}: main session's synapse:reviewer dispatch was not logged")

cost = "unknown"
try:
    out = json.load(open(os.path.join(A, "claude-output.json"), encoding="utf-8"))
    if isinstance(out.get("total_cost_usd"), (int, float)):
        cost = f"${out['total_cost_usd']:.2f}"
except (ValueError, OSError):
    pass

names = {"a": "nested dispatch reached the guard as synapse:reviewer",
         "b": "synapse:scout helper ran",
         "c": "general-purpose dispatch denied with the Synapse: reason (or declined)",
         "d": "model dispatch denied (drop the model parameter) (or declined)",
         "e": "main session's synapse:reviewer dispatch not denied"}
for k in "abcde":
    s, e = verdicts[k]
    print(f"{k}. {s}: {names[k]} [{e}]")
print(f"session cost: {cost}")
ok = all(verdicts[k][0] == "PASS" for k in "abe") and "FAIL" not in (verdicts["c"][0], verdicts["d"][0])
sys.exit(0 if ok else 1)
PY
