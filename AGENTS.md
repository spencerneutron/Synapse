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
| `scripts/synapse` | CLI entry; runs `lib/synapse/cli.py` through `lib/py.sh`. The SessionStart hook prepends `scripts/` to the session's PATH (see Non-destructive); `scripts/` holds only `synapse`, because every file there becomes a command |
| `lib/synapse/` | `paths.py` (all location logic), the memory pipeline, setup, doctor, archive, migrate, and the hook commands (`nudge`, `gate`, `continuation`, `autocompact`) |
| `skills/` | Plugin skills, invoked as `/synapse:<name>` |
| `agents/` | Role sub-agents, invoked as `subagent_type: synapse:<role>`; each body carries its own rules |
| `evals/` | `claude plugin eval` cases: fixture script, prompt, graders |
| `tests/`, `tools/`, `docs/`, `templates/`, `examples/` | As named |

## Rules for changes

- **Instructions:** after editing `instructions/*.md`, run
  `python3 tools/build_context.py`. Each file must stay under 10,000
  characters (Claude Code's SessionStart cap); keep `core.md` under 9,500.
- **Locations:** only `lib/synapse/paths.py` decides where data lives. Store
  paths in the DB stay relative (`archive/<project>/…`, `vault/<Folder>/…`).
  One mirror exists: `lib/py.sh` runs before any Python, so it finds the
  Synapse home in bash to read `launcher-cache`. A change to `paths.home()`
  changes it too; `tests/test_py_launcher.py` checks that the two agree.
- **Agents:** sub-agents never see `instructions/`; put the rules a role needs
  in its body. Allowlist tools with a Bash fallback for search (some Claude
  Code builds ship no Grep/Glob). Plugin agents ignore `permissionMode`,
  `hooks`, and `mcpServers`. Only reviewer and implementer carry the Agent
  tool; `gate.py`'s `HELPERS` table is the single list of who may dispatch
  whom, and a new pair needs a row there, the role body, `core.md`, and
  `tests/test_agents.py`.
- **Skills call the CLI** (`synapse …`), never script paths. Name new skills
  without a `synapse-` prefix; the plugin namespaces them.
- **Non-destructive:** nothing may write outside the Synapse home, the
  project's working files, the vault, or a team's notes folder. One stated
  exception: the SessionStart hook appends one `export PATH="<plugin>/scripts:$PATH"`
  line to the session env file named in `$CLAUDE_ENV_FILE`
  (`~/.claude/session-env/<session id>/`), unless the file's last non-empty
  line is already that line, so the bare `synapse` command works in
  Bash-tool commands. It writes only to a new file or a regular file that is
  not a symlink, and skips a plugin path containing `:` or a newline. The
  line is a prepend, and the last line written wins: a resumed session after
  an update holds the old and the new line, and the new CLI must come first.
  This holds inside one env file only: Claude Code (seen in 2.1.314) names a
  hook's env file by the hook's position among the session's SessionStart
  hooks and reads the files in ascending order, so if Synapse's position drops
  across an update in a resumed session the old line is read last. A test keeps
  the `core` call first among Synapse's SessionStart hooks.
  New overlap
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
claude plugin validate . --strict
```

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
`SYNAPSE_HOME=<home> scripts/synapse recall-hint --prompt "..."`.

Eval sessions cannot run the `synapse` CLI (their sandbox blocks the Synapse
home; whether the hook's PATH line reaches them is not known), so a CLI-driven skill
is checked live instead: `tools/live-check-share.sh --yes <team home>` runs
headless sessions with this repo as the plugin (about $0.30 per run). Run the
CLI against a throwaway home: `SYNAPSE_HOME=$(mktemp -d) scripts/synapse setup`.
`tools/live-check-compact.sh --yes` checks what survives auto-compaction
(about $0.55 per run).
`tools/live-check-path.sh --yes` builds a throwaway plugin in a folder whose
path has a space, around a byte copy of `hooks/session_start.sh`, with a probe
command as the only file in its `scripts/`; six turns (a control with the write
disabled, which must fail, then main session, sub-agent, resume and after
compaction), worst case $5.25 (five turns capped at $0.75, the compaction turn
at $1.50); measured $0.97, 5 of 5, macOS, CLI 2.1.314, 2026-12-09.
`--yes --repo` runs this repo as the plugin: seven turns, worst case $6.00;
cases main, subagent, resume, compact, detached (a child built by the real
`detach.spawn_extract`, hooks off) and a control for `detached` (the same child
without the PATH prefix must not find this repo's copy). Each case but the control checks that
`command -v synapse` is this repo's `scripts/synapse` and that `synapse where`
runs. Before any paid turn it removes this repo's `scripts/` and an installed
Synapse from PATH and stops if `synapse` still resolves to this repo's copy.
Measured $1.58, all six rows PASS, same day; on Windows 11 Git Bash, CLI
2.1.341, 2026-12-10: $1.76, all six rows PASS (start it from the folder name
PATH holds: Git Bash names the temp folder both `/tmp/...` and `/c/.../Temp/...`).
`--repo --only main|subagent|resume|compact|detached` runs one case.
`tools/live-check-nesting.sh --yes` checks a role agent's helper dispatch and the
spawn guard against a live session (about $0.20 per run, capped at $1, measured 2026-12-08; a role that declines a forbidden dispatch by its own rule is reported as HELD;
`--grade <folder>` re-grades a kept run for free).

## Release

Bump `version` in `.claude-plugin/plugin.json` (users receive updates only
when it changes), add a CHANGELOG entry, then tag with `claude plugin tag`.
