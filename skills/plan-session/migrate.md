# Split a large PLAN.md into efforts

Use this only when the user asks to split `.claude-work/current/PLAN.md` (or
asks for effort folders in a project that already has a large plan). Nothing
here runs on its own. Every step that changes files waits for the user.

## 1. Propose (read-only)

```
synapse effort migrate > proposal.json
```

Write `proposal.json` outside the repo or in `.claude-work/.tmp/`. The
proposal is JSON with `version`, `source` (the `sha256` and `lines` of
`PLAN.md` and `EXECUTION.md`), `efforts` (one per open unit, a heading or
`Phase` item: `slug`, `title`, `status`, `waiting_on`, and the line ranges
`plan` and `execution`, each a list of `[first, last]`), `history` (the
closed effort for the finished units: `slug`, `title`, `plan`, `execution`),
`fact_candidates` (`line`, `text`) and `notes`.

Each effort also has a `status` and a `status_basis`: the words that gave it
that status. A false "done" hides live work and a false "active" costs one
confirmation, so only narrow, explicit evidence finishes a unit (sends it to
`history`):

- its own first line carries a mark: a check mark, its own checked box
  (`- [x] **Label**`, `### [x] ...`), "(done)" or "(cancelled)";
- its name is a done word, or `<name> — done` (also `-`, `:` or `(done)`), with a
  date at most ("## Payments — done 2026-09-01", "## Phase 1 — DONE"; not
  "done in v2", "merged to main", "step 1: done");
- a `Status:` line before the unit's first sub-heading that is just a done word
  (done, complete, finished, shipped, merged, released, cancelled), with a date
  at most;
- it has checkboxes and all are checked.

Open work cancels all four: any open box in any form (`[ ]`, `[]`, `[~]`, in a
table, a quote or a code fence) or the words TODO, FIXME, remaining, pending,
"not done", "not yet", "in progress", WIP, blocked anywhere in the unit (for a
phase heading, in the bullets under it too). So does a `Status:` line that does
not say done, and a crossed mark (❌) or a struck word. Such a unit stays
`active` with the basis "looks finished but has open work; confirm with the
user" (or "its Status line does not say done; confirm with the user").

Weaker hints only change the basis to "looks finished (...); confirm with the
user" and never move the unit: a done word with a note ("done, see PR 4",
"merged in #12", "shipped in v1.4") or a checked `## Progress` line that names
its phase. "not started" parks the unit (`parked`). Any other unit is `active`
with the basis "no status found; confirm with the user".

`history.units` lists each finished unit (`name`, `plan` range, `basis`).
`EXECUTION.md` is the one active task. It is matched to an effort by its
title (the title equals the effort's title or name after normalizing case and
punctuation); a matching finished or parked unit becomes `active` and leaves
history. With no match it gets a new effort with an empty `plan`. A title that
is strictly `<name> — done` ("Trellis hotfix: merged to main" is not), or a template placeholder such as `<active task>`, sends it to
history; if it is live, assign it to an effort by hand. `apply` ignores
`status_basis` and `units`.

If `current/` was already split and has not changed since, this step and
step 3 refuse and name the snapshot. Tell the user. Retire `current/`
(step 5), or add `--again` to split it once more (it makes `-2` copies of
every effort, so only on the user's word).

## 2. Confirm with the user

Show the user, in short form:

- the proposed efforts: slug, title, the lines each takes, and each one's
  `status` with its `status_basis`
- the finished units that go to `history` (`history.units`, each with its
  basis)
- where `EXECUTION.md` landed (its `## Resume` among it) and whether parts of
  it belong to other efforts
- the Fact candidates

Ask the user to confirm the status of every effort, starting with those whose
basis is "no status found": a wrong status is the likeliest error in the
proposal. Also ask whether any unit in `history.units` is not finished.

Ask for corrections: rename a slug, merge two efforts, move a line range,
assign a part of `EXECUTION.md` to the effort it belongs to. Edit the JSON to
what the user confirms. Lines assigned to no effort go to `history`, so
nothing is lost.

## 3. Apply

```
synapse effort migrate --apply proposal.json
```

It refuses when a file changed since the proposal (hash mismatch), a target
slug already exists, or the proposal is malformed (a bad range, a missing
hash, a title that is not text). Then fix the JSON, or re-run step 1 and
start over. Before it writes anything, it snapshots `current/` into the
archive as `<date>-pre-split`. When it succeeds it leaves `current/` as it
was and records the split in `efforts/.split.json`; step 5 removes that
record once every file has moved.

## 4. Constraints become Facts

A session lists the project's Facts at start, so a repo-wide constraint
belongs there and not in an always-read file. For each constraint the user
confirms:

1. Write the note with `synapse vault create-note` (type `fact`, with the
   project).
2. Embed it with `synapse extract embed-note`.

Keep one effort's own constraints in that effort's PLAN. The constraint
lines also stay in the history effort's PLAN, so nothing depends on this
step succeeding. Only about 20 Facts show at session start: pick repo-wide
ones.

## 5. Retire the old files, on the user's word

`current/` is left as it is: another session may be using it. When the user
says to retire it, run:

```
synapse effort migrate --retire-current
```

It moves the old planning files to `efforts/_closed/<snapshot id>-current/`
(the history effort later moves to `efforts/_closed/<snapshot id>/`) and
removes the split record. Until then the index keeps one line about
`current/`. After that, `synapse effort migrate` reports that the project
already uses effort folders; use `synapse effort list`.

Finish with `synapse effort resume <slug>` for the effort the user wants to
work on.
