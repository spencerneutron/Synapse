#!/usr/bin/env python3
"""
check-lengths.py — warn about files over the length limits we chose ourselves.

  python3 tools/check-lengths.py

A long file is a warning, never a failure: the exit code is 1 only when a file
cannot be checked. Under GitHub Actions each warning is a workflow command, so
it shows on the pull request. The limit Claude Code sets on a file of
instructions/ is not ours: tools/build_context.py fails over it.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_context import HEADROOM, SOURCES  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# The body of a file of agents/ (after the frontmatter) stays under its limit.
# The extractor carries the extraction rules (sub-agents never see skills), so
# its body gets its own, larger limit. The keeper and the deputy carry the
# reporting contract and the state file's rules.
BODY_LIMIT = 3000
BODY_LIMIT_OVERRIDE = {"extractor": 8500, "keeper": 6500, "deputy": 8900}


def body_of(text):
    """The text after the frontmatter, or None if there is no frontmatter."""
    if not text.startswith("---\n"):
        return None
    parts = text[4:].split("\n---\n", 1)
    return parts[1] if len(parts) == 2 else None


def measure():
    """([(path, rule, where set, size, characters over)], [errors])."""
    rows, errors = [], []

    def read(path):
        try:
            return (ROOT / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"cannot read {path}: {exc}")
            return None

    roles = sorted(p.name for p in (ROOT / "agents").glob("*.md"))
    if not roles:
        errors.append("no role files in agents/")
    for name in roles:
        path = f"agents/{name}"
        text = read(path)
        if text is None:
            continue
        body = body_of(text)
        if body is None:
            errors.append(f"{path} has no frontmatter")
            continue
        limit = BODY_LIMIT_OVERRIDE.get(Path(name).stem, BODY_LIMIT)
        # A body of exactly the limit is already too long.
        rows.append((path, f"body under {limit}, frontmatter not counted",
                     "the limits are in tools/check-lengths.py", len(body), len(body) - (limit - 1)))
    for name in SOURCES:
        path = f"instructions/{name}.md"
        text = read(path)
        if text is not None:
            rows.append((path, f"at most {HEADROOM}", "the limit is HEADROOM in tools/build_context.py",
                         len(text), len(text) - HEADROOM))
    return rows, errors


def escape(value, prop=False):
    """Escape a workflow command's message, or with prop one of its properties."""
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if prop:
        value = value.replace(":", "%3A").replace(",", "%2C")
    return value


def warning(path, message, annotate):
    if not annotate:
        return f"warning: {path}: {message}"
    return (f"::warning file={escape(path, True)},line=1,"
            f"title={escape('Over the length limit', True)}::{escape(f'{path}: {message}')}")


def main(argv=None) -> int:
    # Windows Python writes pipes in the ANSI code page; force UTF-8 output.
    for stream, errors in ((sys.stdout, "replace"), (sys.stderr, "backslashreplace")):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=errors)
    argparse.ArgumentParser(description=__doc__.split("\n\n")[0]).parse_args(argv)
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"

    rows, problems = measure()
    for path, rule, where, size, over in rows:
        print(f"{path}: {size} characters (limit: {rule})")
        if over > 0:
            message = f"{size} characters, {over} over our own limit ({rule}). A warning only; {where}"
            print(warning(path, message, annotate))
    for p in problems:
        print(f"error: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
