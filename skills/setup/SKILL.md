---
name: setup
description: Provision Synapse after the plugin is installed, or repair a broken install — creates the Synapse home (config, global store, Python venv, vector DB), checks Ollama, the embedding model, and notes, on the user's yes sets Claude Code's auto-compact window (`synapse setup --autocompact N`), and offers to import an old V1/v1.5 workspace. Use when the user asks to set up Synapse, when recall reports the DB is missing, or after a fresh install.
allowed-tools: Bash(synapse setup), Bash(synapse setup --notes *), Bash(synapse doctor *), Bash(synapse where *), Bash(synapse migrate * --dry-run)
---

# Setup Skill

## Purpose

Make the plugin's memory features work on this machine without touching
anything Synapse does not own. `synapse setup` writes only under the Synapse
home (`~/.claude/synapse/` unless `SYNAPSE_HOME` or `CLAUDE_CONFIG_DIR` says
otherwise); the one exception, `--autocompact N`, edits `settings.json` on
the user's yes after backing it up. It is safe to re-run: it keeps an existing
config and venv.

---

## Procedure

1. **Ask where notes live** (fresh install only, no `config.toml` yet): in
   **Obsidian** (wikilinks, graph view, the app's search) or a **plain folder**
   (same Markdown notes, no extra app; recall, extraction, facts and sharing
   work the same). Pass the answer as `--notes obsidian` or `--notes folder`.
2. **Provision.** Run `synapse setup` (with `--notes` from step 1). It:
   - creates `config.toml` only if missing (one global store, `main`, with the
     vault `Synapse`)
   - creates each store's archive folder and `vectors.db`, or upgrades an
     older `vectors.db` in place to the current schema (it writes a
     `vectors.db.bak-<date>` first and keeps every vector)
   - builds a venv with `sqlite-vec`
   - lists what is still missing for memory features

3. **Fill the gaps it lists, with consent.** For each item:
   - *Ollama missing or stopped* — tell the user to install it from
     https://ollama.com and start it. Do not install system software yourself.
   - *`nomic-embed-text` not pulled* — ask first (about 270 MB), then run
     `ollama pull nomic-embed-text`.
   - *`obsidian` CLI not on PATH (Obsidian mode)* — tell the user to enable Obsidian's
     command-line interface.
   - *No vault named as configured* — ask whether to create a vault with that
     name in Obsidian, or to point the store at an existing vault by editing
     `vault` (and optionally `vault_path`) in `config.toml`.

   - *Auto-compact advice* — when `synapse setup` prints an `auto-compact:`
     line (no window is set), ask the user whether to set one. Suggest `300k`,
     the value the README's "Long sessions" section documents. Only on their
     yes, run `synapse setup --autocompact 300k` (or the value they pick). It
     backs up `settings.json` beside itself and refuses if a window is already
     set. Never run the flag form without that yes; it is left out of this
     skill's allowed tools, so Claude Code also asks before it runs.

4. **Check.** Run `synapse doctor` and walk the user through each `warn` or
   `error` line. Fix nothing it reports outside the Synapse home without the
   user's explicit go-ahead; most fixes there are the user's call. If it
   reports `auto-update` off, tell the user once and offer the toggle (`/plugin`,
   Marketplaces, `synapse`; see INSTALL.md "Auto-update"). If the row names a
   variable, resolve that first: the toggle is hidden until then. If `/plugin`
   shows no Marketplaces list (the desktop app may not), the user runs `claude`
   in a terminal and does it there. Never turn it on without their yes.

5. **Import old memory (when doctor reports `old-install`).** Show the plan
   first with `synapse migrate --from "<dir>" --dry-run`. If the user agrees,
   run it without `--dry-run`. Migration copies; it never changes the old
   workspace. Afterwards run `synapse backfill --dry-run` and, with consent,
   `synapse backfill` to embed sessions the old install never embedded.

6. **Split stores only on request.** One global store is the default. If the
   user wants a project kept apart, add a `[stores.<name>]` table to
   `config.toml` and a `.synapse.toml` with `store = "<name>"` at that
   project's root; confirm with `synapse where` from inside the project.

7. **Teams only on request.** Sharing with a team is opt-in. When the user
   asks, follow INSTALL.md "Share with a team": `synapse shared init` (one
   member) or `synapse shared join` (the others), each with `--author`.
   Creating the remote repo or the synced folder is the user's step.

---

## Output Behavior

Report what was created or kept, what is still missing and who must act, and
the doctor summary line. Keep it to the facts the user needs to act on.
