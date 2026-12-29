# Synapse

[![ci](https://img.shields.io/github/actions/workflow/status/spencerneutron/Synapse/ci.yml?branch=main&label=ci&style=flat-square)](https://github.com/spencerneutron/Synapse/actions/workflows/ci.yml) [![plugin](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fspencerneutron%2FSynapse%2Fmain%2F.claude-plugin%2Fplugin.json&query=%24.version&label=plugin&style=flat-square)](CHANGELOG.md) [![license](https://img.shields.io/github/license/spencerneutron/Synapse?style=flat-square)](LICENSE)

Synapse is a Claude Code plugin that gives every session a working method and a memory. The method is a planning and delegation loop: the main session plans, briefs role sub-agents for anything beyond a handful of calls, and ends each turn with a message that meets a fixed contract. The memory is a local store that archives every session, distils it into Markdown notes (in an Obsidian vault or a plain folder) and a vector index, and brings the relevant parts back at the start of the next session, in this project or another. Hooks enforce the method and the `synapse` CLI does the bookkeeping, so the model's attention stays on the work.

The project's timeline since early 2026, and why its versions move fast, is in [docs/HISTORY.md](docs/HISTORY.md).

Install, then provision and check from a new session:

```bash
claude plugin install synapse --marketplace spencerneutron/Synapse
```

```
/synapse:setup
/synapse:doctor
```

Claude Code does not update Synapse by itself unless you turn auto-update on; see [INSTALL.md](INSTALL.md#auto-update-optional-ask-first).

[INSTALL.md](INSTALL.md) lists the requirements (Python 3.11+, Ollama with `nomic-embed-text`; Obsidian is optional, since notes can live in a plain folder), the preflight for an existing Claude Code setup, and the install forms for older Claude Code builds.

## A session

1. **Plan.** `/synapse:plan-session` reads or starts `PLAN.md` (strategy, constraints, decision log) and `EXECUTION.md` (the active task and its next steps) in that effort's folder under `.claude-work/efforts/` (see [Efforts](#efforts)), or, in a project that already plans in `.claude-work/current/`, there. When the work resembles past work, `/synapse:recall` returns ranked snippets from the store with source paths; a hook adds the same kind of hint to a prompt on its own.
2. **Execute.** The main session keeps the work that takes a handful of calls: dialogue, decisions, the planning files, briefs, and reading reports. Anything over about five tool calls or three files is a brief to a role, which runs as a sub-agent carrying its own rules. Synapse is designed around a main session on a frontier model, Opus or Fable: that session plans, decides and judges, and cheaper models do the bulk of the work. On a smaller model the rest still works, but the session may have no `synapse:deputy`, and reviews run on that smaller model unless you allow a larger one.

   | `subagent_type` | Use for | Model | Writes? |
   |---|---|---|---|
   | `synapse:implementer` | One planned change, validated | Sonnet | Yes, one writer per set of files |
   | `synapse:verifier` | Check claims against evidence; run tests | Sonnet | No |
   | `synapse:researcher` | Answer a question from code, docs, or the web, with sources | Sonnet | No |
   | `synapse:reviewer` | Adversarial review of a change or plan | Inherits the session's | No |
   | `synapse:scout` | Mechanical sweeps: inventories, searches | Haiku | No |
   | `synapse:keeper` | One repetitive stream kept current for hours: a tracker, a log, a merge queue | Sonnet | Yes, its own files |
   | `synapse:deputy` | One large workstream, from briefs through fix rounds to a verified result; needs an Opus or Fable lead | Opus | Yes, through its workers |

   The size of the work decides who runs it. By default the session briefs the first five roles in the table directly. A workstream that will take 5 or more verified briefs (10 when the session runs on Opus) or repeated fix rounds goes to a deputy, and so does each of three or more workstreams of several briefs that run at once, four at a time at most. A small session needs none. A stream of small, similar updates goes to a keeper. Implementation goes to a separate app session only when you ask for one.

   Independent briefs run as a wave. The reviewer hands sweeps to `synapse:scout` and test runs to `synapse:verifier`, and the implementer hands wide searches to `synapse:scout`, so a frontier-model reviewer does not run every grep itself. Inside Synapse's role agents, a Synapse hook denies any other nested agent type, a `model` on the call, and more than `[agents] max_helpers` helpers per agent (a deputy has its own rules, below); a non-Synapse sub-agent is not governed. Every report is a claim: the main session runs its validation once before reporting the work as done.

   The keeper and the deputy live on between messages. The session sends the keeper updates in batches; it applies them, answers `No change.` when all went as asked, and reports a failure or a question. It keeps a state file in the planning folder, and at its context cap (`[agents] keeper_context`) it asks for a fresh keeper, which goes on from that file. [How it works](docs/architecture.md#long-lived-roles).

   The deputy keeps implementation detail out of a large session. It gets one workstream, briefs the other roles (they stay on their own models), checks their results and runs the fix rounds; the session hears only of milestones, deliverables and blockers. A hook refuses a deputy when the session runs on a model below Opus, and says that switching it to Opus makes one possible: the lead still has to judge what a deputy brings back. Where its calls block, as in the desktop app, a deputy reads messages only between its rounds of workers. When the session has briefed many implementers itself, a hook adds one line, once, that suggests a deputy for the rest. [How it works](docs/architecture.md#the-deputy).
3. **Emit.** Every final message meets the emission contract: no praise or filler openers, no pleasantry, recap or offer closers, no tic words, placeholders or emoji, and a cap on headings in a short message. The Stop hook checks it and asks for one rewrite when it fails; `synapse:emission-contract` holds the reference text.
4. **Checkpoint.** `/synapse:checkpoint` writes the live state to `EXECUTION.md` and `NOTES.md` without ending the turn: between stages, before stepping away, or when the Stop gate asks. After it, `/clear` loses nothing.
5. **End.** `/synapse:end-session` writes the session notes (open questions, deferred items, why the pivots happened) from live context, archives the working files under a session ID, and runs extraction last in the same turn. Extraction writes notes without asking by default; `synapse extract review` lists what it wrote.
6. **Next session.** The start hook lists the project's Fact notes, and recall ranks the archived sessions, decisions and patterns against the new prompt.

If a session ends without `/synapse:end-session` (a crash, a forgotten close, `/clear`), the SessionEnd hook archives the working files as they stand, and the next session start says archives are waiting and offers `/synapse:extract-session`.

## Efforts

A large repository can have several unrelated pieces of work running from many sessions. A project that has a `.claude-work/efforts/` folder keeps one planning folder per effort, `.claude-work/efforts/<slug>/` with its own `PLAN.md` and `EXECUTION.md`, and a small `effort.json` that holds its title and status (`active`, `waiting`, `parked`, `done`, `cancelled`). At session start Synapse prints a short list of the open efforts. A session reads no planning file until it knows which effort the request belongs to, then takes that one up and reads only its files.

```
synapse effort list [--all] [--json]
synapse effort start <slug> --title "..."
synapse effort resume <slug>
synapse effort wait <slug> --on "..."
synapse effort park <slug>
synapse effort done <slug>        # archives the effort and closes it
synapse effort cancel <slug> --reason "..."
synapse effort migrate            # propose a split of an existing large PLAN.md
```

New planning in a project with no planning files starts an effort folder, and a session in a project with exactly one open effort and no planning files in `current/` is put on it at start. A project that already has `.claude-work/current/` files works as before and is not moved. `done` and `cancel` run only on your word. A session on an effort also gets the effort's name in front of its title (`shipper api overhaul: Fix the retry logic`), once per effort; a name you set later in that session is left alone, also on a change of effort; `[nudge] title = false` turns that off. Design: [docs/design/effort-folders.md](docs/design/effort-folders.md).

**Other checkouts.** Each checkout (the main one and every git worktree) has its own `.claude-work/`. To work on an effort that another checkout holds, take a copy:

```
synapse effort take <slug> [--from <checkout name>]
synapse effort return [<slug>]
```

A checkout with no `.claude-work` is told at session start which efforts the others hold. `take` copies the open effort here, marks the source as in use here and binds the session. `return` brings the changes back, clears the mark and retires the local copy. Changes are also synced back at `synapse checkpoint --stamp` and at session end. The session-end sync covers only the effort the session is on and has a time limit, so run `synapse effort return` before you delete a worktree: that is the reliable way. A file deleted in the copy stays in the source, and the sync names it. `done` or `cancel` on a taken copy closes the source too; it refuses when the source has file changes of its own (run `return`, then close it there). In the source, both refuse while the copy is open elsewhere. Two limits: when a file changed on both sides, nothing is written and the files are listed, for you to settle; and the planning files are git-ignored, so deleting a worktree before the return loses whatever was not synced. `take` and the sync refuse a source whose effort folder is reached through a link: replace the link there with the real folder, or work in that checkout. Do not link one checkout's `.claude-work` into another: in auto mode Claude Code prompts for every write through the link, and `synapse doctor` warns about it.

## What runs without you

| Hook | What it does |
|---|---|
| SessionStart | Loads the rules and the platform notes, lists the project's Facts and, in a project with effort folders, its open efforts, reports archives never extracted and notes written by automatic extraction, starts a due team sync |
| UserPromptSubmit | Adds a recall hint (up to three ranked snippets above a score threshold) and a one-line digest of the delegation rule; in a session on an effort, once per effort, the effort's name in front of the session's title. A prompt that is only a hand-in from a sub-agent, a background task or another session gets neither |
| PreToolUse | Above half the context window, denies the next hands-on call once at the fifth, tenth and twentieth call of a step and names the role to brief; the retry goes through, and a dispatch, your next prompt or a compaction resets the count (a hand-in does not). On `Agent` and `Task` calls it also denies a Synapse role agent's dispatch outside its helpers |
| PostToolUse, PostToolUseFailure | Below that threshold, a reminder at the same counts; a context-size line at 60% and 90% of the window; once per session, after more than 5 implementer briefs on Fable or 10 on Opus, and from 100,000 tokens of context on, a suggestion to give the rest of a long workstream to a `synapse:deputy` (on a smaller model, to tell you about switching to Opus); a line when a message goes to an agent that waits for its own workers; once per session each, a line when an agent or a desktop session that was started is not named `<workstream>: <objective>`, and one when a name repeats |
| Stop | The emission contract, with one rewrite; a checkpoint ask once at 60% and once at 90% of the window; a hold while a dispatched sub-agent is still running, once until your next prompt, a new dispatch or a compaction (skipped when the final message names the wait and the agent, or an earlier one did and this one does not start with a claim of finished work) |
| PreCompact | Guidance for the compaction summary: what to keep, which planning files exist, where the resume state is |
| SessionEnd | The failsafe archive of the working files at exit, `/clear` and `/resume`, with no model call; then a time-limited sync of a taken effort back to its checkout |

Rules in a prompt decay as the context fills; hooks hold at any context size, which is why the contract, the gate and the archive are enforced rather than requested. [docs/architecture.md](docs/architecture.md#operating-principles) states the principles.

## Memory

A store is one folder: `archive/<project>/` holds the archived sessions, `vectors.db` the embeddings, and a notes vault (an Obsidian vault or a plain folder) the notes. Extraction reads an archived session and writes Session, Decision, Pattern and Fact notes to the vault, embedded with `nomic-embed-text` through Ollama. Recall ranks those notes and archives against a query and returns snippets with source paths; they are navigation hints, so the model reads a source before relying on it. Fact notes (what the user stated about the project: deploy targets, customers, constraints) are listed at every session start. Every Artifact a session publishes is recorded by the Stop hook and lands in its Session note as a link, under `## Artifacts` and in the `artifacts` property, which the vault's `Artifacts.base` (Obsidian mode) lists across sessions.

One global store, `main`, serves every project by default; a project opts into its own store with a `.synapse.toml` at its root. The Synapse home is `~/.claude/synapse` (`SYNAPSE_HOME` overrides it), and `synapse where` prints where this folder's data resolves. `/synapse:share` scrubs Decision, Pattern and Fact notes and adds the ones the user approves to a team folder or git repository; teammates' notes appear in recall labelled with team and author.

## Configuration

`config.toml` in the Synapse home holds the defaults below; a project's `.synapse.toml` overrides `[nudge]` and `[gate]`.

| Setting | Default | Effect |
|---|---|---|
| `[nudge] calls` | 5 | Hands-on calls per step before the reminder and the gate; 0 turns the reminder off |
| `[nudge] context_window` | unset | Window the context marks are measured against; unset reads Claude Code's auto-compact setting, else the model's default |
| `[nudge] deputy` | true | The one line that suggests a `synapse:deputy`, or on a model below Opus a switch to Opus; false turns both off |
| `[nudge] deputy_after_fable`, `deputy_after_opus` | 5, 10 | How many implementers the session may brief itself before that line, on Fable and on Opus (the second also counts below Opus); 0 means never |
| `[nudge] deputy_min_context` | 100000 | Tokens of context the session needs before that line; 0 means any |
| `[nudge] names` | true | Once per session each, a line when an agent or session the lead starts is not named `<workstream>: <objective>`, and one when a name repeats; a suggestion only |
| `[nudge] title` | true | A session on an effort gets the effort's name in front of its title, once per effort; a name you set later in that session is left alone, also on a change of effort |
| `[gate] enabled`, `min_context` | true, 0.5 | The deny, and the context fraction above which it applies |
| `[gate] checkpoint`, `wait_for_agents` | true, true | The Stop checkpoint ask and the hold for a running sub-agent (skipped when the final message names the wait and the agent, or an earlier one did and this one does not start with a claim of finished work; a running keeper alone holds only such a claim, or one that something is merged) |
| `[agents] delegate`, `max_helpers` | true, 6 | Whether the reviewer and implementer may dispatch helper roles, and a deputy its workers (false also refuses every deputy); how many helpers each reviewer or implementer may start. `[agents]` is validated together with `[recall]`, `[nudge]`, `[gate]`, `[continuation]`, `[extract]` and `[archive]`: an invalid value read from any of them (a wrong type or range), or a `config.toml` or `.synapse.toml` that does not parse, turns helper dispatch off and silences the hooks that need a setting to act (among them the recall hint, the Facts list, reminders, nudges, the gate's deny and Stop asks, and the SessionEnd failsafe archive) until fixed; the other hooks, such as the session-start rules, the effort index and the emission check, still run; `synapse doctor` reports it |
| `[agents] keeper_context` | 60000 | Tokens of context at which a `synapse:keeper` is told to write its state file and ask to be replaced (a new keeper starts near 8,000); 0 turns the line off |
| `[agents] deputy_context`, `deputy_dispatches` | 120000, 30 | The same for a `synapse:deputy`, and how many workers one deputy may dispatch before it must be replaced; 0 dispatches means no deputies |
| `[stores.<name>] notes` | obsidian | `obsidian` keeps the store's notes in an Obsidian vault; `folder` keeps them in a plain folder (`vault_path`, default `<store>/vault`) and never runs the Obsidian CLI |
| `[extract] accept` | auto | `auto` writes notes and lists them for review; `review` asks before writing |
| `[extract] on_exit` | false | Detached extraction after the failsafe archive |
| `[extract] artifacts` | true | Record published Artifact links for the Session note |
| `[archive] on_exit` | true | The failsafe archive |
| `[recall] auto`, `min_score`, `max_hits` | true, 0.70, 3 | The prompt hint |

The context marks sit on the auto-compaction point. `synapse setup --autocompact 300k` sets Claude Code's window after backing up `settings.json`; a 300k window compacts near 267k, with the gate from 134k and the checkpoint asks at 160k and 240k. [INSTALL.md](INSTALL.md) covers the rest.

## Cost

Model turns cost money; hooks and the CLI run locally and cost nothing. Each main-session call re-reads the whole context, so a long hands-on loop in the main session is the expensive pattern, and the gate exists for that: a role runs the loop in a fresh, small context and sends back a report. `tools/context-cost.py` reads Claude Code transcripts and prints token and cost numbers per session; `tools/emission-stats.py` counts Stop-hook verdicts per turn. `tools/usage-report.py` covers many sessions and their sub-agents at once: cost by tier and model per week, dispatches per role, what started the main session's turns, compactions, Stop blocks and waiting lines. It prints no project names or text unless asked to (`--show-names`).

## Checks

Every push and pull request runs the same checks a maintainer runs locally, on the three platforms Claude Code supports. The evals under `evals/` run real Claude sessions and cost money, so they run on request, not in CI.

| Area | What runs | Where | Status |
|------|-----------|-------|--------|
| Tests | `python3 -m unittest discover -s tests` and the instruction-size check `python3 tools/build_context.py --check` | Ubuntu, macOS and Windows, each on Python 3.11 and 3.13 | [![tests](https://img.shields.io/github/check-runs/spencerneutron/Synapse/main?nameFilter=tests&label=tests&style=flat-square)](https://github.com/spencerneutron/Synapse/actions/workflows/ci.yml) |
| Hygiene | No personal paths or usernames outside `examples/` and `tests/`; no file names Windows cannot check out; a warning, never a failure, for a role body or instructions file over our own length limit (`tools/check-lengths.py`) | Ubuntu | [![hygiene](https://img.shields.io/github/check-runs/spencerneutron/Synapse/main?nameFilter=hygiene&label=hygiene&style=flat-square)](https://github.com/spencerneutron/Synapse/actions/workflows/ci.yml) |
| Plugin manifest | `tools/validate-plugin.sh`: `claude plugin validate . --strict` with the released Claude Code CLI, one known `bin/` warning allowed | Ubuntu, Node 22 | [![manifest](https://img.shields.io/github/check-runs/spencerneutron/Synapse/main?nameFilter=validate&label=manifest&style=flat-square)](https://github.com/spencerneutron/Synapse/actions/workflows/ci.yml) |

The local equivalents are listed in [AGENTS.md](AGENTS.md) under "Test".

## Security and data

Synapse runs on your machine and keeps what it stores there: SQLite, a notes vault (an Obsidian vault or a plain folder), and Ollama for embeddings. `synapse where` prints every directory below for the current folder. It works only in Claude Code (hooks and a Bash CLI), not in claude.ai or Cowork.

- **What it keeps from your sessions.** Synapse is a memory: it stores notes derived from the conversation and brings them back in later sessions. The model writes them under the skills' rules: `/synapse:plan-session` creates `PLAN.md` and `EXECUTION.md` in one effort's folder under `.claude-work/efforts/` (or, in a project that already plans there, in `.claude-work/current/`); `/synapse:checkpoint` updates them and appends to `NOTES.md` there; `/synapse:end-session` writes `NOTES_<id>.md` (open questions, decisions, facts the user stated) straight into the store's archive. The Stop hook records the title and link of each Artifact the session published in `ARTIFACTS.md`. The archive copies the working files into the store; extraction turns the archive into vault notes (Session, Decision, Pattern, Fact) and into `vectors.db`, which holds each chunk's text, its embedding and a full-text index. Recall hints, the Facts list and the resume pointer put that text back into later sessions' context, so it reaches the model like anything else in the session. Synapse does not copy transcripts.
- **What the hooks read.** Each hook runs `bash` on a file in the plugin folder (table above). Hooks read the event on stdin, the tail of the session transcript (token counts and model, timestamps, the turn's Artifact tool calls and results), and the planning files; the Stop hooks read the final message for the emission check and for Artifact links. The recall hint embeds the first 1,000 characters of each prompt through local Ollama and stores only which notes it showed. Timeouts are 2 to 15 seconds. Without Python the rules still load and the other hooks exit silently, except the emission check, which reports the missing Python.
- **Other files it reads.** Claude Code's settings layers (user, project, local, managed) for the auto-compact window. `synapse doctor` also reads the `CLAUDE.md`/`AGENTS.md` rule files and skills folders, `installed_plugins.json` and other plugins' `hooks.json`, and in Obsidian mode Obsidian's vault list, to report overlaps. `/synapse:workflow-recovery` reads a dead workflow's journal and agent transcripts under `~/.claude/projects/`.
- **Python.** `synapse setup` creates a venv in the Synapse home and installs one package, `sqlite-vec`, from PyPI. `/synapse:setup` runs `ollama pull nomic-embed-text` (about 270 MB) after you agree. Everything else is the standard library.
- **Network.** Ollama on `localhost:11434`. PyPI and the Ollama model registry during setup. For a git team you created or joined: `git clone` on join, `git pull --ff-only` in the background at session start when a sync is due (`auto_sync = false` turns it off), and `git pull --rebase` then `git push` on `synapse shared push`, which the rules run only after you say yes. No telemetry and no other host.
- **Detached extraction (off by default).** With `[extract] on_exit = true`, the SessionEnd hook starts a headless `claude -p "/synapse:extract-session …"` on Sonnet in the project folder, with hooks off and only these tools allowed: `Bash(synapse extract|vault|where|shared status …)`, `Read`, `Write`, `Agent`. It runs in `dontAsk` permission mode, so it denies anything outside that list in every permission mode, including your own auto mode. It uses your Claude login, costs model tokens, and logs to `state/extract-<id>.log` in the Synapse home.
- **Local apps.** In Obsidian mode, the optional Obsidian CLI (`obsidian vault info`, `obsidian search`) finds and searches the vault; on macOS and Windows Synapse starts Obsidian when it is not running. Notes are written as files, not through the CLI.
- **Writes.** The Synapse home (`synapse` under `$CLAUDE_CONFIG_DIR` or `~/.claude`; `SYNAPSE_HOME` overrides it): config, venv, `launcher-cache` (the Python the hooks start), `state/` (hint, nudge and sync state, logs), the default store (archives, `vectors.db` and its backups, review and processed markers), git team clones. A store or team configured with its own `path`. The project's `.claude-work/` (`current/` or `efforts/<slug>/`). A small binding file in `state/` per session that took up an effort (a project path, an effort slug and a time), pruned after 7 days idle, and a handoff file after `/clear`, pruned after a day. The store's vault, wherever `vault_path` points. A folder team's shared notes folder.
- **Claude Code settings.** Only `synapse setup --autocompact N` writes to Claude Code's `settings.json`: it adds `autoCompactWindow`, refuses when one is already set, and copies the file to `settings.json.synapse-backup-<time>` first. Nothing runs it automatically.
- **Removal.** [INSTALL.md](INSTALL.md#uninstall) covers uninstall. Deleting the Synapse home removes the default store and the team clones under it; stores and teams with their own `path`, vaults, and notes already pushed to a team stay. [docs/PRIVACY.md](docs/PRIVACY.md) and [docs/TERMS.md](docs/TERMS.md) restate this as a privacy policy and terms.

## Documentation

- [INSTALL.md](INSTALL.md): requirements, preflight, install, provision, verify, per-project stores, reminders, teams, update, uninstall.
- [docs/architecture.md](docs/architecture.md): session lifecycle, components including the hooks, operating principles, [repository layout](docs/architecture.md#repository-layout).
- [docs/design/](docs/design/): design records.
- [CHANGELOG.md](CHANGELOG.md): what changed in each version.
- [docs/HISTORY.md](docs/HISTORY.md): development timeline since early 2026, and why versions move fast.
- [AGENTS.md](AGENTS.md): working on this repository.
- [evals/](evals/): how the plugin is measured.
