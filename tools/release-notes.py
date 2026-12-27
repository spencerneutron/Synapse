#!/usr/bin/env python3
"""Print the GitHub release notes for one version, taken from CHANGELOG.md.

    release-notes.py 2.13.1                  the release body
    release-notes.py --title 2.13.1          the release title
    release-notes.py --tag synapse--v2.13.1  the same, for a pushed tag

With --tag, the version must also be the one in .claude-plugin/plugin.json.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/spencerneutron/Synapse"
TAG_PREFIX = "synapse--v"

FENCE = re.compile(r"\s*(`{3,}(?=[^`]*$)|~{3,})")
BLOCK_LINE = re.compile(r"\s*(#{1,6}\s|\||>|(?:-{3,}|\*{3,}|_{3,})\s*$)")
ITEM = re.compile(r"(\s*)(?:[-*+]|(\d+)[.)])\s")
# A code span (left as it is) or the target of an inline link.
SPAN_OR_LINK = re.compile(r"(?P<span>(`+).*?(?<!`)\2(?!`))|\]\((?P<target>[^)\s]+)")


class NotesError(Exception):
    pass


def section(changelog, version):
    """(heading text after the version, body) of the `## <version>` section."""
    head = re.search(rf"^## {re.escape(version)}(?![^\s])(.*)$", changelog, re.MULTILINE)
    if not head:
        raise NotesError(f"CHANGELOG.md has no section for version {version}")
    body = re.split(r"^## ", changelog[head.end():], maxsplit=1, flags=re.MULTILINE)[0]
    body = body.strip("\n").rstrip()
    if not body:
        raise NotesError(f"the CHANGELOG.md section for version {version} is empty")
    return head.group(1).strip(), body


def title(changelog, version):
    rest, _ = section(changelog, version)
    # "— <date> — <title>"; old headings have no title part.
    parts = rest.split(" — ", 1)
    name = parts[1].strip() if len(parts) > 1 else ""
    return f"Synapse {version}: {name}" if name else f"Synapse {version}"


def unwrap(text):
    """Join hard-wrapped lines: GitHub shows each newline of a release body."""
    out = []
    fence = None
    joinable = in_list = False
    ordered = set()  # indents that hold an ordered list
    for line in text.split("\n"):
        stripped = line.strip()
        if fence:
            out.append(line)
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = None
            continue
        opening = FENCE.match(line)
        item = ITEM.match(line)
        # Only "1." may interrupt running text; "49) ..." there is a wrapped line.
        if item and item.group(2) and joinable:
            if item.group(2) != "1" and len(item.group(1)) not in ordered:
                item = None
        indent = len(line) - len(line.lstrip())
        if opening or not stripped or BLOCK_LINE.match(line):
            if opening:
                fence = opening.group(1)
            out.append(line)
            joinable = False
        elif item:
            out.append(line.rstrip())
            joinable = in_list = True
            if item.group(2):
                ordered.add(indent)
        elif joinable:
            out[-1] += " " + stripped
            continue
        else:
            out.append(line.rstrip())
            # Four spaces outside a list is a code block.
            joinable = in_list or indent < 4
        if stripped and not item and indent == 0:
            in_list = False
            ordered.clear()
    return "\n".join(out)


def absolute_links(text, version):
    """A relative link breaks on a release page: point it at the tag."""
    base = f"{REPO}/blob/{TAG_PREFIX}{version}/"

    def fix(match):
        target = match.group("target")
        if target is None or re.match(r"[a-z][a-z0-9+.-]*:|#|//", target, re.IGNORECASE):
            return match.group(0)
        return "](" + base + target.removeprefix("./")

    return SPAN_OR_LINK.sub(fix, text)


def notes(changelog, version):
    _, body = section(changelog, version)
    base = f"{REPO}/blob/{TAG_PREFIX}{version}/"
    footer = (
        "---\n\n"
        f"How to update: [INSTALL.md]({base}INSTALL.md#update). "
        f"All versions: [CHANGELOG.md]({base}CHANGELOG.md)."
    )
    return f"{absolute_links(unwrap(body), version)}\n\n{footer}"


def plugin_version():
    path = ROOT / ".claude-plugin" / "plugin.json"
    return json.loads(path.read_text(encoding="utf-8"))["version"]


def tag_version(tag):
    match = re.fullmatch(re.escape(TAG_PREFIX) + r"(\d+(?:\.\d+)+)", tag)
    if not match:
        raise NotesError(f"tag {tag!r} does not have the form {TAG_PREFIX}<version>")
    version, manifest = match.group(1), plugin_version()
    if version != manifest:
        raise NotesError(f"tag {tag} does not match version {manifest} in .claude-plugin/plugin.json")
    return version


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("version", nargs="?", help="a version with a CHANGELOG.md section")
    which.add_argument("--tag", help=f"a tag, {TAG_PREFIX}<version>")
    parser.add_argument("--title", action="store_true", help="print the release title")
    args = parser.parse_args(argv)
    try:
        version = tag_version(args.tag) if args.tag is not None else args.version
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        print((title if args.title else notes)(changelog, version))
    except NotesError as exc:
        print(f"release-notes: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
