# Architecture

Synapse is a Claude Code plugin that gives every session, in any project, the
same operating loop: plan, execute, archive, and extract, with prior knowledge
recalled in later sessions, on demand and automatically, and optionally
shared with a small team.

Instructions decide *when*; skills decide *how*; Python does the mechanics;
hooks enforce what instructions can only request.

---

## Session lifecycle

1. **Plan** (`/synapse:plan-session`). Explore the repos with batched reads and a
   sub-agent for cross-repo searches; run any session hooks the plan lists;
   `/synapse:recall` when the work resembles prior work. Write
   `.claude-work/current/PLAN.md` (strategy, constraints, Decision Log) and
   `EXECUTION.md` (the active task). New planning in a project with no
   planning files starts an effort folder, `.claude-work/efforts/<slug>/`; a
   project already on `current/` stays there. In a project with
   `.claude-work/efforts/`, each effort has its own folder,
   `.claude-work/efforts/<slug>/`, and the session takes one up with
   `synapse effort resume <slug>`: it reads that effort's files only.
2. **Execute.** Small, verifiable, localized steps, in waves of role-specific
   agents (implementation, verification, research, adversarial review).
   Frontier models plan; right-sized models execute. `EXECUTION.md` updates
   often; `PLAN.md` only for durable decisions.
3. **Emit** (every turn end). A Stop hook checks the user-facing message and,
   on a violation, forces one rewrite; its block reason carries the contract's
   directive, so no skill load is needed. `synapse:emission-contract` is the
   reference text (2.6.1: the per-turn load rule held only while fresh).
4. **Checkpoint** (`/synapse:checkpoint`, any time). Writes `## Resume` in
   `EXECUTION.md` and appends to the working `NOTES.md` (stated facts,
   patterns, decision rationale, open questions, deferred and blocked work)
   without ending the turn; idempotent. After it, `/clear` loses nothing
   and `/compact` is lossy. `synapse checkpoint --stamp` records the time.
   After `/clear` or a compaction, SessionStart adds a one-line pointer to
   the Resume section.
5. **Archive** (`/synapse:end-session`). The skill archives under a session ID
   such as `2026-05-01-1515`, writes `NOTES` from live context and the working
   `NOTES.md` that checkpoints filled, and runs extraction last in the same
   turn. It is the only path that captures what was in the model's context.
   As a failsafe for a session that ends without it, the SessionEnd hook
   (`synapse archive --auto --hook`, at exit, `/clear` and a `/resume`
   switch) copies `PLAN`, `EXECUTION`, `REPORT` and `NOTES` into the active
   store as `archive/<project>/<FILE>_<id>.md` as they stand, with no model
   call, in about 60 ms (`[archive] on_exit = false` turns it off).
6. **Extract** (last step of `/synapse:end-session`, or `/synapse:extract-session`
   on its own). The
   `synapse:extractor` sub-agent reads the archive on disk, without the
   conversation, and drafts Decision, Pattern, and Fact notes. With
   `[extract] accept = auto` (the default) the skill writes them without
   asking and `synapse extract review` lists them later; `accept = review`
   asks once first. `[extract] on_exit` (off by default) runs the same
   extraction detached after the SessionEnd archive. Facts the user stated reach it through NOTES
   `## User-stated facts`.
   Promoted notes and a Session note go to the vault; the archive and new
   notes are embedded; a `.processed/<id>.json` marker records the run.
7. **Recall** (`/synapse:recall`). Later sessions, in any project, query the
   active store's vector DB and get ranked snippets with source paths:
   pointers into the archive, not loaded context. A `UserPromptSubmit` hook
   also adds up to three such pointers to a prompt when something in the
   store scores at least 0.70, and a session-start note names archived
   sessions never extracted. Another session-start hook lists the project's
   active Facts from the DB (`synapse facts --hook`).
8. **Share** (`/synapse:share`, optional). Chosen Decisions, Patterns, and Facts pass
   a scrub gate and the user's approval, then go to a team folder (a git
   repo or a synced folder). Each member's sessions sync it in the
   background and index it locally, so teammates' notes join recall,
   labeled, with the member's own decisions winning a conflict.

`/synapse:workflow-recovery` sits outside the loop: when a background workflow dies,
it harvests finished agents' results from disk before anything is relaunched.

---

## Components

| Layer | Component | Role |
|-------|-----------|------|
| Package | `.claude-plugin/` | Plugin manifest plus a marketplace manifest, so the repo installs with one command at user scope |
| Instructions | `instructions/core.md` | Always-on rules (lifecycle, planning, validation, waves and model right-sizing, recall, team-note, and emission triggers), injected by a `SessionStart` hook; under 10,000 characters |
| Instructions | `instructions/platform-*.md` | Shell conventions for macOS or Windows, picked by the same hook from `uname` |
| Skills | `/synapse:plan-session`, `/synapse:end-session` | Session start/resume and archiving |
| Skills | `/synapse:recall`, `/synapse:extract-session` | Memory read and write; extraction holds the promotion gate |
| Skills | `/synapse:share` | Scrub, show, and share approved notes with a team; ask before each push |
| Skills | `synapse:emission-contract` | Reference text of the output contract the Stop hook enforces: directive, checked patterns, exemplars |
| Skills | `/synapse:workflow-recovery` | Salvage results from an interrupted multi-agent run |
| Skills | `/synapse:language-sweep` | Prose cleanup in strict ASD-STE100 or lite marketing-copy mode |
| Skills | `/synapse:setup`, `/synapse:doctor` | Provision the Synapse home; health and conflict report that changes nothing but the launcher's `launcher-cache` |
| Agents | `synapse:implementer`, `verifier`, `researcher`, `reviewer`, `scout`, `keeper`, `deputy`, `extractor` | Wave roles with their own models and tool limits (the keeper and the deputy live on between messages, see [Long-lived roles](#long-lived-roles); the extractor is dispatched by `/synapse:extract-session`, not by waves); each body carries the rules its job needs, because sub-agents do not receive the `SessionStart` rules |
| Hooks | `emission_check.py` (Stop) | Blocks a non-compliant final message once; the reason names the violations and carries the contract's directive (from `emission_patterns.json`); allows the stop on `stop_hook_active` or any internal error, which it logs to stderr |
| Hooks | `synapse gate --hook` (PreToolUse on Edit, Write, MultiEdit, NotebookEdit, Bash, PowerShell, and on Agent, Task, SendMessage; Stop) | Denies a hands-on call once per crossing at 5, 10 and 20 calls in a step when the context is at least `[gate] min_context` (0.5) of the window, naming the role to brief; the retry goes through and a dispatch, a person's prompt or a SessionStart (a compaction too) re-arms it; a hand-in (`prompts.is_machine`) does not, so between those a session that runs on hand-ins alone is denied at most three times. On Agent and Task, for a call made inside a `synapse:*` role agent, denies a dispatch outside the role's helpers (reviewer: scout, verifier; implementer: scout; deputy: the five wave roles), a `model` on the call, and more than `[agents] max_helpers` helpers; a `synapse:deputy` only for a main session on Opus or above, with rules of its own (see [The deputy](#the-deputy)); a config that `paths.settings()` rejects denies helper dispatch; calls with no `agent_type` and non-Synapse calls pass untouched. On Stop, blocks once at 60% and once at 90% of the window to ask for `/synapse:checkpoint` when `## Resume` is stale, and once while a dispatched sub-agent is still running (re-armed the same way), unless the final message names the wait and the agent, or an earlier one did and this one does not start with a claim of finished work; while only a `synapse:keeper` runs, only such a claim, or one that something is merged, is held. A project's `.synapse.toml` may override `[gate]` and `[nudge]` |
| Hooks | `synapse archive --auto --hook` (SessionEnd) | Failsafe for a session that ends without `/synapse:end-session`: copies the session's planning folder (`.claude-work/current/` or its effort's folder) into the store as it stands at exit, `/clear` and a `/resume` switch: no model call, about 60 ms inside Claude Code's shared 1.5 s SessionEnd budget; skips when nothing changed; `[extract] on_exit = true` then starts a detached headless extraction (off by default). A session on an effort taken from another checkout then syncs it back, within a time limit of its own; an unfinished sync is named at the next session start |
| Hooks | `synapse recall-hint` (UserPromptSubmit), `synapse pending --hook` and `synapse shared hook` (SessionStart) | Automatic recall hints, the extraction reminder, the count of notes automatic extraction wrote (`synapse extract review`), and the team sync (started in the background); all fail silently |
| Hooks | `synapse compact-guide --hook` (PreCompact) | Tells the compaction summary what to keep and drop; defers to the user's `/compact` text; never blocks; fails silently |
| Hooks | `synapse nudge --hook` (PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart) | Dispatch reminder after consecutive hands-on calls (below `[gate] min_context`; above it the PreToolUse gate denies instead); context-size nudge at 60% and 90% of the window (`[nudge] context_window`, else Claude Code's auto-compact point when its settings set a window (the window, capped at the model's, less a 33k buffer; `autocompact.py`), else the model-name rule: 300000 for 1M-window models (Fable, Opus 4.7 and later, any 5-series model), 150000 for older ones, lowered by the smallest auto-compaction `preTokens` seen in the session, kept in `context-<sid>.json`)), read from the transcript's tail; on a person's prompt, a one-line digest and, when the cache expired on a large context, the resume-time line; on a prompt that is only a machine's hand-in (`prompts.py`), neither, and the count stays; resume pointer after `compact` or `clear`; inside `synapse:reviewer`, at 2x and 4x `[nudge] calls` shell calls in a row, one line naming scout and verifier (silent once the helper cap is spent); inside `synapse:keeper` and `synapse:deputy`, at `[agents] keeper_context` or `deputy_context` tokens of that agent's own context and at each further quarter of it (5,000 tokens at least), one line asking it to write its state file and be replaced; once per session, after many implementer briefs of the main session, one line suggesting a `synapse:deputy`, or below Opus a switch to Opus (see [When to use one](#when-to-use-a-deputy)); after a `SendMessage` to an agent that waits for its own workers, one line saying so ([Waiting](#the-deputy)); after the main session starts an agent, or a session in the desktop app, the lines on [names](#names-of-agents-and-sessions); on a person's prompt in a session on an effort, once, [its name in the session's title](#the-effort-in-a-sessions-title). One process, no new matcher in 2.6.0; never blocks; no Ollama or DB; silent on any error |
| CLI | `bin/synapse` → `lib/synapse/` | On the Bash PATH from any folder: `where`, `setup` (incl. `--autocompact`), `doctor`, `archive` (incl. `--auto --hook`), `recall`, `recall-check`, `recall-hint`, `pending`, `facts`, `compact-guide`, `nudge`, `gate`, `checkpoint`, `extract` (incl. `upgrade`, `supersede`, `check-candidates`, `review`), `vault`, `share` (`scrub`, `lint`, `add`), `shared` (`init`, `join`, `sync`, `status`, `retract`, `push`), `backfill`, `migrate`; `lib/py.sh` finds Python 3.11+ |
| Resolver | `lib/synapse/paths.py` | The only code that decides locations: home, store, project, archive, DB, vault, the efforts folder and each session's effort binding |
| Efforts | `lib/synapse/effort.py`, `effort_migrate.py` | `synapse effort`: one folder per effort under `.claude-work/efforts/<slug>/` with a CLI-written `effort.json` (status); a per-session binding file in `state/` so the hooks and `synapse archive` and `checkpoint` use the session's effort; `migrate` splits a large `current/PLAN.md`. The SessionStart nudge prints the index of open efforts, derived from the `effort.json` files |
| Store | `~/.claude/synapse/stores/<store>/archive/<project>/` | Canonical session history |
| Store | `~/.claude/synapse/stores/<store>/vectors.db` | Schema v2: sqlite-vec vectors with project/type/status metadata filtered inside the search, an FTS5 keyword index, `nomic-embed-text` via Ollama, cosine distance, store-relative source paths, supersession status |
| Store | The store's notes vault (an Obsidian vault, default `Synapse`, or a plain folder) | Flat folders: Sessions, Decisions, Patterns, Facts, Projects |
| Team | A team's notes folder (a clone under `~/.claude/synapse/shared/<team>/`, or a synced folder) | `Decisions/`, `Patterns/`, `Facts/`, `Retracted/`: the scrubbed notes members share |
| Team | `~/.claude/synapse/shared/<team>/vectors.db` | Each member's local index of the team folder, rebuilt by content hash; never shared |
| Evals | `evals/`, `tools/run-bench.sh`, `tools/eval-report.py` | A `claude plugin eval` suite run with and without Synapse; run on demand, never in CI |
| Runtime | Claude Code, auto mode | Controls live in the harness instead of permission prompts |

**Stores.** One global store (`main`) by default. A project can opt into
another with a `.synapse.toml` at its root (`store = "<name>"`), and
`SYNAPSE_STORE` overrides both for a session. A store keeps its archive, vector
DB, and vault together, so splitting a project splits all three. Teams
(`[shared.<team>]` in `config.toml`) are searched alongside the stores they
list, or every store by default.

---

### Names of agents and sessions

Each agent and session a lead starts is named `<workstream>: <objective>`, each part one to
about four plain words: the same words for one workstream in agent descriptions, session
titles, state file names and folders, no letter or number labels, and a number for a run
that is repeated or replaced (`tool-load (2): deny rules`). `core.md`, the `deputy` and
`keeper` bodies and step 7 of `/synapse:plan-session` say so. It is suggested, never
enforced: `nudge.py` adds at most one line per call, once per session each, when a name
lacks the shape (a colon and a space, or a full-width colon, and before it a word of three
letters, of two without a digit, or a CJK character) and
when an earlier call had the same name. It reads `description` of `Agent` and `Task` and
`title` of the desktop app's `start_session`, only in the main session, after a successful
call, and not for a session that is only offered or proposed. `[nudge] names = false`
turns both lines off.

### The effort in a session's title

A session on an effort gets the effort's name in front of the title that Claude Code or the
desktop app gave it: effort `shipper-api-overhaul`, title "Fix the retry logic" becomes
"shipper api overhaul: Fix the retry logic". The name is the slug with spaces, cut at a word
to 24 characters. The desktop app passes the title in the hook input. The command line passes
only a name someone set, so for a generated one the hook takes the last `ai-title` line from
the tail of the transcript. `nudge.py` returns it as `sessionTitle` from the `UserPromptSubmit` hook,
on a person's prompt only, with no text for the model (Claude Code 2.1.94 or later).

It happens once per effort. The session's binding file then holds `titled`, so later prompts
read nothing more for it. Within the same session, a name you or the app set later is left
alone, when the session takes up the same effort again and when it changes effort:
`context-<sid>.title` in `state/` remembers the name the title carries for the effort, and a
title that no longer starts with it was renamed. A fork or `/clear` starts a new session,
which knows nothing of that. A change of effort otherwise replaces that name. A title that
already names the effort (`tool-load: deny rules` on `tool-load`, or the effort's name alone)
is not prefixed. In a new session, another effort's name in front is replaced only when it is
written exactly as Synapse writes it. A session with no title yet waits for one, for three
prompts per effort at most (`claude -p` never has one). The marker is kept for 90 idle days,
the session's other files for 7. `[nudge] title = false` turns it off.

## Efforts across checkouts

Each checkout of a repository, the main one and every linked worktree, has its
own `.claude-work/`. Linking one into another does not work: in auto mode Claude
Code prompts for every write whose path resolves outside the working directories
([permissions](https://code.claude.com/docs/en/permissions), "Writes through a
symlink"; Windows junctions too), and its worktree isolation refuses a write to
the main checkout's real path
([worktrees](https://code.claude.com/docs/en/worktrees)). A keeper or deputy
stops at its first write, its state file. `synapse doctor` warns about a linked
`.claude-work`, `current/` or `efforts/`.

So an effort is copied: `synapse effort take <slug> [--from <checkout name>]`
copies an open effort from another checkout into this one, marks the source as
in use here and binds the session. A checkout with no `.claude-work` is told at
session start which efforts the others hold. A source is in use only while the
holder has the open copy. Changes go back at `synapse effort return [<slug>]`
(which also clears the mark and retires the local copy), at `synapse checkpoint
--stamp` and at session end (only the effort the session is on, and within a
time limit, so `return` is the reliable way). A file deleted in the copy stays in the source, and
the sync names it. `done` or `cancel` on a taken copy also closes the source; it
refuses when the source has file changes of its own, and in the source it refuses
while the effort is in use elsewhere. When a file changed on both sides, nothing
is written and the files are listed. Planning files are git-ignored: deleting a worktree before the
return loses what was not synced.

---

## Cache lifetime of the role agents

`synapse:implementer`, `verifier`, `keeper` and `deputy` set
`experimental: cacheTtl: 1h` in their frontmatter. These roles wait on builds,
tests and workers for longer than the 5 minutes a sub-agent's prompt cache lasts
by default, and then pay to write nearly their whole context again. The other
roles rarely wait that long, and a 1-hour write costs more (2 times the input
price against 1.25), so they keep the default. It needs Claude Code 2.1.248 or
later and is ignored on usage credits. The user setting `subagentPromptCacheTtl`
and the environment variable `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL` override
it. The block is experimental and `claude plugin validate --strict` does not
check it; `tests/test_agents.py` does.

## Long-lived roles

`synapse:keeper` owns one repetitive stream (a tracker, a running log, a merge
queue) for as long as the session needs it. `synapse:deputy` runs one workstream
([below](#the-deputy)) with the same lifecycle. Every other role reports once and
is done. The facts below were seen live on Claude Code 2.1.314;
`tools/live-check-keeper.sh` repeats the check.

**Going on.** A finished sub-agent is not gone. `SendMessage` to its id starts
it again with its whole conversation, model, tools and hooks (`agent_type` and
`agent_id` stay the same). It reads the text as a message from its coordinator.

**What a message costs.** Each time the keeper ends a turn, Claude Code hands its
last message to the lead, which starts a turn there that re-reads the lead's
whole context. No setting or wording avoids that (an empty message is refused),
so the number of messages decides the cost:

- *Batch.* One message with a wave's updates costs one hand-back. So do several
  messages sent while the keeper works: it reads them at its next tool call.
- *Send early.* A hand-back that arrives while the lead still works joins that
  turn and starts none.
- *Ask for nothing.* The keeper answers `No change.` when all went as asked.
- A file of updates that the keeper reads when woken saves no hand-back and costs
  the lead a call per update; use a path for long content only. A keeper that
  never ends its turn and polls such a file would show as running all the time.

**State file.** `keeper-<stream>.md` in the lead's planning folder (its effort's
folder, or `.claude-work/current/`); the lead names the path in the brief. It
holds the brief with its permissions, the last update applied, open items and
unanswered questions, and what a newcomer would get wrong. It is written after every
message and after each step that cannot be undone, work first: after a crash
the record is ahead of the file, never behind, and since updates are keyed by
item, sending the last batch again changes nothing. A merge is the exception: it
is noted before it starts, so that a fresh keeper knows an open one as its
predecessor's. The archive does not copy the file; it stays in the planning
folder, so replace or drop a keeper before you close its effort.

**Context cap.** An agent cannot see how large its context is. A Synapse hook
can: `nudge.py` runs after the keeper's shell and edit calls, reads the newest
usage in the keeper's own transcript, and at `[agents] keeper_context` (60,000
tokens) adds one line that asks for the state file and a replacement. If the
hook does not run, the body's own limit of 25 messages stands in. Why 60,000:

- The keeper's cached context expires after an hour, or after 5 minutes where
  [that setting](#cache-lifetime-of-the-role-agents) does not apply. After a
  longer pause the next message writes all of it again, so each message costs in
  proportion to the keeper's size.
- A fresh keeper starts at about 8,000 tokens, reads its state file and goes on
  with the next batch in the same dispatch. A replacement is cheap; a large
  context is not.
- In the live checks a message added about 1,000 to 3,000 tokens, so 60,000
  leaves room for some 20 to 40 messages, or for a long record. A much lower cap
  would replace a keeper with a long record every few messages.

**Replacement.** At the cap the keeper finishes the message in hand and ends its
report with `Replace me: …`, which names the state file. Nothing has to happen
at once: when the next batch is due, the lead sends it to a fresh keeper with
"Resume from" that path. The record wins where the file disagrees with it. The
old keeper applies nothing more, so the record keeps one writer.

**Permissions.** They come from the lead's brief and messages. A fresh keeper
reads them from the `## Brief` section of the state file, which holds the lead's
words; no other text grants one. Whoever can edit that file can change them, so
it belongs in the planning folder, and a lead that doubts it can say the
permissions again in the dispatch.

**Merge queues.** A merge happens in the checkout, so one other writer there is
enough to lose work: `git merge --abort` drops changes that someone staged after
the merge began. The keeper looks before the merge and again before it commits
or aborts, and stops when it sees a change that is not its own. That leaves the
moment between the look and the command, so give it a checkout that nobody edits
meanwhile.

**The wait gate.** An idle keeper is not in `background_tasks`, so it holds
nothing back. While only a keeper works, an ordinary answer passes, because the
keeper reports a failure on its own (`SIDE_ROLES` in `gate.py`); a message that
calls the work finished, or says that something is merged or landed, is still
held once per user prompt or dispatch, also when an earlier one named the wait.
That is a wording heuristic, like the rest of the gate. `SendMessage` does not count as a
dispatch.

### The deputy

A large session drowns in detail when every worker's report, fix round and new
brief goes through its context. `synapse:deputy` takes one workstream out of it:
it briefs the wave roles, checks their results, runs the fix rounds, and tells the
lead of milestones, deliverables and blockers only. The judgment sits in the deputy
(Opus, fixed), the labor in its workers (Sonnet and Haiku, as in their files).
What follows was seen live on Claude Code 2.1.314, headless, in the interactive
terminal and in the desktop app; `tools/live-check-deputy.sh` repeats the main path,
headless.

**Nesting.** Claude Code allows three layers of sub-agents below the main session,
which is what this needs: deputy, then implementer or reviewer, then scout or
verifier. The third layer has no Agent tool, and none of Synapse's needs one there.
With `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1` the deputy has no workers; it then
stops and says so instead of doing their work on Opus.

**Waiting.** Several Agent calls in one message run in parallel. How they return depends
on where the session runs, so the role body covers both ways, and the lead is woken
once in each, by the deputy's last message:

- Headless and in the desktop app the calls block, and the deputy goes on when all have
  returned.
- In the terminal they return at once by default. The deputy ends its turn; Claude Code
  wakes it for each worker's result, and hands the lead nothing until the deputy stops
  with no worker running. That costs the deputy one request per worker instead of one
  per wave. With `CLAUDE_CODE_FORK_SUBAGENT=0` and `run_in_background: false` the calls
  block there too.

What does not work is `run_in_background: true` in a headless or SDK session: the
deputy's turn ends (a wake), and each worker's result then goes to the lead (a wake
each) and never to the deputy. The hook refuses it everywhere. In the desktop app a
nested Agent call has no such parameter, and a sub-agent that ends its turn while a
worker runs is made to hand back at once; the worker's result then goes to the main
session. So background workers stay banned. A worker resumed with `SendMessage` runs
in the background too, and outside the dispatch count, so a deputy may message only
`main`, and each fix round is a new worker with the failure in its brief. A message to
`main` reaches the lead while the deputy works on, so a milestone does not stop the
workstream. A workstream without milestones wakes the lead once.

A message to the deputy waits. An agent whose own Agent calls are open reads none
until they have returned (three local desktop sessions, 2.1.355 to 2.1.358: of 156
delivered messages to blocked deputies, 155 arrived within 5 s after the last call
returned, none before). One that comes while a round is being started also cancels the
calls not yet started. So after the main session's `SendMessage` is queued, `nudge.py`
reads the target's transcript. If the newest answer has Agent calls without a result,
one line says for how many agents it waits, that the message is not yet received, and
names the running workers with their ids, so that a change to running work can go
there too. It never blocks, checks no role, and is silent in the terminal, where by
default calls return at once (they block in the desktop app and headless). Two limits:
a send as a round starts can draw no line, and a message to a worker that has just
finished resumes it in the background, with its report going to the main session.

**Who may have one.** Only the main session, and only on Opus or above (Fable,
Mythos). The lead still judges what a deputy brings back, and Synapse leaves that to
a frontier model. The hook (`gate.py`, 5) decides at the dispatch:

- It reads the model from the hook input, which carries it from Claude Code 2.1.345
  on. Before that it waits for the transcript entry of this very tool call, which
  Claude Code writes about 0.1 s after the hook starts. The newest entry before it is
  no answer: on a first turn there is none, and after a `/model` switch it names the
  old model.
- Below Opus the reason says to brief the roles directly, and suggests a switch of the
  session to Opus. Only one Synapse line per session suggests that: this one or the
  nudge's ([below](#when-to-use-a-deputy)). It is left out when the config would refuse
  the deputy on Opus too.
- A model it cannot tell (an unknown name, no transcript, an error) is refused too.
  Synapse's hooks otherwise let a call pass when they cannot decide. Here a wrong
  refusal costs a retry or a wave without a deputy, and a wrong pass breaks the one
  rule the hook exists for.
- It looks a second time at each of the deputy's own dispatches, at the model of the
  lead's newest answer. That stops one whose lead was switched down meanwhile: it
  reports a blocker and can go on once the lead is back on Opus. It also stops one that
  no Agent call started, such as a skill with `agent: synapse:deputy`. (A workflow script
  can start one without the hook too, but its agents have no Agent tool, so it stops at
  once.) When the lead's model cannot be told here, the dispatch passes only if the first
  look has allowed a deputy in this session.
- `model` on the dispatch may be only `opus`, so a Fable lead does not get a Fable
  deputy. `isolation` is refused: a deputy is a sub-agent, never a side session, and its
  state file must outlive it, which one in its own worktree would not.
- A hook that Claude Code stops at its timeout (10 s) lets the call pass, so the wait for
  the transcript entry ends after 3 s, with a refusal.

**The workers' models.** A deputy passes no `model`, with one exception: `opus` for an
implementer whose task failed verification twice, or for a concrete reason known at the
start. The hook wants that reason in the brief, on a line that starts with `Why Opus:`.

**Limits.** One deputy may make `[agents] deputy_dispatches` (30) dispatches; at the limit
the hook tells it to write its state file and ask to be replaced, so a loop reaches the
lead. A task that fails twice on Sonnet and once on Opus is a blocker, not a fourth try.

**Context cap.** `[agents] deputy_context`, 120,000 tokens. Two coordinators in earlier
large sessions, general-purpose agents on Opus, grew by 20,000 to 34,000 tokens per
dispatch, and in 8 of 10 waves their cache (5 minutes then) had expired while they waited,
so the next request wrote the whole context again at 1.25 times the input price. A wave costs in
proportion to the deputy's size, and a replacement costs a new start, its reading, and
two turns of the lead. With those numbers the cost per wave is nearly flat from 80,000
to 150,000 tokens and rises above that. Within the flat part, higher is better, because a
new deputy lost what the state file does not say; 120,000 keeps it for some 5 to 11
waves, and stays near the minimum also when waves are small. A very low cap only
costs: at 17,000 in a live check, a fresh deputy reached it while it read its way in.

**Replacement and running workers.** Where the dispatches block, no worker runs at the
cap: the deputy sees the line only after they have returned. In the terminal some may;
it dispatches nobody, waits for them and records their results before it ends with
`Replace me:`. It lists each worker under `## Running` in the state file before it
dispatches it, for the case that it dies in between. Stopping a deputy stops its workers
with it (seen headless), so none is left behind; the next deputy looks at the files of
each worker listed there and has the rest finished, instead of starting the task again.
The line calls itself a routine handover, and only a milestone, a question or a blocker
may stand above it: in one live run a lead that got the open failures with it stopped to
ask the user instead of starting the next deputy.

**The wait gate.** A running deputy carries the session's own work, so it is not in
`SIDE_ROLES`: the lead is asked once to name the wait, and may not call the work done.

### When to use a deputy

A deputy costs its own start and its own reading on Opus. It saves the lead every report,
verification and fix round of the workstream, each of which would re-read the lead's
whole context. In a small session that costs more than it saves, so direct briefs are the
default. The estimates behind the numbers, which are not measurements: under a Fable lead
a deputy pays from about 5 worker events on (a brief, a report, a verification or a fix
round is one each); under an Opus lead from about 10 to 15, and only when the lead's
context is above about 100,000 tokens, because there the lead and the deputy cost the same
per token and only the lead's larger context makes the difference.

**At plan time** the rule in `core.md` decides: a deputy for a workstream of 5 or more
verified briefs (10 from an Opus lead) or repeated fix rounds, or one for each of 3 or more
workstreams of several briefs that run at once, 3 or 4 at a time at most. The 5 and the 10
count briefs, not worker events, so they lie above the estimates: a plan is a guess, and a
deputy that was not needed costs more than one that comes late. The rule for 3 or more
workstreams is not a cost rule: each stream may be too small to pay for its deputy, but the
reports of all of them would interleave in the lead, which has to keep them apart. The rule names no context size, because a lead that plans has a
small context whatever comes: in the replay below, every session that briefed more
implementers than the rule leaves to it was past 130,000 tokens by then. Step 7 of `/synapse:plan-session` has the questions for the
estimate. Implementation does not go to a separate app session unless the user asks: one is
hard to steer, can change the same files, and makes the user track which session holds what.

**While the work runs** the nudge hook adds one line when the plan was too small. A hook
cannot see workstreams. What it sees, and how it uses it:

| Signal | Use |
|-|-|
| The lead's successful dispatches of `synapse:implementer` | Counted. A fix round is a new brief, so it counts. The line comes with the first one past `[nudge] deputy_after_fable` (5) or `deputy_after_opus` (10): the work went on after as many briefs as the rule leaves to the lead |
| Its dispatches of verifier and reviewer | Not counted: a small change that is reviewed often is no workstream |
| Hand-ins (`prompts.is_machine`) | Not counted: whether a result arrives as one depends on where the session runs, and it names no role |
| The lead's model, from its newest answer | Which number applies. Below Opus the line suggests, for the user, a switch to Opus. A name that tells no family draws nothing |
| The lead's context | At least `[nudge] deputy_min_context` (100,000), on every model: six small tasks in a small session are no workstream. A size that cannot be read, as right after a compaction, draws nothing, unless the setting is 0 |
| A deputy that `gate.py` allowed in this session | No line: the lead knows the role |
| A checkpoint that Synapse asked for in this turn and that is not written yet | No line now; it comes with a later brief, once the checkpoint is written, a prompt or hand-in starts a new turn, or the context is compacted |

The line comes at most once per session, also over a compaction or a resume, and never in
a sub-agent. It is worded as a condition ("if one workstream still has several briefs
ahead") and as advice to the lead, not news for the user, because the count can be wrong
both ways:

- It can come in a long session of small, unrelated tasks, or for one wide wave with
  nothing after it.
- It misses fix rounds sent to a finished implementer with `SendMessage`, briefs to a
  `general-purpose` agent, and the work the lead does itself.
- A session whose files in `state/` were pruned after 7 idle days starts again at zero.

In a one-off replay (its script is not in this repository) over the 140 main sessions on one
machine that had dispatched agents, the defaults draw the line in 17. In 15 of them the lead briefed more implementers after it,
in 13 at least three more. Counting verifiers and reviewers too would draw it in 26: 4 of
those had fewer than 5 implementer briefs, and in 7 none followed. The replay leaves out
the hold for a checkpoint. It shows when the line comes, not that a deputy would have cost
less.

---

## Operating principles

**Memory**

- Archives are canonical; the vault and the vector DB are regenerable projections.
- Deterministic mechanics in Python, judgment in skills. Scripts never decide what matters.
- Conservative promotion. A Decision must be a choice, carry rationale, stay
  durable, and be non-obvious. A Pattern must transfer across projects and condense.
  A Fact must come from the user, be absent from the code, and change what
  an agent does.
- Idempotency everywhere: content-hash chunk dedup, `.processed` markers,
  always-replace for edited notes.
- Fail loud: encoding errors, embedding-model mismatches, and unreachable
  services error out rather than write bad data.
- Local by default: no egress beyond Claude Code itself, except the
  one-time `sqlite-vec` download from PyPI during setup. With a team, only
  the notes the user approves leave the machine, through the team's git
  remote or sync service, and teammates' notes pass the same scrub gate on
  the way in.
- Recall results are navigation, not context.

**Execution**

- Plan first; explore and reuse existing patterns before introducing new ones.
- Smallest localized change; no unrelated refactors or scope growth.
- Every change carries a run path, an expected outcome, and a failure signal.
- Token discipline: no re-reading unchanged files; conclusions cached in `PLAN.md`.
- When blocked: re-evaluate assumptions, search alternatives, simplify, log the blocker.

**Orchestration**

- Batch parallel tool calls during exploration.
- Sub-agents for bounded investigations; waves of role-specific agents for
  implementation, verification, research, and adversarial review.
- Right-size the model to the wave: frontier for planning, cheaper for execution.
- Move controls into the harness, then remove permission prompts (auto mode).

**Output**

- Keep style constraints out of the reasoning context.
- Keep the output contract out of the context until it is needed: the Stop
  hook's block reason carries it, only when a message breaks it.
- Enforcement over instruction: a rule the model reads decays within a
  session (2.6.1 measured the per-turn skill load at 5 of 91 turns, all
  early); a hook gate holds. The Stop hook carries the emission contract,
  the PreToolUse gate denies the hands-on call the rules only discouraged,
  and the Stop gate asks for the checkpoint the nudge only suggested.
- A per-turn skill load is one extra full-context request per turn, a cost
  anti-pattern; rules the model must see every turn go into the hook's block
  reason or a one-line prompt digest, not a skill.
- Tail-end work (archive, extraction) runs from hooks and the CLI, not from
  the model's memory of a rule: SessionEnd archives, extraction writes by
  default and lists for review.

---

## Operating loop

The execution loop repeats per wave inside a session; the memory loop closes
across sessions when `vectors.db` feeds the next `/recall`.

```mermaid
flowchart TD
    classDef hook fill:#fdebd0,stroke:#b7791f,color:#1a1a1a
    classDef model fill:#dbe9ff,stroke:#2b6cb0,color:#1a1a1a
    classDef agent fill:#e9ddff,stroke:#6b46c1,color:#1a1a1a
    classDef cli fill:#d9f2e6,stroke:#2f855a,color:#1a1a1a
    classDef store fill:#efefef,stroke:#555555,color:#1a1a1a

    subgraph L["Who acts"]
        direction LR
        LH["hook (no model call)"]:::hook ~~~ LM["main session (the model)"]:::model ~~~ LA["sub-agent"]:::agent ~~~ LC["synapse CLI"]:::cli ~~~ LS[("store")]:::store
    end

    subgraph S["Session start · SessionStart hooks"]
        SS["session_start.sh<br/>injects instructions/core.md + platform notes"]:::hook
        SP["synapse pending · facts · shared · nudge<br/>unextracted archives? user-stated facts,<br/>team sync due? resume pointer (## Resume)"]:::cli
    end
    L ~~~ S
    SS --> SP

    subgraph U["Every prompt · UserPromptSubmit hooks"]
        HT["synapse recall-hint<br/>embeds the prompt (first 1,000 chars) with Ollama,<br/>queries vectors.db, adds 'Synapse recall (automatic)'<br/>when a note scores above the threshold"]:::cli
        NU["synapse nudge<br/>context size, checkpoint reminder"]:::cli
    end
    SP -- "turn 1" --> HT
    HT --> NU

    subgraph P["Plan · main session"]
        PS["/synapse:plan-session<br/>read PLAN.md + EXECUTION.md (## Resume),<br/>run ## Session hooks, explore in parallel"]:::model
        RQ{"Resembles prior work?<br/>the model decides from the rules' triggers<br/>('last time', same area, a prior decision)<br/>or from a hint it just received"}:::model
        RC["/synapse:recall → synapse recall<br/>ranked snippets + source paths"]:::cli
        PF["Write PLAN.md + EXECUTION.md<br/>steps with roles: main or a sub-agent"]:::model
    end
    NU -- "structured task" --> PS
    PS --> RQ
    RQ -- yes --> RC
    RQ -- no --> PF
    RC -- "read only the sources worth it;<br/>paraphrase, cite the path" --> PF

    subgraph X["Execute · per step"]
        BR["Pick the next step; a brief if it is not main:<br/>goal, files, done condition, ruled out,<br/>run path, attempt limit"]:::model
        HO["Hands-on calls<br/>(a handful, main session)"]:::model
        GT{"PreToolUse gate · synapse gate --hook<br/>6th hands-on edit above the<br/>context threshold?"}:::hook
        PT["PostToolUse nudge · synapse nudge --hook<br/>context marks 60% / 90% of the compaction point"]:::hook
        WV["Wave of role agents<br/>synapse:implementer · verifier · researcher ·<br/>reviewer · scout — one writer per file set<br/>synapse:keeper — one stream, kept by message<br/>synapse:deputy — one large workstream, briefs the others"]:::agent
        VL{"Claim verified?<br/>run its validation once; read the diff<br/>only when report and run disagree"}:::model
        FB["Re-evaluate, simplify,<br/>log the blocker in PLAN.md"]:::model
        UP["Log the result in EXECUTION.md;<br/>durable decisions to PLAN.md"]:::model
        CK["/synapse:checkpoint<br/>## Resume in EXECUTION.md, NOTES.md,<br/>synapse checkpoint --stamp; then continue"]:::model
        PC["PreCompact · synapse compact-guide --hook<br/>when Claude Code compacts:<br/>tells the summary what to keep"]:::hook
    end
    PF --> BR
    BR -- "more than ~5 calls or 3 files" --> WV
    BR -- "a handful of calls" --> HO
    HO -- "each Edit / Write" --> GT
    GT -- "deny: names the role to brief" --> WV
    GT -- allow --> PT
    PT --> VL
    WV -- "report = a claim" --> VL
    VL -- no --> FB
    FB --> BR
    VL -- yes --> UP
    PT -. "60% / 90%" .-> CK
    CK --> BR
    PC -. "after compaction: ## Resume + planning files" .-> BR

    subgraph E["Every turn end · Stop hooks"]
        DR["Final message"]:::model
        SH{"emission_check.py<br/>contract violated?"}:::hook
        EC["Rewrite with the rules<br/>in the block reason (once)"]:::model
        SG{"synapse gate --hook<br/>agent running, wait not named? checkpoint overdue?<br/>Artifact links → ARTIFACTS.md"}:::hook
        DN{"Session done?"}:::model
    end
    UP --> DR
    DR --> SH
    SH -- yes --> EC
    EC --> SH
    SH -- no --> SG
    SG -- "wait, or checkpoint first" --> CK
    SG -- clear --> DN
    DN -- "no: next prompt" --> HT

    subgraph C["Close · one turn"]
        ND["/synapse:end-session"]:::model
        NO["Write NOTES_ID.md from live context:<br/>user-stated facts, rationale, open questions, pivots<br/>(the extractor cannot see the conversation)"]:::model
        AR["synapse archive<br/>PLAN, EXECUTION, NOTES, ARTIFACTS → archive/"]:::cli
        XS["/synapse:extract-session · same turn"]:::model
        XA["synapse:extractor reads the archive on disk,<br/>proposes Session, Decision, Pattern, Fact specs"]:::agent
        AC{"[extract] accept"}:::model
        WR["synapse vault create-note per spec<br/>synapse extract embed-note · embed-archive"]:::cli
        FS["SessionEnd hook · synapse archive --auto<br/>failsafe: 2 s, no model call"]:::hook
    end
    DN -- yes --> ND
    ND --> NO
    NO --> AR
    AR --> XS
    XS --> XA
    XA --> AC
    AC -- "auto: write, list for synapse extract review" --> WR
    AC -- "review: ask once" --> WR
    DN -- "exit without end-session" --> FS
    FS -. "next SessionStart: pending note" .-> SP

    subgraph M["Store · synapse where"]
        ARC[("archive/PROJECT/<br/>PLAN_, EXECUTION_, NOTES_, ARTIFACTS_")]:::store
        VT[("Notes vault<br/>Sessions · Decisions · Patterns · Facts<br/>the Session note carries the Artifact links")]:::store
        DB[("vectors.db<br/>sqlite-vec + nomic-embed-text<br/>chunk text, embedding, full-text index")]:::store
        BF["synapse backfill · migrate<br/>older stores and vaults"]:::cli
    end
    AR --> ARC
    FS --> ARC
    ARC -- "read" --> XA
    WR -- notes --> VT
    WR -- chunks --> DB
    BF --> DB
    DB -. "semantic query" .-> RC
    DB -. "nearest notes" .-> HT
    DB -. "synapse facts --hook" .-> SP
```

The colours mark who acts: a hook (no model call), the main session, a
sub-agent, the `synapse` CLI, or a store. The emission check fires at every
turn end, not only at session close, and the Session note is written on every
extraction. Team sharing is not drawn: approved notes go to a team folder that
every member indexes next to their own store.

---

## Repository layout

```
.claude-plugin/   plugin.json, marketplace.json (this repo is its own marketplace)
instructions/     core.md, platform-macos.md, platform-windows.md (each under 10,000 chars)
agents/           implementer, verifier, researcher, reviewer, scout, extractor (synapse:<role> sub-agents)
hooks/            hooks.json (SessionStart, UserPromptSubmit, PreCompact, PreToolUse, PostToolUse, Stop, SessionEnd),
                  session_start.sh, context/*.json, emission_check.py, emission_patterns.json
bin/synapse       CLI on the Bash PATH: where, setup (incl. --autocompact), doctor, archive (incl. --auto --hook),
                  recall, recall-check, recall-hint, pending, facts, compact-guide, nudge, gate, checkpoint,
                  share, shared, extract (incl. check-candidates, review), vault, backfill, migrate
lib/              py.sh (finds Python 3.11+), synapse/ (resolver + memory pipeline)
skills/           plan-session, checkpoint, end-session, recall, extract-session, share, emission-contract,
                  workflow-recovery, language-sweep, setup, doctor
templates/        PLAN.md, EXECUTION.md, NOTES.md
tools/            build_context.py (rebuilds hooks/context from instructions/),
                  run-evals.sh (guarded eval runner), run-bench.sh (with vs without Synapse),
                  eval-report.py, build_eval_home.py, live-check-share.sh, live-check-extract.sh,
                  live-check-compact.sh, live-check-nesting.sh, live-check-keeper.sh, live-check-deputy.sh, context-cost.py (cost share per transcript),
                  emission-stats.py (Stop-hook verdicts), usage-report.py (cost and behavior of
                  multi-agent work per week, all sessions)
tests/            unit tests (python -m unittest discover -s tests)
evals/            claude plugin eval suite with a no-plugin baseline (core loop, role agents,
                  triggers, teams; run locally, results gitignored)
docs/             architecture.md, design/packaging.md, design/v2.md
examples/         real PLAN/EXECUTION files from a mature project
```

---

## V2 status

V1 enforced the output contract with a hook but left recall, extraction, and
role selection to instructions. V2 took each seam below in a measured slice
([plan and results](design/v2.md)); the last column is what could come next.

| Seam | Today (2.7) | Further option | Trade-off |
|------|------------|-----------|-----------|
| Recall triggering | **Done in V2 slice D:** a `UserPromptSubmit` hook adds up to three hints scoring ≥ 0.70, once per session, failing silently | Per-project thresholds | Calibrated on the author's store: 0 of 24 unrelated prompts hinted |
| Extraction | **Done in V2 slice D, 2.7.0:** a session-start reminder lists archived sessions never extracted; `/synapse:end-session` runs extraction last, writing notes by default (`[extract] accept = auto`) for `synapse extract review`; a SessionEnd hook archives as a failsafe | Detached extraction after exit (`[extract] on_exit`, shipped off; macOS verified, Windows not) | Nothing is forgotten silently; notes written without asking are listed for review |
| Role orchestration | **Done in V2 slice C:** six plugin agents with per-role models, tool limits, and their own rules; measured with an eval suite | Hooks that route work to a role | Right-sizing is config; agent files to maintain |
| Memory hygiene | **Done in V2 slice 1:** `synapse extract supersede` marks the old decision in the DB and its front matter; recall hides it by default. **2.5.0:** extraction recalls every candidate by concept and proposes `supersedes` or a duplicate for hits ≥ 0.70 | Find conflicts among notes already active | Fewer near-duplicate decisions left active |
| Retrieval | **Done in V2 slice 1:** hybrid keyword + vector with reciprocal rank fusion; exact, case-insensitive filters inside the search | Tuned chunking; a cross-encoder re-ranker | Measured with `synapse recall-check` |
| Memory scope | **Done in V2 slice E:** optional teams share Decisions and Patterns through a git repo or a synced folder, behind a scrub gate and per-note approval, with provenance and local-first ranking | Encryption, access control beyond the git host's | Team leverage; a leak cannot be unshared from teammates' clones. **Gate:** the share step scrubs paths, secrets, identifiers, and session-local references (bare `#17`, "Wave B", "this session"), and sync re-checks every incoming note |
| Evaluation | **Done in V2 slice A:** a `claude plugin eval` suite (core loop, role agents, triggers, teams) run with and without Synapse by `tools/run-bench.sh`, reported by `tools/eval-report.py` ([V2 plan](design/v2.md)) | Evals in CI; more cases per seam | Each run costs money; benchmark upkeep is real work |
| Cost | **Done in 2.5.0:** the main session conducts and roles work (more than about five tool calls or three files go to a role); extraction runs in a fresh context as `synapse:extractor`; a PreCompact hook guides the compaction summary; `tools/context-cost.py` measures the baseline ([design](design/cost-sweep.md)). **Done in 2.6.0:** continuation assist: `/synapse:checkpoint`, a resume pointer after `/clear` or compaction, a context-size nudge and a resume-time line in the nudge hook ([design](design/continuation-assist.md)). **Done in 2.6.1 and 2.7.x:** the Stop hook carries the emission contract (no per-turn skill load; `tools/emission-stats.py` counts its verdicts); a PreToolUse gate denies hands-on calls at 5, 10 and 20 above half the window; the Stop hook asks for a checkpoint at 60% and 90%; the window is Claude Code's auto-compact point, the setting less 33k (`autocompact.py`) | Per-project windows; a checkpoint eval case | Smaller main context; one more agent file to maintain |

Closed since V1: v1.5 merged the instruction files and split out the platform
conventions; v1.6 packaged Synapse as a user-scope plugin with a global store
([design](design/packaging.md)); V2 slices 1, C, D, E, and A followed
(2.0.0 to 2.3.0). Still open: slice F, reach (an MCP server for recall
outside Claude Code, a Linux platform profile, other agents' manifests).
