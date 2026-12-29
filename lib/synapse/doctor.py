#!/usr/bin/env python3
"""
doctor.py — health and conflict report for a Synapse install (read-only except the launcher's own `launcher-cache`).

  synapse doctor [--json] [--project-dir DIR]

Checks the runtime (Python, venv, DB, Ollama, the obsidian CLI or the notes folder), where data
resolves, and the conflicts INSTALL.md lists: same-named skills, competing
always-on rules, other Stop, PreCompact, PreToolUse, PostToolUse and SessionEnd hooks, the
auto-compact window (and where Synapse's marks land for it), an output style,
hooks disabled by settings, an old V1/v1.5 install, an unignored
.claude-work/, a linked .claude-work/, the project's effort folders, and whether
Claude Code auto-updates the synapse marketplace. It changes nothing except the launcher's own `launcher-cache`. Exit code 1 when any check is an error.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autocompact  # noqa: E402
import paths  # noqa: E402

OLLAMA_BASE = "http://localhost:11434"
EMBEDDING_MODEL = "nomic-embed-text"
SKILL_NAMES = ("plan-session", "end-session", "recall", "extract-session", "share",
               "emission-contract", "workflow-recovery", "language-sweep",
               "setup", "doctor")
RULE_KEYWORDS = ("PLAN.md", "EXECUTION.md", ".claude-work", "/recall",
                 "extract-session", "emission", "Stop hook", "vector")
MANAGED_SETTINGS = autocompact.MANAGED_SETTINGS


class Report:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, level: str, check: str, detail: str, fix: str = "") -> None:
        self.items.append({"level": level, "check": check, "detail": detail, "fix": fix})

    def count(self, level: str) -> int:
        return sum(1 for i in self.items if i["level"] == level)


def tilde(p) -> str:
    s, h = str(p), str(Path.home())
    return "~" + s[len(h):] if s.startswith(h) else s


def claude_dir() -> Path:
    return autocompact.claude_dir()


def read_json(path: Path, rep: Report) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        rep.add("warn", "settings", f"cannot parse {tilde(path)}: {e}")
        return {}


# ---------- Runtime ----------

def check_ollama() -> tuple[bool, bool]:
    """(reachable, model present)"""
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=3) as resp:
            models = [m.get("name", "") for m in json.load(resp).get("models", [])]
    except (urllib.error.URLError, OSError, ValueError):
        return False, False
    return True, any(m.split(":")[0] == EMBEDDING_MODEL for m in models)


def obsidian_config_file() -> Path:
    """Obsidian's own config file, which lists its vaults."""
    if sys.platform == "darwin":
        return Path("~/Library/Application Support/obsidian/obsidian.json").expanduser()
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", "")) / "obsidian" / "obsidian.json"
    return Path("~/.config/obsidian/obsidian.json").expanduser()


def obsidian_vaults() -> dict[str, str]:
    """Vault folder name -> path, from Obsidian's own vault list."""
    cfg = obsidian_config_file()
    try:
        vaults = json.loads(cfg.read_text(encoding="utf-8")).get("vaults", {})
    except (OSError, ValueError):
        return {}
    return {Path(v["path"]).name: v["path"] for v in vaults.values() if v.get("path")}


def check_notes_folder(rep: Report, r: paths.Resolved) -> None:
    """Folder mode: the notes folder replaces the obsidian and vault checks."""
    vp = r.vault_path
    if vp is None or not (vp.is_absolute() and vp.is_dir()):
        rep.add("error", "notes", f"notes folder {tilde(vp)} is not an existing absolute folder",
                f"run `synapse vault verify` for the default folder, or fix vault_path under "
                f"[stores.{r.store}] in {tilde(paths.config_path())}")
    elif not os.access(vp, os.W_OK):
        rep.add("error", "notes", f"notes folder {tilde(vp)} is not writable",
                f"fix its permissions, or vault_path under [stores.{r.store}] in {tilde(paths.config_path())}")
    else:
        missing = [f for f in paths.VAULT_FOLDERS if not (vp / f).is_dir()]
        if missing:
            rep.add("warn", "notes", f"notes folder {tilde(vp)} lacks {', '.join(missing)}",
                    "run: synapse vault verify")
        else:
            rep.add("ok", "notes", f"notes folder {tilde(vp)}")


def check_runtime(rep: Report, r: paths.Resolved) -> None:
    v = sys.version_info
    rep.add("ok", "python", f"{v.major}.{v.minor}.{v.micro} ({sys.executable})")

    if os.environ.get("EVAL_SYNAPSE_HOME") and not os.environ.get("SYNAPSE_HOME"):
        rep.add("warn", "home", f"{tilde(paths.home())} comes from EVAL_SYNAPSE_HOME, meant for eval runs only",
                "unset EVAL_SYNAPSE_HOME outside eval runs")
    if paths.config_path().exists():
        rep.add("ok", "config", tilde(paths.config_path()))
    else:
        rep.add("warn", "config", f"{tilde(paths.config_path())} missing", "run: synapse setup")

    rep.add("ok", "store", f"{r.store!r} at {tilde(r.store_path)} (from {tilde(r.store_source)})")
    rep.add("ok", "project", f"{r.project!r} (from {tilde(r.project_source)})")

    try:
        st = paths.settings()
        rep.add("ok", "triggers",
                f"recall hints {'on' if st['recall_auto'] else 'off'} (min_score {st['min_score']}, "
                f"max_hits {st['max_hits']}); extraction reminder {'on' if st['extract_remind'] else 'off'}; "
                f"facts at session start {'on' if st['facts_at_start'] else 'off'}; "
                f"nudge {'off' if not st['nudge_calls'] else 'at %d calls' % st['nudge_calls']}; "
                + ("context nudge off" if st['context_window'] == 0 else
                   "context nudge at %dk/%dk" % (st['context_window'] * 0.6 / 1000,
                                                 st['context_window'] * 0.9 / 1000)
                   if st['context_window'] else
                   "context nudge window from the model (300k for 1M-window models, 150k for "
                   "older ones), lowered by the session's smallest auto-compaction"))
    except SystemExit as e:
        rep.add("error", "triggers", str(e))
    from archive import discover_sessions
    pending = [s["id"] for s in discover_sessions(r.archive_dir) if not s["processed"]]
    if pending:
        rep.add("info", "pending", f"{len(pending)} archived session(s) in {r.project!r} never extracted "
                f"(latest {pending[-1]})", "run /synapse:extract-session")

    vp = paths.venv_python()
    if not vp.exists():
        rep.add("warn", "venv", f"{tilde(paths.venv_dir())} missing", "run: synapse setup")
    elif subprocess.run([str(vp), "-c", "import sqlite_vec"], capture_output=True).returncode:
        rep.add("warn", "venv", "sqlite-vec is not installed in the venv", "run: synapse setup")
    else:
        rep.add("ok", "venv", tilde(paths.venv_dir()))

    if r.db.exists():
        try:
            con = sqlite3.connect(f"file:{r.db}?mode=ro", uri=True)
            n = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
            tables = {t[0] for t in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() \
                if "meta" in tables else None
            version = int(row[0]) if row else 1
            if version < 2:
                rep.add("warn", "vectors", f"{n} chunks in {tilde(r.db)}, schema v{version}",
                        "run: synapse setup (upgrades in place, backs up first, keeps every vector)")
            else:
                rep.add("ok", "vectors", f"{n} chunks in {tilde(r.db)} (schema v{version})")
        except sqlite3.Error as e:
            rep.add("error", "vectors", f"{tilde(r.db)} unreadable: {e}")
    else:
        rep.add("warn", "vectors", f"{tilde(r.db)} missing", "run: synapse setup")

    reachable, has_model = check_ollama()
    if not reachable:
        rep.add("warn", "ollama", f"not reachable at {OLLAMA_BASE}; recall and extraction need it",
                "install Ollama and start it (ollama serve)")
    elif not has_model:
        rep.add("warn", "ollama", f"{EMBEDDING_MODEL} not pulled", f"run: ollama pull {EMBEDDING_MODEL}")
    else:
        rep.add("ok", "ollama", f"{EMBEDDING_MODEL} available")

    if r.notes == "folder":
        check_notes_folder(rep, r)
        return
    if shutil.which("obsidian"):
        rep.add("ok", "obsidian", "obsidian CLI on PATH")
    else:
        rep.add("warn", "obsidian", "obsidian CLI not on PATH; /synapse:extract-session cannot write notes",
                "enable Obsidian's command-line interface")
    if r.vault_path is not None and not (r.vault_path.is_absolute() and r.vault_path.is_dir()):
        rep.add("error", "vault_path", f"vault_path {tilde(r.vault_path)} is not an existing absolute "
                "folder, so /synapse:extract-session cannot write notes",
                f"fix vault_path under [stores.{r.store}] in {tilde(paths.config_path())}")
    vaults = obsidian_vaults()
    if r.vault in vaults:
        detail = f"vault {r.vault!r} found at {tilde(vaults[r.vault])}"
        if r.vault_path is None:
            rep.add("info", "vault", detail,
                    f"set vault_path = \"{vaults[r.vault]}\" under [stores.{r.store}]: notes are then written "
                    "there without asking Obsidian, and recall prints note paths")
        elif paths.same_path(r.vault_path, vaults[r.vault]):
            rep.add("ok", "vault", detail)
        else:
            rep.add("warn", "vault", f"vault_path {tilde(r.vault_path)} is not where Obsidian keeps "
                    f"{r.vault!r} ({tilde(vaults[r.vault])}); notes are written to vault_path",
                    f"set vault_path = \"{vaults[r.vault]}\" under [stores.{r.store}]")
    elif vaults:
        rep.add("warn", "vault", f"no Obsidian vault named {r.vault!r} (have: {', '.join(sorted(vaults))})",
                f"create it, or set vault under [stores.{r.store}] in {tilde(paths.config_path())}")


LAUNCH_WARN_MS = 1000   # a launcher start this slow leaves little of most hooks' 10 s timeout
LAUNCH_FIX_WINDOWS = ("exclude the Python and bash programs from antivirus real-time scanning (Windows "
                      "Security > Virus & threat protection > Exclusions, type Process), or ask the IT "
                      "team, and reduce the load on the machine")
LAUNCH_FIX_OTHER = "this machine is slow to start processes; reduce its load"


def _is_windowsapps(p: str) -> bool:
    return "windowsapps" in p.replace("\\", "/").lower().split("/")


def _find_bash(which=shutil.which, windows: bool = False) -> str | None:
    """bash as Claude Code runs it: on Windows skip System32's and WindowsApps' WSL launchers, use Git's."""
    found = which("bash")
    if not windows:
        return found
    if found and not (_is_windowsapps(found) or "system32" in found.replace("\\", "/").lower().split("/")):
        return found
    git = which("git")
    cands = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"]
    if git:
        cands.insert(0, Path(git).resolve().parent.parent / "bin" / "bash.exe")
    return next((str(c) for c in cands if c.exists()), None)


def _run_bounded(cmd: list[str], env: dict | None, timeout: float) -> tuple[int, str]:
    """(exit code, stderr) of cmd, which has no stdin. A run over `timeout` seconds is
    killed and raises subprocess.TimeoutExpired; a grandchild that keeps the pipes open
    cannot hold doctor longer (on Windows `run` would wait for it, so the tree is killed)."""
    nt = os.name == "nt"
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if nt else {}
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, **extra)
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if nt:
            # By full path: Windows looks in the current folder before System32.
            taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                    "System32", "taskkill.exe")
            try:
                subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
            except Exception:
                pass
            try:
                proc.kill()  # in case taskkill is missing or slow
            except Exception:
                pass
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass  # a survivor still holds the pipes: closing them here would block
        else:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        raise
    return proc.returncode, err.decode("utf-8", "replace")


def _median_ms(cmd: list[str], runs: int = 3, env: dict | None = None,
               timeout: float = 10) -> tuple[float, str]:
    """Median wall-clock ms of `runs` runs, and stderr of the last run. A run slower
    than `timeout` (most hooks' own is 10 s) raises subprocess.TimeoutExpired at once."""
    times, err = [], ""
    for _ in range(runs):
        t0 = time.perf_counter()
        code, err = _run_bounded(cmd, env, timeout)
        times.append((time.perf_counter() - t0) * 1000)
        if code != 0:
            raise RuntimeError(f"exit {code}: {' '.join(err.split())[:200]}")
    return sorted(times)[len(times) // 2], err


def _measure_launch(bash: str, timeout: float = 10) -> tuple[float, float, bool | None]:
    """Median ms of the launcher starting a Python that does nothing and of a bare
    `bash -c true`, and whether the last launcher run was a cache hit (None when the
    launcher did not say)."""
    root = Path(__file__).resolve().parent.parent.parent
    base, _ = _median_ms([bash, "-c", "true"], timeout=timeout)
    launcher, err = _median_ms([bash, str(root / "lib" / "py.sh"), str(root / "lib" / "synapse" / "noop.py")],
                               env={**os.environ, "SYNAPSE_PY_DEBUG": "1"}, timeout=timeout)
    # A remembered interpreter that cannot run prints "hit" and then "miss".
    hit = False if "synapse-py: miss" in err else True if "synapse-py: hit" in err else None
    return launcher, base, hit


def _read_launcher_cache() -> tuple[str, str] | None:
    """(version, interpreter) of the last py1 line of the launcher cache, as the launcher
    reads it (it needs the interpreter and its real path), or None."""
    try:
        f = paths.home() / "launcher-cache"
        if f.is_symlink():   # the launcher ignores a symlinked cache
            return None
        text = f.read_text(encoding="utf-8")
    except (Exception, SystemExit):   # unreadable, or a home that cannot be expanded
        return None
    last = None
    for line in text.splitlines():
        fields = line.split("\t")
        if fields[0] == "py1":
            last = fields
    if last and len(last) >= 5 and last[3] and last[4]:
        return last[1], last[3]
    return None


def check_launch(rep: Report, *, windows: bool | None = None, which=shutil.which, measure=None) -> None:
    """Time a hook start (bash + py.sh + Python) and report the launcher cache.

    `measure(bash)` returns (launcher ms, bare bash ms[, cache hit True/False/None]); tests
    inject it. The launcher may rewrite launcher-cache in the Synapse home; nothing else is written."""
    win = os.name == "nt" if windows is None else windows
    measure = measure or _measure_launch
    slow_fix = LAUNCH_FIX_WINDOWS if win else LAUNCH_FIX_OTHER

    times = None
    try:
        bash = _find_bash(which, win)
    except Exception:  # a failing PATH lookup must not break doctor
        bash = None
    if not bash:
        rep.add("warn", "hook-launch", "bash was not found, so hook start time was not measured",
                "hooks run through bash; install Git for Windows (Git Bash) or put bash on PATH")
    else:
        try:
            times = measure(bash)
            if not times:
                raise RuntimeError("no timing returned")
        except Exception as e:  # timing must never break doctor
            times = None
            if isinstance(e, subprocess.TimeoutExpired):
                rep.add("warn", "hook-launch", "could not time a hook start: timed out", slow_fix)
            else:
                rep.add("warn", "hook-launch", f"could not time a hook start: {str(e) or type(e).__name__}",
                        "run synapse setup, or install Python 3.11+ (python.org on Windows), then run "
                        "synapse doctor again")

    # Read the cache after the timing run, which may have rewritten it.
    cache = _read_launcher_cache()
    hit = times[2] if times and len(times) > 2 else None
    state = ""
    if os.environ.get("SYNAPSE_PY_CACHE") == "0":
        rep.add("info", "launcher", "SYNAPSE_PY_CACHE=0: the launcher cache is off, so every hook "
                "searches for Python")
    elif hit is False:
        rep.add("warn", "launcher", "the launcher searched for Python on every start, so each hook pays "
                "an extra interpreter start",
                "the launcher could not use its cache: the Synapse home may be missing, read-only, or "
                "one the launcher cannot resolve (for example ~user); fix that, then run synapse doctor again")
    elif cache is None and hit:
        state = "; hooks start with no search"
    elif cache is None:
        rep.add("warn", "launcher", "the launcher cache (launcher-cache in the Synapse home) is missing "
                "or unreadable, so every hook pays an extra interpreter start",
                "check that the Synapse home exists and is writable, then run synapse doctor again")
    elif _is_windowsapps(cache[1]):
        rep.add("warn", "launcher", f"hooks start {tilde(cache[1])}, a WindowsApps alias that starts slowly",
                "install Python from python.org, then run synapse doctor")
    elif hit is not True and not (win and cache[1].startswith("/")) and not Path(cache[1]).is_file():
        # (a Git Bash path such as /c/... is one a Windows Python cannot check)
        rep.add("warn", "launcher", f"the launcher cache names {tilde(cache[1])}, which does not exist",
                "run synapse doctor again; the launcher looks for Python and rewrites the entry")
    else:
        state = f"; hooks start {tilde(cache[1])} (Python {cache[0]}) with no search"

    if times:
        launcher, base = times[0], times[1]
        detail = f"{launcher:.0f} ms per hook start (bash {base:.0f} ms; median of 3 runs){state}"
        if launcher >= LAUNCH_WARN_MS:
            rep.add("warn", "hook-launch", detail + "; most hooks have a 10 s timeout, and a slow start "
                    "uses part of it", slow_fix)
        else:
            rep.add("ok", "hook-launch", detail)

    if win:
        for name in ("python3", "python"):
            try:
                found = which(name)
            except Exception:  # a failing PATH lookup must not break doctor
                found = None
            if found and _is_windowsapps(found):
                rep.add("info", "python-alias", f"{name} on PATH is a WindowsApps alias ({tilde(found)}); "
                        "Synapse tries it last and prefers a real install")
                break


# ---------- Conflicts ----------

def check_skills(rep: Report, project_dir: Path) -> None:
    dirs = [claude_dir() / "skills"] + [d / ".claude" / "skills" for d in (project_dir, *project_dir.parents)]
    for d in dict.fromkeys(dirs):
        clash = [n for n in SKILL_NAMES if (d / n / "SKILL.md").exists()]
        for n in clash:
            rep.add("warn", "skills", f"{tilde(d / n)} shares a name with /synapse:{n}; both load",
                    "remove or rename yours if it is an older copy of the same skill")


def check_rules(rep: Report, project_dir: Path) -> None:
    files = [claude_dir() / "CLAUDE.md", *sorted((claude_dir() / "rules").glob("*.md"))]
    for d in (project_dir, *project_dir.parents):
        files += [d / "CLAUDE.md", d / "AGENTS.md", d / "CLAUDE.local.md", d / ".claude" / "CLAUDE.md"]
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        v1 = (".claude-work" in text or "Local Knowledge Recall" in text) and \
             ("plan-session" in text or "/recall" in text)
        if v1:
            rep.add("warn", "rules", f"{tilde(f)} looks like Synapse V1/v1.5 instructions; the plugin now loads these rules",
                    "after migrating, retire or trim it so the rules are not loaded twice (the user's call)")
            continue
        hits = [k for k in RULE_KEYWORDS if k in text]
        if hits:
            rep.add("info", "rules", f"{tilde(f)} mentions {', '.join(hits)}",
                    "check it does not contradict Synapse's rules; project rules win where they do")


def plugin_stop_hooks(settings: dict, event: str = "Stop") -> list[str]:
    """Other enabled plugins that have a hook for `event` (default Stop)."""
    found = []
    installed = read_json(claude_dir() / "plugins" / "installed_plugins.json", Report())
    for pid, enabled in settings.get("enabledPlugins", {}).items():
        if not enabled or pid.startswith("synapse@"):
            continue
        for inst in installed.get("plugins", {}).get(pid, []):
            hooks = read_json(Path(inst.get("installPath", "")) / "hooks" / "hooks.json", Report())
            if hooks.get("hooks", {}).get(event):
                found.append(pid)
    return found


autocompact_values = autocompact.values


AUTOCOMPACT_UNSET = ("no auto-compact window is set, so the default applies "
                     "(about 967k tokens on a native 1M-context model)")
AUTOCOMPACT_FIX = ("see 'Long sessions' in the README: /autocompact 300k, autoCompactWindow, or "
                   "CLAUDE_CODE_AUTO_COMPACT_WINDOW; or ask Synapse to write it: synapse setup --autocompact 300k")


def gate_min_context(project_dir: Path) -> float:
    try:
        return paths.settings(project_dir)["gate_min_context"]
    except SystemExit:
        return 0.5   # a bad config is reported by its own check


def check_autocompact(rep: Report, windows: list[str], models: list[str],
                      values: list | None = None, min_context: float = 0.5) -> None:
    """Read-only: the auto-compact window(s) found, where Claude Code compacts for each
    and where Synapse's marks land before it, and whether a 1M-context model runs on the default."""
    if windows:
        lines = []
        for v in dict.fromkeys(values or []):
            m = autocompact.marks(v, min_context)
            if m:
                lines.append(f"{v}: {m}")
        rep.add("info", "autocompact-window", "auto-compact window: " + "; ".join(windows)
                + "".join(f"; {x}" for x in lines))
        return
    big = [m for m in models if "[1m]" in m.lower()]
    if big:
        rep.add("warn", "autocompact-window", f"{AUTOCOMPACT_UNSET}; model {big[0]!r} has a 1M context, "
                "so the PreCompact hook rarely runs", AUTOCOMPACT_FIX)
    else:
        rep.add("info", "autocompact-window", AUTOCOMPACT_UNSET, AUTOCOMPACT_FIX)


POSTTOOLUSE_FIX = ("Synapse's nudge hook runs here too; another PostToolUse hook only conflicts if it "
                   "blocks (decision: block) or adds its own context on the same calls")

PRETOOLUSE_FIX = ("Synapse's gate (synapse gate --hook) denies a hands-on call once per threshold above "
                  "[gate] min_context, and denies a role agent's dispatch outside its helpers (matcher Agent|Task|SendMessage); "
                  "a deny wins over another hook's allow. Another PreToolUse hook "
                  "only conflicts if it also denies or rewrites input on the same calls")


SESSIONEND_FIX = ("all SessionEnd hooks share a 1.5 s budget, and Synapse's archive hook needs a fraction of it; "
                  "raise it with a per-hook `timeout` in your settings, or set the "
                  "CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS environment variable (milliseconds)")


TITLE_FIX = ("Synapse sets the title once per effort, the effort's name in front; two hooks that set it override "
             "each other. Set [nudge] title = false, or drop that part of the other hook")
# A shell word: quoted and bare pieces that touch are one ("$DIR"/x.py).
_HOOK_WORD = re.compile(r"""(?:"[^"]*"|'[^']*'|[^\s"';|&<>()]+)+""")
_QUOTED = re.compile(r""""([^"]*)"|'([^']*)'""")


def _title_setter(hook: dict, variables: dict, project_dir: Path) -> str:
    """The script or program of a command hook that sets session titles (it, or a readable script
    file it names, mentions sessionTitle), else "". Never the command: it may hold a token."""
    args = hook.get("args") if isinstance(hook.get("args"), list) else []
    text = " ".join(x for x in (hook.get("command"), *args) if isinstance(x, str))
    inline = "sessionTitle" in text
    for name, value in variables.items():
        text = text.replace("${" + name + "}", value).replace("$" + name, value)
    words = [_QUOTED.sub(lambda m: m[1] or m[2] or "", w) for w in _HOOK_WORD.findall(text)]
    if not inline:
        for word in words:
            try:
                f = project_dir / Path(word).expanduser()
                if f.is_file() and f.stat().st_size < 1_000_000 and b"sessionTitle" in f.read_bytes():
                    return tilde(f)
            except (OSError, ValueError, RuntimeError):
                continue
        return ""
    program = next((w for w in words if "=" not in w), "")   # TOKEN=x, $env:TOKEN='x'
    return Path(program).name or "a command"


def check_title_hooks(rep: Report, project_dir: Path, sources: list) -> None:
    """`sources` is (where, hooks table, plugin root or "")."""
    for where, hooks, root in sources:
        variables = {"CLAUDE_PROJECT_DIR": str(project_dir), "HOME": str(Path.home())}
        if root:
            variables["CLAUDE_PLUGIN_ROOT"] = root
        groups = hooks.get("UserPromptSubmit") if isinstance(hooks, dict) else None
        for group in groups if isinstance(groups, list) else []:
            entries = group.get("hooks") if isinstance(group, dict) else None
            for h in entries if isinstance(entries, list) else []:
                name = _title_setter(h, variables, project_dir) if isinstance(h, dict) else ""
                if name:
                    rep.add("warn", "session-title", f"{where} runs a UserPromptSubmit hook that sets the "
                            f"session title: {name}", TITLE_FIX)


def plugin_hook_sources(settings: dict) -> list:
    """(where, hooks table, root) of the other enabled plugins."""
    installed = read_json(claude_dir() / "plugins" / "installed_plugins.json", Report())
    found = []
    for pid in plugin_stop_hooks(settings, "UserPromptSubmit"):
        for inst in installed.get("plugins", {}).get(pid, []):
            root = inst.get("installPath", "")
            found.append((f"plugin {pid}", read_json(Path(root) / "hooks" / "hooks.json", Report()).get("hooks", {}),
                          root))
    return found


def check_settings(rep: Report, project_dir: Path) -> None:
    layers = [claude_dir() / "settings.json",
              project_dir / ".claude" / "settings.json",
              project_dir / ".claude" / "settings.local.json"]
    managed = MANAGED_SETTINGS.get(sys.platform)
    windows: list[str] = []
    env_window = os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
    values: list = []
    if env_window:
        windows.append(f"{env_window} (CLAUDE_CODE_AUTO_COMPACT_WINDOW in the environment)")
        values.append(env_window)
    models = [m for m in [os.environ.get("ANTHROPIC_MODEL")] if m]
    for path in [*layers, managed] if managed else layers:
        s = read_json(path, rep)
        if not s:
            continue
        env_block = s.get("env") if isinstance(s.get("env"), dict) else {}
        if env_block.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"):
            windows.append(f"{env_block['CLAUDE_CODE_AUTO_COMPACT_WINDOW']} "
                           f"(CLAUDE_CODE_AUTO_COMPACT_WINDOW in env of {tilde(path)})")
            values.append(env_block["CLAUDE_CODE_AUTO_COMPACT_WINDOW"])
        for scope, value in autocompact_values(s):
            values.append(value)
            windows.append(f"{value} (top level, {tilde(path)})" if scope == "top level"
                           else f"{scope}: {value} (modelSettings, {tilde(path)})")
        models += [m for m in (s.get("model"), env_block.get("ANTHROPIC_MODEL")) if isinstance(m, str)]
        for group in s.get("hooks", {}).get("Stop", []):
            for h in group.get("hooks", []):
                rep.add("warn", "stop-hooks", f"{tilde(path)} runs a Stop hook: {h.get('command', h)}",
                        "if it can block, it and Synapse's emission check may both ask for rewrites")
        for group in s.get("hooks", {}).get("PreCompact", []):
            for h in group.get("hooks", []):
                rep.add("warn", "precompact-hooks", f"{tilde(path)} runs a PreCompact hook: {h.get('command', h)}",
                        "each hook's stdout is capped on its own; two sets of compaction instructions can conflict")
        for group in s.get("hooks", {}).get("PreToolUse", []):
            for h in group.get("hooks", []):
                rep.add("info", "pretooluse-hooks", f"{tilde(path)} runs a PreToolUse hook: {h.get('command', h)}",
                        PRETOOLUSE_FIX)
        for group in s.get("hooks", {}).get("PostToolUse", []):
            for h in group.get("hooks", []):
                rep.add("info", "posttooluse-hooks", f"{tilde(path)} runs a PostToolUse hook: {h.get('command', h)}",
                        POSTTOOLUSE_FIX)
        for group in s.get("hooks", {}).get("SessionEnd", []):
            for h in group.get("hooks", []):
                rep.add("info", "sessionend-hooks", f"{tilde(path)} runs a SessionEnd hook: {h.get('command', h)}",
                        SESSIONEND_FIX)
        check_title_hooks(rep, project_dir, [(tilde(path), s.get("hooks", {}), "")])
        if s.get("outputStyle"):
            rep.add("info", "output-style", f"{tilde(path)} sets outputStyle {s['outputStyle']!r}",
                    "make sure it does not contradict /synapse:emission-contract")
        if s.get("disableAllHooks"):
            rep.add("error", "hooks", f"{tilde(path)} sets disableAllHooks; Synapse's rules and Stop hook never load, "
                    "and the role agents' dispatch limits are not enforced either (the spawn guard is a hook)",
                    "remove the setting, or Synapse cannot work")
        if path == managed and s.get("allowManagedHooksOnly"):
            rep.add("error", "hooks", "managed settings allow only managed hooks; Synapse's hooks never run",
                    "ask your administrator")
        if path == layers[0]:
            check_title_hooks(rep, project_dir, plugin_hook_sources(s))
            for pid in plugin_stop_hooks(s):
                rep.add("warn", "stop-hooks", f"plugin {pid} also has a Stop hook",
                        "check it does not also ask for rewrites")
            for pid in plugin_stop_hooks(s, "PreCompact"):
                rep.add("warn", "precompact-hooks", f"plugin {pid} also has a PreCompact hook",
                        "check its compaction instructions do not conflict with Synapse's")
            for pid in plugin_stop_hooks(s, "PreToolUse"):
                rep.add("info", "pretooluse-hooks", f"plugin {pid} also has a PreToolUse hook", PRETOOLUSE_FIX)
            for pid in plugin_stop_hooks(s, "SessionEnd"):
                rep.add("info", "sessionend-hooks", f"plugin {pid} also has a SessionEnd hook", SESSIONEND_FIX)
            for pid in plugin_stop_hooks(s, "PostToolUse"):
                rep.add("info", "posttooluse-hooks", f"plugin {pid} also has a PostToolUse hook", POSTTOOLUSE_FIX)
    check_autocompact(rep, windows, models, values, gate_min_context(project_dir))


def migrated_count(old_archive: Path, r: paths.Resolved) -> tuple[int, int]:
    """(sessions in an old flat archive, how many are fully in the store)."""
    from archive import discover_sessions
    sessions = discover_sessions(old_archive)
    in_store = sum(
        all(any((proj / f.name).exists() for proj in r.archive_root.glob("*/")) for f in s["files"].values())
        for s in sessions)
    return len(sessions), in_store


def check_subagent_models(rep: Report, project_dir: Path) -> None:
    """Settings that override the role agents' own models."""
    sources = [("environment", dict(os.environ))]
    managed = MANAGED_SETTINGS.get(sys.platform)
    for path in (claude_dir() / "settings.json", project_dir / ".claude" / "settings.json",
                 project_dir / ".claude" / "settings.local.json", *([managed] if managed else [])):
        env = read_json(path, Report()).get("env") or {}
        if isinstance(env, dict):
            sources.append((tilde(path), env))
    # Claude Code exports a settings file's env block into the process environment, so one
    # setting shows up as several sources; report each condition once, naming every source.
    forcing, setting = [], []
    for where, env in sources:
        model = env.get("CLAUDE_CODE_SUBAGENT_MODEL")
        if str(env.get("CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "")).strip().lower() in {"1", "true", "yes", "on"}:
            forcing.append((where, model))
        if model:
            setting.append((where, model))
    if forcing:
        names = ", ".join(w for w, _ in forcing)
        models = {m for _, m in setting}
        if len(models) > 1:   # sources disagree: list each with its model, so none is dropped
            runs_on = ("one of the CLAUDE_CODE_SUBAGENT_MODEL values (set in: "
                       + ", ".join(f"{w} ({m})" for w, m in setting) + ")")
        else:
            model = next((m for _, m in forcing if m), None) or (setting[0][1] if setting else None)
            runs_on = f"CLAUDE_CODE_SUBAGENT_MODEL={model}" if model else "the main conversation's model"
        rep.add("warn", "agent-models", f"{names} forces sub-agent models "
                f"(CLAUDE_CODE_SUBAGENT_MODEL_FORCE); every sub-agent runs on {runs_on}, "
                "so Synapse's role models are ignored",
                "unset it to let synapse:implementer/verifier/researcher/scout use their own models")
    elif setting:
        names = ", ".join(f"{w} ({m})" for w, m in setting)
        rep.add("info", "agent-models", f"CLAUDE_CODE_SUBAGENT_MODEL is set in {names}",
                "it applies only to agents without their own model; Synapse's roles set theirs")
    # The same once-per-condition rule for the nesting depth: one row naming every source.
    depths = []
    for where, env in sources:
        depth = str(env.get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH", "")).strip()
        try:
            if depth != "":
                depths.append((where, int(depth)))
        except ValueError:
            pass
    if any(d == 1 for _, d in depths):   # only 1 is documented as "disables nesting"
        off = ("nested agents are off, so synapse:reviewer and synapse:implementer cannot hand "
               "work to synapse:scout / synapse:verifier and do it themselves on their own model, "
               "and a synapse:deputy has no workers and stops")
        if all(d == 1 for _, d in depths):
            rep.add("info", "agent-models", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1 is set in "
                    + ", ".join(w for w, _ in depths) + ": " + off,
                    "unset it or set 2 or more")
        else:   # sources disagree: list each one that parsed, with its number
            rep.add("info", "agent-models", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH is set in "
                    + ", ".join(f"{w} ({d})" for w, d in depths) + "; if 1 is the value in effect, "
                    + off,
                    "unset it or set 2 or more")


def check_old_installs(rep: Report, project_dir: Path, r: paths.Resolved) -> None:
    try:
        children = [c for c in project_dir.iterdir() if c.is_dir() and not c.name.startswith(".")]
    except OSError:
        children = []
    for d in (project_dir, *project_dir.parents, *children):
        old = [p for p in ("kb/scripts/extract.py", ".claude-work/kb/vectors.db", ".claude-work/archive")
               if (d / p).exists()]
        if not old:
            continue
        total, done = migrated_count(d / ".claude-work" / "archive", r)
        if total and done == total and not (d / "kb" / "scripts").exists():
            rep.add("ok", "old-install", f"V1/v1.5 memory at {tilde(d)}: all {total} sessions are in "
                    f"store {r.store!r}; the old copy is only a backup")
            continue
        detail = f"V1/v1.5 memory at {tilde(d)} ({', '.join(old)})"
        if total:
            detail += f"; {done} of {total} sessions already in store {r.store!r}"
        fix = f"copy it into the store: synapse migrate --from \"{d}\" --dry-run, then without --dry-run"
        if total and done == total:
            fix = "the sessions are migrated; retire the V1 scripts (kb/) when ready"
        rep.add("info", "old-install", detail, fix)


def check_teams(rep: Report, r: paths.Resolved) -> None:
    """Each team: folder present, last sync, unpushed commits, conflict copies."""
    import shared
    try:
        teams = paths.teams()
    except SystemExit as e:
        rep.add("error", "teams", str(e))
        return
    for t in teams.values():
        name = f"team {t.name}"
        if not t.notes.is_dir():
            rep.add("error", name, f"notes folder {tilde(t.notes)} missing",
                    "check the path (folder team) or rejoin: synapse shared join")
            continue
        s = shared.team_status(t)
        in_store = t.stores is None or r.store in t.stores
        detail = (f"{t.transport}, {s['notes']} notes, author {t.author}, last sync {s['last_success'] or 'never'}"
                  + ("" if in_store else f"; not searched from store {r.store!r}"))
        if s["last_error"]:
            rep.add("warn", name, f"{detail}; last error: {s['last_error']}", f"run: synapse shared sync {t.name}")
        else:
            rep.add("ok", name, detail)
        if s["unpushed"]:
            rep.add("info", name, f"{s['unpushed']} commit(s) not pushed", f"after the user's OK: synapse shared push {t.name}")
        if s["conflicts"]:
            rep.add("warn", name, f"{len(s['conflicts'])} sync-conflict copies not indexed: "
                    + ", ".join(Path(c).name for c in s["conflicts"][:3]), "merge them into the original and delete the copy")


def check_gitignore(rep: Report, project_dir: Path) -> None:
    work = project_dir / ".claude-work"
    if not work.exists() or not paths.find_upwards(project_dir, ".git"):
        return
    probes = []
    if (work / "current").exists() or not paths.efforts_dir(project_dir).is_dir():
        probes.append(".claude-work/current/PLAN.md")
    if paths.efforts_dir(project_dir).is_dir():
        probes.append(".claude-work/efforts/x/PLAN.md")
    for probe_path in probes:
        probe = subprocess.run(["git", "-C", str(project_dir), "check-ignore", "-q", probe_path],
                               capture_output=True)
        if probe.returncode == 1:
            rep.add("warn", "gitignore", f"{tilde(work)} is not ignored by git ({probe_path})",
                    "add .claude-work/ to the repo's .gitignore (ask the user first)")
            return


def check_work_link(rep: Report, project_dir: Path) -> None:
    """Read-only: planning folders that are links (symlink or Windows junction) or
    lead out of the checkout. Parent folders of the checkout may be links."""
    root = paths.work_root(project_dir) or project_dir
    real_root = os.path.realpath(root)
    for parts in ((".claude-work",), (".claude-work", "current"), (".claude-work", "efforts")):
        path = Path(root).joinpath(*parts)
        target = os.path.realpath(path)
        # Resolved paths, not os.path.isjunction: that needs Python 3.12.
        if os.path.normcase(target) == os.path.normcase(os.path.join(real_root, *parts)):
            continue
        rep.add("warn", "work-link", f"{tilde(path)} is a link or leads out of the checkout "
                f"(to {tilde(target)}); auto mode prompts for every write through it",
                "remove the link itself (its target stays), then run: synapse effort take <slug>")
        if len(parts) == 1:   # what is inside goes through the same link
            return


# ---------- Efforts ----------

CLOSING_STALE_S = 3600        # a .closing claim this old is a crashed close
CLOSED_IN_PLACE_S = 86400     # a closed effort's folder still under efforts/ after a day
LARGE_PLAN_LINES = 400        # a current/PLAN.md this long is worth splitting


def _age(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def check_efforts(rep: Report, project_dir: Path) -> None:
    """Read-only: the project's effort folders. Silent when the project has none
    (and no current/PLAN.md long enough to split)."""
    root = paths.work_root(project_dir)
    if root is None:
        return
    base = paths.efforts_dir(root)
    if not base.is_dir():
        plan = paths.work_dir(root) / "PLAN.md"
        try:
            lines = len(plan.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            return
        if lines >= LARGE_PLAN_LINES:
            rep.add("info", "efforts", f"{tilde(plan)} has {lines} lines",
                    "to split it into one folder per effort, ask the user, then run: synapse effort migrate")
        return
    try:
        folders = sorted(p for p in base.iterdir()
                         if p.is_dir() and not p.name.startswith((".", "_")))
    except OSError as e:
        rep.add("warn", "efforts", f"cannot list {tilde(base)}: {e}")
        return
    open_n = problems = 0
    for folder in folders:
        try:
            meta = json.loads(paths.effort_file(root, folder.name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
        if not isinstance(meta, dict) or not isinstance(meta.get("status"), str):
            problems += 1
            rep.add("warn", "efforts", f"{tilde(folder)} has no readable effort.json",
                    "if it is a real effort, restore effort.json from the archive or move the folder out of "
                    "efforts/; Synapse never deletes it")
            continue
        if meta["status"] in paths.EFFORT_OPEN:
            open_n += 1
        elif meta["status"] in paths.EFFORT_CLOSED:
            age = _age(paths.effort_file(root, folder.name))
            if age is not None and age > CLOSED_IN_PLACE_S:
                rep.add("info", "efforts", f"closed effort {folder.name} is still in efforts/",
                        "the next synapse effort start moves it to efforts/_closed/; "
                        "close any program holding its files open")
        claim = paths.effort_claim(root, folder.name)
        age = _age(claim)
        if age is not None and age > CLOSING_STALE_S:
            problems += 1
            rep.add("warn", "efforts", f"{tilde(claim)} is a close claim older than an hour",
                    f"a close crashed; run synapse effort done {folder.name} again (it takes over a stale claim)")
    if not problems:
        rep.add("ok", "efforts", f"{len(folders)} effort folder(s), {open_n} open or parked")


# ---------- Entry point ----------

def check_namesake(rep: Report, project_dir: Path) -> None:
    """Warn when another plugin named `synapse` (not synapse@synapse) is enabled or installed.

    The life-sciences marketplace once shipped a Synapse.org connector under
    the same name, so its skills would share the /synapse: namespace.
    Read-only; a missing or unreadable file is skipped silently.
    """
    def load(path: Path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    found: dict[str, Path] = {}
    for path in (claude_dir() / "settings.json",
                 project_dir / ".claude" / "settings.json",
                 project_dir / ".claude" / "settings.local.json"):
        data = load(path)
        enabled = data.get("enabledPlugins") if isinstance(data, dict) else None
        if isinstance(enabled, dict):
            for pid, on in enabled.items():
                if on and isinstance(pid, str):
                    found.setdefault(pid, path)
    path = claude_dir() / "plugins" / "installed_plugins.json"
    data = load(path)
    installed = data.get("plugins") if isinstance(data, dict) else None
    if isinstance(installed, dict):
        for pid in installed:
            if isinstance(pid, str):
                found.setdefault(pid, path)
    for pid, where in found.items():
        if pid.startswith("synapse@") and pid != "synapse@synapse":
            rep.add("warn", "namesake",
                    f"another plugin named synapse ({pid}, in {tilde(where)}) shares the /synapse: namespace",
                    f"run: claude plugin uninstall {pid} (it was removed upstream; "
                    "the Synapse.org connector is available directly)")


UPDATE_BLOCKERS = ("DISABLE_UPDATES", "DISABLE_AUTOUPDATER", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")


def check_auto_update(rep: Report, project_dir: Path) -> None:
    """Whether Claude Code auto-updates the `synapse` marketplace (no network call).

    A settings file's `autoUpdate` on extraKnownMarketplaces.synapse beats the one
    in known_marketplaces.json; the default for a third-party marketplace is off.
    Silent when the marketplace is unknown (--plugin-dir) or a local directory.
    Read-only; a missing, unreadable or odd-shaped file is skipped silently.
    """
    def load(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    entries: list[tuple[dict, Path]] = []   # the synapse entries, highest precedence first
    envs: list[tuple[str, dict]] = []      # the same order for env variables
    for path in reversed(autocompact.settings_files(project_dir)):
        data = load(path)
        markets = data.get("extraKnownMarketplaces")
        if isinstance(markets, dict) and isinstance(markets.get("synapse"), dict):
            entries.append((markets["synapse"], path))
        if isinstance(data.get("env"), dict):
            envs.append((f"env of {tilde(path)}", data["env"]))
    envs.append(("the environment", dict(os.environ)))
    path = claude_dir() / "plugins" / "known_marketplaces.json"
    known = load(path).get("synapse")
    if isinstance(known, dict):
        entries.append((known, path))
    if not entries:
        return
    source = (known if isinstance(known, dict) else entries[0][0]).get("source")
    if isinstance(source, dict) and source.get("source") == "directory":
        return   # a local folder loads in place: there is nothing to update

    def decided_by(name: str) -> tuple[str, str]:
        """(where, value) from the first source that defines `name`, else ("", "").
        Settings files come first: Claude Code exports their env into the process."""
        return next(((where, str(env[name])) for where, env in envs if name in env), ("", ""))

    def is_set(value: str) -> bool:
        return value.strip().lower() in {"1", "true", "yes", "on"}

    def blocker() -> str:
        """"NAME in WHERE" for the variable that turns plugin auto-update off, or ""."""
        if is_set(decided_by("FORCE_AUTOUPDATE_PLUGINS")[1]):
            return ""
        for name in UPDATE_BLOCKERS:
            where, value = decided_by(name)
            # The desktop app sets this one for its own updater; plugins still update.
            if (name == "DISABLE_AUTOUPDATER" and where == "the environment"
                    and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop"):
                continue
            # Any non-empty value of the third counts, even "0".
            if value != "" if name == "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" else is_set(value):
                return f"{name} in {where}"
        return ""

    on, where = next(((e["autoUpdate"], p) for e, p in entries if isinstance(e.get("autoUpdate"), bool)),
                     (None, None))
    if on:
        state = f"on (set in {tilde(where)})"
    elif where:
        state = f"off (set in {tilde(where)})"
    elif any(p == autocompact.MANAGED_SETTINGS.get(sys.platform) for _, p in entries):
        state = ("not set for a managed marketplace (the default depends on the Claude Code "
                 "version; announced in 2.1.331 to become on)")
    else:
        state = "off (Claude Code's default)"
    by_hand = "or update by hand: claude plugin update synapse@synapse"
    toggle = "/plugin > Marketplaces > synapse > auto-update"
    missing = "new versions do not install and Claude Code shows no notice"
    blocked = blocker()
    if blocked:
        unset = f"unset {blocked.split()[0]} or set FORCE_AUTOUPDATE_PLUGINS=1"
        if on:
            rep.add("info", "auto-update", f"{state} but blocked by {blocked}: {missing}",
                    f"{unset}; {by_hand}")
        else:
            rep.add("info", "auto-update", f"{state}, and blocked by {blocked}: {missing}",
                    f"first {unset} (the /plugin toggle is hidden until then), then turn it on: "
                    f"{toggle}; {by_hand}")
    elif on:
        rep.add("ok", "auto-update", state)
    else:
        detail = f"{state}: {missing}" if state.startswith("off") else state
        rep.add("info", "auto-update", detail, f"to turn it on: {toggle}; {by_hand}")


def run(project_dir: Path) -> Report:
    rep = Report()
    try:
        r = paths.resolve(cwd=project_dir)
    except SystemExit as e:
        rep.add("error", "config", str(e))
        return rep
    check_runtime(rep, r)
    check_launch(rep)
    check_teams(rep, r)
    check_skills(rep, project_dir)
    check_rules(rep, project_dir)
    check_settings(rep, project_dir)
    check_namesake(rep, project_dir)
    check_auto_update(rep, project_dir)
    check_subagent_models(rep, project_dir)
    check_old_installs(rep, project_dir, r)
    check_gitignore(rep, project_dir)
    check_work_link(rep, project_dir)
    check_efforts(rep, project_dir)
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="synapse doctor", description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    rep = run(args.project_dir.resolve())
    if args.json:
        print(json.dumps(rep.items, indent=2))
    else:
        print("Synapse doctor (read-only except the launcher's cache)")
        for i in rep.items:
            print(f"  {i['level']:<6} {i['check']:<13} {i['detail']}")
            if i["fix"]:
                print(f"  {'':<6} {'':<13} fix: {i['fix']}")
        print(f"summary: {rep.count('ok')} ok, {rep.count('info')} info, "
              f"{rep.count('warn')} warn, {rep.count('error')} error")
    return 1 if rep.count("error") else 0


if __name__ == "__main__":
    sys.exit(main())
