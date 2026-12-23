#!/usr/bin/env python3
"""
effort_take.py — work on an effort whose folder lives in another checkout of the
same repository (`synapse effort take` and `return`).

`take` copies the effort folder into this checkout (the copy), records where it
came from (effort.json `taken_from`) and a hash of every file copied (the base,
in .base.json), and marks the source effort `in_use_by` this checkout. `sync`
writes what changed only in the copy back to the source; a file that changed on
both sides is a conflict, and then nothing is written. Nothing is ever pulled
from the source into the copy, and nothing is ever deleted in the source. Links
are never followed and never made. Stdlib only; no git calls.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import time
import uuid
from datetime import datetime
from pathlib import Path

import effort
import paths
from effort import EffortError

FIELDS = ("status", "waiting_on", "reason", "title")   # of effort.json, carried back to the source
SKIP_TOP = ("effort.json", ".closing", ".base.json")
TEMP_FILE = re.compile(r"(\.\d+\.tmp|^\.EXECUTION-.*\.tmp|^\.DS_Store)$")
OTHER = "?"               # a path that holds something else than a plain readable file
HOOK_BUDGET_S = 0.7       # SessionEnd hooks share 1.5 s


# ---- small helpers ---------------------------------------------------------

def _is_link(path) -> bool:
    """A symlink, or a Windows junction. False for a missing path."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    tag = getattr(st, "st_reparse_tag", 0)
    return bool(tag) and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def _inside(path, root) -> bool:
    """`path` resolves to where it is spelled, under `root`."""
    want = os.path.join(os.path.realpath(root), os.path.relpath(path, root))
    return os.path.normcase(os.path.realpath(path)) == os.path.normcase(want)


def _exists(checkout) -> bool:
    try:
        return Path(checkout).is_dir() and (Path(checkout) / ".git").exists()
    except OSError:
        return False


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _walk(folder: Path, rel: str = ""):
    """(relative posix path, kind) under `folder`: "dir", "file" or "link".
    Links are reported and never entered; other special files count as links."""
    with os.scandir(folder) as it:
        entries = sorted(it, key=lambda e: e.name)
    for e in entries:
        name = f"{rel}{e.name}"
        if (not rel and e.name in SKIP_TOP) or TEMP_FILE.search(e.name):
            continue
        if _is_link(e.path):
            yield name, "link"
        elif e.is_dir(follow_symlinks=False):
            yield name, "dir"
            yield from _walk(Path(e.path), name + "/")
        elif e.is_file(follow_symlinks=False):
            yield name, "file"
        else:
            yield name, "link"


def _state(folder: Path, rel: str) -> str | None:
    """The hash of a file in the source, None when absent, OTHER when a link,
    a folder or anything unreadable is in the way."""
    cur = folder
    parts = rel.split("/")
    for i, part in enumerate(parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return None
        except OSError:
            return OTHER
        if _is_link(cur):
            return OTHER
        if i < len(parts) - 1:
            if not stat.S_ISDIR(st.st_mode):
                return OTHER
        elif not stat.S_ISREG(st.st_mode):
            return OTHER
    try:
        return _sha(cur.read_bytes())
    except OSError:
        return OTHER


def _claimed(root, slug: str) -> bool:
    claim = paths.effort_claim(root, slug)
    return claim.exists() and effort._claim_fresh(claim)


# ---- who holds what --------------------------------------------------------

def base_of(root, slug: str, meta: dict) -> dict | None:
    """The take record of a copy: its base. None for an ordinary effort, which
    includes a folder copied by hand."""
    t = _dict(meta.get("taken_from"))
    if not (t.get("id") and t.get("path")):
        return None
    base = paths._json_dict(paths.effort_base(paths.effort_dir(root, slug)))
    if not base or not isinstance(base.get("files"), dict) or base.get("id") != t["id"]:
        return None
    return base


def _holds(checkout, slug: str, take_id) -> bool:
    """`checkout` has the open copy with this take id."""
    copy = effort.read(checkout, slug)
    return bool(copy and take_id and copy.get("status") in paths.EFFORT_OPEN
                and _dict(copy.get("taken_from")).get("id") == take_id)


def _at(found: list, path: str) -> Path | None:
    """Of the checkouts that carry a take id, the one at the recorded path, else the first."""
    return next((s for s in found if paths.same_path(s, path)), found[0] if found else None)


def holder(root, slug: str, meta: dict) -> dict | None:
    """The `in_use_by` mark of a source effort in `root`, while another checkout
    has the open copy with that take id. It is looked up by that id, then by the
    recorded path, and the mark returned names where it is now."""
    u = _dict(meta.get("in_use_by"))
    p = u.get("path")
    if not p:
        return None
    try:
        s = _at([s for s in paths.sibling_roots(root) if _holds(s, slug, u.get("id"))], p)
        if s is not None:
            return u if paths.same_path(s, p) else {**u, "name": s.name, "path": str(s)}
        if _exists(p) and not paths.same_path(p, root):
            if _holds(p, slug, u.get("id")):
                return u
            # there but unreadable for now: still in use
            if effort.read(p, slug) is None and paths.effort_dir(p, slug).is_dir():
                return u
    except OSError:
        return None
    return None


def _source_inside(src, slug: str) -> bool:
    """The source's effort folder really lies inside its checkout: no link leads to it."""
    folder = paths.effort_dir(src, slug)
    return not _is_link(folder) and _inside(folder, src)


def source_of(root, slug: str, meta: dict) -> tuple[str, Path | None, dict | None]:
    """For a copy: ("ok", source root, source meta), ("gone", ...) when no other
    checkout has the open effort any more, ("linked", ...) when the source's
    folder is a link or leads out of its checkout, or ("released", ...) when the
    source is no longer in use by this copy. The source checkout is looked up by
    the take id, then by the recorded path."""
    t = _dict(meta.get("taken_from"))
    sibs = paths.sibling_roots(root)
    recorded = t.get("path", "")
    src = _at([s for s in sibs
               if _dict(_dict(effort.read(s, slug)).get("in_use_by")).get("id") == t.get("id")], recorded)
    if src is None:
        src = next((s for s in sibs if paths.same_path(s, recorded)), None)
    if src is None:
        return "gone", None, None
    smeta = effort.read(src, slug)
    if (not smeta or smeta.get("status") not in paths.EFFORT_OPEN
            or paths.same_path(paths.effort_dir(src, slug), paths.effort_dir(root, slug))):
        return "gone", None, None
    if not _source_inside(src, slug):
        return "linked", src, smeta
    u = _dict(smeta.get("in_use_by"))
    if u.get("id") != t.get("id"):
        return "released", src, smeta
    other = holder(src, slug, smeta)
    if other and not paths.same_path(other["path"], root):
        return "released", src, smeta
    return "ok", src, smeta


# ---- conflicts -------------------------------------------------------------

def _clear(marker: Path) -> None:
    try:
        marker.unlink()
    except OSError:
        pass


def _clear_conflict(take_id: str) -> None:
    _clear(paths.take_conflict(take_id))
    _clear(paths.take_unfinished(take_id))


def _mark(marker: Path, root, slug: str, meta: dict, **more) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    effort._write_text(marker, json.dumps({"slug": slug, "source": meta["taken_from"].get("name", ""),
                                           "copy": Path(root).name, **more}))


def expect_sync(root, slug: str) -> None:
    """Leave the "did not finish" marker before a sync that may be cut off; the
    sync that completes removes it."""
    meta = effort.read(root, slug)
    if meta and base_of(root, slug, meta):
        _mark(paths.take_unfinished(meta["taken_from"]["id"]), root, slug, meta)


def conflict_lines(root, entries: list[dict]) -> list[str]:
    """One index line per effort (source or copy) with an unresolved conflict or
    an unfinished sync. In the source, only while the holder still has the copy."""
    out = []
    for e in entries:
        copy_id = _dict(e.get("taken_from")).get("id")
        take_id = copy_id or _dict(e.get("in_use_by")).get("id")
        if not isinstance(take_id, str) or not paths._safe_id(take_id):
            continue
        conflict = paths._json_dict(paths.take_conflict(take_id))
        slow = paths._json_dict(paths.take_unfinished(take_id))
        c = conflict or slow
        if not c or (not copy_id and not holder(root, e["slug"], e)):
            continue
        how = f"`synapse checkpoint --stamp --effort {e['slug']}`"
        if conflict:
            files = effort._clip(", ".join(str(x) for x in c.get("files") or []), 120)
            out.append(f"- SYNC CONFLICT on {e['slug']} between {c.get('copy')} and {c.get('source')} "
                       f"({files}); nothing was written. In {c.get('copy')} run {how} for what to do.")
        else:
            out.append(f"- SYNC NOT FINISHED on {e['slug']} from {c.get('copy')} to {c.get('source')}; "
                       f"in {c.get('copy')} run {how}.")
    return out


# ---- sync ------------------------------------------------------------------

def _save_base(here: Path, base: dict) -> None:
    effort._write_text(paths.effort_base(here), json.dumps(base, indent=1) + "\n")


def _recover(here: Path, there: Path, base: dict, smeta: dict) -> dict:
    """The base of a sync that was killed midway: what it announced in `pending`
    and did write to the source counts as synced."""
    pending = _dict(base.get("pending"))
    if not pending:
        return base
    files, meta = dict(base["files"]), dict(_dict(base.get("meta")))
    for rel, sha in _dict(pending.get("files")).items():
        if _state(there, rel) == sha:
            files[rel] = sha
    for k, value in _dict(pending.get("meta")).items():
        if smeta.get(k, "") == value:
            meta[k] = value
    base = {**{k: v for k, v in base.items() if k != "pending"}, "files": files, "meta": meta}
    _save_base(here, base)
    return base


def _mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return None


def sync(root, slug: str, budget_s: float | None = None, closing: bool = False) -> dict:
    """Write what changed only in the copy back to its source. The result's
    "state" is "ordinary" (not a taken copy), "gone", "released", "busy" (the
    source is being closed), "slow" (over budget_s; a sync without a time
    limit finishes it),
    "conflict" or "ok". With `closing`, a source with file changes of its own is
    "diverged" and nothing is written. Safe to kill at any point."""
    deadline = None if budget_s is None else time.monotonic() + budget_s
    late = lambda: deadline is not None and time.monotonic() > deadline  # noqa: E731
    out = {"state": "ordinary", "name": "", "slug": slug, "written": [], "changed": [], "added": [],
           "removed": [], "kept": [], "links": [], "unreadable": [], "conflicts": []}
    meta = effort.read(root, slug)
    base = base_of(root, slug, meta) if meta else None
    if base is None:
        return out
    t = meta["taken_from"]
    out["name"] = str(t.get("name") or "the source")
    if budget_s is not None:
        expect_sync(root, slug)
    state, src, smeta = source_of(root, slug, meta)
    if state != "ok":
        _clear_conflict(t["id"])
        return {**out, "state": state}
    if _claimed(src, slug):
        return {**out, "state": "busy"}
    here, there = paths.effort_dir(root, slug), paths.effort_dir(src, slug)
    if not paths.same_path(t["path"], src):   # the source checkout was moved
        t.update(path=str(src), name=src.name)
        out["name"] = src.name
        effort.write(root, slug, meta)
    mark = smeta["in_use_by"]
    moved = not paths.same_path(mark.get("path", ""), root)   # this checkout was
    base = _recover(here, there, base, smeta)

    known = base["files"]
    mine, new, agreed, gone = {}, dict(known), {}, []
    for rel, kind in _walk(here):
        if late():
            return {**out, "state": "slow"}
        if kind == "file":
            mine[rel] = _state(here, rel)
        elif kind == "link":
            out["links"].append(rel)
    writes = []   # (rel, the source state it was judged against)
    for rel in sorted(set(known) | set(mine)):
        if late():
            return {**out, "state": "slow"}
        was, c, s = known.get(rel), mine.get(rel), _state(there, rel)
        if c is None and s is None:   # deleted on both sides: forget it
            new.pop(rel, None)
            gone.append(rel)
        elif c is None:
            out["kept"].append(rel)
            if s != was:
                out["changed"].append(rel)
        elif c == OTHER:
            out["unreadable"].append(rel)
        elif c == s:
            new[rel] = agreed[rel] = c
        elif c == was:
            out["removed" if s is None else "changed"].append(rel)
        elif s == was and s != OTHER:
            writes.append((rel, s))
            new[rel] = c
        else:
            out["conflicts"].append(rel)

    base_meta = _dict(base.get("meta"))
    new_meta, changes = dict(base_meta), {}
    for k in FIELDS:
        was, c, s = base_meta.get(k, ""), meta.get(k, ""), smeta.get(k, "")
        if c == s:
            new_meta[k] = c
        elif c == was:
            out["changed"].append(f"effort.json ({k})")
        elif s == was:
            changes[k] = new_meta[k] = c
        else:
            out["conflicts"].append(f"effort.json ({k})")

    try:
        for rel, kind in _walk(there):
            if late():
                return {**out, "state": "slow"}
            if kind == "file" and rel not in known and rel not in mine:
                out["added"].append(rel)
    except OSError:
        pass

    if out["conflicts"]:
        # what already matches counts as synced, so that resolving file by file holds
        files = {rel: sha for rel, sha in {**known, **agreed}.items() if rel not in gone}
        same = {**base_meta, **{k: v for k, v in new_meta.items() if meta.get(k, "") == smeta.get(k, "")}}
        if files != known or same != base_meta:
            _save_base(here, {**base, "files": files, "meta": same})
        _mark(paths.take_conflict(t["id"]), root, slug, meta, files=out["conflicts"])
        return {**out, "state": "conflict"}
    theirs = [f for f in out["changed"] + out["added"] + out["removed"] if not f.startswith("effort.json (")]
    if closing and theirs:
        return {**out, "state": "diverged", "theirs": sorted(theirs)}
    ready = []
    for rel, expected in writes:
        if late():
            return {**out, "state": "slow"}
        ready.append((rel, expected, (here / rel).read_bytes()))
    if ready or changes:
        # said before writing, so that a sync killed midway is not read as a conflict
        _save_base(here, {**base, "pending": {"files": {rel: _sha(data) for rel, _, data in ready},
                                              "meta": changes}})
    for rel, expected, data in ready:
        if late():
            return {**out, "state": "slow"}
        target = there / rel
        if not _source_inside(src, slug) or not _inside(target.parent, src):
            raise EffortError(f"{rel} in {out['name']} is now reached through a link; nothing written there")
        if _state(there, rel) != expected:
            raise EffortError(f"{rel} changed in {out['name']} during the sync; run it again")
        target.parent.mkdir(parents=True, exist_ok=True)
        effort._write_bytes(target, data, _mode(target) if expected else _mode(here / rel))
        new[rel] = _sha(data)
        out["written"].append(rel)
    if changes or moved:
        if not _source_inside(src, slug):
            raise EffortError(f"the effort in {out['name']} is now reached through a link; nothing written there")
        fresh = effort.read(src, slug) or smeta
        if moved:
            fresh["in_use_by"] = {**mark, "name": Path(root).name, "path": str(Path(root).resolve())}
        effort.write(src, slug, {**fresh, **changes})
        out["written"] += [f"effort.json ({k})" for k in changes]
    if ready or changes or new != known or new_meta != base_meta:
        _save_base(here, {**base, "files": new, "meta": new_meta})
    _clear_conflict(t["id"])
    return {**out, "state": "ok"}


def sync_quiet(root, slug: str) -> None:
    """The SessionEnd sync. Never raises; a conflict, or a sync that did not
    finish, leaves its marker."""
    try:
        sync(root, slug, budget_s=HOOK_BUDGET_S)
    except Exception:
        pass


def report(out: dict) -> list[str]:
    """What a sync did, as lines for the command line (not for "ordinary")."""
    name = out["name"]
    if out["state"] == "gone":
        return [f"note: {name} no longer has this effort; nothing was synced"]
    if out["state"] == "released":
        return [f"note: the effort in {name} is no longer in use by this copy; nothing was synced"]
    if out["state"] == "linked":
        return [f"note: the effort folder in {name} is a link or leads out of that checkout; "
                f"nothing was synced. Replace the link in {name} with the real folder, or work in "
                "that checkout"]
    if out["state"] == "busy":
        return [f"note: the effort in {name} is being closed; nothing was synced"]
    if out["state"] == "conflict":
        return [f"error: sync conflict with {name}; nothing was written. Changed on both sides: "
                f"{', '.join(out['conflicts'])}",
                f"To resolve: set your version aside (outside this effort folder), make this copy of "
                f"each listed file match {name}'s (for effort.json, the same value), run "
                f"`synapse checkpoint --stamp --effort {out['slug']}` again, then redo your changes here."]
    lines = [f"synced to {name}: {', '.join(out['written'])}" if out["written"]
             else f"nothing to sync to {name}"]
    for key, text in (("changed", f"changed in {name}, not pulled into this copy"),
                      ("added", f"new in {name}, not pulled into this copy"),
                      ("removed", f"deleted in {name}, not recreated"),
                      ("kept", f"deleted here, kept in {name}"),
                      ("links", "links, not synced"),
                      ("unreadable", "unreadable here, not synced")):
        if out[key]:
            lines.append(f"note: {text}: {', '.join(out[key])}")
    return lines


# ---- take ------------------------------------------------------------------

def _labels(roots: list[Path]) -> dict[Path, str]:
    """Folder names, made distinct with parent names (name@parent), never a path."""
    depth = {r: 1 for r in roots}
    label = lambda r: "@".join(reversed([p for p in r.parts[-depth[r]:]]))  # noqa: E731
    while True:
        names = [label(r) for r in roots]
        clash = [r for r in roots if names.count(label(r)) > 1 and depth[r] < len(r.parts) - 1]
        if not clash:
            return {r: label(r) for r in roots}
        for r in clash:
            depth[r] += 1


def _local_check(root) -> None:
    for p in (paths.efforts_dir(root).parent, paths.efforts_dir(root), paths.closed_dir(root)):
        if os.path.lexists(p) and (_is_link(p) or not _inside(p, root)):
            raise EffortError(f"{effort._rel(p)} is a link or leads out of this checkout; remove the "
                              "link first (removing a link does not touch its target), then take again")


def _candidates(root, slug: str) -> tuple[dict, list]:
    """(checkout labels, [(checkout, meta)] of the siblings with this open effort).
    A folder reached through a second checkout's link counts once."""
    sibs = paths.sibling_roots(root)
    found = {}
    for s in sibs:
        meta = effort.read(s, slug)
        if meta and meta.get("status") in paths.EFFORT_OPEN:
            folder = paths.effort_dir(s, slug)
            key = os.path.normcase(os.path.realpath(folder))
            if key not in found or _inside(folder, s):
                found[key] = (s, meta)
    return _labels(sibs), list(found.values())


def _choose(root, slug: str, wanted: str | None) -> tuple[Path, dict, str]:
    labels, found = _candidates(root, slug)
    if not found:
        raise EffortError(f"no other checkout of this repository has an open effort {slug!r}")
    if wanted is None:
        # a copy whose source still shows it as in use is that source's effort, not a second one
        originals = []
        for s, m in found:
            if base_of(s, slug, m):
                state, src, _ = source_of(s, slug, m)
                if state == "ok" and any(paths.same_path(src, o) for o, _ in found):
                    continue
            originals.append((s, m))
        found = originals
        picked = found
    else:
        picked = [(s, m) for s, m in found if labels[s] == wanted]
        picked = picked or [(s, m) for s, m in found if s.name == wanted]
    if len(picked) != 1:
        names = ", ".join(sorted(f'"{labels[s]}"' for s, _ in found))
        if wanted is None:
            raise EffortError(f"more than one checkout has {slug!r}: {names}; pick one with --from <name>")
        raise EffortError(f"--from {wanted!r} does not name one checkout with {slug!r} (it is in: {names})")
    src, meta = picked[0]
    return src, meta, labels[src]


def _copy(source: Path, dest: Path) -> tuple[dict, list[str]]:
    """Copy a folder's files and subfolders into `dest`; links are skipped and named."""
    files, links = {}, []
    for rel, kind in _walk(source):
        if kind == "link":
            links.append(rel)
        elif kind == "dir":
            (dest / rel).mkdir(exist_ok=True)
        else:
            shutil.copy2(source / rel, dest / rel)
            files[rel] = _sha((dest / rel).read_bytes())
    return files, links


def take(root: Path, slug: str, wanted: str | None) -> tuple[str, list[str]]:
    """Copy a sibling checkout's effort into `root` and mark it in use. Returns
    (source name, notes). Raises EffortError with nothing changed."""
    if not paths.valid_slug(slug):
        raise EffortError(f"invalid slug {slug!r}")
    _local_check(root)
    if paths.efforts_dir(root).is_dir():
        effort.sweep_closed(root)
    dest = paths.effort_dir(root, slug)
    if os.path.lexists(dest) or any(e["slug"] == slug and e.get("status") in paths.EFFORT_CLOSED
                                    for e in effort.all_efforts(root)):
        raise EffortError(f"effort {slug!r} already exists in this checkout (open or closed)")
    src, meta, name = _choose(root, slug, wanted)
    if not _source_inside(src, slug):
        raise EffortError(f"the effort folder in {name} is a link or leads out of that checkout; "
                          f"nothing taken. Replace the link in {name} with the real folder, or work in "
                          "that checkout")
    if base_of(src, slug, meta):
        state, origin, _ = source_of(src, slug, meta)
        if state == "ok" and not paths.same_path(origin, root):
            raise EffortError(f"{slug!r} in {name} is a copy taken from {origin.name}, which is in use "
                              f"in {name}; run `synapse effort return {slug}` there first")
    other = holder(src, slug, meta)
    if other:
        raise EffortError(f"{slug!r} in {name} is in use in {other.get('name')}; run "
                          f"`synapse effort return {slug}` there first")
    if _claimed(src, slug):
        raise EffortError(f"effort {slug!r} is being closed in {name}")
    notes = []
    mark = _dict(meta.get("in_use_by"))
    if mark.get("path"):
        notes.append(f"note: {name} showed it in use in {mark.get('name')}, which no longer holds a copy; "
                     "you have the last synced state")

    now = effort._iso(effort._now())
    take_id = uuid.uuid4().hex
    source = paths.effort_dir(src, slug)
    tmp = paths.closed_dir(root) / f".take-{slug}-{take_id[:8]}"   # aside: no scan reads it as an effort
    copy_meta = {k: v for k, v in meta.items() if k != "in_use_by"}
    copy_meta.update(slug=slug, status="active", waiting_on="", reason="", updated=now,
                     taken_from={"id": take_id, "name": name, "path": str(src), "time": now})
    try:
        tmp.mkdir(parents=True)
        files, links = _copy(source, tmp)
        effort._write_text(paths.effort_meta(tmp), json.dumps(copy_meta, indent=2, ensure_ascii=False) + "\n")
        effort._write_text(paths.effort_base(tmp), json.dumps(
            {"id": take_id, "files": files, "meta": {k: meta.get(k, "") for k in FIELDS}}, indent=1) + "\n")
        if effort.read(src, slug) != meta or _claimed(src, slug) or not _source_inside(src, slug):
            raise EffortError(f"{slug!r} changed in {name} while it was being copied; nothing changed, "
                              "take it again")
        # marked before the copy appears: a mark without a copy counts as free
        effort.write(src, slug, {**meta, "in_use_by": {
            "id": take_id, "name": Path(root).name, "path": str(Path(root).resolve()), "time": now}})
        try:
            os.rename(tmp, dest)
        except OSError:
            effort.write(src, slug, meta)
            raise
    except OSError as e:
        raise EffortError(f"could not take {slug!r}, nothing changed: {e}")
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    if links:
        notes.append(f"note: links in the source were not copied: {', '.join(links)}")
    return name, notes


# ---- return and close ------------------------------------------------------

def _need_readable(out: dict) -> None:
    """The copy is about to be retired: a file that was not read has no other version."""
    if out["unreadable"]:
        raise EffortError(f"could not read {', '.join(out['unreadable'])} in this checkout, so it was not "
                          f"synced to {out['name']}; nothing more changed. Make it readable and run this again")

def release(root, slug: str) -> list[str]:
    """Sync a copy, retire it to _closed/ (nothing is deleted) and clear the
    source's in-use mark. Returns lines to print; raises with nothing changed on
    a conflict or a missing source."""
    meta = effort.read(root, slug) if paths.valid_slug(slug) else None
    if meta is None or meta.get("status") not in paths.EFFORT_OPEN:
        raise EffortError(f"no open effort {slug!r} in this checkout")
    if not base_of(root, slug, meta):
        raise EffortError(f"effort {slug!r} was not taken from another checkout; nothing changed")
    if _claimed(root, slug):
        raise EffortError(f"effort {slug!r} is being closed by another session")
    out = sync(root, slug)
    name = out["name"]
    if out["state"] == "conflict":
        raise EffortError("\n".join(report(out)).removeprefix("error: "))
    if out["state"] == "gone":
        raise EffortError(f"{name} no longer has {slug!r}, so there is nowhere to return it to; "
                          "it stays here as an ordinary effort")
    if out["state"] != "ok":
        raise EffortError("\n".join(report(out)).removeprefix("note: "))
    _need_readable(out)
    base = f"{datetime.now():%Y-%m-%d-%H%M}-{slug}-returned"
    target, n = paths.closed_dir(root) / base, 2
    while os.path.lexists(target):
        target, n = paths.closed_dir(root) / f"{base}-{n}", n + 1
    state, src, smeta = source_of(root, slug, meta)
    try:
        paths.closed_dir(root).mkdir(parents=True, exist_ok=True)
        os.rename(paths.effort_dir(root, slug), target)
    except OSError as e:
        raise EffortError(f"synced, but could not move the copy away (a file in it may be open): {e}")
    if state == "ok":
        try:
            effort.write(src, slug, {k: v for k, v in smeta.items() if k != "in_use_by"})
        except OSError as e:
            os.rename(target, paths.effort_dir(root, slug))
            raise EffortError(f"synced, but could not release the effort in {name}: {e}")
    return report(out) + [f"the copy was moved to {effort._rel(target)}/"]


def close_copy(root, slug: str, status: str, reason: str) -> tuple[dict, list[str]] | None:
    """`done` or `cancel` on a taken copy: sync, archive and close the copy, and
    close the source with the same outcome. None for an ordinary effort."""
    meta = effort.read(root, slug)
    if not meta or not base_of(root, slug, meta):
        return None
    synced = sync(root, slug, closing=True)
    _need_readable(synced)
    if synced["state"] == "diverged":
        name = synced["name"]
        raise EffortError(f"{name} has changes of its own that closing here would leave out of the archive: "
                          f"{', '.join(synced['theirs'])}. Nothing changed; run `synapse effort return {slug}` "
                          f"here, then close the effort in {name}")
    if synced["state"] in ("conflict", "busy", "linked"):
        raise EffortError("\n".join(report(synced)).split(": ", 1)[1])
    lines = report(synced)
    state, src, _ = source_of(root, slug, meta)
    if state != "ok":
        out = effort.close(root, slug, status, reason)
        _clear_conflict(meta["taken_from"]["id"])
        return out, lines
    now = effort._now()
    claim = paths.effort_claim(src, slug)
    effort._take_claim(claim, slug)
    try:
        out = effort.close(root, slug, status, reason, now=now)
        try:
            smeta = effort.read(src, slug)
            smeta.pop("in_use_by", None)
            effort.write(src, slug, {**smeta, "status": status, "reason": reason or "",
                                     "archive_id": out["session_id"]})
            plan = paths.effort_dir(src, slug) / "PLAN.md"
            if plan.is_file() and not _is_link(plan):
                data = plan.read_bytes()
                new = effort.add_outcome(data, effort._outcome_line(status, reason, now))
                if new != data:
                    effort._write_bytes(plan, new, _mode(plan))
            lines.append(f"closed in {synced['name']} too")
        except (OSError, AttributeError) as e:
            lines.append(f"note: closed here, but not in {synced['name']}: {e}")
    finally:
        try:
            claim.unlink()
        except OSError:
            pass
    if _inside(paths.closed_dir(src), src):
        effort.sweep_closed(src)
    _clear_conflict(meta["taken_from"]["id"])
    return out, lines
