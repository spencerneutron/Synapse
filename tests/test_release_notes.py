"""tools/release-notes.py: the GitHub release text taken from CHANGELOG.md."""

import importlib.util
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "release-notes.py"

spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
rn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rn)

SAMPLE = """\
# Changelog

## 12.1.0 — 2026-01-03 — Twelve

- twelve

## 2.10.0 — 2026-01-02 — Ten

- ten

## 2.1.0 — 2026-01-01 — One: the first

- one

## 1.6.1 — 2026-01-01

- old

## 1.2.0 — 2026-01-01 — Empty

## Repository, after 1.1.0 — not a version

- other
"""


def changelog():
    return (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def versions():
    return re.findall(r"^## (\d+(?:\.\d+)+)(?=\s|$)", changelog(), re.MULTILINE)


def run(*args):
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env["PYTHONIOENCODING"] = "cp1252"
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          env=env, capture_output=True, timeout=60)


class SectionTest(unittest.TestCase):
    def test_version_matches_exactly(self):
        self.assertEqual(rn.section(SAMPLE, "2.1.0")[1], "- one")
        self.assertEqual(rn.section(SAMPLE, "2.10.0")[1], "- ten")
        for version in ("2.1", "2.1.", "1.0"):
            with self.subTest(version=version), self.assertRaises(rn.NotesError):
                rn.section(SAMPLE, version)

    def test_title(self):
        self.assertEqual(rn.title(SAMPLE, "2.1.0"), "Synapse 2.1.0: One: the first")
        self.assertEqual(rn.title(SAMPLE, "1.6.1"), "Synapse 1.6.1")

    def test_missing_and_empty(self):
        for version, word in (("9.9.9", "no section"), ("1.2.0", "empty")):
            with self.subTest(version=version):
                with self.assertRaisesRegex(rn.NotesError, word):
                    rn.notes(SAMPLE, version)

    def test_footer(self):
        body = rn.notes(SAMPLE, "2.1.0")
        base = f"{rn.REPO}/blob/synapse--v2.1.0/"
        self.assertIn(f"({base}INSTALL.md#update)", body)
        self.assertIn(f"({base}CHANGELOG.md)", body)
        self.assertNotIn("claude plugin update", body)


class UnwrapTest(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(rn.unwrap(text), expected)

    def test_paragraph_and_heading(self):
        self.check("One\ntwo `a\nb` [c\nd](e).\n\n### Head\nThree\nfour",
                   "One two `a b` [c d](e).\n\n### Head\nThree four")

    def test_list_items_and_nested_items(self):
        self.check("- a\n  b\n  - c\n    d\n\n      e\n      f\n- g\n1. h\n   i\n2. j",
                   "- a b\n  - c d\n\n      e f\n- g\n1. h i\n2. j")

    def test_wrapped_number_is_not_an_item(self):
        self.check("- see issue\n  49) here", "- see issue 49) here")

    def test_a_paragraph_ends_the_list(self):
        text = "- a\n\ntext\n\n    x\n    y"
        self.check(text, text)

    def test_a_paragraph_ends_the_ordered_list(self):
        self.check("1. a\n\ntext\n49) here", "1. a\n\ntext 49) here")

    def test_fence_table_quote_and_code_block(self):
        for text in ("```sh\na\nb\n```", "- x\n\n  ~~~\n  a\n  b\n  ~~~",
                     "| a | b |\n|---|---|\n| 1 | 2 |", "> a\n> b", "text\n\n    a\n    b"):
            with self.subTest(text=text):
                self.check(text, text)

    def test_inline_backticks_do_not_open_a_fence(self):
        self.check("- a\n  ```` ```x``` ```` b\n  c", "- a ```` ```x``` ```` b c")


class LinkTest(unittest.TestCase):
    def test_relative_links_point_at_the_tag(self):
        text = "[a](docs/x.md#y) [b](https://example.com) `[c](url)`"
        self.assertEqual(
            rn.absolute_links(text, "2.1.0"),
            f"[a]({rn.REPO}/blob/synapse--v2.1.0/docs/x.md#y) [b](https://example.com) `[c](url)`")


class CommandTest(unittest.TestCase):
    def assert_fails(self, args, word):
        proc = run(*args)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertIn(word, proc.stderr.decode("utf-8"))

    def test_missing_version(self):
        self.assert_fails(["0.0.0"], "no section")

    def test_wrong_tag_form(self):
        for tag in ("v2.13.1", "synapse--v", "synapse--v2.13.1-rc1", ""):
            with self.subTest(tag=tag):
                self.assert_fails([f"--tag={tag}"], "form")

    def test_tag_and_manifest_differ(self):
        self.assert_fails(["--tag", "synapse--v0.0.0"], "plugin.json")

    def test_matching_tag(self):
        version = rn.plugin_version()
        proc = run("--tag", f"synapse--v{version}", "--title")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8").strip(), rn.title(changelog(), version))

    def test_output_is_utf8_under_cp1252(self):
        text = changelog()
        version = next(v for v in versions() if not rn.notes(text, v).isascii())
        proc = run(version)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8").splitlines(),
                         rn.notes(text, version).splitlines())


class RealChangelogTest(unittest.TestCase):
    def test_every_version_extracts_with_its_words(self):
        text = changelog()
        self.assertGreater(len(versions()), 0)
        for version in versions():
            with self.subTest(version=version):
                self.assertTrue(rn.title(text, version).startswith(f"Synapse {version}"))
                body = rn.notes(text, version).rsplit("\n\n---\n\n", 1)[0]
                body = body.replace(f"]({rn.REPO}/blob/synapse--v{version}/", "](")
                self.assertEqual(body.split(), rn.section(text, version)[1].split())

    def test_current_version_has_a_section(self):
        # A version bump without a changelog entry fails here, before the tag.
        rn.notes(changelog(), rn.plugin_version())


if __name__ == "__main__":
    unittest.main()
