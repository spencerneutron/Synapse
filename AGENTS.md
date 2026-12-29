# AGENTS.md — working on the Synapse repo

This file is for agents changing this repository. **If the user asked you to
install Synapse, stop here and follow [INSTALL.md](INSTALL.md).** The rules
Synapse gives every session are in `instructions/`, not here.

## Layout

| Path | What |
|------|------|
| `.claude-plugin/` | Plugin manifest (version lives here) and the marketplace manifest |
| `instructions/` | Always-on rules, injected by the SessionStart hook |
| `hooks/` | `hooks.json`, `session_start.sh`, prebuilt `context/*.json`, the Stop hook and its patterns |
| `bin/synapse` | CLI entry on the Bash PATH; runs `lib/synapse/cli.py` through `lib/py.sh` |
| `lib/synapse/` | `paths.py` (all location logic), the memory pipeline, setup, doctor, archive, migrate, and the hook commands (`nudge`, `gate`, `continuation`, `autocompact`) |
| `skills/` | Plugin skills, invoked as `/synapse:<name>` |
| `agents/` | Role sub-agents, invoked as `subagent_type: synapse:<role>`; each body carries its own rules |
| `evals/` | `claude plugin eval` cases: fixture script, prompt, graders |
| `tests/`, `tools/`, `docs/`, `templates/`, `examples/` | As named |

## Rules for changes

- **Instructions:** after editing `instructions/*.md`, run
  `python3 tools/build_context.py`. Each file must stay under 10,000
  characters (Claude Code's SessionStart cap; `build_context.py` fails over
  it); keep `core.md` at 9,500 or less (`tools/check-lengths.py` only warns).
- **Locations:** only `lib/synapse/paths.py` decides where data lives. Store
  paths in the DB stay relative (`archive/<project>/…`, `vault/<Folder>/…`).
  One mirror exists: `lib/py.sh` runs before any Python, so it finds the
  Synapse home in bash to read `launcher-cache`. A change to `paths.home()`
  changes it too; `tests/test_py_launcher.py` checks that the two agree.
- **Agents:** sub-agents never see `instructions/`; put the rules a role needs
  in its body. Allowlist tools with a Bash fallback for search (some Claude Code
  builds ship no Grep/Glob). The implementer also lists PowerShell: on Windows a
  Bash entry does not bring it in. Plugin agents ignore `permissionMode`,
  `hooks`, and `mcpServers`. The `experimental: cacheTtl: 1h` block on
  implementer, verifier, keeper and deputy is experimental and `claude plugin
  validate` does not check it; `tests/test_agents.py` does. Only deputy, reviewer and implementer carry the
  Agent tool, and Claude Code allows three layers below the main session, so
  only the deputy may have helpers that have helpers; `gate.py`'s `HELPERS`
  table is the single list of who may dispatch whom, and a new pair needs a row
  there, the role body, `core.md`, and `tests/test_agents.py`. The body length
  limits are in `tools/check-lengths.py`; they only warn.
- **Long-lived roles** (`docs/architecture.md`, "Long-lived roles"): the body
  carries the reporting contract word for word, a state file and the
  `Replace me:` line. The context cap is a row in `nudge.py`'s `CAPS` and an
  `[agents]` setting. A role that works beside the session's own work, so that
  an ordinary answer need not wait for it, goes in `gate.py`'s `SIDE_ROLES`; one
  that carries the session's work does not.
- **When to use a deputy** is said with the same numbers (5, and 10 for an Opus lead) in
  `core.md`, step 7 of `plan-session`, the deputy's `description`, the
  `[nudge] deputy_after_*` defaults, README, INSTALL and `docs/architecture.md`.
  `tests/test_agents.py` compares them. Only one
  Synapse line per session may suggest a switch to Opus: claim it with
  `gate.claim_switch`.
- **Skills call the CLI** (`synapse …`), never script paths. Name new skills
  without a `synapse-` prefix; the plugin namespaces them.
- **Non-destructive:** nothing may write outside the Synapse home, the
  project's working files, the vault, or a team's notes folder. New overlap
  risks get a check in `lib/synapse/doctor.py` and a row in INSTALL.md's
  preflight table.
- **Store schema:** a change to `vectors.db` bumps `extract.SCHEMA_VERSION`
  and extends `synapse extract upgrade` (backup first, no re-embedding,
  verify every vector). Measure retrieval changes with `synapse
  recall-check` against a golden set before and after.
- **Python:** 3.11+, stdlib only except `sqlite-vec`.
- **Output encoding:** installed paths run through `lib/py.sh`
  (`PYTHONUTF8=1`), but tests and direct runs do not, and Windows pipes
  default to cp1252 (an em dash leaves as byte 0x97). `cli.main` reconfigures
  stdout and stderr to UTF-8 for every `synapse` command; a new script run
  directly (`tools/`, `hooks/`) does the same before its first print.
  `tests/test_cli_encoding.py` checks every entry point under a forced
  cp1252 stdout on any OS, so this fails locally, not on Windows CI.
- **No personal data:** no home paths, usernames, machine ids, or private
  links outside `examples/` (CI scans for them).

## Test

```bash
python3 -m unittest discover -s tests
```

```bash
python3 tools/build_context.py --check
```

```bash
python3 tools/check-lengths.py
```

```bash
tools/validate-plugin.sh
```

This runs `claude plugin validate . --strict` and allows one known warning (CLI
2.1.337+ warns about files in `bin/`). Moving `bin/synapse` is planned; the
exception goes when it moves.

Try the plugin without installing it: `claude --plugin-dir .`.

## Evals (cost money: run only when the user asks)

`evals/` holds a `claude plugin eval` suite of real Claude sessions. "Run the
tests" means the unit tests above, never the evals. Run evals only when the
user explicitly asks, and say the cost first: about $2.50-3.00 for the whole
suite (22 cases, 2 runs each), much less for one tag or case. Use the
wrapper, which refuses to start without `--yes`, keeps reports local, and
caps cost:

```bash
tools/run-evals.sh --yes
```

Never run a bare `claude plugin eval`: by default it runs 3 runs per case in
two arms and publishes its report to claude.ai. The `slice-d` and `slice-e`
cases need a fixture home (below); without one they fail by design, so run
the whole suite through the bench.

The bench runs every case with Synapse and without it (the no-plugin
baseline), builds the fixture homes it needs, and prints what Synapse adds
(about $8, capped at $17.50). The `hard` tag holds the cases built so plain
Sonnet usually fails them; the `guard` tag holds fair cases it passes too,
left out of the bench (run them by tag):

```bash
tools/run-bench.sh --yes
```

`python3 tools/eval-report.py RUN.json...` reports with vs without;
`--compare OLD.json NEW.json` compares two runs. A grader that only means
something with Synapse (a `synapse:<role>` dispatch, a Synapse rule's
offer) carries `arm: with-only`, so it is shown but not scored.

The `slice-d` cases need a memory: build fixture homes with
`python3 tools/build_eval_home.py <dir> --triggers on|off` (uses Ollama), then
run `EVAL_SYNAPSE_HOME=<dir> tools/run-evals.sh --yes --tag slice-d`. Eval runs
cannot read files outside their workspace, so a hint's snippet is all the
agent sees of a memory there. Eval traces record `SessionStart` hook output
but not `UserPromptSubmit` output, so no grader can see a hint: measure it by
outcome, hints-on home against hints-off home. The `slice-e` case needs
`build_eval_home.py <dir> --triggers on --team`, and the `hard` cases
`--triggers on --hard`. A memory case must be winnable from a hint's
200-character snippet; after a retrieval change, re-probe its prompt with
`SYNAPSE_HOME=<home> bin/synapse recall-hint --prompt "..."`.

Eval sessions cannot run the `synapse` CLI (the plugin's `bin/` is not on
their PATH, and their sandbox blocks the Synapse home), so a CLI-driven skill
is checked live instead: `tools/live-check-share.sh --yes <team home>` runs
headless sessions with this repo as the plugin (about $0.30 per run). Run the
CLI against a throwaway home: `SYNAPSE_HOME=$(mktemp -d) bin/synapse setup`.
`tools/live-check-compact.sh --yes` checks what survives auto-compaction
(about $0.55 per run).
`tools/live-check-nesting.sh --yes` checks a role agent's helper dispatch and the
spawn guard against a live session (about $0.20 per run, capped at $1, measured 2026-12-08; a role that declines a forbidden dispatch by its own rule is reported as HELD;
`--grade <folder>` re-grades a kept run for free).
`tools/live-check-keeper.sh --yes` runs a keeper through batches, a repeat, a
failing merge, its context cap and a replacement (about $0.50 per run, capped at
$1.50; `--grade <folder>` re-grades a kept run for free).
With `--worktree` it runs in auto mode in a linked worktree on an effort taken
from the main checkout, returns it, and ends with a write through a link that
must be refused, so that a pass shows no permission prompt (issue 49).
`tools/live-check-deputy.sh --yes` shows that a Sonnet lead is refused a deputy,
and that after a switch to Opus a deputy runs two tasks and a fix round on
Sonnet workers with one wake of the lead (about $1.10 per run, capped at $3;
`--replace` lowers the cap so that replacements follow, about $1.60; `--grade
<folder>` as above).
With `--auto` either of these two runs in auto mode with no write pre-allowed,
and grades that the state file was written and no write of it was refused; the
default `acceptEdits` run cannot show a permission prompt.
Run it after a change to `gate.py`'s deputy guard, and on a new Claude Code
release: the guard waits for the transcript entry of the call it judges.

## Usage report

`python3 tools/usage-report.py --project '*my-app*' --week-start 'fri 05:00'`
sums real transcripts per week: cost by tier and model, dispatches per role,
triggers, hooks, waiting lines and long-lived agents. Run it before and after a
change that should cut cost, and compare full weeks only. Its prices are one dated table (`PRICES`, checked
against the page in `PRICES_SOURCE`); update both together. Its weighted figure
prices every cache write at the 5-minute rate, so compare a change of cache
lifetime on the cost column. Its hook counts
match message openings from `gate.py`, `nudge.py`, `continuation.py` and
`emission_check.py`: when you reword one, update `BLOCKS` or `NUDGES` too.
Keep its output on real projects out of this repo.

## Release

1. Bump `version` in `.claude-plugin/plugin.json`. Users receive updates only
   when it changes.
2. Add the CHANGELOG entry.
3. Merge.
4. Tag the merge commit on main with `claude plugin tag --push`.

The pushed tag makes `.github/workflows/release.yml` publish a GitHub release
from that version's CHANGELOG section. The title comes from the heading
`## <version> — <date> — <title>`. Releases are for people. Claude Code reads
only `version`.
