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
`PLAN.md` and `EXECUTION.md`), `efforts` (one per unit, a heading or `Phase`
item: `slug`, `title`, `status`, `suggest`, `status_basis`, `waiting_on`, and
the line ranges `plan` and `execution`, each a list of `[first, last]`),
`history` (the closed effort for everything outside an effort: `slug`,
`title`, `plan`, `execution`, `sections`), `fact_candidates` (`line`, `text`)
and `notes`.

The proposal suggests and the user decides. Every effort has `status:
"active"`; the detector never parks a unit and never sends one to history.
Each effort carries two advisory keys:

- `suggest`: `"history"` (it looks finished), `"parked"` (it says "not
  started") or `""` (no suggestion).
- `status_basis`: the reason in words, such as "suggest history: its heading
  says done", "suggest parked: its heading says not started", "looks finished
  but has open work; confirm with the user" or "no status found; confirm with
  the user".

`suggest` is `"history"` when the unit shows a done signal and has no open
work: its own mark (a check mark, its own checked box, "(done)",
"(cancelled)"), a name that is a done word or `<name> — done` (also `-`, `:`
or `(done)`), a `Status:` line that is just a done word, all boxes checked, or
a weaker hint (a done word with a note such as "done, see PR 4", or a checked
`## Progress` line that names its phase; the basis then reads "suggest
history: looks finished (...)"). Open work always cancels it: any open box in
any form (`[ ]`, `[]`, `[~]`, ☐, ⬜, an unchecked HTML checkbox, in a table, a
quote or a code fence) or the words TODO, FIXME, remaining, pending, in
progress, WIP, blocked, not started, next, left, outstanding, still to, TBD,
later, deferred, on hold, follow-up, reopened anywhere in the unit (for a
phase heading, in the bullets under it too). So does a `Status:` line that
does not say done, and a crossed mark (❌, ⚠) or a struck word. "not started"
gives `"parked"`.

`EXECUTION.md` always goes to an effort: the one whose title or name equals
its title (after normalizing case and punctuation), else a new effort with an
empty `plan`. A done title or a template placeholder such as `<active task>`
does not change that (a placeholder gets the title "Active task from
EXECUTION.md"); a done title with no open work only sets `suggest` to
`"history"`. A blank `EXECUTION.md` goes to history.

Lines outside every effort (the standard sections, the title line, text before
the first heading, anything under a container such as `## Roadmap` that is not
a `###` heading or a `- **bold**` bullet) go to `history`. `history.sections`
lists one entry per section (from a heading, or the start of the file, to the
next heading or effort; headings count as text): `lines` (`[first, last]`),
`section` (its heading, or "(before the first heading)") and `open_work`
(an open box or word, or anything under a Backlog or container heading). A
note names every section (15 at most, open ones first). `apply` ignores
`suggest` and `status_basis`, but `history.sections` must cover every text
line that goes to history (step 3), so an unedited proposal hides
nothing: a unit reaches history only when its effort is deleted from
`efforts`. The proposal refuses a `PLAN.md` or `EXECUTION.md` that is not
UTF-8 (UTF-16 from PowerShell 5 `>`) or cannot be read, and `apply` refuses a
proposal without `history.sections` (made by 2.9.0): run step 1 again.

If `current/` was already split and has not changed since, this step and
step 3 refuse and name the snapshot. Tell the user. Retire `current/`
(step 5), or add `--again` to split it once more (it makes `-2` copies of
every effort, so only on the user's word).

## 2. Confirm with the user

Show the user the efforts in short form (slug, title, lines) and where
`EXECUTION.md` landed (its `## Resume` among it), then ask in groups, not one
question per effort. On a plan of about 18 units this is 3 or 4 questions:

1. ONE question listing every effort whose `suggest` is `"history"` (slug,
   title, `status_basis`): which of these go to history? Offer all, none, or
   name the exceptions.
2. ONE question listing every effort whose `suggest` is `"parked"`: which of
   these are parked? (A parked one gets `"status": "parked"`.)
3. ONE question showing the remaining efforts (`suggest` is `""`): which of
   them are waiting (and on what: `"status": "waiting"` needs `waiting_on`) or
   parked? The rest stay active. Start with those whose basis is "no status
   found".
4. Show EVERY entry of `history.sections` (section and lines), the ones with
   `open_work` true first and marked; `open_work` only orders them, since a
   word the detector does not know can hide open work. Ask: which of these
   are live work that needs an effort? Quote the open ones. Also show the
   Fact candidates and ask which are repo-wide constraints. Say that
   `current/NOTES.md` is copied whole into the history effort.

Edit the JSON to the answers. Moving a confirmed effort to history takes two
edits: delete the effort from `efforts` AND add one `history.sections` entry
per range it had, `{"file": "PLAN.md", "lines": [first, last], "section":
<its title>, "open_work": <as it was>}` (`file` is `"EXECUTION.md"` for a
range of `EXECUTION.md`). Also ask for corrections: rename a slug, merge two
efforts, move a line range, assign a part of `EXECUTION.md` to the effort it
belongs to. A range key (`plan`, `execution`) that is present must be a list
of `[first, last]` pairs; leave out a key to give no ranges. Do not add keys
the proposal does not use.

## 3. Apply

```
synapse effort migrate --apply proposal.json
```

It refuses when a file changed since the proposal (hash mismatch, `NOTES.md`
included), a target slug already exists, the proposal is malformed (a bad or
mistyped range list, an unknown key, a missing hash, a title that is not
text), or a non-blank line would go to history without a `history.sections`
entry. That last error names each range with its file and heading and gives
the entry to add if the user confirmed it, else the lines belong to an
effort. It also refuses a `history.sections` entry that covers a line an
effort keeps: narrow it to the history lines or remove it. Then fix the JSON, or re-run step 1 and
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
