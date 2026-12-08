#!/usr/bin/env python3
"""
effort_migrate.py — split .claude-work/current/ into effort folders.

  synapse effort migrate                      propose a split as JSON (read-only)
  synapse effort migrate --apply FILE         snapshot current/, then write the (edited) proposal
  synapse effort migrate --retire-current     move current/'s planning files to efforts/_closed/<snapshot id>-current/
  synapse effort migrate --apply FILE --retire-current
  synapse effort migrate [--apply FILE] --again   split again although current/ was already split

A successful apply writes efforts/.split.json (snapshot ID and the hashes of the files
split); while current/ still matches it, propose and apply refuse unless given --again.
--retire-current removes the marker once every file moved (a marker kept after that would
make a fresh current/PLAN.md look like the pre-split copy). A later run without
current/PLAN.md reports that the project is already split; it is not the "nothing here" case.

The proposal suggests; the user decides. Every unit with a heading becomes an effort with
status "active" (the detector never sets parked and never sends a unit to history). An effort
carries `suggest` ("history", "parked" or "") and `status_basis`, the human reason. "history"
means a done signal (its own mark, a name that ends in "- done", a Status line, every box
checked, or a weaker hint) and no open work anywhere in the unit; open work always cancels it.
"parked" means "not started". EXECUTION.md with any text always goes to an effort (the one of
its title, else a new one); a blank one goes to history. Lines outside every effort (the
standard sections, text before the first heading) go to history and are listed under
`history.sections`, one entry per section (from a heading, or the start of the file, up to
the next heading or effort range; headings count as content) with an `open_work` flag, and
a note names every section (15 at most). So an unedited --apply hides nothing: a unit
reaches history only when the user deletes its effort from the proposal. `suggest` and
`status_basis` are advisory: apply ignores them. `history.sections` is not: it must cover every
non-blank line that goes to history, and every line of an entry must go to history, or apply
refuses (see below). A proposal without `history.sections` (made by 2.9.0, which could send
open work to history) is refused.
Apply refuses an edit that would send a non-blank line to history unreported: every such
line must lie in a `history.sections` entry (`file` PLAN.md by default, or EXECUTION.md), so
deleting an effort means adding one entry per range it had. A range key that is present
must be a list of [first, last] integer pairs inside its file, unknown keys are refused, and
a changed NOTES.md is refused (a proposal without the NOTES.md source key is not checked). A
PLAN.md or EXECUTION.md that is not UTF-8 (UTF-16 from PowerShell 5) or cannot be read is
refused, not read as garbage or dropped.

The proposal lists line ranges of PLAN.md and EXECUTION.md per effort; every line
lands in exactly one effort or in the closed `history` effort. Apply copies the
ranges verbatim, never edits or deletes current/, and removes only the folders it
created if it fails. Retiring renames files one by one (os.rename); a file that
cannot be moved is left and named. Stdlib only.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import archive  # noqa: E402
import effort  # noqa: E402
import paths  # noqa: E402

EffortError = effort.EffortError
VERSION = 1
STANDARD = ("purpose", "constraints", "session hooks", "decision log", "backlog", "progress", "outcome")
CONTAINERS = ("strategy", "phases", "roadmap", "workstreams")
FILES = ("PLAN.md", "EXECUTION.md")
RETIRE = ("PLAN.md", "EXECUTION.md", "NOTES.md", "REPORT.md", "ARTIFACTS.md")
HISTORY_TITLE = "Finished work before the split"
# A fence line: up to 3 spaces, optional quote markers and one list marker, then 3+ backticks
# or tildes. CommonMark: the info string of a backtick fence holds no backtick, so
# "```npm test``` gates every merge." is text, not a fence.
FENCE = re.compile(r"^ {0,3}(?:>[ \t]?)*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(`{3,}|~{3,})(.*)$")
EFFORT_KEYS = {"slug", "title", "status", "suggest", "status_basis", "waiting_on", "plan", "execution"}
HISTORY_KEYS = {"slug", "title", "plan", "execution", "sections"}
SECTION_KEYS = {"file", "lines", "section", "open_work"}
HEAD = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*$")
BULLET = re.compile(r"^[-*+][ \t]+(?:\[[ xX]\][ \t]+)?\*\*(.+?)\*\*")
CHECK = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[([ xX])\]")
LISTITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(.*\S)")
_DONE_WORDS = r"done|complete|completed|finished|shipped|merged|released|cancelled|canceled"
# after the not-started phrase: nothing, a date, "on/in/as of <one token>", or a (note)
_TAIL = r"(?:[ \t]+(?:on|in|as[ \t]+of)[ \t]+[\w./#-]+|[ \t]+\d[\d./-]*|[ \t]*\([^)]*\))?[ \t.!)\]]*$"
_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})"
# an optional date, or a parenthesised one, after a done word
_DT = rf"(?:[ ]+{_DATE}|[ ]*\([ ]*{_DATE}[ ]*\))?"
_SEP = r"(?:[—–:(\[.,]|(?<=\s)-)[ \t]*"
_NS = r"not[ \t]+(?:yet[ \t]+)?started\b(?:[ \t]+yet\b)?"
SIG_NOT_STARTED = re.compile(rf"{_SEP}{_NS}{_TAIL}", re.I)
VALUE_NOT_STARTED = re.compile(rf"^{_NS}{_TAIL}", re.I)
STATUS_LINE = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?[*_]*status[*_]*(?:[ \t]*:|[ \t]+[—–-][ \t]+)[ \t]*[*_]*[ \t]*(.+?)[ \t*_]*$", re.I)
CROSSED = re.compile(r"[❌✗✖✘⚠]")
STRUCK = re.compile(rf"~~[^~]*?\b(?:{_DONE_WORDS})\b[^~]*?~~", re.I)
PHASE = re.compile(r"\bPhase[ \t]+([A-Za-z0-9]+(?:\.[0-9]+)*)", re.I)
TITLE = re.compile(r"^(Phase[ \t]+[A-Za-z0-9]+)[ \t]*[—–:.\-]+[ \t]*(.+)$", re.I)

# ---- what finishes a unit (only these; everything else is a hint for status_basis) ----
# S1: its own first line carries a mark: a check mark, its own checked box, "(done)", "(cancelled)"
OWN_BOX = re.compile(r"^[ \t]*(?:#{1,6}|[-*+]|\d+[.)])[ \t]+\[[xX]\]")
EXPLICIT = re.compile(r"✅|\((?:done|cancell?ed)\)", re.I)
# S2: the name is just a done word, or "<name> <sep> <done word> [date]"
PHASE_PREFIX = re.compile(r"^Phase[ ]+(?:\d+(?:\.\d+)?|[A-Za-z])(?:[ ]+[—–-][ ]+|:[ ]+|\.[ ]+)", re.I)
NAME_PLAIN = re.compile(rf"^(?:{_DONE_WORDS}){_DT}\.?$", re.I)
NAME_SEP = re.compile(rf"^(?P<name>\S.*?)(?P<sep>[ ][—–-][ ]|:[ ])(?:{_DONE_WORDS}){_DT}\.?$", re.I)
NAME_PAREN = re.compile(rf"^(?P<name>\S.*?)(?P<sep>[ ]\()(?:{_DONE_WORDS})(?:[ ]+{_DATE})?\)\.?$", re.I)
NAME_BAD_CHARS = re.compile(r"[—–:();,/]")
NAME_BAD_WORDS = re.compile(r"\b(?:not|never|pending|todo|to[ ]do|wip|in[ ]progress|open|blocked|partial|partially|almost|nearly|mostly|step|part|of)\b", re.I)
# S3: a Status value that is just a done word, optionally with a date
VALUE_DONE = re.compile(rf"^(?:{_DONE_WORDS}){_DT}\.?$", re.I)
# open work cancels every done signal, wherever it stands in the unit (code and quotes too)
OPEN_BOX = re.compile(r"\[[^\]xX✓✔]{0,3}\]|[☐□⬜]|<input\b(?![^>]*\bchecked\b)[^>]*\btype\s*=\s*[\"']?checkbox", re.I)
OPEN_WORDS = re.compile(
    r"\b(?:TODO|FIXME|remaining|pending|not[ \t]+done|not[ \t]+yet|not[ \t]+started|in[ \t]+progress|WIP|blocked|"
    r"next|left|outstanding|still[ \t]+to|TBD|later|deferred|on[ \t]+hold|follow-?ups?|re-?opened|"
    r"to[ \t-]do|unfinished|not[ \t]+finished|incomplete|need[ \t]+to|needs|awaiting|waiting[ \t]+on|"
    r"planned|upcoming|open[ \t]+question)\b|\u23f3|\U0001F6A7", re.I)
# weak hint: a done word that is not negated or qualified
DONE_WORD = re.compile(rf"\b(?:{_DONE_WORDS})\b", re.I)
QUALIFIED = re.compile(r"\b(?:not|never|isn['’]t|wasn['’]t|partial|partially|partly|almost|nearly|mostly|except|but|then|criteria|reverted|rollback|rolled[ \t]+back|definition[ \t]+of)\b|\d+(?:%|[ \t]*/[ \t]*\d+)", re.I)
CONFIRM = "; confirm with the user"


# ---- reading ---------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _blank(line: str) -> bool:
    """True when the line is empty once only space, tab, CR and LF are removed. str.strip()
    also drops NBSP, U+3000 and other Unicode spaces, so such a line would reach history unlisted."""
    return not line.strip(" \t\r\n")


def _text(raw: bytes) -> list[str]:
    out = [l.decode("utf-8", errors="replace").rstrip("\r\n") for l in raw.splitlines(keepends=True)]
    if out:
        out[0] = out[0].lstrip("\ufeff")   # a BOM must not hide the first heading
    return out


def _clean(text: str) -> str:
    text = re.sub(r"✅|\[[xX]\]|\((?:done|cancell?ed)\)|\*\*|__|`", "", text, flags=re.I)
    return " ".join(text.split()).strip(" .:-—–")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _cut(slug: str, n: int = 40) -> str:
    """slug cut to n characters, at the last dash when the cut would fall inside a word."""
    if len(slug) <= n:
        return slug
    if slug[n] != "-":
        i = slug.rfind("-", 0, n)
        if i >= n // 2:   # a cut back to a first short word would lose most of the name
            return slug[:i].strip("-")
    return slug[:n].strip("-")


def _slugify(text: str) -> str:
    return _cut(_norm(text))


def _plain(line: str) -> str:
    """A heading or bullet line without its marker, checkbox and emphasis marks."""
    line = re.sub(r"^[ \t]*(?:#{1,6}|[-*+]|\d+[.)])[ \t]+(?:\[[ xX]\][ \t]+)?", "", line)
    return " ".join(re.sub(r"\*\*|__|`", "", line).split())


def _bare(text: str) -> str:
    """text without symbol (So), format (Cf) and emoji-selector characters, spaces collapsed."""
    return " ".join("".join(c for c in text if unicodedata.category(c) not in ("So", "Cf")
                            and c != "️").split())


def _crossed(text: str) -> bool:
    return bool(CROSSED.search(text) or STRUCK.search(text))


def not_started(text: str, value: bool = False) -> bool:
    """The text says "not started" after a separator near its end, or (value=True: a Status
    value or a whole heading) at its start."""
    if _crossed(text):
        return False
    text = _bare(text)
    return bool(VALUE_NOT_STARTED.match(text) or (not value and SIG_NOT_STARTED.search(text)))


def _name_done(text: str) -> int | None:
    """S2: where the done phrase starts when `text` (a heading or bullet name) is just a done
    word, or "<name> <sep> <done word> [date]" with a plain name; else None. The name holds no
    - : ( ) ; , / and no status, negation or progress word. A leading "Phase <N>" is dropped."""
    text = " ".join(text.split())
    m = PHASE_PREFIX.match(text)
    off = m.end() if m else 0
    rest = text[off:]
    if NAME_PLAIN.match(rest):
        return off
    m = NAME_SEP.match(rest) or NAME_PAREN.match(rest)
    if m and not NAME_BAD_CHARS.search(m.group("name")) and not NAME_BAD_WORDS.search(m.group("name")):
        return off + m.start("sep")
    return None


def _value_done(value: str) -> bool:
    """S3: a Status value that is just a done word, with a date at most."""
    return not _crossed(value) and bool(VALUE_DONE.match(_bare(value)))


def _open_work(chunk: list[str]) -> bool:
    return any(OPEN_BOX.search(l) or OPEN_WORDS.search(l) for l in chunk)


def _strip_status(name: str) -> str:
    """name without a trailing status phrase ("- not started", "(shipped 2026-03-01)")."""
    m = SIG_NOT_STARTED.search(name)
    i = m.start() if m else _name_done(name)
    return name[:i].strip(" .:,-—–([") if i else name


def _unique(base: str, taken) -> str:
    """base, or base-2, base-3 ... that is a valid slug and not in `taken` (a set or predicate)."""
    is_taken = taken if callable(taken) else taken.__contains__
    base = base if paths.valid_slug(base) else (_slugify(f"{base}-effort") or "effort")
    cand, n = base, 2
    while not paths.valid_slug(cand) or is_taken(cand):
        suffix = f"-{n}"
        cand, n = _cut(base, 40 - len(suffix)) + suffix, n + 1
    return cand


def _ranges(numbers) -> list[list[int]]:
    out = []
    for n in sorted(numbers):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


# ---- the proposal ----------------------------------------------------------

def _code_mask(lines: list[str]) -> list[bool]:
    """Per line: whether it is inside (or opens or closes) a fenced code block."""
    code, fence = [], None
    for line in lines:
        m = FENCE.match(line.rstrip("\r\n"))
        if fence:
            code.append(True)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = None
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = m.group(1)
            code.append(True)
        else:
            code.append(False)
    return code


def _is_section(low: str, names: tuple) -> bool:
    """The heading text is one of `names`, optionally followed by non-letters only
    ("Progress", "Outcome:", "Phases (2)"); "Progress bar component" is an ordinary unit."""
    return any(low.startswith(n) and not re.search(r"[^\W\d_]", low[len(n):]) for n in names)


def parse_plan(lines: list[str]) -> tuple[list[dict], list[dict]]:
    """(units, fact candidates). A unit: start, end (0-based, end exclusive), name, suggest
    ("history", "parked" or ""), basis. Every unit becomes an effort; `suggest` only advises."""
    code = _code_mask(lines)

    starts, sect, facts, progress = [], None, [], []
    for i, line in enumerate(lines):
        if code[i]:
            continue
        m = HEAD.match(line)
        if m and len(m.group(1)) <= 2:
            name = m.group(2)
            low = _clean(name).lower()
            if len(m.group(1)) == 1:
                sect = None
                starts.append({"at": i, "label": None})
            elif _is_section(low, STANDARD):
                sect = ("progress" if low.startswith("progress")
                        else "constraints" if low.startswith("constraints") else "std")
                starts.append({"at": i, "label": None})
            elif _is_section(low, CONTAINERS):
                sect = "container"
                starts.append({"at": i, "label": None})
            else:
                sect = "other"
                starts.append({"at": i, "label": name, "first": line, "bullet": False})
        elif m and len(m.group(1)) == 3 and sect == "container":
            starts.append({"at": i, "label": m.group(2), "first": line, "bullet": False})
        elif sect == "container" and BULLET.match(line):
            starts.append({"at": i, "label": BULLET.match(line).group(1), "first": line, "bullet": True})
        elif sect == "progress":
            c = CHECK.match(line)
            if c and c.group(1) in "xX":
                progress.append(line)
        elif sect == "constraints":
            li = LISTITEM.match(line)
            if li:
                facts.append({"line": i + 1, "text": li.group(1)})

    units = []
    for k, s in enumerate(starts):
        if s["label"] is None:
            continue
        end = starts[k + 1]["at"] if k + 1 < len(starts) else len(lines)
        label, first = s["label"], s["first"]
        # a phase heading owns the bold bullets under it when looking for open work
        family_end = end
        if not s["bullet"]:
            j = k + 1
            while j < len(starts) and starts[j].get("bullet"):
                j += 1
            family_end = starts[j]["at"] if j < len(starts) else len(lines)
        body = [lines[j] for j in range(s["at"], end) if not code[j]]
        boxes = [CHECK.match(l).group(1) for l in body if CHECK.match(l)]
        value, has_status = "", False
        for l in body[1:]:
            if HEAD.match(l):   # a Status line below a sub-heading belongs to that step
                break
            m = STATUS_LINE.match(l)
            if m:
                value, has_status = m.group(1), True
                break
        plain = _plain(first)
        name_text = plain
        if s["bullet"]:   # the text after the closing ** must start with a separator
            after = " ".join(re.sub(r"\*\*|__|`", "", first[BULLET.match(first).end():]).split())
            name_text = (label + ("" if after.startswith(":") else " ") + after
                         if after[:1] in ("—", "–", ":", "(") or after.startswith("- ") else "")
        ns_status = has_status and not_started(value, value=True)
        ns = ns_status or not_started(plain)
        crossed = _crossed(first) or (has_status and _crossed(value))
        is_open = _open_work(lines[s["at"]:family_end])
        # strong evidence (S1-S4); a Status line that is not S3's form cancels S1, S2 and S4
        status_ok = has_status and _value_done(value)
        status_other = has_status and not status_ok
        strong = None
        if not crossed:
            if EXPLICIT.search(first) or OWN_BOX.match(first):
                strong = "its heading carries a done mark"
            elif status_ok:
                strong = "its Status line says done"
            elif name_text and _name_done(name_text) is not None:
                strong = "its heading says done"
            elif boxes and all(b in "xX" for b in boxes):
                strong = "every checkbox in it is checked"
            if status_other:
                strong = None
        # weak hints only shape the basis
        hint = None
        if not crossed:
            src, why = (value, "its Status line says done") if has_status else (plain, "its heading says done")
            if DONE_WORD.search(src) and not QUALIFIED.search(src):
                hint = why
        ph = PHASE.search(label)
        if ph and not hint and not crossed:
            ref = re.compile(rf"\bPhase[ \t]+{re.escape(ph.group(1))}(?![A-Za-z0-9]|\.[0-9])", re.I)
            if any(ref.search(l) for l in progress):
                hint = "Progress lists it as checked"
        suggest = ""
        if ns:
            suggest = "parked"
            basis = "suggest parked: its " + ("Status line" if ns_status else "heading") + " says not started"
        elif (strong or hint) and not is_open:
            suggest = "history"
            basis = f"suggest history: {strong}" if strong else f"suggest history: looks finished ({hint})"
        elif strong or hint:
            basis = "looks finished but has open work" + CONFIRM
        elif has_status:
            basis = "its Status line does not say done" + CONFIRM
        else:
            basis = "no status found" + CONFIRM
        units.append({"start": s["at"], "end": end, "name": _strip_status(_clean(label)) or _clean(label),
                      "suggest": suggest, "basis": basis})
    return units, facts


def _marker(root) -> dict | None:
    """The split marker when it is readable and every recorded hash still equals the
    file on disk; None when absent, unreadable or current/ changed since the split."""
    try:
        m = json.loads(paths.split_marker(root).read_text(encoding="utf-8-sig"))
        sid, srcs = m["snapshot_id"], m["sources"]
        if not isinstance(sid, str) or not sid or not isinstance(srcs, dict) or not srcs:
            return None
        cur = paths.work_dir(root)
        for name, want in srcs.items():
            raw = _read(cur / name)
            if name not in FILES or raw is None or _sha(raw) != want:
                return None
        return {"snapshot_id": sid}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _refuse_if_split(root, again: bool) -> None:
    m = None if again else _marker(root)
    if m:
        raise EffortError(f".claude-work/current/ was already split into efforts (snapshot {m['snapshot_id']}) "
                          "and has not changed since. Move it away with `synapse effort migrate "
                          "--retire-current`, or pass --again to split it once more.")


def _retired_folder(root) -> str | None:
    """The newest efforts/_closed/ folder holding a retired PLAN.md (an effort folder, which has
    an effort.json, is not one), else None."""
    try:
        found = sorted(f for f in paths.closed_dir(root).iterdir()
                       if (f / "PLAN.md").is_file() and not (f / "effort.json").exists())
    except OSError:
        return None
    return effort._rel(found[-1]) if found else None


def _exec_title(raw: bytes | None) -> tuple[str | None, bool]:
    """(task title of EXECUTION.md or None, whether its title line says done)."""
    lines = _text(raw or b"")
    for line, in_code in zip(lines, _code_mask(lines)):
        m = None if in_code else re.match(r"^#[ \t]+(.+?)\s*$", line)
        if not m:
            continue
        text = " ".join(re.sub(r"\*\*|__|`", "", m.group(1)).split())
        title = re.sub(r"^EXECUTION\b[ \t]*[—–:\-]*[ \t]*", "", text, flags=re.I)
        title = re.sub(r"[ \t]*\((?:\d{4}-\d{2}-\d{2}|<[^>]*>)\)$", "", title).strip(" .:—–-")
        return (title or None), bool(title) and _name_done(title) is not None
    return None, False


def propose(root, again: bool = False) -> dict:
    _refuse_if_split(root, again)
    cur = paths.work_dir(root)
    plan_raw = _read(cur / "PLAN.md", strict=True)
    if plan_raw is None:
        if paths.efforts_dir(root).is_dir():
            kept = _retired_folder(root)
            raise EffortError("current/ holds no PLAN.md to split: this project already uses effort folders. "
                              "Run `synapse effort list` to see them"
                              + (f" (the old planning files are in {kept})." if kept else "."))
        raise EffortError("no .claude-work/current/PLAN.md to split")
    exec_raw = _read(cur / "EXECUTION.md", strict=True)
    plan_lines = plan_raw.splitlines(keepends=True)
    units, facts = parse_plan(_text(plan_raw))
    source = {"PLAN.md": {"sha256": _sha(plan_raw), "lines": len(plan_lines)}}
    notes_raw = _read(cur / "NOTES.md")
    source["NOTES.md"] = {"sha256": _sha(notes_raw) if notes_raw is not None else None}
    exec_n = 0
    if exec_raw is not None:
        exec_n = len(exec_raw.splitlines(keepends=True))
        source["EXECUTION.md"] = {"sha256": _sha(exec_raw), "lines": exec_n}

    used, efforts, taken = set(), [], set()
    free = lambda s: s in used or paths.effort_dir(root, s).exists()  # noqa: E731

    for u in units:
        slug = _unique(_slugify(u["name"]), free)
        used.add(slug)
        t = TITLE.match(u["name"])
        title = (t.group(2) if t else u["name"]).strip(" .:-—–") or slug
        taken.update(range(u["start"] + 1, u["end"] + 1))
        efforts.append({"slug": slug, "title": title, "status": "active", "suggest": u["suggest"],
                        "status_basis": u["basis"], "waiting_on": "",
                        "plan": [[u["start"] + 1, u["end"]]], "execution": [],
                        "_names": {_norm(title), _norm(u["name"])} - {""}})
    n_units = len(efforts)
    hist = _unique("history", free)
    used.add(hist)   # the active task's effort must not take the history slug
    exec_lines = _text(exec_raw) if exec_raw is not None else []
    exec_live = any(not _blank(l) for l in exec_lines)
    exec_where, placeholder, exec_done = "", False, False
    if exec_live:
        title, done = _exec_title(exec_raw)
        if title and re.fullmatch(r"<[^<>]*>", title):
            title, placeholder = None, True
        keys = {_norm(title)} if title else set()
        if done:   # "<name> - done": match by the name too; a bare done word has no name
            base = title[:_name_done(title)].strip(" .:,-—–([")
            keys.add(_norm(base))
            title = base or None
        keys -= {""}
        title = title or "Active task from EXECUTION.md"
        exec_done = done and not _open_work(exec_lines)
        match = next((e for e in efforts if keys & e["_names"]), None)
        if match:
            both = exec_done and match["suggest"] == "history"
            if not both:
                match["suggest"], match["status_basis"] = "", "the active task in EXECUTION.md"
            else:
                match["status_basis"] = "suggest history: its heading and the title of EXECUTION.md say done"
            match["execution"] = [[1, exec_n]]
            exec_where = f"the effort {match['slug']}"
        else:
            slug = _unique(_slugify(title), free)
            used.add(slug)
            efforts.append({"slug": slug, "title": title, "status": "active",
                            "suggest": "history" if exec_done else "",
                            "status_basis": ("suggest history: the title of EXECUTION.md says done, and it holds no open work"
                                             if exec_done else "the active task in EXECUTION.md"),
                            "waiting_on": "", "plan": [], "execution": [[1, exec_n]]})
            exec_where = f"a new effort, {slug}, with an empty plan"
    for e in efforts:
        e.pop("_names", None)
    plan_text = _text(plan_raw)
    history = {"slug": hist, "title": HISTORY_TITLE,
               "plan": _ranges(set(range(1, len(plan_lines) + 1)) - taken),
               "execution": [] if exec_live or not exec_n else [[1, exec_n]]}
    history["sections"] = _history_sections(plan_text, history["plan"])
    covered = sum(b - a + 1 for e in efforts for a, b in e["plan"]) + sum(b - a + 1 for a, b in history["plan"])
    if covered != len(plan_lines):
        raise EffortError("internal error: the proposal does not cover every line of PLAN.md once")
    count = lambda k: sum(e["suggest"] == k for e in efforts[:n_units])  # noqa: E731
    notes = [f"{n_units} unit(s) became efforts, all active. Suggested: {count('history')} for history, "
             f"{count('parked')} parked. Nothing was moved for you: each effort's `suggest` and "
             "status_basis say what the detector saw; to move an effort to history, delete it from `efforts`."]
    if not n_units:
        notes.append("No unit was found; edit the proposal to name the efforts, or start one with "
                     "`synapse effort start`.")
    secs = history["sections"]
    if secs:
        ordered = [x for x in secs if x["open_work"]] + [x for x in secs if not x["open_work"]]
        names = ", ".join(f"{x['section']} {x['lines'][0]}-{x['lines'][1]}" + (" (open work)" if x["open_work"] else "")
                          for x in ordered[:15])
        more = f", and {len(ordered) - 15} more" if len(ordered) > 15 else ""
        notes.append(f"{len(secs)} section(s) outside every effort go to history, {sum(x['open_work'] for x in secs)} "
                     f"with open work: {names}{more}. Give a range to an effort by editing the proposal if it is live work.")
    if placeholder:
        notes.append(f"The title of EXECUTION.md is a template placeholder; it went to {exec_where}. If it belongs "
                     "to another effort, move its line range into that effort's `execution` list.")
    elif exec_done:
        notes.append(f"The title of EXECUTION.md says it is done; it still went to {exec_where}, status active. "
                     "Delete that effort if it is finished.")
    elif exec_where:
        notes.append(f"EXECUTION.md is the active task and went to {exec_where}. To give parts of it "
                     "(its `## Resume` among them) to other efforts, move their line ranges between "
                     "the `execution` lists.")
    elif exec_n:
        notes.append("EXECUTION.md has no text: all of it is listed under history (nothing to hide).")
    if (cur / "NOTES.md").is_file():
        notes.append("current/NOTES.md is copied whole into the history effort.")
    return {"version": VERSION, "source": source, "efforts": efforts, "history": history,
            "fact_candidates": facts, "notes": notes}


def _history_sections(lines: list[str], ranges: list[list[int]]) -> list[dict]:
    """One entry per section of the history ranges that holds any non-blank line (headings
    count): a section runs from a heading, or the start of a range, to the next heading or the
    end of the range. `section` is its heading text (the nearest heading above when it starts
    mid-section, else "(before the first heading)"). `open_work` is true when it holds an open
    box or word, or lies under a Backlog or container heading."""
    code = _code_mask(lines)
    heads = [(i, len(HEAD.match(l).group(1)), _plain(l)) for i, l in enumerate(lines) if not code[i] and HEAD.match(l)]

    def above(i):
        return next(((lv, t) for j, lv, t in reversed(heads) if j <= i), (0, ""))

    def top(i):   # the nearest heading of level 1-2 at or above line i
        return next((t for j, lv, t in reversed(heads) if j <= i and lv <= 2), "")

    out = []
    for a, b in ranges:
        cuts = [a - 1] + [j for j, _, _ in heads if a - 1 < j <= b - 1]
        for k, start in enumerate(cuts):
            end = cuts[k + 1] if k + 1 < len(cuts) else b
            idx = range(start, end)
            if all(_blank(lines[i]) for i in idx):
                continue
            low = _clean(top(start)).lower()
            container = _is_section(low, ("backlog",) + CONTAINERS)
            out.append({"lines": [start + 1, end], "section": above(start)[1] or "(before the first heading)",
                        "open_work": container or _open_work([lines[i] for i in idx])})
    return out


def _read(path: Path, strict: bool = False) -> bytes | None:
    """The file's bytes; None when absent. Unreadable: None, or (strict) an EffortError
    naming the path, so a locked or protected file is not mistaken for an absent one."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        if strict:
            raise EffortError(f"cannot read {path}: {e}")
        return None
    if strict and (raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw):
        raise EffortError(f"{path.name} is not UTF-8 (it looks like UTF-16, as PowerShell 5 writes with `>`); "
                          "save it as UTF-8 and run again")
    return raw


# ---- apply -----------------------------------------------------------------

def _ranges_of(entry, key, total, where):
    out = []
    if key not in entry:
        return out
    val = entry[key]
    if not isinstance(val, list):
        raise EffortError(f"{where}: {key} must be a list of [first, last] line ranges, not {val!r}")
    for r in val:
        if (not isinstance(r, (list, tuple)) or len(r) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in r)
                or not 1 <= r[0] <= r[1] <= total):
            raise EffortError(f"{where}: bad {key} range {r!r} (lines 1-{total})")
        out.append((r[0], r[1]))
    return out


def _check_sections(secs, totals) -> list[tuple[str, int, int]]:
    """history.sections checked: entries with a `file` (default PLAN.md) and a `lines` pair."""
    if not isinstance(secs, list):
        raise EffortError("history: sections must be a list")
    out = []
    for s in secs:
        if not isinstance(s, dict):
            raise EffortError(f"history.sections: {s!r} is not an object")
        extra = sorted(set(s) - SECTION_KEYS)
        if extra:
            raise EffortError(f"history.sections: unknown key(s) {extra} (allowed: {sorted(SECTION_KEYS)})")
        name = s.get("file", "PLAN.md")
        if name not in FILES:
            raise EffortError(f"history.sections: file must be PLAN.md or EXECUTION.md, not {name!r}")
        r = s.get("lines")
        if (not isinstance(r, (list, tuple)) or len(r) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in r)
                or not 1 <= r[0] <= r[1] <= totals[name]):
            raise EffortError(f"history.sections: bad lines {r!r} for {name} (lines 1-{totals[name]})")
        out.append((name, r[0], r[1]))
    return out


def _uncovered(raws, rest, secs) -> list[str]:
    """Messages for non-blank history lines that no history.sections entry covers."""
    msgs = []
    for name in FILES:
        covered = set()
        for f, a, b in secs:
            if f == name:
                covered |= set(range(a, b + 1))
        lines = _text(raws[name]) if raws[name] is not None else []
        for ent in _history_sections(lines, [list(r) for r in rest[name]]):
            a, b = ent["lines"]
            bad = [n for n in range(a, b + 1) if not _blank(lines[n - 1]) and n not in covered]
            if not bad:
                continue
            for x, y in _ranges(bad):
                head = ent["section"]
                msgs.append(f'{name} lines {x}-{y} ("{head}") go to history but are not in history.sections; if the user '
                            f'confirmed this goes to history, add {{"file": "{name}", "lines": [{x}, {y}], "section": '
                            f'{json.dumps(head, ensure_ascii=False)}, "open_work": {json.dumps(ent["open_work"])}}} to history.sections, '
                            "else give the lines to an effort")
    return msgs


def validate(root, prop) -> dict:
    """The proposal checked against the files now on disk; the normalized plan, or EffortError."""
    if not isinstance(prop, dict) or type(prop.get("version")) is not int or prop["version"] != VERSION:
        raise EffortError(f"not a version {VERSION} proposal")
    cur = paths.work_dir(root)
    src = prop.get("source")
    if not isinstance(src, dict) or "PLAN.md" not in src:
        raise EffortError("the proposal has no source hash for PLAN.md")
    raws, totals = {}, {}
    for name in FILES:
        raw = _read(cur / name, strict=True)
        want = src.get(name)
        have = _sha(raw) if raw is not None else None
        if name in src and not (isinstance(want, dict) and isinstance(want.get("sha256"), str)):
            raise EffortError(f"source {name}: needs an object with a sha256 string")
        wanted = want["sha256"] if name in src else None
        if wanted != have:
            raise EffortError(f"{name} changed since the proposal; run `synapse effort migrate` again")
        raws[name] = raw
        totals[name] = len(raw.splitlines(keepends=True)) if raw is not None else 0
    if "NOTES.md" in src:   # 2.9.1 proposals made before this key existed are not checked
        want = src["NOTES.md"]
        notes_raw = _read(cur / "NOTES.md")
        if not isinstance(want, dict) or want.get("sha256") != (_sha(notes_raw) if notes_raw is not None else None):
            raise EffortError("NOTES.md changed since the proposal; run `synapse effort migrate` again")
    efforts = prop.get("efforts")
    history = prop.get("history")
    if not isinstance(efforts, list) or not isinstance(history, dict):
        raise EffortError("the proposal needs an efforts list and a history object")
    if "sections" not in history:
        raise EffortError("this proposal was made by Synapse 2.9.0, which could send open work to history; "
                          "run `synapse effort migrate` again and confirm the new proposal")
    secs = _check_sections(history["sections"], totals)
    seen, plan_used, exec_used, out = set(), set(), set(), []
    for e in efforts + [history]:
        is_hist = e is history
        where = f"history" if is_hist else f"effort {e.get('slug')!r}" if isinstance(e, dict) else "an effort"
        if not isinstance(e, dict):
            raise EffortError(f"{where}: not an object")
        extra = sorted(set(e) - (HISTORY_KEYS if is_hist else EFFORT_KEYS))
        if extra:
            raise EffortError(f"{where}: unknown key(s) {extra} (allowed: {sorted(HISTORY_KEYS if is_hist else EFFORT_KEYS)})")
        slug = e.get("slug")
        if not paths.valid_slug(slug):
            raise EffortError(f"{where}: invalid slug {slug!r} (1-40 lower-case letters, digits and dashes)")
        if slug in seen:
            raise EffortError(f"slug {slug!r} is used twice")
        seen.add(slug)
        if paths.effort_dir(root, slug).exists():
            raise EffortError(f"a folder for {slug!r} exists in .claude-work/efforts/; pick another slug")
        status = "done" if is_hist else e.get("status")
        if not is_hist and not (isinstance(status, str) and status in paths.EFFORT_OPEN):
            raise EffortError(f"{where}: status must be active, waiting or parked, not {status!r}")
        waiting = " ".join(str(e.get("waiting_on") or "").split())
        if status == "waiting" and not waiting:
            raise EffortError(f"{where}: a waiting effort needs waiting_on")
        for field in ("title", "waiting_on"):
            v = e.get(field)
            if v is not None and not isinstance(v, str):
                raise EffortError(f"{where}: {field} must be text")
            try:
                (v or "").encode("utf-8")
            except UnicodeEncodeError:
                raise EffortError(f"{where}: {field} holds characters that cannot be written as UTF-8")
        item = {"slug": slug, "title": " ".join(str(e.get("title") or slug).split()), "status": status,
                "waiting_on": waiting if status == "waiting" else "", "hist": is_hist}
        for key, name, used in (("plan", "PLAN.md", plan_used), ("execution", "EXECUTION.md", exec_used)):
            rs = _ranges_of(e, key, totals[name], where)
            for a, b in rs:
                span = set(range(a, b + 1))
                if span & used:
                    raise EffortError(f"{where}: {name} lines {a}-{b} overlap another effort's ranges")
                used |= span
            item[key] = rs
        out.append(item)
    for key, name, used in (("plan", "PLAN.md", plan_used), ("execution", "EXECUTION.md", exec_used)):
        rest = _ranges(set(range(1, totals[name] + 1)) - used)
        out[-1][key] = sorted(out[-1][key] + [tuple(r) for r in rest])
    inside = {n: {i for a, b in out[-1][k] for i in range(a, b + 1)}
              for n, k in (("PLAN.md", "plan"), ("EXECUTION.md", "execution"))}
    for f, a, b in secs:
        stray = [i for i in range(a, b + 1) if i not in inside[f]]
        if stray:
            x = ", ".join(f"{p}-{q}" if p != q else str(p) for p, q in _ranges(stray))
            raise EffortError(f'history.sections entry {{"file": "{f}", "lines": [{a}, {b}]}} covers {f} lines {x}, '
                              "which do not go to history (an effort keeps them); narrow the entry to the history "
                              "lines or remove it")
    gone = _uncovered(raws, {"PLAN.md": out[-1]["plan"], "EXECUTION.md": out[-1]["execution"]}, secs)
    if gone:
        raise EffortError("; ".join(gone))
    return {"efforts": out, "raw": raws}


def _chunks(lines: list[bytes], ranges, eol: bytes) -> bytes:
    parts = []
    for a, b in ranges:
        seg = b"".join(lines[a - 1:b])
        if seg and not seg.endswith((b"\n", b"\r")):
            seg += eol
        parts.append(seg)
    return b"".join(parts)


def _snapshot(root, r, now) -> str:
    """Copy current/'s files to the archive as <date>-pre-split. ARTIFACTS is copied whole
    and not marked archived (that would write to current/), so a later ordinary archive of
    current/ may repeat those artifact links once."""
    cur = paths.work_dir(root)
    sources = {p: cur / f"{p}.md" for p in archive.PREFIXES
               if p != "ARTIFACTS" and (cur / f"{p}.md").is_file()}
    try:
        sid, _ = archive.copy_to_archive(cur, r, f"{now:%Y-%m-%d-%H%M}-pre-split", sources)
        if (cur / "ARTIFACTS.md").is_file():
            archive.put(r.archive_dir / f"ARTIFACTS_{sid}.md", cur / "ARTIFACTS.md")
    except (OSError, ValueError) as e:
        raise EffortError(f"snapshot failed, nothing else written: {e}")
    return sid


def _write_marker(root, sid, raws, now) -> None:
    sources = {n: _sha(raws[n]) for n in FILES if raws[n] is not None}
    data = json.dumps({"snapshot_id": sid, "sources": sources, "time": effort._iso(now)}, indent=2) + "\n"
    effort._write_bytes(paths.split_marker(root), data.encode("utf-8"))


def apply(root, prop, now, again: bool = False) -> dict:
    _refuse_if_split(root, again)
    plan = validate(root, prop)
    cur = paths.work_dir(root)
    r = paths.resolve(cwd=root)
    sid = _snapshot(root, r, now)
    raws = plan["raw"]
    lines = {n: (raws[n] or b"").splitlines(keepends=True) for n in FILES}
    for n in FILES:   # a BOM belongs to the source file, not mid-file under the new header
        if lines[n] and lines[n][0].startswith(b"\xef\xbb\xbf"):
            lines[n][0] = lines[n][0][3:]
    eol = b"\r\n" if b"\r\n" in raws["PLAN.md"] else b"\n"
    enc = lambda s: s.replace("\n", eol.decode()).encode("utf-8")  # noqa: E731
    today, stamp = f"{now:%Y-%m-%d}", effort._iso(now)
    created = []
    made_efforts = not paths.efforts_dir(root).exists()
    try:
        for e in plan["efforts"]:
            slug, title = e["slug"], e["title"]
            # exclusive create: a folder another session started since validate is an error,
            # and is not ours to remove.
            paths.effort_dir(root, slug).mkdir(parents=True, exist_ok=False)
            created.append(slug)
            if e["hist"]:
                meta = {"title": title, "status": "done", "waiting_on": "", "archive_id": sid,
                        "reason": "finished before the split", "created": stamp}
            else:
                meta = {"title": title, "status": e["status"], "waiting_on": e["waiting_on"],
                        "reason": "", "archive_id": "", "created": stamp}
            effort.write(root, slug, meta)
            folder = paths.effort_dir(root, slug)
            head = enc(f"# PLAN — {title}\n<!-- Split from .claude-work/current/PLAN.md on {today}; "
                       f"snapshot {sid}. -->\n\n")
            effort._write_bytes(folder / "PLAN.md", head + _chunks(lines["PLAN.md"], e["plan"], eol))
            if e["execution"]:
                head = enc(f"# EXECUTION — {title} ({today})\n\n")
                body = head + _chunks(lines["EXECUTION.md"], e["execution"], eol)
            else:
                body = enc(effort._template("EXECUTION.md", title, today))
            effort._write_bytes(folder / "EXECUTION.md", body)
            if e["hist"] and (cur / "NOTES.md").is_file():
                effort._write_bytes(folder / "NOTES.md", (cur / "NOTES.md").read_bytes())
        _write_marker(root, sid, raws, now)   # last, so a rollback never leaves one
    except Exception as ex:
        for slug in created:
            shutil.rmtree(paths.effort_dir(root, slug), ignore_errors=True)
        try:
            paths.split_marker(root).unlink()
        except OSError:
            pass
        if made_efforts:   # an empty efforts/ would switch the project's layout
            try:
                os.rmdir(paths.efforts_dir(root))
            except OSError:
                pass
        raise EffortError(f"apply failed, the folders it created were removed (snapshot {sid} stays): {ex}")
    hist = next(e["slug"] for e in plan["efforts"] if e["hist"])
    return {"snapshot_id": sid, "created": [s for s in created if s != hist], "history": hist,
            "retired": False, "current": effort._rel(cur)}


# ---- retire ----------------------------------------------------------------

def _pre_split_id(root, r) -> str | None:
    """The newest archived -pre-split session whose files equal current/ now, else None."""
    cur = paths.work_dir(root)
    now_files = {p: cur / f"{p}.md" for p in archive.PREFIXES if (cur / f"{p}.md").is_file()}
    snaps = [s for s in archive.discover_sessions(r.archive_dir) if re.search(r"-pre-split(?:-v\d+)?$", s["id"])]
    if snaps and archive.content_hash(snaps[-1]["files"]) == archive.content_hash(now_files):
        return snaps[-1]["id"]
    return None


def retire(root, sid, result: dict) -> dict:
    cur, closed = paths.work_dir(root), paths.closed_dir(root)
    target, n = closed / f"{sid}-current", 2   # not <sid>: the history effort sweeps there
    while target.exists():
        target = closed / f"{sid}-current-{n}"
        n += 1
    moved, left = [], []
    for name in RETIRE:
        if not (cur / name).is_file():
            continue
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.rename(cur / name, target / name)
            moved.append(name)
        except OSError:
            left.append(name)
    if not left:
        try:
            paths.split_marker(root).unlink()
        except OSError:
            pass
    return {**result, "snapshot_id": sid, "retired": True, "moved": moved, "left": left,
            "folder": effort._rel(target), "current": effort._rel(cur)}


def retire_alone(root, now) -> dict:
    if not paths.efforts_dir(root).is_dir():
        raise EffortError("this project has no efforts folder; run `synapse effort migrate` first")
    cur = paths.work_dir(root)
    if not any((cur / n).is_file() for n in RETIRE):
        raise EffortError("no planning files left in .claude-work/current/")
    r = paths.resolve(cwd=root)
    m = _marker(root)
    sid = (m and m["snapshot_id"]) or _pre_split_id(root, r) or _snapshot(root, r, now)
    return retire(root, sid, {})


# ---- command line ----------------------------------------------------------

def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="synapse effort migrate",
        description="Split .claude-work/current into effort folders. With no flags: print a JSON "
                    "proposal (read-only) with line ranges per effort. Edit it, then --apply it.")
    p.add_argument("--apply", metavar="FILE", help="snapshot current/, then write the proposal in FILE")
    p.add_argument("--retire-current", action="store_true",
                   help="move current/'s planning files to efforts/_closed/<snapshot id>-current/")
    p.add_argument("--again", action="store_true",
                   help="split current/ even though it was already split and has not changed")
    args = p.parse_args(argv)
    try:
        root = paths.work_root(Path.cwd())
        if root is None:
            raise EffortError("no .claude-work folder here; nothing to split")
        now = effort._now()
        if args.apply:
            try:
                prop = json.loads(Path(args.apply).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as e:
                raise EffortError(f"cannot read the proposal {args.apply}: {e}")
            out = apply(root, prop, now, args.again)
            if args.retire_current:
                out = retire(root, out["snapshot_id"], out)
        elif args.retire_current:
            out = retire_alone(root, now)
        else:
            out = propose(root, args.again)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    except EffortError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
