#!/usr/bin/env python3
"""
paths.py — resolve where Synapse keeps its data. No other module hard-codes a
location; everything asks resolve().

  Home     $SYNAPSE_HOME, else $EVAL_SYNAPSE_HOME (eval runs only), else
           ${CLAUDE_CONFIG_DIR:-~/.claude}/synapse
  Config   <home>/config.toml
  Store    $SYNAPSE_STORE, else the nearest .synapse.toml's `store`, else the
           config's `default_store`, else "main". A store is an archive folder,
           a vectors.db, and a notes vault (an Obsidian vault or a plain folder), kept together so a project can
           split all three at once.
  Project  an explicit --project, else the nearest .synapse.toml's `project`,
           else the git root's folder name, else the working directory's name.
  Settings config.toml's behaviour tables; the nearest .synapse.toml may
           override [nudge] and [gate] keys for its project.
  Team     a [shared.<team>] table in the config: a shared notes folder (git
           checkout or synced folder) and its local index in
           <home>/shared/<team>/. Recall on a store includes its teams.

Paths stored inside a store's DB are relative ("archive/<project>/<file>",
"vault/<Folder>/<file>") so a store can move, or later be shared, intact.
"""

import hashlib
import json
import os
import re
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_STORE = "main"
DEFAULT_VAULT = "Synapse"
DEFAULT_MIN_SCORE = 0.70   # recall-hint threshold; calibrated in docs/design/v2.md
DEFAULT_MAX_HITS = 3
MARKER = ".synapse.toml"
VAULT_FOLDERS = ("Sessions", "Decisions", "Patterns", "Facts", "Projects")
NOTES_MODES = ("obsidian", "folder")

CONFIG_TEMPLATE = """\
# Synapse configuration. Written once by `synapse setup`; edit freely.
# A store keeps one archive, one vectors.db, and one notes vault (Obsidian or a plain folder).
# Projects use `default_store` unless a .synapse.toml at their root names
# another store (store = "<name>"), or SYNAPSE_STORE is set.

default_store = "main"

[stores.main]
# path = "~/.claude/synapse/stores/main"   # default
notes = "obsidian"                        # where notes live: "obsidian" (an Obsidian vault) or "folder" (a plain folder)
vault = "Synapse"                         # the Obsidian vault's name (obsidian mode)
# vault_path = "/path/to/the/notes/folder" # where notes are written; obsidian: optional (Obsidian's
#                                          # path for the vault); folder: default <store>/vault

# [stores.client-x]
# path = "~/clients/x/synapse-store"
# vault = "Client X"

[recall]
# auto = true          # add recall hints to prompts (UserPromptSubmit hook)
# min_score = 0.70     # cosine score a hit needs to become a hint
# max_hits = 3
# facts = true         # at session start, list this project's Fact notes

[nudge]
# calls = 5            # hands-on calls in a row before the dispatch reminder; 0 turns it off
# context_window = 300000   # tokens; context nudge at 60% and 90% of it, and the resume-time line; 0 turns both off
#                           # unset: Claude Code's auto-compact point (its window less 33k), else the
#                           # model; lowered by the session's last auto-compaction (see README)
# digest = true        # one line on each of your prompts (not on hand-ins): when to brief a role, and that the Stop hook checks the final message; false turns it off
# deputy = true        # one line, once per session, when the session has briefed many implementers itself: hand the rest of a long workstream to a synapse:deputy, or, below Opus, tell the user about switching; false turns both off
# deputy_after_fable = 5   # implementer briefs a Fable session makes before that line; 0 = never
# deputy_after_opus = 10   # the same for an Opus session, and for the line below Opus; 0 = never
# deputy_min_context = 100000  # tokens of context the session needs before the line; 0 = any
# names = true         # after an agent or session is started, once per session each: a line when its name is not `<workstream>: <objective>`, and one when a name repeats; false turns both off
# title = true         # a session on an effort gets the effort's name in front of its title, once per effort; false turns it off

[gate]
# enabled = true       # PreToolUse: deny the next hands-on call once at [nudge] calls, 2x and 4x, above min_context
# min_context = 0.5    # share of the context window the gate needs; below it the [nudge] reminder line runs instead
# checkpoint = true    # Stop: ask once for /synapse:checkpoint at 60% and at 90% of the window
# wait_for_agents = true  # Stop: once until your next prompt, a new dispatch or a compaction, ask to wait while a dispatched sub-agent is still running, unless the final message already names the wait and the agent; while only a synapse:keeper runs, only for a claim of finished or merged work
# A project's .synapse.toml may override [nudge] and [gate] keys for that project.

[agents]
# delegate = true      # let synapse:reviewer and synapse:implementer dispatch cheap helper sub-agents, and synapse:deputy its workers (PreToolUse guard); false denies every such dispatch, and so every deputy
# max_helpers = 6      # helper dispatches one reviewer or implementer may make; 0 denies them all
# keeper_context = 60000  # tokens at which a synapse:keeper is told to write its state file and ask to be replaced; 0 = never; a new keeper starts near 8000
# deputy_context = 120000  # the same for a synapse:deputy, which holds more judgment and costs more to replace
# deputy_dispatches = 30   # worker dispatches one synapse:deputy may make before it must be replaced; 0 = no deputies

[continuation]
# compact_guide = true     # PreCompact: guidance for the compaction summary; false prints nothing

[extract]
# remind = true        # at session start, mention archived sessions never extracted
# accept = "auto"      # auto: write every proposed note, list them later with `synapse extract review`; review: ask once first
# artifacts = true     # Stop: record each Artifact the session publishes in .claude-work/current/ARTIFACTS.md for the Session note
# on_exit = false      # SessionEnd: after the auto archive, extract it in a detached headless `claude -p` (Sonnet, costs money per session)

[archive]
# on_exit = true       # SessionEnd: copy .claude-work/current into the archive (no model call); false turns it off

# A team shares Decisions, Patterns, and Facts through a git repo or a synced folder.
# `synapse shared init` or `synapse shared join` writes this table.
# [shared.acme]
# transport = "git"                         # or "folder"
# remote = "git@github.com:acme/notes.git"  # git only
# path = "~/Dropbox/acme-synapse"           # folder: required; git: default <home>/shared/acme/notes
# author = "alex"                           # written into every note you share
# stores = ["main"]                         # whose recall includes this team; default all
# auto_sync = true                          # background pull + re-index at session start
"""


def home() -> Path:
    # EVAL_SYNAPSE_HOME exists for `claude plugin eval`, whose isolated runs
    # receive only EVAL_* variables; it lets an eval use a fixture home.
    for var in ("SYNAPSE_HOME", "EVAL_SYNAPSE_HOME"):
        if os.environ.get(var):
            return Path(os.environ[var]).expanduser()
    base = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
    return Path(base).expanduser() / "synapse"


def config_path() -> Path:
    return home() / "config.toml"


def venv_dir() -> Path:
    return home() / "venv"


def venv_python() -> Path:
    if sys.platform == "win32":
        return venv_dir() / "Scripts" / "python.exe"
    return venv_dir() / "bin" / "python"


def load_toml(path: Path) -> dict:
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as e:
        sys.exit(f"error: cannot parse {path}: {e}")


PROJECT_TABLES = ("nudge", "gate")   # behaviour a project's .synapse.toml may override


def settings(cwd: Path | None = None) -> dict:
    """Behaviour switches from config.toml, with defaults. The nearest
    .synapse.toml (from cwd) may override keys of PROJECT_TABLES. Exits with a
    clear error on a wrong type or range, so doctor reports it and the hooks that need a
    setting to act stay silent (among them the recall hint, the Facts list,
    reminders, nudges, the gate's deny and Stop asks, and the SessionEnd failsafe
    archive); the other hooks, such as the session-start rules, the effort index
    and the emission check, still run, and the spawn guard in gate.py denies
    helper dispatch."""
    cfg = load_toml(config_path())
    marker = find_upwards((cwd or Path.cwd()), MARKER)
    mk = load_toml(marker) if marker else {}

    def table(name: str) -> dict:
        t = cfg.get(name, {})
        if not isinstance(t, dict):
            sys.exit(f"error: [{name}] in {config_path()} must be a table")
        if name in PROJECT_TABLES and name in mk:
            if not isinstance(mk[name], dict):
                sys.exit(f"error: [{name}] in {marker} must be a table")
            t = {**t, **mk[name]}
        return t

    def value(name: str, key: str, default, ok, want: str):
        v = table(name).get(key, default)
        if isinstance(v, bool) != isinstance(default, bool) or not ok(v):
            src = (marker if name in PROJECT_TABLES and isinstance(mk.get(name), dict)
                   and key in mk[name] else config_path())
            sys.exit(f"error: [{name}] {key} in {src} must be {want}, got {v!r}")
        return v

    return {
        "recall_auto": value("recall", "auto", True, lambda v: True, "true or false"),
        "min_score": float(value("recall", "min_score", DEFAULT_MIN_SCORE,
                                 lambda v: isinstance(v, (int, float)) and 0 <= v <= 1, "a number from 0 to 1")),
        "max_hits": value("recall", "max_hits", DEFAULT_MAX_HITS,
                          lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "nudge_calls": value("nudge", "calls", 5, lambda v: isinstance(v, int) and v >= 0,
                             "a whole number, 0 or more"),
        # None (unset): the nudge derives the window per session (continuation.window_for)
        "context_window": value("nudge", "context_window", None,
                                lambda v: v is None or (isinstance(v, int) and v >= 0),
                                "a whole number, 0 or more"),
        "nudge_digest": value("nudge", "digest", True, lambda v: True, "true or false"),
        "nudge_deputy": value("nudge", "deputy", True, lambda v: True, "true or false"),
        "nudge_names": value("nudge", "names", True, lambda v: True, "true or false"),
        "nudge_title": value("nudge", "title", True, lambda v: True, "true or false"),
        "nudge_deputy_after_fable": value("nudge", "deputy_after_fable", 5,
                                          lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "nudge_deputy_after_opus": value("nudge", "deputy_after_opus", 10,
                                         lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "nudge_deputy_min_context": value("nudge", "deputy_min_context", 100000,
                                          lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "gate_enabled": value("gate", "enabled", True, lambda v: True, "true or false"),
        "gate_min_context": float(value("gate", "min_context", 0.5,
                                        lambda v: isinstance(v, (int, float)) and 0 <= v <= 1,
                                        "a number from 0 to 1")),
        "gate_checkpoint": value("gate", "checkpoint", True, lambda v: True, "true or false"),
        "gate_wait_for_agents": value("gate", "wait_for_agents", True, lambda v: True, "true or false"),
        "agents_delegate": value("agents", "delegate", True, lambda v: True, "true or false"),
        "agents_max_helpers": value("agents", "max_helpers", 6,
                                    lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "agents_keeper_context": value("agents", "keeper_context", 60000,
                                       lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "agents_deputy_context": value("agents", "deputy_context", 120000,
                                       lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "agents_deputy_dispatches": value("agents", "deputy_dispatches", 30,
                                          lambda v: isinstance(v, int) and v >= 0, "a whole number, 0 or more"),
        "compact_guide": value("continuation", "compact_guide", True, lambda v: True, "true or false"),
        "extract_remind": value("extract", "remind", True, lambda v: True, "true or false"),
        "extract_accept": value("extract", "accept", "auto", lambda v: v in ("auto", "review"),
                                '"auto" or "review"'),
        "extract_artifacts": value("extract", "artifacts", True, lambda v: True, "true or false"),
        "extract_on_exit": value("extract", "on_exit", False, lambda v: True, "true or false"),
        "archive_on_exit": value("archive", "on_exit", True, lambda v: True, "true or false"),
        "facts_at_start": value("recall", "facts", True, lambda v: True, "true or false"),
    }


def repo_name(git: Path) -> str:
    """The repository's folder name. In a linked worktree (.git is a file
    pointing into <repo>/.git/worktrees/<name>) it is the main checkout's, so
    every worktree of a repo is one project."""
    if git.is_file():
        try:
            line = git.read_text(encoding="utf-8").strip()
        except OSError:
            return git.parent.name
        if line.startswith("gitdir:"):
            gitdir = Path(line[len("gitdir:"):].strip())
            if not gitdir.is_absolute():
                gitdir = (git.parent / gitdir).resolve()
            if len(gitdir.parts) >= 3 and gitdir.parts[-2] == "worktrees":
                common = gitdir.parent.parent   # <repo>/.git, or a bare <repo>.git
                return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")
    return git.parent.name


def same_path(a, b) -> bool:
    """One folder, allowing for symlinks and Windows' case-insensitive paths."""
    norm = lambda p: os.path.normcase(str(Path(p).expanduser().resolve()))  # noqa: E731
    return norm(a) == norm(b)


def find_upwards(start: Path, name: str) -> Path | None:
    for d in (start, *start.parents):
        candidate = d / name
        if candidate.exists():
            return candidate
    return None


def safe_project(name: str) -> str:
    """A project name usable as a folder name on every platform."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")
    return cleaned or "unsorted"


@dataclass
class Resolved:
    home: Path
    config: Path
    store: str
    store_source: str
    store_path: Path
    vault: str
    vault_path: Path | None
    notes: str
    project: str
    project_source: str
    archive_root: Path
    archive_dir: Path
    processed_dir: Path
    db: Path

    def as_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Path) else v) for k, v in asdict(self).items()}


def resolve(project: str | None = None, cwd: Path | None = None) -> Resolved:
    cwd = (cwd or Path.cwd()).resolve()
    cfg = load_toml(config_path())
    marker = find_upwards(cwd, MARKER)
    mk = load_toml(marker) if marker else {}

    if os.environ.get("SYNAPSE_STORE"):
        store, store_source = os.environ["SYNAPSE_STORE"], "SYNAPSE_STORE"
    elif mk.get("store"):
        store, store_source = mk["store"], str(marker)
    elif cfg.get("default_store"):
        store, store_source = cfg["default_store"], str(config_path())
    else:
        store, store_source = DEFAULT_STORE, "built-in default"

    stores = cfg.get("stores", {})
    if store in stores:
        sc = stores[store]
    elif store == DEFAULT_STORE:
        sc = {}
    else:
        sys.exit(f"error: store {store!r} (from {store_source}) is not defined in {config_path()}")

    store_path = Path(sc["path"]).expanduser() if sc.get("path") else home() / "stores" / store
    vault = os.environ.get("SYNAPSE_VAULT") or sc.get("vault") or DEFAULT_VAULT
    notes = sc.get("notes", "obsidian")
    if notes not in NOTES_MODES:
        sys.exit(f"error: store {store!r} in {config_path()}: notes must be "
                 f"{' or '.join(repr(m) for m in NOTES_MODES)}, got {notes!r}")
    vault_path = Path(sc["vault_path"]).expanduser() if sc.get("vault_path") else None
    if notes == "folder":
        vault_path = vault_path or store_path / "vault"   # SYNAPSE_VAULT only names an Obsidian vault
    elif vault != (sc.get("vault") or DEFAULT_VAULT):
        vault_path = None   # SYNAPSE_VAULT names another vault: the configured folder is not its

    if project:
        project_source = "argument"
    elif mk.get("project"):
        project, project_source = mk["project"], str(marker)
    else:
        git = find_upwards(cwd, ".git")
        if git:
            project, project_source = repo_name(git), "git root"
        else:
            project, project_source = cwd.name, "working directory"
    project = safe_project(project)

    archive_root = store_path / "archive"
    archive_dir = archive_root / project
    return Resolved(
        home=home(),
        config=config_path(),
        store=store,
        store_source=store_source,
        store_path=store_path,
        vault=vault,
        vault_path=vault_path,
        notes=notes,
        project=project,
        project_source=project_source,
        archive_root=archive_root,
        archive_dir=archive_dir,
        processed_dir=archive_dir / ".processed",
        db=store_path / "vectors.db",
    )


TEAM_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
AUTHOR = re.compile(r"[\w][\w .'-]{0,39}")   # shown in teammates' hints: one short line
TRANSPORTS = ("git", "folder")


@dataclass
class Team:
    name: str
    transport: str
    notes: Path            # the shared folder: Decisions/, Patterns/, Facts/, Retracted/
    db: Path               # local index, rebuilt from notes; never shared
    remote: str | None
    author: str
    stores: list[str] | None   # None: every store's recall includes the team
    auto_sync: bool

    @property
    def dir(self) -> Path:
        return team_dir(self.name)

    @property
    def state(self) -> Path:
        return home() / "state" / f"shared-{self.name}.json"


def work_dir(project_root: Path) -> Path:
    """The folder holding a project's planning files (PLAN.md, EXECUTION.md, ...)."""
    return Path(project_root) / ".claude-work" / "current"


EFFORT_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?")   # 1-40 chars, no leading/trailing dash
EFFORT_OPEN = ("active", "waiting", "parked")
EFFORT_CLOSED = ("done", "cancelled")
_DEVICE_NAMES = {"con", "prn", "aux", "nul",
                 *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}


def valid_slug(slug) -> bool:
    """An effort's folder name: lower case, safe on every OS, and never one
    that reads as an archive ID suffix (-v2) or a version (v2)."""
    return (isinstance(slug, str) and EFFORT_SLUG.fullmatch(slug) is not None
            and slug not in _DEVICE_NAMES
            and not re.search(r"(?:^|-)v\d+$", slug))


def work_root(start: Path, max_levels: int = 20) -> Path | None:
    """The folder whose .claude-work holds current/ or efforts/: `start` or the
    nearest parent. The search stops at the first match, at a folder holding
    .git, at the filesystem root, or after max_levels folders. None with no match."""
    folder = Path(start)
    for _ in range(max_levels):
        if work_dir(folder).is_dir() or efforts_dir(folder).is_dir():
            return folder
        if (folder / ".git").exists() or folder.parent == folder:
            break
        folder = folder.parent
    return None


def efforts_dir(root) -> Path:
    return Path(root) / ".claude-work" / "efforts"


def effort_dir(root, slug: str) -> Path:
    return efforts_dir(root) / slug


def closed_dir(root) -> Path:
    return efforts_dir(root) / "_closed"


def effort_meta(folder) -> Path:
    """The effort.json inside an effort folder (open, or moved to _closed/)."""
    return Path(folder) / "effort.json"


def effort_file(root, slug: str) -> Path:
    return effort_meta(effort_dir(root, slug))


def effort_base(folder) -> Path:
    """In a copy made by `synapse effort take`: the hashes of what was copied."""
    return Path(folder) / ".base.json"


def take_conflict(take_id: str) -> Path:
    """An unresolved sync conflict between a taken copy and its source."""
    return home() / "state" / f"take-conflict-{_safe_id(take_id)}.json"


def take_unfinished(take_id: str) -> Path:
    """A session-end sync of a taken copy that has not finished."""
    return home() / "state" / f"take-unfinished-{_safe_id(take_id)}.json"


def effort_claim(root, slug: str) -> Path:
    """The claim a close holds while it runs (created with O_EXCL)."""
    return effort_dir(root, slug) / ".closing"


def split_marker(root) -> Path:
    """Written by `synapse effort migrate --apply`: the snapshot ID and the
    hashes of the current/ files that were split into efforts."""
    return efforts_dir(root) / ".split.json"


def effort_states() -> list[Path]:
    """Every session's effort binding file (not the /clear handoffs)."""
    try:
        return sorted(p for p in (home() / "state").glob("effort-*.json")
                      if not p.name.startswith("effort-handoff-"))
    except OSError:
        return []


def _safe_id(session_id: str) -> str:
    return "".join(c for c in session_id if c.isalnum() or c in "-_")


def _root_hash(root) -> str:
    return hashlib.sha256(os.path.normcase(str(Path(root).resolve())).encode("utf-8")).hexdigest()[:16]


def effort_state(session_id: str) -> Path:
    """Which effort a Claude session is on; the file's mtime is its last activity."""
    return home() / "state" / f"effort-{_safe_id(session_id)}.json"


def effort_handoff(root, session_id: str) -> Path:
    """Written by a session that ends with /clear; the next session in the project may claim it."""
    return home() / "state" / f"effort-handoff-{_root_hash(root)}-{_safe_id(session_id)}.json"


def effort_handoffs(root) -> list[Path]:
    try:
        return sorted((home() / "state").glob(f"effort-handoff-{_root_hash(root)}-*.json"))
    except OSError:
        return []


def archive_effort_marker(r: "Resolved", archive_id: str) -> Path:
    """A text file holding the slug of the effort an archived session came from."""
    return r.archive_dir / ".effort" / archive_id


def _json_dict(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def bound_effort(root, session_id) -> str | None:
    """The open effort this session is on in this work root, else None. Never raises."""
    try:
        if not session_id or not root:
            return None
        state = _json_dict(effort_state(session_id))
        if not state or not same_path(state.get("root", ""), root):
            return None
        slug = state.get("slug")
        if not valid_slug(slug):
            return None
        meta = _json_dict(effort_file(root, slug))
        return slug if meta and meta.get("status") in EFFORT_OPEN else None
    except Exception:
        return None


def sibling_roots(root) -> list[Path]:
    """The other checkouts of the same repository (main checkout and linked
    worktrees), read from .git without calling git. [] unless `root` holds .git."""
    try:
        git = Path(root) / ".git"
        if git.is_file():
            line = git.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                return []
            gitdir = Path(line[len("gitdir:"):].strip())
            if not gitdir.is_absolute():
                gitdir = (git.parent / gitdir).resolve()
            if gitdir.parent.name != "worktrees":   # a submodule's gitdir is not a linked worktree
                return []
            common = gitdir.parent.parent
        elif git.is_dir():
            common = git
        else:
            return []
        found = []
        if common.name == ".git":
            found.append(common.parent)
        for gf in sorted((common / "worktrees").glob("*/gitdir")):
            try:
                found.append(Path(gf.read_text(encoding="utf-8").strip()).parent)
            except OSError:
                continue
        out = []
        for f in found:
            if f.is_dir() and not same_path(f, root) and not any(same_path(f, o) for o in out):
                out.append(f)
        return out
    except Exception:
        return []


def find_work_dir(start: Path, max_levels: int = 20, session_id: str | None = None,
                  effort: str | None = None) -> Path:
    """The folder holding a project's planning files for `start` or the nearest
    parent that has a work root (see work_root). With `effort`, that effort's
    folder (the caller checks it exists). With `session_id` bound to an open
    effort, that effort's folder. Otherwise work_dir() of the root, or of
    `start` with no match."""
    root = work_root(start, max_levels)
    if effort:
        return effort_dir(root or start, effort)
    if session_id and root:
        slug = bound_effort(root, session_id)
        if slug:
            return effort_dir(root, slug)
    return work_dir(root if root else start)


def team_dir(name: str) -> Path:
    return home() / "shared" / name


def hint_state(session_id: str) -> Path:
    """Stored paths already shown to this session (recall hints, the Facts list)."""
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return home() / "state" / f"hints-{safe}.json"


def nudge_state(session_id: str) -> Path:
    """Count of consecutive hands-on main-session tool calls (one byte per call)."""
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return home() / "state" / f"nudge-{safe}.count"


def context_state(session_id: str) -> Path:
    """Context-size nudge state for a session: fired levels and fire count (JSON)."""
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return home() / "state" / f"context-{safe}.json"


def auto_archive_state(r: Resolved, session_id: str, effort: str | None = None) -> Path:
    """What the SessionEnd archive last wrote for a Claude session (and effort): archive ID and content hash."""
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return r.archive_dir / ".auto" / (f"{safe}--{effort}.json" if effort else f"{safe}.json")


def detached_log(session_id: str) -> Path:
    """Log of the detached on-exit extraction for an archive session ID."""
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_.")
    return home() / "state" / f"extract-{safe}.log"


def review_ledger(r: Resolved) -> Path:
    """Notes written without per-note approval ([extract] accept = auto), until reviewed."""
    return r.store_path / "review.json"


def teams() -> dict[str, Team]:
    """Every [shared.<team>] in config.toml. Exits with a clear error on a bad
    table, like settings()."""
    raw = load_toml(config_path()).get("shared", {})
    if not isinstance(raw, dict):
        sys.exit(f"error: [shared] in {config_path()} must hold [shared.<team>] tables")
    out = {}
    for name, t in raw.items():
        where = f"[shared.{name}] in {config_path()}"
        if not TEAM_NAME.fullmatch(name):
            sys.exit(f"error: {where}: team names use a-z, 0-9, - and _")
        if not isinstance(t, dict):
            sys.exit(f"error: {where} must be a table")
        transport = t.get("transport", "git")
        if transport not in TRANSPORTS:
            sys.exit(f"error: {where}: transport must be \"git\" or \"folder\", got {transport!r}")
        if transport == "folder" and not t.get("path"):
            sys.exit(f"error: {where}: a folder team needs path = \"<the synced folder>\"")
        author, stores, auto = t.get("author"), t.get("stores"), t.get("auto_sync", True)
        if not isinstance(author, str) or not AUTHOR.fullmatch(author.strip()):
            sys.exit(f"error: {where}: set author = \"<your name>\" (letters, digits, space, . ' -; 40 at most)")
        if stores is not None and not (isinstance(stores, list) and all(isinstance(s, str) for s in stores)):
            sys.exit(f"error: {where}: stores must be a list of store names")
        if not isinstance(auto, bool):
            sys.exit(f"error: {where}: auto_sync must be true or false")
        notes = Path(t["path"]).expanduser() if t.get("path") else team_dir(name) / "notes"
        out[name] = Team(name=name, transport=transport, notes=notes, db=team_dir(name) / "vectors.db",
                         remote=t.get("remote"), author=author.strip(), stores=stores, auto_sync=auto)
    return out


def teams_for(store: str) -> list[Team]:
    """The teams whose notes join recall on this store."""
    return [t for t in teams().values() if t.stores is None or store in t.stores]


def source_id(author: str, stored_path: str) -> str:
    """A shared note's lineage: the same personal note shared again (edited or
    renamed in the team folder) replaces its copy. Reveals no path."""
    return hashlib.sha256(f"{author}\n{stored_path}".encode()).hexdigest()[:16]


def configured_stores() -> dict[str, Path]:
    """Every store in config.toml, plus the default store, mapped to its folder."""
    cfg = load_toml(config_path())
    names = [*cfg.get("stores", {}), cfg.get("default_store", DEFAULT_STORE)]
    stores = {}
    for name in dict.fromkeys(names):
        sc = cfg.get("stores", {}).get(name, {})
        stores[name] = Path(sc["path"]).expanduser() if sc.get("path") else home() / "stores" / name
    return stores


def to_stored_path(path: Path, r: Resolved) -> str:
    """The portable form of a source path, as written to the DB."""
    path = Path(path)
    best = None   # (relative path, stored prefix): the deeper root wins
    if r.notes == "folder" and r.vault_path:
        try:
            best = (path.resolve().relative_to(r.vault_path.resolve()), "vault/")
        except ValueError:
            pass
    try:
        rel = path.resolve().relative_to(r.store_path.resolve())
        if best is None or len(rel.parts) <= len(best[0].parts):
            best = (rel, "")
    except ValueError:
        pass
    if best:
        return best[1] + best[0].as_posix()
    if len(path.parts) >= 2 and path.parts[-2] in VAULT_FOLDERS:
        return f"vault/{path.parts[-2]}/{path.parts[-1]}"
    return str(path)


def to_display_path(stored: str, r: Resolved) -> str:
    """The readable location of a stored path on this machine."""
    if stored.startswith("archive/"):
        return str(r.store_path / stored)
    if stored.startswith("vault/") and r.vault_path:
        return str(r.vault_path / stored.removeprefix("vault/"))
    return stored
