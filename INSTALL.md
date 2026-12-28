# Installing Synapse

Synapse installs as a Claude Code plugin at user scope, so it works in every
project. It writes only to its own folders, and it never changes an existing
setup: where it overlaps one, it reports the overlap and the user decides.

**For a Claude Code agent installing this for a user:** follow the steps in
order. Steps 1 and 5 change nothing (but for the launcher cache, below). Ask the user before step 2 and wherever
this page says *ask*. Never fix a conflict on the user's behalf during
install.

---

## Requirements

| Need | Check | Notes |
|------|-------|-------|
| Claude Code 2.1.292+ (one-step CLI install) | `claude --version` | 2.1.275+ supports the one-step in-session `/plugin install`; older versions use the two-step install in step 2 |
| bash | `bash --version` | macOS and Linux have it; on Windows, Claude Code uses Git Bash. `synapse` is a Bash command: run it from the Bash tool, not the PowerShell tool or `cmd` |
| Python 3.11+ | `python3 --version` (Windows: `python --version`) | Synapse picks the first 3.11+ it finds and remembers it for a day; `synapse doctor` and `synapse setup` look again |
| Ollama + `nomic-embed-text` | `ollama list` | Needed for recall and extraction |
| Obsidian with its CLI on `PATH` (Obsidian mode only) | `obsidian --help` | Folder mode (`notes = "folder"`) needs nothing |
| Network access to GitHub | `git ls-remote https://github.com/spencerneutron/Synapse` | The repo is public; installs and updates fetch it from GitHub |
| git (only for a team shared through git) | `git --version` | Not needed for a single user or a synced-folder team |

Ollama and Obsidian can come later; the session rules, skills, and output
contract work without them.

---

## 0. Get this runbook

Fetch the raw file:
`https://raw.githubusercontent.com/spencerneutron/Synapse/main/INSTALL.md`.

---

## 1. Preflight (read-only)

Installing is additive, but Synapse's rules, its Stop hook and its PreToolUse
gate take effect in every new session. Look for overlaps first and report them to the user. Run these
from the folder where the user usually starts Claude Code.

| Look for | Command | If found |
|----------|---------|----------|
| Skills named `plan-session`, `checkpoint`, `end-session`, `recall`, `extract-session`, `share`, `emission-contract`, `workflow-recovery`, `language-sweep`, `setup`, `doctor` | `ls ~/.claude/skills .claude/skills 2>/dev/null` | Both copies load beside `/synapse:<name>`. An older Synapse copy should be retired later (the user's call) |
| Always-on rules about planning files, recall, memory, or output style | `ls ~/.claude/CLAUDE.md ~/.claude/rules CLAUDE.md AGENTS.md CLAUDE.local.md .claude/CLAUDE.md 2>/dev/null`, then read them | Where a project's rules conflict, Synapse defers to them; tell the user which rules overlap |
| Other `Stop` hooks, an `outputStyle`, or `disableAllHooks` | `grep -n -e '"Stop"' -e outputStyle -e disableAllHooks ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` | Another blocking Stop hook can stack rewrite requests. Synapse's Stop hook also blocks the stop once at 60% and once at 90% of the window to ask for `/synapse:checkpoint` when `## Resume` is stale, and once while a dispatched sub-agent is still running, re-armed by the user's next prompt, a new dispatch or a compaction but not by a hand-in (skipped when the final message names the wait and the agent, or an earlier one did and this one does not start with a claim of finished work; a running `synapse:keeper` alone holds only a claim of finished or merged work) (`[gate] checkpoint = false` and `wait_for_agents = false` turn those off). `disableAllHooks` stops Synapse from working at all |
| Other `PreCompact` hooks | `grep -n -e '"PreCompact"' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` | Each hook's stdout is capped on its own, so two sets of compaction-summary instructions can conflict with Synapse's |
| Other `PreToolUse` hooks | `grep -n -e '"PreToolUse"' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` | Synapse's `synapse gate --hook` (2.7.0, on Edit, Write, MultiEdit, NotebookEdit, Bash and PowerShell) denies a hands-on call once per threshold (5, 10, 20 calls in a step) when the context is at least `[gate] min_context` of the window; `[gate] enabled = false` turns that off. The same command also runs on `Agent` and `Task`, where it denies a dispatch made inside a Synapse role agent that falls outside its helpers (another agent type, a `model` on the call, or more than `[agents] max_helpers`); `[agents] delegate = false` denies every helper dispatch from a role, and `[gate] enabled` does not switch this part. It also denies a `synapse:deputy` when the session runs on a model below Opus, or on one it cannot tell, and on `SendMessage` a deputy's message to anyone but the session (no other call is touched there). A deny wins over another hook's allow and over auto and bypass modes. Another PreToolUse hook only conflicts if it also denies or rewrites input on the same calls; a user's own hook on `Agent` or `Task` runs beside Synapse's, and a deny from either stops the call |
| Other `PostToolUse` hooks | `grep -n -e '"PostToolUse"' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` | A blocking PostToolUse hook stops the turn; one that adds context on every Bash or Edit call stacks text with Synapse's nudge. Synapse's own hook (`synapse nudge --hook`, on PostToolUse, PostToolUseFailure, UserPromptSubmit and SessionStart) gives the dispatch reminder, the context-size nudge, the resume-time line, and the resume pointer after `compact` or `clear`; inside `synapse:reviewer` a line that names cheaper helpers, and inside `synapse:keeper` and `synapse:deputy` one at its context cap; from 2.12.0, once per session, a line that suggests a `synapse:deputy` after many implementer briefs (`[nudge] deputy = false` turns it off); from 2.13.1, after a `SendMessage` to an agent that waits for its own workers, a line that says so; once per session each, a line when an agent or a desktop session it started is not named `<workstream>: <objective>`, and one when a name repeats (`[nudge] names = false` turns both off); in a session on an effort it also sets the session's title once per effort, the effort's name in front (`[nudge] title = false` turns it off). 2.6.0 adds no hook entry and no matcher; 2.13.1 adds `SendMessage` to the matcher, and 2.15.0 the desktop app's `mcp__ccd_session__start_session`. It always exits 0, never blocks, and is silent on any error. The context window comes from `[nudge] context_window`, else Claude Code's auto-compact point (its auto-compact window less 33k, from 2.7.1), else the model name, lowered by the session's smallest auto-compaction; `[nudge] context_window = 0` turns the context lines off; `calls = 0` turns the dispatch reminder off. From 2.7.0 the dispatch line runs only below `[gate] min_context` of the window; above it the PreToolUse gate acts instead (previous row) |
| Other `SessionEnd` hooks | `grep -n -e '"SessionEnd"' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` | Synapse's failsafe archive (`synapse archive --auto --hook`) runs at session end and takes well under a second. All SessionEnd hooks share one 1.5 s budget, so a slow hook from another source can cut it off. See "Archive at session end" below |
| Another `UserPromptSubmit` hook that sets `sessionTitle` | `synapse doctor` (the `session-title` row), or `grep -n -e '"UserPromptSubmit"' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null` and search its command and script for `sessionTitle` | Synapse sets the title once per effort, so the two override each other. `[nudge] title = false` turns Synapse's off |
| No auto-compact window on a 1M-context model | `grep -n -e autoCompactWindow -e '\[1m\]' ~/.claude/settings.json .claude/settings.json .claude/settings.local.json 2>/dev/null; echo "$CLAUDE_CODE_AUTO_COMPACT_WINDOW"` | Auto-compaction then triggers near 967k tokens, so the PreCompact hook rarely runs. Tell the user about the README's "Long sessions" paragraph (`/autocompact 300k`), or offer `synapse setup --autocompact 300k` (next row); never change the setting without the user's yes |
| `autoCompactWindow` in `~/.claude/settings.json` (top level or under `modelSettings`) | `grep -n autoCompactWindow ~/.claude/settings.json 2>/dev/null` | Synapse writes it only through `synapse setup --autocompact N`, on the user's OK: it copies the file to `settings.json.synapse-backup-<time>` beside itself first and refuses if a window is already set. `synapse doctor` reports the value(s) found |
| Managed settings that allow only managed hooks | macOS `/Library/Application Support/ClaudeCode/managed-settings.json`, Linux `/etc/claude-code/managed-settings.json`, Windows `C:\Program Files\ClaudeCode\managed-settings.json` | `allowManagedHooksOnly` means Synapse cannot load; stop and tell the user |
| A V1 or v1.5 install, here, in a parent folder, or in a child folder | `ls -d kb/scripts .claude-work/archive .claude-work/kb ../.claude-work/archive */.claude-work/archive 2>/dev/null` | Offer migration in step 6 |
| Working files a repo would commit | `git check-ignore -q .claude-work/current/PLAN.md; echo $?` inside a repo (`1` means not ignored; probe `.claude-work/efforts/x/PLAN.md` too when `.claude-work/efforts/` exists) | Suggest adding `.claude-work/` to that repo's `.gitignore` (ask first) |
| A linked `.claude-work`, or a linked `current/` or `efforts/` in it (common in a git worktree) | `ls -ld .claude-work .claude-work/current .claude-work/efforts 2>/dev/null` (a symlink shows `->`), or `synapse doctor` (the `work-link` row, which also finds Windows junctions) | In auto mode Claude Code prompts for every write through the link. With the user's OK, remove the link itself (its target stays), then `synapse effort take <slug>` |
| Effort folders that look broken | `synapse doctor` (the `efforts` row): a folder under `.claude-work/efforts/` with no readable `effort.json`, or a close claim older than an hour | Report it; fix with the user's OK. Synapse never deletes an effort folder |
| Another plugin named `synapse` (the life-sciences Synapse.org connector wrapper) | `grep -n 'synapse@' ~/.claude/settings.json ~/.claude/plugins/installed_plugins.json 2>/dev/null` | Anything other than `synapse@synapse` shares the `/synapse:` namespace. Uninstall it with `claude plugin uninstall synapse@<marketplace>` (removed upstream on 2026-10-23; the Synapse.org connector is available directly), ask first. `synapse doctor` reports it |
| An earlier v1.6+ install (its `config.toml`) | `ls ~/.claude/synapse/config.toml 2>/dev/null` | Setup reuses it and never overwrites it |

Summarize what you found, then *ask* whether to continue.

---

## 2. Install (ask first)

This adds `enabledPlugins` and `extraKnownMarketplaces` entries to
`~/.claude/settings.json`. Tell the user that before running it. Nothing else
outside Claude Code's plugin cache changes.

```bash
claude plugin install synapse --marketplace spencerneutron/Synapse
```

This one-step form needs Claude Code 2.1.292 or later. On older versions,
add the marketplace, then install:

```bash
claude plugin marketplace add spencerneutron/Synapse
```

```bash
claude plugin install synapse@synapse
```

Inside a session (Claude Code 2.1.275 or later) the user can type
`/plugin install synapse --marketplace spencerneutron/Synapse`.

**Expected:** `claude plugin list` shows `synapse@synapse`, enabled, scope
`user`. **Failure signal:** a network or "repository not found" error means
GitHub was unreachable or the name is mistyped; nothing was installed.

## 3. Start a new session (hand off to the user)

Plugins load at session start, and an agent cannot start a session. **Stop
here** and ask the user to start a new Claude Code session and say *"continue
INSTALL.md from step 4"*. The installed copy of this file is at
`~/.claude/plugins/cache/synapse/synapse/<version>/INSTALL.md`
(`claude plugin list --json` shows the exact path).

In the new session, `/synapse:doctor` appears in the slash menu, and asking
"Which skill runs after /synapse:end-session?" gets `/synapse:extract-session`
as the answer. A generic answer means the rules did not load: check step 1's
hook settings.

## 4. Provision (`/synapse:setup`)

Before running setup, ask the user where notes should live: in **Obsidian**
(wikilinks, graph view, the app's search) or in a **plain folder** (the same
Markdown notes, no extra app; recall, extraction, facts and team sharing work
the same). Pass the answer as `synapse setup --notes obsidian` or `--notes
folder`. With no preference, omit the flag: setup then asks in a terminal, or
from the Bash tool picks Obsidian if its CLI or config file is found, else a
folder. The choice is one line in `config.toml` (`notes` under
`[stores.<name>]`), applied only when setup creates the file; an existing
config is left alone, and a differing `--notes` prints a to-do line. It can be
changed later; the notes are plain files either way.

Run `/synapse:setup`, or `synapse setup` from the Bash tool. It creates, under
`~/.claude/synapse/` only:

- `config.toml` (when missing): one global store, `main`, using the vault `Synapse`
- `stores/main/archive/` and `stores/main/vectors.db`
- `venv/` with `sqlite-vec`, downloaded once from PyPI (tell the user)
- the archive folder and `vectors.db` of every store in `config.toml`

The one write outside that folder is opt-in: when no auto-compact window is
set, `synapse setup` prints an `auto-compact:` line, and `synapse setup
--autocompact N` (only on the user's yes) writes `autoCompactWindow` for the
session's model into `~/.claude/settings.json` after copying it to
`settings.json.synapse-backup-<time>`.

Then it lists what is still missing. *Ask* before pulling the embedding
model (`ollama pull nomic-embed-text`, about 270 MB). Never install Ollama or
Obsidian for the user; point them to it.

**Expected:** the last lines read `memory features ready` (or a short list of
what is missing) and `next: synapse doctor`.

### Auto-update (optional, ask first)

Claude Code does not auto-update third-party marketplaces such as `synapse`
unless the user turns it on. *Ask* whether they want that, and tell them what
they agree to: new Synapse releases, hooks included, then run without their
review.

If the `auto-update` row of `synapse doctor` names a variable, resolve that
first: the `/plugin` toggle is hidden until then. The desktop app's own
`DISABLE_AUTOUPDATER` does not block plugin updates, but setting it yourself
does.

On a yes, the user types `/plugin`, opens Marketplaces, selects `synapse` and
turns on auto-update. If `/plugin` does not open a Marketplaces list there (the
desktop app may not), they run `claude` in a terminal and do it there. Or, on
their explicit yes, back up `~/.claude/settings.json` and add
`"autoUpdate": true` to the existing `extraKnownMarketplaces.synapse` entry.

Claude Code then checks after the first message of an interactive session,
within about ten minutes. A new version loads at `/reload-plugins` or the next
start. After a release that changes the store schema, `synapse setup` must run
once; until then `synapse recall` stops with a message that says to run it, and
recall hints stay silent.

**Expected:** `synapse doctor` shows `auto-update` as `ok`.

## 5. Verify (`/synapse:doctor`, read-only)

Run `/synapse:doctor`, or `synapse doctor`. Doctor changes nothing except
`launcher-cache` in the Synapse home, which it refreshes and its hook-start
timing may rewrite. It ends with a summary such as
`summary: 8 ok, 1 info, 0 warn, 0 error`. Since 2.7 it also reports
`autocompact-window` (the window, where Claude Code compacts for it, and where
Synapse's gate and checkpoint marks land), `pretooluse-hooks` and
`sessionend-hooks`.

- **error:** Synapse cannot work until the user changes this.
- **warn:** Synapse works, but something will surprise the user (a same-named
  skill, another Stop hook, a missing dependency).
- **info:** worth knowing; acts only if the user wants.

Rerun it any time Synapse misbehaves.

## 6. Bring in old memory (optional, ask first)

When doctor reports `old-install`:

```bash
synapse migrate --from "<old workspace>" --dry-run
```

Show the user the plan, then run it again without `--dry-run`. Migration
copies archives and vectors into the active store and never changes the old
workspace; re-running it adds nothing twice. Then embed any sessions the old
install never embedded:

```bash
synapse backfill --dry-run
```

After migrating, doctor reports the old memory as `ok` (already in the store)
and flags the old instruction files and skill copies, which duplicate what the
plugin now loads. Retiring them is the user's call; moving them into a folder
such as `.claude-work/v1-retired/` keeps them restorable.

If V1's `plan-session` ran a project command at session start (for example a
roadmap sync), list that command under `## Session hooks` in the project's
`PLAN.md`; `/synapse:plan-session` runs only what is listed there. Project
skills that are not Synapse's own (a deploy or log-triage skill, say) keep
working where they are.

---

## Keep a project in its own store (optional)

One global store is the default. To keep a project's archive, vector DB, and
vault apart, add a store to `~/.claude/synapse/config.toml`:

```toml
[stores.client-x]
path = "~/clients/x/synapse-store"
vault = "Client X"
```

and a `.synapse.toml` at that project's root:

```toml
store = "client-x"
```

Then run `synapse setup` once to create the new store's archive and
`vectors.db`. `synapse where`, run inside the project, confirms which store,
archive, DB, and vault apply and why. `SYNAPSE_STORE=<name>` overrides both for one
session.

A project may also override the nudge and the gate for itself. Only the
`[nudge]` and `[gate]` tables are read from `.synapse.toml`; any other table
there is ignored:

```toml
store = "client-x"

[gate]
min_context = 0.4   # gate earlier in this project

[nudge]
calls = 8
context_window = 200000
```

## Automatic recall and reminders

Three hooks act on their own, and all stay silent when anything they need is
missing:

- **Recall hints.** On each prompt of four words or more, Synapse searches
  the active store and, when a past session or note scores at least 0.70,
  adds up to three pointers to the prompt (about 0.2 s with Ollama warm).
  Each hint is shown once per session. Slash commands and background-task
  notifications get none.
- **Extraction reminder.** At session start, if this project has archived
  sessions that were never extracted, one line says so; another says how many notes automatic extraction wrote
  since the last `synapse extract review`.
- **Project facts.** At session start (and after `/clear` or compaction),
  the project's active Fact notes are listed: one line each, at most 20,
  from the DB alone (no Ollama).

All are switches in `~/.claude/synapse/config.toml`:

```toml
[recall]
auto = true        # false turns hints off
min_score = 0.70   # higher means fewer, surer hints
max_hits = 3
facts = true       # false stops listing this project's Facts at session start

[extract]
remind = true      # false turns the reminder off
accept = "auto"    # auto: write every proposed note, list them with `synapse extract review`; "review": ask first
on_exit = false    # true: extract in a detached headless session at exit (costs money; see below)
artifacts = true   # false stops recording published Artifact links in ARTIFACTS.md in the planning folder

[archive]
on_exit = true     # false stops the SessionEnd archive

[nudge]
calls = 5                    # hands-on calls in a step before the reminder and the [gate] deny; 0 turns both off
digest = true                # false stops the one line on each of your prompts
deputy = true                # false stops the line that suggests a synapse:deputy (below Opus: switching to Opus)
deputy_after_fable = 5       # implementers a Fable session briefs itself before that line, once per session; 0 = never
deputy_after_opus = 10       # the same for an Opus session, and below Opus; 0 = never
deputy_min_context = 100000  # tokens of context the session needs before that line; 0 = any
names = true                 # false stops the lines on how agents and sessions are named
title = true                 # false stops putting a session's effort in front of its title (done once per effort; a name you set later in that session is left alone, also on a change of effort)

[gate]
enabled = true       # false turns the PreToolUse deny and the Stop checkpoint ask off
min_context = 0.5    # the PreToolUse deny starts at this share of the context window
checkpoint = true    # false stops the Stop hook asking for /synapse:checkpoint
wait_for_agents = true  # false stops the Stop hook asking to wait for a running sub-agent (it skips the ask when the final message names the wait and the agent, or an earlier one did and this one does not start with a claim of finished work; while only a synapse:keeper runs, it asks only for a claim of finished or merged work)

[agents]
delegate = true         # false denies the reviewer's and implementer's helper dispatches, and every deputy
max_helpers = 6         # helper dispatches one reviewer or implementer may make
keeper_context = 60000  # tokens at which a synapse:keeper is told to ask for a replacement; 0 turns the line off
deputy_context = 120000 # the same for a synapse:deputy
deputy_dispatches = 30  # worker dispatches one synapse:deputy may make; 0 refuses every deputy
```

Prompts go only to the local Ollama server.

## Archive at session end

End a session with `/synapse:end-session`. It writes the session notes (open
questions, deferred items, why the pivots happened) from live context,
archives PLAN and EXECUTION, and runs extraction as its last step in the same
turn. It is the only path that captures what was in the model's context: the
extractor reads files on disk, never the conversation.

The SessionEnd hook is the failsafe for a session that ends without it (a
crash, a forgotten close, `/clear`). At exit, `/clear` and `/resume` it copies
the session's planning folder (`.claude-work/current/`, or its effort's folder under `.claude-work/efforts/`: PLAN, EXECUTION, REPORT, NOTES) into the archive as
the files stand, which may be stale. It makes no model call and no embedding,
and skips when nothing changed since the last archive. The next session start
reports the archived session as never extracted, and
`/synapse:extract-session` projects it. SessionEnd never runs after a crash or
a killed terminal.

The budget is 1.5 s, shared by all SessionEnd hooks, and a plugin cannot raise
it. You can, with `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS` (milliseconds) in
your environment or in the `env` block of your settings. `[archive] on_exit =
false` in `config.toml` turns the hook off.

`[extract] on_exit = true` (off by default) goes one step further: after a
successful archive, the hook starts a detached headless `claude -p` that runs
`/synapse:extract-session` on Sonnet and writes the notes without asking
(`synapse extract review` lists them). It costs money at every exit: about
$0.20 per session with a small archive, more with a large one. It uses your
normal Claude login, runs with hooks off, and never blocks the exit. Its log,
with the JSON result and `total_cost_usd`, is `<home>/state/extract-<id>.log`.
Needs `claude` on PATH and, as for any extraction, Ollama running and, in Obsidian mode, Obsidian running with the store's vault open (the extraction stops if `synapse vault verify` fails). SessionEnd
never runs after a crash or a killed terminal, so nothing starts then.

## Share with a team (optional)

A team shares Decisions, Patterns, and Facts, never session archives. The notes live
in a folder that reaches every member through a **git repo** (GitHub, GitLab,
a bare repo on a NAS) or a **synced folder** (Dropbox, iCloud Drive, SMB).
Each member builds a local index from it; the index is never shared.

One member creates the team (ask first; creating the remote repo is the
user's step):

```bash
synapse shared init acme --author alex --remote git@github.com:acme/synapse-notes.git
```

```bash
synapse shared init acme --author alex --path ~/Dropbox/acme-synapse
```

Push the first commit of a git team with `synapse shared push acme`. The
others join:

```bash
synapse shared join acme git@github.com:acme/synapse-notes.git --author sam
```

```bash
synapse shared join acme ~/Dropbox/acme-synapse --author sam
```

From then on:

- **Sharing** is `/synapse:share`: it scrubs each note (home paths become
  `~/`; secrets, emails, private IPs, host names, and device ids block it;
  session-local references such as a bare `#17` must be reworded), shows the
  result, adds only the notes the user approves, and asks before each push.
- **Receiving** is automatic: each session start runs a background pull and
  re-index (at most every 10 minutes) that never prompts for credentials and
  never makes the session wait. `synapse shared sync` does it by hand.
- **Recall and hints** include the team's notes, labeled `shared:<team>,
  <author>`, ranked by relevance with your own note first on a tie; a
  teammate's note never overrides your own decision.
- **Incoming notes pass the scrub gate too.** A teammate's note with a
  secret, an identifier, or text aimed at an agent is held back from your
  index; `synapse shared status` lists it.
- **Git identity:** commits in a git team carry your git name and email,
  like any commit you push.
- **Taking a note back:** `synapse shared retract acme "<note>" --reason
  "<why>"` moves it to `Retracted/`; every member's next sync drops it.
- `synapse share lint <folder>` checks a whole team folder, for example in
  the team repo's CI.

Per-team settings live under `[shared.<team>]` in `config.toml`: `stores`
limits which stores search the team, and `auto_sync = false` turns the
background sync off.

## What Synapse writes

| Location | What | Written by |
|----------|------|------------|
| `~/.claude/plugins/` | The plugin itself | Claude Code's installer |
| `~/.claude/settings.json` | `enabledPlugins`, `extraKnownMarketplaces` entries; `autoUpdate` only if the user turns auto-update on | Claude Code's installer and `/plugin` |
| `~/.claude/synapse/` | Config, stores (archives + `vectors.db`), venv, `state/` (which hints a session has seen, pruned after 7 days; the nudge hook's call counters, one small file per session, pruned after a day; each team's last sync), `shared/<team>/` (a git team's clone and every team's index), `launcher-cache` (the Python interpreter the hooks start, so a hook does not search for one each time; any `synapse` command and every hook can write it, doctor included) | `synapse setup`, `archive`, `extract`, `migrate`, `shared`, the hooks |
| A folder team's synced folder | `Decisions/`, `Patterns/`, `Facts/`, `Retracted/`, `.synapse-team.toml` | `synapse shared init`, `/synapse:share`, `synapse shared retract` |
| `<project>/.claude-work/current/` | `PLAN.md`, `EXECUTION.md` (a project that already has them, or when `synapse` cannot run) | The agent, during structured work |
| `<project>/.claude-work/efforts/<slug>/` | `effort.json`, `PLAN.md`, `EXECUTION.md`, `NOTES.md` (the default for new planning) | `synapse effort`, and the agent during structured work |
| The store's notes vault | `Sessions/`, `Decisions/`, `Patterns/`, `Facts/`, `Projects/` notes | `/synapse:extract-session` |

`~/.claude/synapse/` moves with `CLAUDE_CONFIG_DIR`, or anywhere with
`SYNAPSE_HOME`.

## Update

With [auto-update](#auto-update-optional-ask-first) on, Claude Code installs
new versions itself, and after a schema change step 2 below still applies.
With it off, new versions do not install and Claude Code shows no notice. To
hear of each release, watch the GitHub repo (Watch > Custom > Releases). To
update by hand, one command refreshes the marketplace and the plugin:

```bash
claude plugin update synapse@synapse
```

**Expected:** `Plugin "synapse" updated from <old> to <new>`, and `claude
plugin list` shows the new version. Then:

1. **Start new sessions** (restart Claude Code): running sessions keep the
   old rules, skills, and hooks.
2. **Run `synapse setup` once.** It changes nothing when the stores are
   current. After a release that changes the store schema (see
   [CHANGELOG.md](CHANGELOG.md)), it upgrades each `vectors.db` in place,
   writes a `vectors.db.bak-<date>` first, and keeps every vector, so
   nothing is re-embedded; until then, recall stops with a message that
   says to run it. A store shared by several machines (a synced folder)
   needs the new version on all of them before the upgrade: older versions
   cannot read an upgraded store.
3. **Run `/synapse:doctor`** to confirm.

New features that need setup of their own (a team, for example) are opt-in
and described above; an update never turns them on.

## Uninstall

```bash
claude plugin uninstall synapse@synapse
```

The rules, skills, and hooks stop loading. `~/.claude/synapse/` stays, because
it holds the user's archives, knowledge base, and team clones; deleting it is
the user's decision. A folder team's synced folder is the team's, and stays
too.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Rules do not load in a new session | Plugin disabled, `disableAllHooks`, or managed hooks only | `claude plugin list`; `/synapse:doctor` |
| `synapse: no Python 3.11+ found` | No suitable interpreter on `PATH` | macOS: `brew install python`; Windows: python.org installer, not the Microsoft Store |
| `CantActivateDocumentInPipeline` from `synapse` (Windows) | `synapse` was run from PowerShell; `bin/synapse` is a Bash script with no extension, so PowerShell treats it as a document | Run it from the Bash tool (Git Bash) |
| Hooks are slow or time out, mostly on Windows | Every hook starts bash and Python; antivirus scanning and a loaded machine make each start slow | `synapse doctor` (the `hook-launch` row) shows the time per start. Exclude the Python and bash programs from real-time scanning, and install Python from python.org instead of the Microsoft Store |
| `synapse:implementer` reports a browser or MCP check as Unverified, or says it has no such tool | Role agents have fixed tool lists without browser, web (except the researcher) or MCP tools, so they start small | Run that check in the main session, or brief a `general-purpose` agent, which has every tool. If your changes always need one MCP server, make your own role: copy the plugin's `agents/implementer.md` to `.claude/agents/`, change its `name:` field, add `mcp__<server>__*` to its `tools` line, change its "You have no browser, web, or MCP tools" rule, and tell Claude to use it. A copy gets no plugin updates, and Synapse's limits on helper dispatch do not apply to it |
| `error: DB not found` from recall | Setup has not run for this store | `/synapse:setup` |
| `cannot reach Ollama` | Ollama is not running | `ollama serve` |
| A team's notes never arrive | The background sync fails (credentials, network) | `synapse shared sync <team>` shows the git error; `/synapse:doctor` lists each team |
| `conflict copy, not indexed` | The sync service saved two versions of a note | Merge the copy into the original, then delete the copy |
| `is Obsidian running with the 'Synapse' vault open?` (Obsidian mode) | Obsidian closed or another vault open | Open the store's vault in Obsidian |
