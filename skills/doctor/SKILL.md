---
name: doctor
description: Read-only health and conflict check for Synapse — runtime (Python, venv, vector DB, Ollama, notes), where data resolves, and conflicts with the user's existing setup (same-named skills, competing rules, other Stop, PreCompact, PreToolUse, PostToolUse, and SessionEnd hooks, the auto-compact window, output styles, disabled hooks, old installs, unignored working files). Use after install, when Synapse misbehaves, or before changing the user's Claude Code setup.
allowed-tools: Bash(synapse doctor *), Bash(synapse where *)
---

# Doctor Skill

## Purpose

Tell the user exactly how Synapse sits next to their existing setup, without
changing anything. The one exception: starting doctor refreshes `launcher-cache`
in the Synapse home, and its hook-start timing may rewrite that file too.
Synapse never edits files it does not own; this skill turns
each conflict into a finding and a recommendation the user decides on.

---

## Procedure

1. Run `synapse doctor` from the project the user cares about (or pass
   `--project-dir <path>`). Use `--json` if you need to process the output.
   If `synapse` is not found, run it by path:
   `bash "${CLAUDE_PLUGIN_ROOT}/scripts/synapse" doctor`.
2. Group the findings:
   - **error** — Synapse cannot work until this changes (for example,
     `disableAllHooks` is set, or managed settings allow only managed hooks).
   - **warn** — Synapse works, but something will behave unexpectedly
     (a same-named skill, another Stop hook, a missing dependency).
   - **info** — worth knowing (rules files that mention the same topics, an
     old install that can be migrated, a vault path to record).
3. For each warn or error, explain the consequence in one sentence and give
   the fix the report suggests. Ask before applying any fix outside the
   Synapse home (`synapse where` shows it).

## What it checks

| Check | Looks at | Why it matters |
|-------|----------|----------------|
| skills | `~/.claude/skills/`, the project's and its parents' `.claude/skills/` | A skill with a Synapse skill's name loads next to `/synapse:<name>`; the model may pick the other one |
| rules | `~/.claude/CLAUDE.md`, `~/.claude/rules/`, `CLAUDE.md` / `AGENTS.md` / `CLAUDE.local.md` in the project and its parents | Competing always-on rules about planning files, recall, or output |
| stop-hooks | every settings layer, other enabled plugins | Two hooks that block on Stop can both ask for rewrites |
| precompact-hooks | every settings layer, other enabled plugins | Each PreCompact hook's stdout is capped on its own; two sets of compaction instructions can conflict |
| posttooluse-hooks | every settings layer, other enabled plugins | Info only: a PostToolUse hook conflicts with Synapse's nudge only if it blocks or adds its own context on the same calls |
| pretooluse-hooks | every settings layer, other enabled plugins | Info only: another PreToolUse hook conflicts with Synapse's gate only if it also denies or rewrites input on the same calls |
| sessionend-hooks | every settings layer, other enabled plugins | All SessionEnd hooks share one 1.5 s budget; a slow one can cut off Synapse's auto archive |
| autocompact-window | every settings layer (`autoCompactWindow`, also per model under `modelSettings`, `env`), the `CLAUDE_CODE_AUTO_COMPACT_WINDOW` and `ANTHROPIC_MODEL` environment | With no window set, a 1M-context model compacts near 967k tokens and the PreCompact hook rarely runs; info normally, warn when the model name has `[1m]`. Read-only: see the README's "Long sessions". When a window is set, it prints where Claude Code compacts (the window less its 33k buffer) and where Synapse's deny gate, 60% and 90% marks land. |
| output-style | settings `outputStyle` | May contradict the emission contract |
| hooks | `disableAllHooks`, managed `allowManagedHooksOnly` | None of Synapse's hooks load |
| agent-models | `CLAUDE_CODE_SUBAGENT_MODEL` / `_FORCE` in the environment or any settings `env` | A forced sub-agent model silently overrides every role agent's model. It also reports `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1` (nested agents off, so the reviewer and implementer cannot hand work to helpers; when sources set different numbers, one row lists each with its number) |
| old-install | `kb/scripts`, `.claude-work/archive`, `.claude-work/kb` in the project and parents | A V1/v1.5 memory system running beside the plugin |
| gitignore | the project's git repo | `.claude-work/` working files (`current/` and `efforts/`) would be committed |
| efforts | the project's `.claude-work/efforts/` (and a long `current/PLAN.md` when there is none) | A folder with no readable `effort.json`, a stale `.closing` claim, a closed effort's folder left in place; info when `current/PLAN.md` is long enough to split |
| hook-launch | Median of three runs of `bash -c true` and of the launcher starting a Python that does nothing (`bash lib/py.sh` on a no-op script), so the number is the launch cost before Synapse's own code; the last run says whether the launcher cache was hit | Most hooks have a 10 s timeout; warn at 1 s or more per start (on Windows, usually antivirus scanning each process). Names the interpreter hooks start |
| launcher | Whether the launcher used its cache (`launcher-cache` in the Synapse home), `SYNAPSE_PY_CACHE` | Info when `SYNAPSE_PY_CACHE=0`; warn when the launcher searched for Python on a timed start (home missing, read-only, or unresolvable), the file is missing, or the interpreter is missing or a slow `WindowsApps` alias: each hook then pays an extra interpreter start |
| python-alias | Windows only: `python3` / `python` on PATH under a `WindowsApps` folder | Info: Synapse tries such an alias last and prefers a real install |
| cli-path | Whether `synapse` on PATH is this plugin's `scripts/synapse` (on Windows it walks PATH itself, since an extensionless script is invisible to Python's lookup) | ok when it is; warn for another copy (such as an old install's `bin/synapse`) or when it is not found inside a session: start a new session, and if it is still missing run the CLI by path |
| env-file | Windows only: `CLAUDE_ENV_FILE` in the environment, settings hook commands and the script files they name (quoted paths with spaces, relative paths against the project folder), and text files in other enabled plugins' `hooks/` folders | Synapse adds a PATH line to that file, so PowerShell-tool commands may lose variables other hooks write there (Bash-tool commands still get them); a text search, so a hook that builds the file name another way is not found; warn when another hook seems to use it, and a clean row is not proof |
| python, venv, vectors, ollama, obsidian, vault, vault_path, notes | Python, venv, `vectors.db` and its schema version, Ollama, `obsidian` CLI, the vault (only the active mode's checks) | Memory features degrade without them; an old schema needs `synapse setup` |
| triggers | `[recall]` and `[extract]` in `config.toml` | Whether automatic recall hints and the pending-extraction reminder are on, and the hint threshold |
| pending | `<store>/archive/<project>/` without a `.processed` marker | Archived sessions recall cannot find until they are extracted |
| teams | each `[shared.<team>]`: its notes folder, last sync, unpushed commits, sync-conflict copies | A team that stopped syncing or has unpushed notes leaves teammates without them |

## Output Behavior

Lead with the summary line (counts of ok / info / warn / error), then the warn
and error items with their fixes. Mention info items only when they lead to an
action.
