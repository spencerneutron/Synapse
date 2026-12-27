import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolated SYNAPSE_HOME, lib on sys.path)
import archive
import effort
import effort_migrate
import paths
from helpers import ROOT
from test_effort import EffortBase

HERE = Path(__file__).resolve().parent
# git may check the fixtures out with CRLF (Windows autocrlf); the tests build
# their own CRLF variants, so start from LF bytes everywhere.
PLAN = (HERE / "fixtures-plan-giant.md").read_bytes().replace(b"\r\n", b"\n")
EXEC = (HERE / "fixtures-execution-giant.md").read_bytes().replace(b"\r\n", b"\n")


def digest(folder: Path) -> dict:
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(folder.iterdir()) if f.is_file()}


class MigrateBase(EffortBase):
    def setUp(self):
        super().setUp()
        self.cur = self.proj / ".claude-work" / "current"
        self.cur.mkdir(parents=True)
        self.put("PLAN.md", PLAN)
        self.put("EXECUTION.md", EXEC)
        self.put("NOTES.md", b"# NOTES\n\n- a note\n")

    def put(self, name, data):
        (self.cur / name).write_bytes(data)

    def cli_migrate(self, *args):
        return self.cli("migrate", *args)

    def propose(self):
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def apply(self, prop, *extra, name="proposal.json"):
        f = self.proj.parent / name
        f.write_text(json.dumps(prop), encoding="utf-8")
        return self.cli_migrate("--apply", str(f), *extra)

    def efforts_names(self):
        d = paths.efforts_dir(self.proj)
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def plan_line(self, prefix, raw=PLAN):
        for n, l in enumerate(raw.decode().splitlines(), 1):
            if l.startswith(prefix):
                return n
        raise AssertionError(prefix)


class ProposeTests(MigrateBase):
    def test_covers_every_line_once(self):
        prop = self.propose()
        for key, name, raw in (("plan", "PLAN.md", PLAN), ("execution", "EXECUTION.md", EXEC)):
            seen = []
            for e in prop["efforts"] + [prop["history"]]:
                for a, b in e[key]:
                    seen.extend(range(a, b + 1))
            n = len(raw.splitlines())
            self.assertEqual(sorted(seen), list(range(1, n + 1)), name)
            self.assertEqual(prop["source"][name]["lines"], n)
            self.assertEqual(prop["source"][name]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertGreaterEqual(len(PLAN.splitlines()), 80)

    def test_every_unit_is_an_effort_and_only_suggestions_differ(self):
        prop = self.propose()
        self.assertEqual([e["slug"] for e in prop["efforts"]],
                         ["phase-a-ledger-schema", "phase-b-invoice-rounding", "phase-aa-tax-tables",
                          "phase-ad-billing-export", "phase-ae-ci-cache", "phase-f-reporting",
                          "phase-g-audit-trail", "phase-h-webhooks", "phase-i-retry-queue",
                          "billing-platform-rework"])
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertEqual({e["status"] for e in prop["efforts"]}, {"active"})
        self.assertEqual({k: v["suggest"] for k, v in by.items() if v["suggest"]},
                         {"phase-b-invoice-rounding": "history", "phase-f-reporting": "history",
                          "phase-g-audit-trail": "history"})
        self.assertTrue(by["phase-a-ledger-schema"]["status_basis"].startswith("looks finished"))
        self.assertEqual(by["phase-ad-billing-export"]["title"], "Billing export")
        start = self.plan_line("- **Phase AD")
        self.assertEqual(by["phase-ad-billing-export"]["plan"], [[start, self.plan_line("- **Phase AE") - 1]])
        hist = {n for a, b in prop["history"]["plan"] for n in range(a, b + 1)}
        # only the standard sections and the title line are left for history
        for prefix in ("## Purpose", "## Constraints", "## Decision Log", "### Rejected", "## Backlog",
                       "## Progress", "## Outcome", "# PLAN"):
            self.assertIn(self.plan_line(prefix), hist, prefix)
        for prefix in ("- **Phase A —", "- **Phase B", "## Phase F", "## Phase G", "- **Phase AA", "## Phase H",
                       "## Phase I"):
            self.assertNotIn(self.plan_line(prefix), hist, prefix)
        self.assertEqual(prop["history"]["slug"], "history")
        self.assertNotIn("units", prop["history"])
        # EXECUTION.md is the active task: its own effort (empty plan), not history
        self.assertEqual(prop["history"]["execution"], [])
        self.assertEqual(by["billing-platform-rework"]["plan"], [])
        self.assertEqual(by["billing-platform-rework"]["execution"], [[1, len(EXEC.splitlines())]])
        self.assertTrue(any("Resume" in n for n in prop["notes"]))
        # every history range with text is listed, with its section and open-work flag
        secs = prop["history"]["sections"]
        plan_lines = PLAN.decode().splitlines()
        listed = {n for x in secs for n in range(x["lines"][0], x["lines"][1] + 1)}
        self.assertLessEqual(listed, hist)
        self.assertTrue(all(plan_lines[n - 1].strip() == "" or n in listed for n in hist))
        self.assertGreater(len(secs), len(prop["history"]["plan"]))   # one entry per section, not per run
        self.assertTrue(all(set(x) == {"lines", "section", "open_work"} for x in secs))
        self.assertTrue(any(x["open_work"] for x in secs))   # the Backlog has open boxes
        self.assertTrue(any("outside every effort go to history" in n for n in prop["notes"]), prop["notes"])

    def test_fenced_heading_is_not_a_unit(self):
        prop = self.propose()
        fake = self.plan_line("## Not a heading")
        inside = [e for e in prop["efforts"] if any(a <= fake <= b for a, b in e["plan"])]
        self.assertEqual([e["slug"] for e in inside], ["phase-i-retry-queue"])
        self.assertFalse(any("phase-z" in e["slug"] or "not-a-heading" in e["slug"] for e in prop["efforts"]))

    def test_fact_candidates(self):
        prop = self.propose()
        first = self.plan_line("- No downtime")
        self.assertEqual(prop["fact_candidates"], [
            {"line": first, "text": "No downtime during the export cutover."},
            {"line": first + 1, "text": "Keep the CI cache key stable across branches."},
            {"line": first + 2, "text": "Never log customer identifiers."}])

    def test_slugs_valid_and_unique(self):
        text = "# P\n\n## Strategy\n" + "".join(
            f"- **Phase A — Same name.**\n  - [ ] x\n" for _ in range(3)) + "## v2\n- [ ] y\n## " + "Long " * 20 + "\n"
        self.put("PLAN.md", text.encode())
        (paths.efforts_dir(self.proj) / "phase-a-same-name").mkdir(parents=True)
        (paths.efforts_dir(self.proj) / "history").mkdir()
        prop = self.propose()
        slugs = [e["slug"] for e in prop["efforts"]] + [prop["history"]["slug"]]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertTrue(all(paths.valid_slug(s) for s in slugs), slugs)
        self.assertEqual(slugs[0], "phase-a-same-name-2")
        self.assertEqual(prop["history"]["slug"], "history-2")

    def test_proposal_is_read_only(self):
        before = digest(self.cur)
        self.propose()
        self.assertEqual(digest(self.cur), before)
        self.assertEqual(self.efforts_names(), [])

    def test_no_plan_is_an_error(self):
        (self.cur / "PLAN.md").unlink()
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.startswith("error: "), r.stderr)
        self.assertEqual(r.stdout, "")

    def test_help(self):
        r = self.cli_migrate("--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--apply", r.stdout)


class ApplyTests(MigrateBase):
    def test_apply_writes_efforts_history_and_snapshot(self):
        prop = self.propose()
        before = digest(self.cur)
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["created"], [e["slug"] for e in prop["efforts"]])
        self.assertEqual(out["history"], "history")
        self.assertFalse(out["retired"])
        self.assertTrue(re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{4}-pre-split", out["snapshot_id"]))
        self.assertEqual(digest(self.cur), before)
        # the snapshot
        arch = self.archive_dir()
        for prefix, raw in (("PLAN", PLAN), ("EXECUTION", EXEC)):
            self.assertEqual((arch / f"{prefix}_{out['snapshot_id']}.md").read_bytes(), raw)
        self.assertTrue((arch / f"NOTES_{out['snapshot_id']}.md").is_file())
        self.assertIsNone(archive.effort_of(paths.resolve(cwd=self.proj), out["snapshot_id"]))
        # an effort: header, verbatim range
        slug = "phase-ad-billing-export"
        folder = paths.effort_dir(self.proj, slug)
        a, b = {e["slug"]: e for e in prop["efforts"]}[slug]["plan"][0]
        body = (folder / "PLAN.md").read_bytes()
        expected = b"".join(PLAN.splitlines(keepends=True)[a - 1:b])
        self.assertTrue(body.startswith(b"# PLAN \xe2\x80\x94 Billing export\n<!-- Split from .claude-work/current/PLAN.md on "))
        self.assertIn(f"snapshot {out['snapshot_id']}. -->".encode(), body)
        self.assertTrue(body.endswith(expected))
        self.assertRegex((folder / "EXECUTION.md").read_text(encoding="utf-8").splitlines()[0],
                         r"^# EXECUTION — Billing export \(\d{4}-\d{2}-\d{2}\)$")
        self.assertIn("## Next", (folder / "EXECUTION.md").read_text(encoding="utf-8"))
        self.assertEqual(effort.read(self.proj, slug)["status"], "active")
        # history
        meta = effort.read(self.proj, "history")
        self.assertEqual((meta["status"], meta["archive_id"], meta["reason"]),
                         ("done", out["snapshot_id"], "finished before the split"))
        self.assertNotIn("history", [e["slug"] for e in effort.open_efforts(self.proj)])
        self.assertEqual(len(effort.open_efforts(self.proj)), 10)   # every unit and the active task stay open
        hist = paths.effort_dir(self.proj, "history")
        self.assertIn(b"## Purpose", (hist / "PLAN.md").read_bytes())
        active = paths.effort_dir(self.proj, "billing-platform-rework")
        self.assertEqual((active / "EXECUTION.md").read_bytes().split(b"\n", 2)[2], EXEC)
        self.assertEqual((hist / "NOTES.md").read_bytes(), b"# NOTES\n\n- a note\n")

    def test_edited_execution_assignment_and_dropped_ranges(self):
        prop = self.propose()
        resume = [self.plan_line("## Resume", EXEC), self.plan_line("## Status", EXEC) - 1]
        prop["history"]["execution"] = [[resume[1] + 1, len(EXEC.splitlines())]]
        prop["efforts"][-1]["execution"] = []    # the active-task effort gives EXECUTION.md up
        {e["slug"]: e for e in prop["efforts"]}["phase-ad-billing-export"]["execution"] = [resume]
        dropped = prop["efforts"][0]["plan"]
        prop["efforts"][0]["plan"] = []          # an edited proposal drops the range
        prop["history"]["sections"] += [{"file": "PLAN.md", "lines": list(r), "section": "x", "open_work": True}
                                        for r in dropped]
        prop["history"]["sections"] += [{"file": "EXECUTION.md", "lines": lr, "section": "x", "open_work": True}
                                        for lr in ([1, resume[0] - 1], [resume[1] + 1, len(EXEC.splitlines())])]
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        execm = (paths.effort_dir(self.proj, "phase-ad-billing-export") / "EXECUTION.md").read_bytes()
        self.assertTrue(execm.endswith(b"".join(EXEC.splitlines(keepends=True)[resume[0] - 1:resume[1]])))
        hp = (paths.effort_dir(self.proj, "history") / "PLAN.md").read_bytes()
        a, b = dropped[0]
        self.assertIn(b"".join(PLAN.splitlines(keepends=True)[a - 1:b]), hp)
        # nothing lost: EXECUTION lines are all in the two folders
        hx = (paths.effort_dir(self.proj, "history") / "EXECUTION.md").read_bytes()
        self.assertIn(b"## Status", hx)
        self.assertNotIn(b"## Resume", hx)

    def test_refusals_write_nothing(self):
        prop = self.propose()
        arch = self.archive_dir()

        def refused(p, text):
            r = self.apply(p)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn(text, r.stderr)
            self.assertEqual(self.efforts_names(), [])
            self.assertFalse(arch.is_dir() and any(arch.iterdir()))

        bad = json.loads(json.dumps(prop))
        bad["efforts"][0]["plan"] = [[1, 5]]                       # overlaps history
        refused(bad, "overlap")
        bad = json.loads(json.dumps(prop))
        bad["efforts"][1]["slug"] = bad["efforts"][0]["slug"]
        refused(bad, "twice")
        bad = json.loads(json.dumps(prop))
        bad["efforts"][0]["slug"] = "Bad Slug"
        refused(bad, "invalid slug")
        bad = json.loads(json.dumps(prop))
        bad["efforts"][0]["status"] = "waiting"
        refused(bad, "waiting_on")
        bad = json.loads(json.dumps(prop))
        bad["efforts"][0]["plan"] = [[1, 9999]]
        refused(bad, "range")
        bad = json.loads(json.dumps(prop))
        bad["version"] = 2
        refused(bad, "version")
        paths.effort_dir(self.proj, prop["efforts"][2]["slug"]).mkdir(parents=True)
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1)
        self.assertIn("exists", r.stderr)
        self.assertEqual(self.efforts_names(), [prop["efforts"][2]["slug"]])
        self.assertFalse(arch.is_dir() and any(arch.iterdir()))

    def test_refuses_when_plan_changed(self):
        prop = self.propose()
        self.put("PLAN.md", PLAN + b"- late edit\n")
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(),
                         "error: PLAN.md changed since the proposal; run `synapse effort migrate` again")
        self.assertEqual(self.efforts_names(), [])
        self.put("PLAN.md", PLAN)
        self.put("EXECUTION.md", EXEC + b"x\n")
        r = self.apply(prop)
        self.assertIn("EXECUTION.md changed", r.stderr)

    def test_rollback_removes_only_created_folders(self):
        prop = self.propose()
        real = effort._write_bytes
        calls = []

        def flaky(path, data):
            calls.append(path)
            if len(calls) == 4:
                raise OSError("disk full")
            return real(path, data)

        keep = paths.efforts_dir(self.proj) / "other"
        keep.mkdir(parents=True)
        with mock.patch.object(effort, "_write_bytes", flaky), \
                mock.patch.object(Path, "cwd", return_value=self.proj):
            with mock.patch("sys.stderr"):
                code = effort_migrate.main(["--apply", self._file(prop)])
        self.assertEqual(code, 1)
        self.assertEqual(self.efforts_names(), ["other"])

    def _file(self, prop):
        f = self.proj.parent / "p.json"
        f.write_text(json.dumps(prop), encoding="utf-8")
        return str(f)

    def test_crlf_is_kept(self):
        crlf = PLAN.replace(b"\n", b"\r\n")
        self.put("PLAN.md", crlf)
        self.put("EXECUTION.md", EXEC.replace(b"\n", b"\r\n"))
        prop = self.propose()
        self.assertEqual(prop["source"]["PLAN.md"]["lines"], len(PLAN.splitlines()))
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        for slug in ("phase-ad-billing-export", "history"):
            for name in ("PLAN.md", "EXECUTION.md"):
                data = (paths.effort_dir(self.proj, slug) / name).read_bytes()
                self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), (slug, name))
        a, b = {e["slug"]: e for e in prop["efforts"]}["phase-ad-billing-export"]["plan"][0]
        self.assertTrue((paths.effort_dir(self.proj, "phase-ad-billing-export") / "PLAN.md").read_bytes()
                        .endswith(b"".join(crlf.splitlines(keepends=True)[a - 1:b])))


class RetireTests(MigrateBase):
    def test_apply_with_retire_moves_files(self):
        prop = self.propose()
        r = self.apply(prop, "--retire-current")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["retired"])
        self.assertEqual(out["left"], [])
        dest = paths.closed_dir(self.proj) / f"{out['snapshot_id']}-current"
        self.assertEqual((dest / "PLAN.md").read_bytes(), PLAN)
        self.assertEqual((dest / "NOTES.md").read_bytes(), b"# NOTES\n\n- a note\n")
        self.assertEqual(sorted(p.name for p in self.cur.iterdir()), [])

    def test_retire_alone_reuses_matching_snapshot(self):
        out = json.loads(self.apply(self.propose()).stdout)
        r = self.cli_migrate("--retire-current")
        self.assertEqual(r.returncode, 0, r.stderr)
        again = json.loads(r.stdout)
        self.assertEqual(again["snapshot_id"], out["snapshot_id"])
        self.assertEqual(again["moved"], ["PLAN.md", "EXECUTION.md", "NOTES.md"])
        self.assertEqual([p.name for p in self.archive_dir().glob("PLAN_*")], [f"PLAN_{out['snapshot_id']}.md"])

    def test_retire_alone_snapshots_changed_current(self):
        out = json.loads(self.apply(self.propose()).stdout)
        self.put("PLAN.md", PLAN + b"- changed after the split\n")
        again = json.loads(self.cli_migrate("--retire-current").stdout)
        # A new id: the first one with -v2, or a later minute when the clock moved on in between.
        self.assertGreater(again["snapshot_id"], out["snapshot_id"])
        self.assertEqual((paths.closed_dir(self.proj) / f"{again['snapshot_id']}-current" / "PLAN.md").read_bytes(),
                         PLAN + b"- changed after the split\n")

    def test_retire_alone_needs_efforts_dir(self):
        r = self.cli_migrate("--retire-current")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: ", r.stderr)
        self.assertTrue((self.cur / "PLAN.md").is_file())

    def test_rename_failure_leaves_the_file(self):
        self.apply(self.propose())
        real = os.rename

        def fail_plan(src, dst):
            if Path(src).name == "PLAN.md":
                raise PermissionError("in use")
            return real(src, dst)

        with mock.patch.object(effort_migrate.os, "rename", fail_plan):
            out = effort_migrate.retire(self.proj, "2026-11-15-0900-pre-split", {})
        self.assertEqual(out["left"], ["PLAN.md"])
        self.assertEqual(out["moved"], ["EXECUTION.md", "NOTES.md"])
        self.assertEqual((self.cur / "PLAN.md").read_bytes(), PLAN)
        dest = paths.closed_dir(self.proj) / "2026-11-15-0900-pre-split-current"
        self.assertFalse((dest / "PLAN.md").exists())
        self.assertTrue((dest / "EXECUTION.md").is_file())


class SplitMarkerTests(MigrateBase):
    def test_marker_content(self):
        out = json.loads(self.apply(self.propose()).stdout)
        m = json.loads(paths.split_marker(self.proj).read_text(encoding="utf-8"))
        self.assertEqual(m["snapshot_id"], out["snapshot_id"])
        self.assertEqual(m["sources"], {"PLAN.md": hashlib.sha256(PLAN).hexdigest(),
                                        "EXECUTION.md": hashlib.sha256(EXEC).hexdigest()})
        self.assertRegex(m["time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

    def test_marker_lists_only_existing_files(self):
        (self.cur / "EXECUTION.md").unlink()
        self.apply(self.propose())
        m = json.loads(paths.split_marker(self.proj).read_text(encoding="utf-8"))
        self.assertEqual(list(m["sources"]), ["PLAN.md"])

    def test_second_propose_and_apply_refuse(self):
        prop = self.propose()
        out = json.loads(self.apply(prop).stdout)
        before = self.efforts_names()
        archived = sorted(p.name for p in self.archive_dir().iterdir())
        for r in (self.cli_migrate(), self.apply(prop)):
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertEqual(r.stdout, "")
            self.assertEqual(r.stderr.strip(),
                             f"error: .claude-work/current/ was already split into efforts (snapshot "
                             f"{out['snapshot_id']}) and has not changed since. Move it away with "
                             "`synapse effort migrate --retire-current`, or pass --again to split it once more.")
        self.assertEqual(self.efforts_names(), before)
        self.assertEqual(sorted(p.name for p in self.archive_dir().iterdir()), archived)

    def test_again_splits_once_more(self):
        prop = self.propose()
        self.apply(prop)
        r = self.cli_migrate("--again")
        self.assertEqual(r.returncode, 0, r.stderr)
        prop2 = json.loads(r.stdout)
        self.assertEqual(prop2["history"]["slug"], "history-2")
        r = self.apply(prop2, "--again")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(paths.effort_dir(self.proj, "history-2").is_dir())

    def test_edited_plan_lifts_the_refusal(self):
        self.apply(self.propose())
        self.put("PLAN.md", PLAN + b"- added after the split\n")
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_retire_reuses_marker_snapshot_and_removes_it(self):
        out = json.loads(self.apply(self.propose()).stdout)
        again = json.loads(self.cli_migrate("--retire-current").stdout)
        self.assertEqual(again["snapshot_id"], out["snapshot_id"])
        self.assertFalse(paths.split_marker(self.proj).exists())

    def test_retire_keeps_marker_when_a_file_is_left(self):
        self.apply(self.propose())
        real = os.rename

        def fail_plan(src, dst):
            if Path(src).name == "PLAN.md":
                raise PermissionError("in use")
            return real(src, dst)

        with mock.patch.object(effort_migrate.os, "rename", fail_plan):
            out = effort_migrate.retire(self.proj, "x-pre-split", {})
        self.assertEqual(out["left"], ["PLAN.md"])
        self.assertTrue(paths.split_marker(self.proj).is_file())

    def test_apply_with_retire_leaves_no_marker(self):
        self.apply(self.propose(), "--retire-current")
        self.assertFalse(paths.split_marker(self.proj).exists())


class RollbackAndShapeTests(MigrateBase):
    def run_main(self, prop, *extra):
        with mock.patch.object(Path, "cwd", return_value=self.proj), mock.patch("sys.stderr") as err, \
                mock.patch("sys.stdout"):
            code = effort_migrate.main(["--apply", self._file(prop), *extra])
        return code, "".join(str(c.args[0]) for c in err.write.call_args_list)

    def _file(self, prop):
        f = self.proj.parent / "p.json"
        f.write_text(json.dumps(prop), encoding="utf-8")
        return str(f)

    def test_rollback_removes_empty_efforts_dir_and_no_marker(self):
        prop = self.propose()
        real = effort._write_bytes
        n = []

        def flaky(path, data):
            n.append(path)
            if len(n) == 3:
                raise OSError("disk full")
            return real(path, data)

        self.assertFalse(paths.efforts_dir(self.proj).exists())
        with mock.patch.object(effort, "_write_bytes", flaky):
            code, _ = self.run_main(prop)
        self.assertEqual(code, 1)
        self.assertFalse(paths.efforts_dir(self.proj).exists())

    def test_marker_write_failure_rolls_back_everything(self):
        prop = self.propose()
        with mock.patch.object(effort_migrate, "_write_marker", side_effect=OSError("nope")):
            code, _ = self.run_main(prop)
        self.assertEqual(code, 1)
        self.assertFalse(paths.efforts_dir(self.proj).exists())

    def test_preexisting_efforts_dir_is_kept(self):
        keep = paths.efforts_dir(self.proj) / "other"
        keep.mkdir(parents=True)
        prop = self.propose()
        with mock.patch.object(effort_migrate, "_write_marker", side_effect=OSError("nope")):
            self.run_main(prop)
        self.assertEqual(self.efforts_names(), ["other"])

    def test_folder_created_by_another_session_is_not_overwritten(self):
        prop = self.propose()
        plan = effort_migrate.validate(self.proj, prop)        # passes: nothing exists yet
        victim = prop["efforts"][1]["slug"]
        mine = paths.effort_dir(self.proj, victim)
        mine.mkdir(parents=True)
        (mine / "PLAN.md").write_bytes(b"theirs\n")
        with mock.patch.object(effort_migrate, "validate", return_value=plan):
            code, err = self.run_main(prop)
        self.assertEqual(code, 1)
        self.assertIn("error: ", err)
        self.assertEqual((mine / "PLAN.md").read_bytes(), b"theirs\n")
        self.assertEqual(self.efforts_names(), [victim])        # the earlier one was rolled back
        self.assertFalse(paths.split_marker(self.proj).exists())

    def test_hostile_shapes_fail_cleanly(self):
        prop = self.propose()

        def mutate(fn):
            p = json.loads(json.dumps(prop))
            fn(p)
            return p

        cases = [
            lambda p: p["source"].__setitem__("EXECUTION.md", {"sha256": None}),
            lambda p: p["source"].__setitem__("PLAN.md", {"sha256": 5}),
            lambda p: p.__setitem__("source", []),
            lambda p: p["source"].__setitem__("PLAN.md", "abc"),
            lambda p: p["efforts"][0].__setitem__("plan", "1-5"),
            lambda p: p["efforts"][0].__setitem__("plan", ["1-5"]),
            lambda p: p["efforts"][0].__setitem__("plan", [[1, "5"]]),
            lambda p: p["efforts"][0].__setitem__("title", ["x"]),
            lambda p: p["efforts"][0].__setitem__("title", "bad \ud800 title"),
            lambda p: p["efforts"][0].__setitem__("waiting_on", {"a": 1}),
            lambda p: p["efforts"][0].__setitem__("status", ["active"]),
            lambda p: p["efforts"][0].__setitem__("slug", 7),
            lambda p: p["efforts"].__setitem__(0, "nope"),
            lambda p: p.__setitem__("efforts", {}),
            lambda p: p.__setitem__("history", []),
            lambda p: p["history"].__setitem__("execution", {"a": [1, 2]}),
        ]
        for i, fn in enumerate(cases):
            code, err = self.run_main(mutate(fn))
            self.assertEqual(code, 1, i)
            self.assertTrue(err.startswith("error: "), (i, err))
            self.assertEqual(self.efforts_names(), [], i)
            self.assertFalse(self.archive_dir().is_dir() and any(self.archive_dir().iterdir()), i)
        # a null sha with the file missing
        (self.cur / "EXECUTION.md").unlink()
        p = mutate(lambda p: p["source"].__setitem__("EXECUTION.md", {"sha256": None}))
        code, err = self.run_main(p)
        self.assertEqual(code, 1)
        self.assertEqual(self.efforts_names(), [])


STATUS_PLAN = """# PLAN — Garden gadgets

## Strategy
- **Phase A — Soil sensor.** — done
  - [x] calibrate
- **Phase B — Pump timer** (shipped 2026-03-01)
  - [x] x
- **Phase C — Valve mapper.** Not started
- **Phase D — Drip plan** — not started
  - [ ] y
- **Phase E — Leaf scanner**
  - Status: Completed
  - [x] z
- **Phase F — Rain gauge**
  - **Status:** not done
  - [ ] w
- **Phase G — Hose reel** — not complete
- **Phase H — Fence lights**
  - Status — Merged (2026-03-02)
- **Phase I — Seed tray** — incomplete
- **Phase J — Greenhouse fan** blocked until the vendor ships
- **Phase K — Compost bin** done criteria:
  - [ ] q
- **Phase L — Definition of done**
- **Phase M — Shed door** — cancelled

## Phase N — Birdbath, done
- [x] a
## Phase O — Wind vane — Not Yet Started
- [ ] b
## Phase P — Ladder
```
Status: done
```
- [ ] c
"""


def _by_name(prop):
    return {e["title"]: e for e in prop["efforts"]}


def _hist_names(prop):
    """Titles of the efforts the detector suggests for history."""
    return [e["title"] for e in prop["efforts"] if e["suggest"] == "history"]


def _view(prop):
    """What each other effort is suggested as: "parked" or its status (always "active")."""
    return [("parked" if e["suggest"] == "parked" else e["status"])
            for e in prop["efforts"] if e["suggest"] != "history"]


class StatusTests(MigrateBase):
    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()
        self.put("PLAN.md", STATUS_PLAN.encode())

    def test_status_words_suggest_history_parked_and_nothing(self):
        prop = self.propose()
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertEqual({e["status"] for e in prop["efforts"]}, {"active"})   # the detector never decides
        self.assertEqual({k: v["suggest"] for k, v in by.items() if v["suggest"]}, {
            "phase-c-valve-mapper": "parked", "phase-d-drip-plan": "parked", "phase-o-wind-vane": "parked",
            **{k: "history" for k in ("phase-a-soil-sensor", "phase-b-pump-timer", "phase-e-leaf-scanner",
                                      "phase-h-fence-lights", "phase-m-shed-door", "phase-n-birdbath-done")}})
        for slug in ("phase-f-rain-gauge", "phase-g-hose-reel", "phase-i-seed-tray", "phase-j-greenhouse-fan",
                     "phase-k-compost-bin", "phase-l-definition-of-done", "phase-p-ladder"):
            self.assertEqual(by[slug]["suggest"], "", slug)
        self.assertEqual(len(prop["efforts"]), 16)

    def test_basis_and_suggest_shape(self):
        prop = self.propose()
        for e in prop["efforts"]:
            self.assertTrue(e["status_basis"], e["slug"])
            self.assertIn(e["suggest"], ("history", "parked", ""))
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertEqual(by["phase-d-drip-plan"]["status_basis"], "suggest parked: its heading says not started")
        self.assertIn("no status found", by["phase-j-greenhouse-fan"]["status_basis"])
        self.assertIn("Status", by["phase-e-leaf-scanner"]["status_basis"])
        self.assertTrue(by["phase-e-leaf-scanner"]["status_basis"].startswith("suggest history: "))
        self.assertNotIn("units", prop["history"])

    def test_negated_done_words_are_not_done(self):
        for text in ("- **Phase X \u2014 Net** \u2014 not complete", "- **Phase X \u2014 Net** \u2014 not done",
                     "- **Phase X \u2014 Net** (not yet shipped)", "- **Phase X \u2014 Net** \u2014 incomplete",
                     "- **Phase X \u2014 Net \u2014 not complete**", "- **Phase X \u2014 Net \u2014 NOT DONE**"):
            self.put("PLAN.md", f"# P\n\n## Strategy\n{text}\n".encode())
            prop = self.propose()
            self.assertEqual(len(prop["efforts"]), 1, text)
            self.assertEqual((prop["efforts"][0]["status"], prop["efforts"][0]["suggest"]), ("active", ""), text)

    def test_ambiguous_text_stays_active(self):
        for text in ("- **Phase X \u2014 Net** blocked until the vendor ships",
                     "- **Phase X \u2014 Net** done criteria: tests pass",
                     "- **Phase X \u2014 Net** Definition of done below",
                     "## Phase X \u2014 Net: done criteria", "## Phase X \u2014 Definition of done"):
            body = "## Strategy\n" + text + "\n" if text.startswith("-") else text + "\n"
            self.put("PLAN.md", f"# P\n\n{body}- [ ] todo\n".encode())
            prop = self.propose()
            self.assertEqual([(e["status"], e["suggest"]) for e in prop["efforts"]], [("active", "")], text)

    def test_2_9_proposal_without_new_keys_is_refused(self):
        prop = self.propose()
        for e in prop["efforts"]:
            e.pop("status_basis")
            e.pop("suggest")
        prop["history"].pop("sections")
        prop["history"]["units"] = []   # a 2.9.0 key
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1)
        self.assertIn("made by Synapse 2.9.0", r.stderr)
        self.assertEqual(self.efforts_names(), [])

    def test_a_parked_edit_applies_as_parked(self):
        prop = self.propose()
        for e in prop["efforts"]:
            if e["suggest"] == "parked":
                e["status"] = "parked"   # the user's choice, not the detector's
        self.apply(prop)
        self.assertEqual([e["slug"] for e in effort.parked_efforts(self.proj)],
                         ["phase-c-valve-mapper", "phase-d-drip-plan", "phase-o-wind-vane"])

    def test_unedited_apply_parks_and_closes_nothing(self):
        self.apply(self.propose())
        self.assertEqual(effort.parked_efforts(self.proj), [])
        self.assertEqual(len(effort.open_efforts(self.proj)), 16)


EXEC_PLAN = "# P\n\n## Phase A — Importer\n- [ ] a\n\n## Phase B — Exporter\n- [ ] b\n"


class ExecutionAssignmentTests(MigrateBase):
    def exec_of(self, prop, slug):
        return {e["slug"]: e for e in prop["efforts"]}[slug]["execution"]

    def test_execution_goes_to_the_matching_effort(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Phase B \xe2\x80\x94 Exporter (2026-10-20)\n\n## Resume\n\nGo.\n")
        prop = self.propose()
        self.assertEqual(self.exec_of(prop, "phase-b-exporter"), [[1, 5]])
        self.assertEqual(self.exec_of(prop, "phase-a-importer"), [])
        self.assertEqual(prop["history"]["execution"], [])
        self.assertTrue(any("EXECUTION.md" in n for n in prop["notes"]))
        self.assertFalse(any("all of it is listed under history" in n for n in prop["notes"]))

    def test_execution_matches_by_effort_title_and_long_titles(self):
        long = "Phase A — " + "Importer " * 8
        self.put("PLAN.md", f"# P\n\n## {long.strip()}\n- [ ] a\n".encode())
        self.put("EXECUTION.md", f"# EXECUTION — {long.strip()} (2026-10-20)\nx\n".encode())
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 1)
        self.assertEqual(prop["efforts"][0]["execution"], [[1, 2]])
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", "# EXECUTION — Exporter (2026-10-20)\nx\n".encode())
        self.assertEqual(self.exec_of(self.propose(), "phase-b-exporter"), [[1, 2]])

    def test_unmatched_title_becomes_a_new_effort_with_empty_plan(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        ex = b"# EXECUTION - Hotfix the login (2026-10-20)\n\n## Resume\nA\n\n## Next\n- b\n"
        self.put("EXECUTION.md", ex)
        prop = self.propose()
        new = prop["efforts"][-1]
        self.assertEqual((new["slug"], new["title"], new["status"], new["plan"], new["execution"]),
                         ("hotfix-the-login", "Hotfix the login", "active", [], [[1, 7]]))
        self.assertEqual(new["status_basis"], "the active task in EXECUTION.md")
        self.assertEqual(prop["history"]["execution"], [])
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        folder = paths.effort_dir(self.proj, "hotfix-the-login")
        meta = effort.read(self.proj, "hotfix-the-login")
        self.assertEqual((meta["status"], meta["title"]), ("active", "Hotfix the login"))
        plan = (folder / "PLAN.md").read_text(encoding="utf-8")
        self.assertTrue(plan.startswith("# PLAN — Hotfix the login\n<!-- Split from"), plan)
        self.assertEqual(plan.strip().splitlines()[-1].startswith("<!--") or plan.strip().endswith("-->"), True)
        body = (folder / "EXECUTION.md").read_bytes()
        self.assertTrue(body.endswith(ex), body)
        # every EXECUTION line lands exactly once across all folders
        total = b"".join((paths.effort_dir(self.proj, s) / "EXECUTION.md").read_bytes()
                         for s in ("hotfix-the-login", "history", "phase-a-importer", "phase-b-exporter"))
        self.assertEqual(total.count(b"\nA\n"), 1)
        self.assertEqual(total.count(b"- b\n"), 1)
        self.assertEqual(self.cli_migrate().returncode, 1)   # split marker still guards

    def test_missing_title_uses_default(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        for ex in (b"no heading\nbody\n", b"# EXECUTION\nbody\n"):
            self.put("EXECUTION.md", ex)
            new = self.propose()["efforts"][-1]
            self.assertEqual(new["title"], "Active task from EXECUTION.md", ex)
            self.assertEqual(new["slug"], "active-task-from-execution-md", ex)

    def test_placeholder_title_gets_the_default_title_and_a_note(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        for ex in (b"# EXECUTION \xe2\x80\x94 <active task> (<YYYY-MM-DD>)\n\nbody\n",
                   b"# EXECUTION \xe2\x80\x94 <anything at all>\n\nbody\n"):
            self.put("EXECUTION.md", ex)
            prop = self.propose()
            self.assertEqual([e["slug"] for e in prop["efforts"]],
                             ["phase-a-importer", "phase-b-exporter", "active-task-from-execution-md"], ex)
            self.assertEqual((prop["history"]["execution"], prop["efforts"][-1]["execution"],
                              prop["efforts"][-1]["status"]), ([], [[1, 3]], "active"), ex)
            self.assertTrue(any("placeholder" in n and "execution" in n for n in prop["notes"]), prop["notes"])

    def test_blank_execution_stays_in_history(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", b"\n\n")
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 2)
        self.assertEqual(prop["history"]["execution"], [[1, 2]])
        self.assertTrue(any("no text" in n and "nothing to hide" in n for n in prop["notes"]), prop["notes"])

    def test_done_title_still_goes_to_an_effort(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Exporter \xe2\x80\x94 done\n\nbody\n")
        prop = self.propose()   # its unit has an open box, so no history suggestion
        self.assertEqual([(e["execution"], e["status"], e["suggest"]) for e in prop["efforts"]],
                         [([], "active", ""), ([[1, 3]], "active", "")])
        self.assertEqual(prop["history"]["execution"], [])
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Hotfix \xe2\x80\x94 done\n\nbody\n")
        new = self.propose()["efforts"][-1]
        self.assertEqual((new["title"], new["status"], new["suggest"], new["plan"], new["execution"]),
                         ("Hotfix", "active", "history", [], [[1, 3]]))
        self.assertIn("done", new["status_basis"])
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Hotfix \xe2\x80\x94 done\n\n- [ ] still to ship\n")
        self.assertEqual(self.propose()["efforts"][-1]["suggest"], "")


class SlugCutTests(unittest.TestCase):
    def test_cut_at_a_dash(self):
        s = effort_migrate._slugify("Phase AD — Billing export importer for thelegacy customers")
        self.assertEqual(s, "phase-ad-billing-export-importer-for")
        self.assertLessEqual(len(s), 40)

    def test_exact_fit_and_no_dash_keep_the_hard_cut(self):
        self.assertEqual(effort_migrate._slugify("a" * 60), "a" * 40)
        t = "word-" * 7 + "x"          # 36 chars
        self.assertEqual(effort_migrate._slugify(t + "-y"), t + "-y")
        self.assertEqual(effort_migrate._slugify("a" * 39 + " bc"), "a" * 39)

    def test_unique_suffix_cuts_at_a_dash_and_stays_valid(self):
        base = "billing-export-importer-for-the-legacyxy"        # 40 chars
        taken = {base}
        a = effort_migrate._unique(base, taken)
        taken.add(a)
        b = effort_migrate._unique(base, taken)
        self.assertEqual((a, b), ("billing-export-importer-for-the-2", "billing-export-importer-for-the-3"))
        self.assertTrue(all(paths.valid_slug(x) for x in (base, a, b)))
        self.assertEqual(effort_migrate._unique("a" * 40, {"a" * 40}), "a" * 38 + "-2")

    def test_two_long_titles_with_shared_words_stay_unique(self):
        a = effort_migrate._slugify("Billing export importer for thelegacy customers one")
        b = effort_migrate._slugify("Billing export importer for thelegacy customers two")
        self.assertEqual(a, b)
        self.assertNotEqual(effort_migrate._unique(a, {a}), a)


class SecondRunMessageTests(MigrateBase):
    def test_after_retire_the_second_run_says_already_split(self):
        self.apply(self.propose(), "--retire-current")
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 1)
        self.assertIn("holds no PLAN.md to split", r.stderr)
        self.assertIn("already uses effort folders", r.stderr)
        self.assertIn("synapse effort list", r.stderr)
        self.assertIn("-current", r.stderr)

    def test_plain_message_without_efforts_folder(self):
        (self.cur / "PLAN.md").unlink()
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no .claude-work/current/PLAN.md to split", r.stderr)
        self.assertNotIn("effort folders", r.stderr)


class ClosedFolderNameTests(MigrateBase):
    def test_retired_files_and_history_get_distinct_names(self):
        out = json.loads(self.apply(self.propose(), "--retire-current").stdout)
        sid = out["snapshot_id"]
        self.assertEqual(out["folder"], f".claude-work/efforts/_closed/{sid}-current")
        effort.sweep_closed(self.proj, force_slug=out["history"])
        names = sorted(p.name for p in paths.closed_dir(self.proj).iterdir())
        self.assertEqual(names, [sid, f"{sid}-current"])
        self.assertTrue((paths.closed_dir(self.proj) / sid / "effort.json").is_file())
        self.assertFalse((paths.closed_dir(self.proj) / f"{sid}-current" / "effort.json").exists())
        self.assertTrue((paths.closed_dir(self.proj) / f"{sid}-current" / "PLAN.md").is_file())

    def test_retire_twice_numbers_the_folder(self):
        sid = "2026-11-15-0900-pre-split"
        (paths.efforts_dir(self.proj)).mkdir()
        a = effort_migrate.retire(self.proj, sid, {})
        self.put("PLAN.md", b"# again\n")
        b = effort_migrate.retire(self.proj, sid, {})
        self.put("PLAN.md", b"# third\n")
        c = effort_migrate.retire(self.proj, sid, {})
        self.assertEqual([x["folder"].rsplit("/", 1)[1] for x in (a, b, c)],
                         [f"{sid}-current", f"{sid}-current-2", f"{sid}-current-3"])

    def test_2_9_0_layout_still_lists_and_retires(self):
        sid = "2026-11-15-0900-pre-split"
        closed = paths.closed_dir(self.proj)
        (closed / sid).mkdir(parents=True)
        (closed / sid / "PLAN.md").write_bytes(b"# old\n")
        (closed / f"{sid}-2").mkdir()
        meta = {"title": "Finished work before the split", "status": "done", "waiting_on": "",
                "archive_id": sid, "reason": "finished before the split", "created": "2026-11-15T09:00:00+00:00",
                "updated": "2026-11-15T09:00:00+00:00", "slug": "history"}
        (closed / f"{sid}-2" / "effort.json").write_text(json.dumps(meta), encoding="utf-8")
        listed = [e for e in effort.all_efforts(self.proj) if e.get("closed_folder")]
        self.assertEqual([(e["slug"], Path(e["closed_folder"]).name) for e in listed], [("history", f"{sid}-2")])
        r = self.cli("list", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("history", r.stdout)
        out = effort_migrate.retire_alone(self.proj, effort._now())
        self.assertEqual(out["left"], [])
        self.assertTrue(out["folder"].endswith("-current"), out["folder"])
        self.assertEqual((closed / sid / "PLAN.md").read_bytes(), b"# old\n")   # untouched


def _plan(body):
    return f"# P\n\n{body}".encode()


class StatusFixTests(MigrateBase):
    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def result(self, text):
        self.put("PLAN.md", _plan(text))
        prop = self.propose()
        return prop, _view(prop), _hist_names(prop)

    def test_status_words_inside_an_open_heading_stay_open(self):
        for h in ("## Phase 2: Complete the biscuit tin label printer", "## Auto-complete search box",
                  "## Completed-orders report", "## Shipped items export", "## Cancelled orders export",
                  "## Payments \u2014 not fully complete", "## Payments \u2014 isn't complete yet",
                  "## Payments \u2014 partially complete", "## Payments \u2014 80% complete",
                  "## Definition of DONE"):
            _, status, hist = self.result(f"{h}\n- [ ] todo\n")
            self.assertEqual((status, hist), (["active"], []), h)

    def test_done_forms_in_a_heading_still_finish(self):
        for h in ("## Phase 1 \u2014 DONE", "## Payments (Complete)", "## Payments \u2014 done 2026-09-01",
                  "## Payments \u2705", "## Payments (cancelled)", "## Payments (canceled)"):
            _, status, hist = self.result(f"{h}\n- [x] a\n")
            self.assertEqual((status, len(hist)), ([], 1), h)

    def test_qualified_done_words_in_a_status_line_are_no_signal(self):
        for v in ("partially complete", "not fully done", "almost done", "nearly complete", "80% complete",
                  "isn't complete yet", "mostly done"):
            _, status, hist = self.result(f"## Payments\nStatus: {v}\n- [x] a\n")
            self.assertEqual((status, hist), (["active"], []), v)

    def test_status_line_forms(self):
        for v in ("Done \u2705", "\u2705 Done", "Done (2026-10-01) \u2705"):
            _, status, hist = self.result(f"## Payments\nStatus: {v}\n- [x] a\n")
            self.assertEqual((status, len(hist)), ([], 1), v)
        for v in ("done, see PR 4", "complete \u2014 merged in #12", "Shipped; see PR 9"):   # hints only
            prop, status, hist = self.result(f"## Payments\nStatus: {v}\n- [x] a\n")
            self.assertEqual((status, hist), ([], ["Payments"]), v)
            self.assertTrue(prop["efforts"][0]["status_basis"].startswith("suggest history: looks finished"), v)
        for v in ("done criteria", "Unfinished", "Incomplete", "in progress"):
            _, status, hist = self.result(f"## Payments\nStatus: {v}\n- [ ] a\n")
            self.assertEqual((status, hist), (["active"], []), v)
        _, status, hist = self.result("## Payments\nStatus: Not started yet\n- [ ] a\n")
        self.assertEqual((status, hist), (["parked"], []))

    def test_heading_forms_after_a_separator(self):
        for h in ("## Payments \u2014 merged in #123", "## Payments: done, see PR 12"):   # hints only
            prop, status, hist = self.result(f"{h}\n\nbody\n")
            self.assertEqual((status, len(hist)), ([], 1), h)
            self.assertTrue(prop["efforts"][0]["status_basis"].startswith("suggest history: looks finished"), h)
        for h in ("## Payments \u2014 done criteria", "## Payments \u2014 Unfinished"):
            _, status, hist = self.result(f"{h}\n- [ ] a\n")
            self.assertEqual((status, hist), (["active"], []), h)

    def test_a_sub_step_status_does_not_close_the_unit(self):
        _, status, hist = self.result("## Payments\n### Step 1\nStatus: done\n### Step 2\nStatus: in progress\n- [ ] a\n")
        self.assertEqual((status, hist), (["active"], []))
        _, status, hist = self.result("## Payments\nStatus: done\n### Step 2\nStatus: in progress\n- [x] a\n")
        self.assertEqual((status, hist), (["active"], []))   # "in progress" anywhere in the unit is open work
        _, status, hist = self.result("## Payments\nStatus: done\n### Step 2\nStatus: ok\n- [x] a\n")
        self.assertEqual((status, len(hist)), ([], 1))

    def test_a_whole_heading_that_is_a_status_phrase(self):
        for h in ("## Done", "## Finished", "## Completed"):
            _, status, hist = self.result(f"{h}\n- [x] a\n")
            self.assertEqual((status, len(hist)), ([], 1), h)
        _, status, hist = self.result("## Not started\n- [ ] a\n")
        self.assertEqual((status, hist), (["parked"], []))

    def test_explicit_status_beats_checkboxes_and_progress(self):
        _, status, hist = self.result("## Phase 2 \u2014 Payments\nStatus: in progress\n- [x] a\n- [x] b\n")
        self.assertEqual((status, hist), (["active"], []))
        _, status, hist = self.result("## Phase 2 \u2014 Payments\nStatus: in progress\n- [ ] a\n\n"
                                      "## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual((status, hist), (["active"], []))
        _, status, hist = self.result("## Phase 2 \u2014 Payments\n- [ ] a\n\n## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual((status, hist), (["active"], []))   # Progress does not close a unit with open boxes
        _, status, hist = self.result("## Phase 2 \u2014 Payments\n- [x] a\n\n## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual((status, len(hist)), ([], 1))   # all boxes checked: finished either way

    def test_bom_does_not_hide_the_first_heading(self):
        raw = "\ufeff## Payments \u2014 not started\n- [ ] x\n## Search\n- [ ] y\n".encode("utf-8")
        self.put("PLAN.md", raw)
        prop = self.propose()
        self.assertEqual([(e["slug"], e["status"]) for e in prop["efforts"]],
                         [("payments", "active"), ("search", "active")])
        self.assertEqual([e["suggest"] for e in prop["efforts"]], ["parked", ""])
        self.assertEqual(prop["source"]["PLAN.md"]["sha256"], hashlib.sha256(raw).hexdigest())
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        body = (paths.effort_dir(self.proj, "payments") / "PLAN.md").read_bytes()
        self.assertNotIn(b"\xef\xbb\xbf", body)   # the BOM is not copied under the new header
        self.assertIn(b"## Payments", body)

    def test_bom_execution_title_matches_its_effort(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Payments\n- [ ] x\n"))
        self.put("EXECUTION.md", "\ufeff# EXECUTION \u2014 Payments (2026-11-10)\n\nbody\n".encode("utf-8"))
        prop = self.propose()
        self.assertEqual([(e["slug"], e["execution"]) for e in prop["efforts"]],
                         [("search", []), ("payments", [[1, 3]])])


class StatusReviewTests(MigrateBase):
    """Round-two review fixes: a false "done" hides open work, so doubt gives no done signal."""

    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def result(self, text):
        self.put("PLAN.md", _plan(text))
        prop = self.propose()
        return prop, _view(prop), _hist_names(prop)

    def test_done_word_heading_with_notes_and_open_boxes_stays_open(self):
        plan = ("## Done \u2014 remaining polish\n- [ ] fix x\n## Shipped \u2014 follow-ups\n- [ ] y\n"
                "## Kanban \u2014 Done, Doing, Todo\n- [ ] z\n## Launch checklist (done, todo, blocked)\n- [ ] q\n")
        prop, status, hist = self.result(plan)
        self.assertEqual((status, hist), (["active"] * 4, []))

    def test_a_bare_done_heading_still_finishes_and_open_boxes_downgrade_done(self):
        _, status, hist = self.result("## Done\n- [x] a\n")
        self.assertEqual((status, len(hist)), ([], 1))
        _, status, hist = self.result("## Done\nNotes only\n")
        self.assertEqual((status, len(hist)), ([], 1))
        _, status, hist = self.result("## Done 2026-09-01\nNotes only\n")
        self.assertEqual((status, len(hist)), ([], 1))
        for text in ("## Payments \u2014 done\n- [ ] a\n", "## Payments \u2705\n- [ ] a\n",
                     "## [x] Payments\n- [ ] a\n", "## Payments (done)\n- [ ] a\n",
                     "## Payments\nStatus: done\n- [ ] a\n"):
            prop, status, hist = self.result(text)
            self.assertEqual((status, hist), (["active"], []), text)
            self.assertEqual(prop["efforts"][0]["status_basis"], "looks finished but has open work; confirm with the user", text)
        _, status, hist = self.result("## Payments\n```\n- [ ] a\n```\nStatus: done\n")
        self.assertEqual((status, hist), (["active"], []))   # a box inside code is open work too

    def test_a_done_word_followed_by_a_reversal_note_is_no_signal(self):
        for h in ("## Foo \u2014 done, then re-opened", "## Foo: shipped; rollback pending",
                  "## Foo \u2014 complete (except search)", "## Foo \u2014 merged, but reverted",
                  "## Foo \u2014 completed - pending QA", "## Foo - Complete - 2/3 tasks",
                  "## Foo: done (reverted 2026-11-02)"):
            _, status, hist = self.result(f"{h}\n\nbody\n")
            self.assertEqual((status, hist), (["active"], []), h)
        for v in ("done, then reopened", "shipped; rollback pending", "merged, reverted later"):
            _, status, hist = self.result(f"## Foo\nStatus: {v}\n")
            self.assertEqual((status, hist), (["active"], []), v)

    def test_allowed_done_tails_still_finish(self):
        for h in ("## Foo \u2014 done 2026-09-01", "## Foo \u2014 done (2026-10-01)"):
            _, status, hist = self.result(f"{h}\n\nbody\n")
            self.assertEqual((status, len(hist)), ([], 1), h)
        for v in ("Done (2026-10-01) \u2705", "shipped 2026-10-01"):
            _, status, hist = self.result(f"## Foo\nStatus: {v}\n")
            self.assertEqual((status, len(hist)), ([], 1), v)
        _, status, hist = self.result("## Foo\n**Status:** shipped 2026-10-01\n")
        self.assertEqual((status, len(hist)), ([], 1))

    def test_arrows_crossed_and_struck_words_are_no_signal(self):
        for v in ("done -> reopened", "done \u2192 reopened", "~~done~~", "\u274c done", "done \u274c",
                  "\u2717 done", "~~done~~ reopened"):
            _, status, hist = self.result(f"## Foo\nStatus: {v}\n")
            self.assertEqual((status, hist), (["active"], []), v)
        _, status, hist = self.result("## Foo \u2014 done \u274c\n\nbody\n")
        self.assertEqual((status, hist), (["active"], []))

    def test_a_generic_type_in_the_execution_title_is_not_a_placeholder(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        self.put("EXECUTION.md", "# EXECUTION \u2014 Port Vec<T> to the new API (2026-11-10)\n\nbody\n".encode("utf-8"))
        prop = self.propose()
        self.assertEqual([(e["slug"], e["execution"]) for e in prop["efforts"]],
                         [("search", []), ("port-vec-t-to-the-new-api", [[1, 3]])])
        self.assertEqual(prop["history"]["execution"], [])
        self.put("EXECUTION.md", "# EXECUTION \u2014 <active task> (<date>)\n\nbody\n".encode("utf-8"))
        prop = self.propose()   # a placeholder title: still an effort, with the default title
        self.assertEqual((prop["history"]["execution"], prop["efforts"][-1]["title"], prop["efforts"][-1]["execution"]),
                         ([], "Active task from EXECUTION.md", [[1, 3]]))

    def test_status_quo_is_not_a_status_line(self):
        _, status, hist = self.result("## Payments\nStatus-quo analysis first\n- [x] a\n")
        self.assertEqual((status, len(hist)), ([], 1))   # the checkbox rule still applies
        for line in ("Status - done", "Status \u2014 done", "**Status** \u2014 done", "- Status: done"):
            _, status, hist = self.result(f"## Payments\n{line}\n- [x] a\n")
            self.assertEqual((status, len(hist)), ([], 1), line)

    def test_bom_is_not_copied_into_the_effort(self):
        raw = "\ufeff## Payments \u2014 not started\n- [ ] x\n## Search\n- [ ] y\n".encode("utf-8")
        self.put("PLAN.md", raw)
        prop = self.propose()
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        pay = (paths.effort_dir(self.proj, "payments") / "PLAN.md").read_bytes()
        sea = (paths.effort_dir(self.proj, "search") / "PLAN.md").read_bytes()
        self.assertNotIn(b"\xef\xbb\xbf", pay + sea)
        self.assertTrue(pay.endswith("## Payments \u2014 not started\n- [ ] x\n".encode("utf-8")))


class ActiveTaskMatchTests(MigrateBase):
    def test_active_task_unit_marked_done_by_progress_becomes_an_effort(self):
        self.put("PLAN.md", _plan("## Phase 2 \u2014 Payments\nStatus: in progress\n- [ ] a\n\n"
                                  "## Progress\n- [x] Phase 2 kickoff\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Payments (2026-11-10)\n\nbody\n")
        prop = self.propose()
        self.assertEqual([(e["slug"], e["status"], e["execution"]) for e in prop["efforts"]],
                         [("phase-2-payments", "active", [[1, 3]])])
        self.assertEqual(_hist_names(prop), [])

    def test_a_finished_unit_matching_the_title_loses_its_history_suggestion(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Phase 2 \u2014 Payments\n- [x] a\n- [x] b\n\n## Outcome\nz\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Payments (2026-11-10)\n\nbody\n")
        prop = self.propose()
        by = {e["slug"]: e for e in prop["efforts"]}
        e = by["phase-2-payments"]
        self.assertEqual((e["status"], e["status_basis"], e["execution"], e["plan"]),
                         ("active", "the active task in EXECUTION.md", [[1, 3]], [[6, 9]]))
        self.assertEqual((e["suggest"], _hist_names(prop)), ("", []))
        hist = {n for a, b in prop["history"]["plan"] for n in range(a, b + 1)}
        self.assertFalse(hist & set(range(6, 10)))
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_parked_match_becomes_active(self):
        self.put("PLAN.md", _plan("## Payments \u2014 not started\n- [ ] a\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Payments (2026-11-10)\n\nbody\n")
        e = self.propose()["efforts"][0]
        self.assertEqual((e["status"], e["status_basis"], e["execution"]),
                         ("active", "the active task in EXECUTION.md", [[1, 3]]))

    def test_long_titles_that_share_a_cut_slug_do_not_match(self):
        self.put("PLAN.md", _plan("## Build the reporting dashboard for finance ops\n- [ ] a\n"))
        self.put("EXECUTION.md", b"# EXECUTION - Build the reporting dashboard for finance team (2026-11-10)\nx\n")
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 2)
        self.assertEqual(prop["efforts"][0]["execution"], [])
        self.assertEqual(prop["efforts"][1]["execution"], [[1, 2]])

    def test_titles_that_normalize_to_nothing_do_not_match(self):
        self.put("PLAN.md", _plan("## \u65e5\u672c\u8a9e\n- [ ] a\n"))
        self.put("EXECUTION.md", "# EXECUTION \u2014 \u4e2d\u6587 (2026-11-10)\nx\n".encode("utf-8"))
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 2)
        self.assertEqual(prop["efforts"][0]["execution"], [])
        self.assertEqual(self.apply(prop).returncode, 0)

    def test_execution_titled_history_gets_its_own_slug_and_applies(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 History (2026-11-10)\n\nbody\n")
        prop = self.propose()
        slugs = [e["slug"] for e in prop["efforts"]] + [prop["history"]["slug"]]
        self.assertEqual(len(slugs), len(set(slugs)), slugs)
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_execution_titled_like_a_suffixed_history_slug(self):
        paths.effort_dir(self.proj, "history").mkdir(parents=True)
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 History 2 (2026-11-10)\n\nbody\n")
        prop = self.propose()
        slugs = [e["slug"] for e in prop["efforts"]] + [prop["history"]["slug"]]
        self.assertEqual(prop["history"]["slug"], "history-2")
        self.assertEqual(len(slugs), len(set(slugs)), slugs)


class SlugCutFixTests(unittest.TestCase):
    def test_a_cut_never_shrinks_the_slug_to_its_first_word(self):
        self.assertEqual(effort_migrate._slugify("x " + "y" * 50), "x-" + "y" * 38)
        self.assertEqual(effort_migrate._cut("ab-" + "c" * 60), "ab-" + "c" * 37)
        self.assertEqual(effort_migrate._cut("word-" * 12), "word-word-word-word-word-word-word-word")


class RetiredFolderTests(MigrateBase):
    def message_for(self, closed_names):
        closed = paths.closed_dir(self.proj)
        for name, with_json in closed_names:
            (closed / name).mkdir(parents=True)
            (closed / name / "PLAN.md").write_bytes(b"# old\n")
            if with_json:
                (closed / name / "effort.json").write_text("{}", encoding="utf-8")
        (self.cur / "PLAN.md").unlink()
        r = self.cli_migrate()
        self.assertEqual(r.returncode, 1)
        return r.stderr

    def test_the_2_9_0_layout_names_the_folder_without_effort_json(self):
        sid = "2026-11-15-0900-pre-split"
        err = self.message_for([(sid, False), (f"{sid}-2", True)])
        self.assertIn(f"_closed/{sid})", err)

    def test_a_later_closed_effort_folder_is_skipped(self):
        sid = "2026-11-15-0900-pre-split"
        err = self.message_for([(sid, False), (f"{sid}-current", False), ("zz-later-effort", True)])
        self.assertIn(f"_closed/{sid}-current)", err)


class StatusFinalReviewTests(MigrateBase):
    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def result(self, text):
        self.put("PLAN.md", _plan(text))
        prop = self.propose()
        return prop, _view(prop), _hist_names(prop)

    def test_progress_does_not_close_a_phase_with_open_boxes(self):
        prop, status, hist = self.result("## Phase 2 \u2014 Seed trays\n- [ ] water them\n- [ ] label them\n"
                                         "## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual(hist, [])
        self.assertIn("active", status)

    def test_lower_case_word_with_number_is_not_a_reference(self):
        for text in ("## Trellis \u2014 done, phase-1\n\nbody\n", "## Trellis: shipped round-2\n\nbody\n",
                     "## Trellis \u2014 merged, step-2\n\nbody\n", "## Trellis\nStatus: done, part-1\n",
                     "## Trellis \u2014 done 10\n\nbody\n", "## Trellis \u2014 shipped in 2\n\nbody\n"):
            with self.subTest(text=text):
                prop, _, _ = self.result(text)
                for e in prop["efforts"]:   # at most a weak hint, never strong evidence
                    self.assertIn(e["suggest"], ("", "history"))
                    self.assertTrue(e["suggest"] == "" or e["status_basis"].startswith("suggest history: looks finished"))

    def test_ticket_keys_versions_and_branches_are_hints_only(self):
        for text in ("## Trellis \u2014 done via GARD-12\n\nbody\n", "## Trellis \u2014 shipped in v1.4\n\nbody\n",
                     "## Trellis \u2014 released in 2.9.0\n\nbody\n", "## Trellis \u2014 merged to main\n\nbody\n",
                     "## Trellis\nStatus: shipped to production\n", "## Trellis\nStatus: done, see PR 4\n"):
            with self.subTest(text=text):
                prop, status, hist = self.result(text)
                self.assertEqual((status, len(hist)), ([], 1))
                self.assertTrue(prop["efforts"][0]["status_basis"].startswith("suggest history: looks finished"))


class NarrowDoneTests(MigrateBase):
    """Only narrow, explicit evidence finishes a unit; every weaker signal keeps it an effort
    and only shapes status_basis. A false "done" hides live work, a false "active" costs one
    confirmation."""

    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def propose_text(self, text, raw=None):
        self.put("PLAN.md", raw if raw is not None else _plan(text))
        return self.propose()

    def assertOpen(self, text, why=None, raw=None):
        prop = self.propose_text(text, raw)
        self.assertEqual(_hist_names(prop), [], why or text)
        self.assertTrue(prop["efforts"], why or text)
        return prop

    def assertWeak(self, text, why=None):
        """A done hint without strong evidence: suggest history, with the hint as the reason."""
        prop = self.propose_text(text)
        self.assertEqual(len(_hist_names(prop)), 1, why or text)
        self.assertTrue(prop["efforts"][0]["status_basis"].startswith("suggest history: looks finished"), why or text)
        return prop

    def assertNotStrong(self, text, why=None):
        """A done word with a note or tail: never strong evidence (at most a weak hint)."""
        prop = self.propose_text(text)
        self.assertTrue(prop["efforts"], why or text)
        for e in prop["efforts"]:
            if e["suggest"] == "history":
                self.assertTrue(e["status_basis"].startswith("suggest history: looks finished"), why or text)
        return prop

    def assertDone(self, text, why=None):
        prop = self.propose_text(text)
        self.assertEqual(len(_hist_names(prop)), 1, why or text)
        return prop

    def test_progress_lines_never_finish_a_unit(self):
        body = "## Phase 2 — Payments\nRemaining: refunds, tax.\n\n## Progress\n"
        cases = {
            "A": "- [x] Phase 2 kickoff\n- [ ] Phase 2 refunds\n- [ ] Phase 2 launch\n",
            "B": "- [ ] Phase 2\n  - [x] Phase 2 schema\n  - [ ] Phase 2 refunds\n",
            "C": "- [x] Phase 1 complete, moving to Phase 2\n",
            "D": "- [x] Phase 1 (Phase 2 not started, blocked on vendor)\n",
            "E": "- [x] Phase 2: not done, deferred\n",
        }
        for k, prog in cases.items():
            with self.subTest(case=k):
                self.assertOpen(body + prog)
        plan = (body + cases["A"]).replace("\n", "\r\n")
        self.assertOpen("", "A with CRLF and BOM", raw=("﻿# P\n\n" + plan.replace("\r\n", "\n")).replace("\n", "\r\n").encode("utf-8"))
        with self.subTest(case="F"):
            self.assertOpen("## Phase 2.1 — Schema\nRemaining: x.\n\n## Phase 2.2 — Backfill\nRemaining: y.\n\n"
                            "## Progress\n- [x] Phase 2.1 schema\n")
        with self.subTest(case="G"):
            self.assertOpen("## Phase 2 — Payments\n- wire up refunds\n- TODO: tax\n\n## Progress\n- [x] Phase 2 kickoff\n")

    def test_done_words_with_a_note_or_tail_are_not_strong_evidence(self):
        heads = ["## Trellis: complete in v2.1", "## Trellis — plan: complete in 3.0",
                 "## Trellis — target: released in v3.0", "## Trellis — phase 1 of 3: shipped to prod",
                 "## Trellis — step 1: done in v2.1", "## Trellis (1/3: merged to main)",
                 "## Trellis — backend PR open; frontend: merged to main",
                 "## Trellis — docs only: merged to main", "## To do: merged to main",
                 "## Not done: merged to main", "## Trellis — done in v2.1; in v3.0",
                 "## Trellis — step 1: done", "## Trellis — frontend: pending, backend: done",
                 "## TRELLIS — DONE, STEP-2", "## Trellis — DONE, PHASE-1",
                 "## Trellis — done in PHASE-1", "## Launch — shipped RC-1", "## Launch — shipped BETA-2",
                 "## Trellis — done, M-1", "## Launch — done Q3-2026"]
        heads += [f"## Trellis — {x}" for x in (
            "done in v2 of the plan, v3 pending", "merged to main-line review", "done to main points",
            "merged to develop", "shipped to prod 10%", "merged to main, deploy pending")]
        for h in heads:
            with self.subTest(heading=h):
                self.assertNotStrong(f"{h}\nnotes\n")
        for v in ("complete in v2.1", "DONE, STEP-2"):
            with self.subTest(status=v):
                self.assertNotStrong(f"## Trellis\nStatus: {v}\nnotes\n")

    def test_open_boxes_in_any_form_cancel_a_done_mark(self):
        forms = ["> - [ ] refunds", "- [  ] refunds", "- [] tax", "- [ ] refunds", "- [~] refunds",
                 "- [-] tax", "- [/] vat", "| refunds | [ ] |", "-[ ] x", "• [ ] y", "– [ ] z",
                 "a. [ ] w", "```\n- [ ] refunds\n```"]
        for head in ("## Phase 2 — Payments ✅", "## Phase 2 — Payments — done"):
            for f in forms:
                with self.subTest(head=head, form=f):
                    prop = self.assertOpen(f"{head}\n- [x] a\n{f}\n")
                    self.assertEqual(prop["efforts"][0]["status_basis"],
                                     "looks finished but has open work; confirm with the user")

    def test_open_work_words_cancel_a_done_mark(self):
        for w in ("TODO: tax", "fixme later", "Remaining: tax", "pending review", "not done yet", "not yet wired",
                  "in progress", "WIP", "blocked on legal"):
            with self.subTest(word=w):
                self.assertOpen(f"## Payments ✅\n{w}\n")

    def test_phase_heading_owns_the_open_work_of_its_bullets(self):
        for head in ("### Phase 2 — Payments", "### Phase 2 — Payments ✅", "### Phase 2 — Payments — done"):
            with self.subTest(head=head):
                self.assertOpen(f"## Phases\n\n{head}\n- **Stripe**: wire up\n  - [ ] refunds\n- **Tax**\n  - [ ] vat\n\n"
                                "## Progress\n- [x] Phase 2 kickoff\n")

    def test_progress_words_inside_other_names_are_only_hints(self):
        self.assertWeak("## Cleanup after Phase 1\nnotes\n\n## Progress\n- [x] Phase 1\n")
        self.assertWeak("## Phase out legacy API\nnotes\n\n## Progress\n- [x] Announced: phase out starts in March\n")
        prop = self.propose_text("## Phase 2 — Payments\n- [ ] x\n\n## Phase 2 — Payments\nnotes\n\n"
                                 "## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual([e["suggest"] for e in prop["efforts"]], ["", "history"])   # per unit: the open one stays

    def test_an_execution_title_with_a_tail_stays_with_an_effort(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        self.put("EXECUTION.md", "# EXECUTION — Trellis hotfix: merged to main (2026-11-10)\n\nbody\n".encode("utf-8"))
        prop = self.propose()
        self.assertEqual(prop["history"]["execution"], [])
        self.assertEqual([e["execution"] for e in prop["efforts"]], [[], [[1, 3]]])
        self.put("EXECUTION.md", "# EXECUTION — Trellis hotfix — done (2026-11-10)\n\nbody\n".encode("utf-8"))
        prop = self.propose()   # a done title is still an effort; only the suggestion differs
        self.assertEqual((prop["history"]["execution"], [e["execution"] for e in prop["efforts"]]), ([], [[], [[1, 3]]]))
        self.assertEqual([e["suggest"] for e in prop["efforts"]], ["", "history"])

    def test_narrow_evidence_finishes_a_unit(self):
        for text in ("## Kettle descaler rollout — done", "## Kettle descaler rollout — done 2026-09-01",
                     "## Kettle descaler rollout (done)", "## Phase 1 — Seed tray — done",
                     "## Phase 1 — DONE", "## Payments (Complete)", "## Payments ✅", "## Done",
                     "## Completed (2026-10-01)"):
            with self.subTest(text=text):
                self.assertDone(f"{text}\nnotes\n")
        with self.subTest(text="bullet"):
            self.assertDone("## Strategy\n- **Lantern importer** — done 2026-09-01\n")
        for v in ("Done ✅", "shipped 2026-10-01"):
            with self.subTest(status=v):
                self.assertDone(f"## Kettle descaler rollout\nStatus: {v}\nnotes\n")
        self.assertDone("## Kettle descaler rollout\n**Status:** shipped 2026-10-01\nnotes\n")
        with self.subTest(text="boxes"):
            self.assertDone("## Kettle descaler rollout\n- [x] a\n- [x] b\n")

    def test_weak_signals_suggest_history_with_a_looks_finished_basis(self):
        for v in ("done, see PR 4", "merged in #12", "shipped in v1.4"):
            for text in (f"## Payments — {v}\nnotes\n", f"## Payments\nStatus: {v}\nnotes\n"):
                with self.subTest(text=text):
                    prop = self.assertWeak(text)
                    self.assertEqual(prop["efforts"][0]["status"], "active")
        prop = self.assertWeak("## Phase 2 — Payments\nnotes\n\n## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual(prop["efforts"][0]["status"], "active")

    def test_a_status_line_that_is_not_done_cancels_the_marks(self):
        for head in ("## Payments ✅", "## Payments — done", "## Payments (done)"):
            prop = self.assertOpen(f"{head}\nStatus: in review\n- [x] a\n")
            self.assertEqual(prop["efforts"][0]["status_basis"], "its Status line does not say done; confirm with the user")

    def test_crossed_marks_give_no_strong_evidence(self):
        for text in ("## Payments ✅ ❌\nnotes\n", "## Payments — ~~done~~\nnotes\n",
                     "## Payments\nStatus: done ✗\nnotes\n"):
            with self.subTest(text=text):
                self.assertOpen(text)


class SuggestNeverDecideTests(MigrateBase):
    """The proposal suggests; an unedited --apply hides nothing."""

    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def unedited(self, plan, execution=None, units=None):
        """Propose and apply the unedited proposal. Every line with open work that reaches the
        history effort must lie in a history.sections range with open_work true."""
        self.put("PLAN.md", plan.encode("utf-8"))
        if execution is not None:
            self.put("EXECUTION.md", execution.encode("utf-8"))
        prop = self.propose()
        if units is not None:
            self.assertEqual(len(prop["efforts"]) - (execution is not None), units, plan)
        self.assertLessEqual({e["status"] for e in prop["efforts"]}, {"active"}, plan)
        lines = plan.splitlines()
        secs = prop["history"]["sections"]
        open_ok = {n for x in secs if x["open_work"] for n in range(x["lines"][0], x["lines"][1] + 1)}
        listed = {n for x in secs for n in range(x["lines"][0], x["lines"][1] + 1)}
        in_hist = {n for a, b in prop["history"]["plan"] for n in range(a, b + 1)}
        for n in in_hist:
            if effort_migrate._open_work([lines[n - 1]]):
                self.assertIn(n, open_ok, (plan, n))
            if lines[n - 1].strip() and not lines[n - 1].startswith("#"):
                self.assertIn(n, listed, (plan, n))
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        body = (paths.effort_dir(self.proj, prop["history"]["slug"]) / "PLAN.md").read_text(encoding="utf-8")
        allowed = {lines[n - 1] for n in open_ok}
        for l in body.splitlines()[3:]:
            if effort_migrate._open_work([l]):
                self.assertIn(l, allowed, (plan, l))
        for x in prop["efforts"]:   # every other line landed in an effort, once
            for a, b in x["plan"]:
                self.assertFalse(set(range(a, b + 1)) & in_hist)
        if execution is not None:
            self.assertEqual(prop["history"]["execution"], [], plan)
            self.assertEqual(sum(len(e["execution"]) for e in prop["efforts"]), 1, plan)
        self.assertEqual(self.cli_migrate().returncode, 1)   # the marker guards a second split
        return prop

    def test_unedited_apply_hides_no_open_work(self):
        cases = [
            ("## Billing\n- [ ] invoices\n## Roadmap\n1. **Search** \u2014 in progress\n2. **Export** \u2014 TODO\n"
             "## Progress bar component\n- [ ] build it", None, 2),
            ("# Payments\n- [ ] deploy\n# Search\n- [ ] ranking TODO", None, 0),
            ("## Strategy for caching\n- [ ] implement LRU", None, 1),
            ("## Phases\n  - **Search** \u2014 in progress", None, 0),
            ("## Phases\n#### Phase 1\n- [ ] TODO", None, 0),
            ("Search\n------\n- [ ] TODO", None, 0),
            ("## Search\n- [ ] ranking", "# EXECUTION \u2014 Fix login \u2014 done\n## Resume\n- [ ] step 3 pending: rerun e2e\n"
             "Next: deploy", 1),
            ("## Search\n- [ ] ranking", "```\n# Setup: done\n```\nnotes\n", 1),
            ("## Rollout \u2705 EU; US and APAC outstanding", None, 1),
            ("## Search\n- [x] index\n- \u2610 ranking", None, 1),
            ("## Migration almost \u2014 done", None, 1),
            ("## Payments\nStatus: done \u26a0\ufe0f", None, 1),
            ("## Payments\nStatus: done\n### Disputes \u2014 not started\n- write spec", None, 1),
        ]
        for plan, execution, units in cases:
            with self.subTest(plan=plan):
                for f in (self.cur / "EXECUTION.md",):
                    if f.exists():
                        f.unlink()
                shutil.rmtree(paths.efforts_dir(self.proj), ignore_errors=True)
                marker = paths.split_marker(self.proj)
                if marker.exists():
                    marker.unlink()
                prop = self.unedited(plan, execution, units)
                if execution and "Fix login" in execution:
                    new = prop["efforts"][-1]
                    self.assertEqual((new["title"], new["suggest"], new["status"]), ("Fix login", "", "active"))
                if execution and "Setup" in execution:
                    self.assertEqual(prop["efforts"][-1]["title"], "Active task from EXECUTION.md")

    def test_sections_are_listed_with_their_nearest_heading(self):
        self.put("PLAN.md", b"intro\n- [ ] first\n\n## Search\n- [ ] y\n\n## Outcome\ndone well\n\n## Backlog\n- [ ] later idea\n")
        prop = self.propose()
        self.assertEqual([e["slug"] for e in prop["efforts"]], ["search"])
        self.assertEqual(prop["history"]["sections"], [
            {"lines": [1, 3], "section": "(before the first heading)", "open_work": True},
            {"lines": [7, 9], "section": "Outcome", "open_work": False},
            {"lines": [10, 11], "section": "Backlog", "open_work": True}])
        note = [n for n in prop["notes"] if "outside every effort" in n][0]
        self.assertEqual(note, "3 section(s) outside every effort go to history, 2 with open work: "
                               "(before the first heading) 1-3 (open work), Backlog 10-11 (open work), Outcome 7-9. "
                               "Give a range to an effort by editing the proposal if it is live work.")
        self.put("PLAN.md", b"## Search\n- [ ] y\n\n## Outcome\nAll shipped.\n")
        sec = self.propose()["history"]["sections"]
        self.assertEqual(sec, [{"lines": [4, 5], "section": "Outcome", "open_work": False}])
        self.put("PLAN.md", b"# Plan\n\n## Search\n- [ ] y\n")   # a title line is content too
        self.assertEqual(self.propose()["history"]["sections"],
                         [{"lines": [1, 2], "section": "Plan", "open_work": False}])

    def test_open_work_forms_and_words_cancel_a_history_suggestion(self):
        forms = ["- \u2610 a", "- \u25a1 a", "- \u2b1c a", '<input type="checkbox"> a', "<INPUT TYPE=checkbox disabled> a",
                 "- next: wire it", "2 left", "outstanding items", "still to review", "TBD", "revisit later",
                 "deferred", "on hold", "follow-up needed", "reopened once", "TODO", "FIXME", "in progress",
                 "pending", "WIP", "blocked", "not started"]
        for f in forms:
            with self.subTest(form=f):
                self.put("PLAN.md", _plan(f"## Payments \u2705\n- [x] a\n{f}\n"))
                e = self.propose()["efforts"][0]
                self.assertEqual((e["status"], e["suggest"]), ("active", ""), f)
                self.assertTrue(e["status_basis"].startswith(("looks finished but has open work", "suggest parked")), f)
        self.put("PLAN.md", _plan('## Payments \u2705\n- [x] a\n<input type="checkbox" checked> b\n'))
        self.assertEqual(self.propose()["efforts"][0]["suggest"], "history")

    def test_suggestions(self):
        self.put("PLAN.md", _plan("## Kettle descaler rollout \u2014 done\n"))
        e = self.propose()["efforts"][0]
        self.assertEqual((e["status"], e["suggest"]), ("active", "history"))
        self.assertIn("done", e["status_basis"])
        self.put("PLAN.md", _plan("## Teapot sync (not started)\n- [ ] a\n"))
        e = self.propose()["efforts"][0]
        self.assertEqual((e["status"], e["suggest"]), ("active", "parked"))
        self.assertIn("not started", e["status_basis"])
        self.put("PLAN.md", _plan("## Rollout \u2705 EU; US outstanding\n"))
        e = self.propose()["efforts"][0]
        self.assertEqual((e["status"], e["suggest"]), ("active", ""))
        self.assertIn("open work", e["status_basis"])

    def test_section_names_must_equal_the_standard_name(self):
        self.put("PLAN.md", _plan("## Purpose-built importer\n- [ ] x\n## Outcome dashboards\n- [ ] y\n"
                                  "## Strategy for caching\n- [ ] z\n## Progress bar component\n- [ ] w\n"
                                  "## Outcome:\nnotes\n## Phases (2)\nnotes\n"))
        prop = self.propose()
        self.assertEqual([e["slug"] for e in prop["efforts"]],
                         ["purpose-built-importer", "outcome-dashboards", "strategy-for-caching",
                          "progress-bar-component"])

    def test_execution_always_goes_to_an_effort(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        for ex, title in (("# EXECUTION \u2014 Reindex \u2014 done\n\nall good\n", "Reindex"),
                          ("# EXECUTION \u2014 <active task>\n\nbody\n", "Active task from EXECUTION.md"),
                          ("no heading\n```\n# Setup: done\n```\n", "Active task from EXECUTION.md")):
            self.put("EXECUTION.md", ex.encode("utf-8"))
            prop = self.propose()
            new = prop["efforts"][-1]
            self.assertEqual((new["title"], new["status"], new["plan"], prop["history"]["execution"]),
                             (title, "active", [], []), ex)
            self.assertEqual(new["execution"], [[1, len(ex.splitlines())]], ex)
        self.put("EXECUTION.md", b"\n  \n")   # blank only: nothing to hide
        prop = self.propose()
        self.assertEqual((len(prop["efforts"]), prop["history"]["execution"]), (1, [[1, 2]]))
        self.assertTrue(any("nothing to hide" in n for n in prop["notes"]))

    def test_deleting_an_effort_is_what_sends_a_unit_to_history(self):
        self.put("PLAN.md", _plan("## Kettle descaler rollout \u2014 done\n- [x] a\n\n## Search\n- [ ] y\n"))
        prop = self.propose()
        self.assertEqual([e["suggest"] for e in prop["efforts"]], ["history", ""])
        gone = prop["efforts"].pop(0)
        prop["history"]["sections"].append({"file": "PLAN.md", "lines": gone["plan"][0], "section": gone["title"],
                                            "open_work": False})
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (paths.effort_dir(self.proj, "history") / "PLAN.md").read_text(encoding="utf-8")
        self.assertIn("## Kettle descaler rollout", text)
        self.assertNotIn("## Search", text)
        self.assertEqual(self.efforts_names(), [".split.json", "history", "search"])

    def test_crlf_and_bom_round_trip_every_line_once(self):
        plan = "\ufeff# P\n\n## Search\n- [ ] y\n\n## Done thing \u2014 done\n- [x] a\n\n## Outcome\nnotes\n"
        ex = "\ufeff# EXECUTION \u2014 Search (2026-11-10)\n\n## Resume\nGo.\n"
        self.put("PLAN.md", plan.replace("\n", "\r\n").encode("utf-8"))
        self.put("EXECUTION.md", ex.replace("\n", "\r\n").encode("utf-8"))
        prop = self.propose()
        self.assertEqual([(e["slug"], e["suggest"]) for e in prop["efforts"]],
                         [("search", ""), ("done-thing", "history")])   # suggested, not moved
        self.assertEqual([x["lines"] for x in prop["history"]["sections"]], [[1, 2], [9, 10]])   # the title line is listed too
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = []
        for e in prop["efforts"] + [prop["history"]]:
            data = (paths.effort_dir(self.proj, e["slug"]) / "PLAN.md").read_bytes()
            self.assertNotIn(b"\xef\xbb\xbf", data)
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
            got += data.decode("utf-8").split("\r\n")[3:-1]
        self.assertEqual(sorted(got), sorted(plan.lstrip("\ufeff").splitlines()))
        data = (paths.effort_dir(self.proj, "search") / "EXECUTION.md").read_bytes()
        self.assertEqual(data.decode("utf-8").split("\r\n")[2:-1], ex.lstrip("\ufeff").splitlines())

    def test_2_9_0_closed_folder_names_are_left_alone(self):
        sid = "2026-11-15-0900-pre-split"
        closed = paths.closed_dir(self.proj)
        (closed / sid).mkdir(parents=True)
        (closed / sid / "PLAN.md").write_bytes(b"# old\n")
        (closed / f"{sid}-2").mkdir()
        meta = {"title": "Finished work before the split", "status": "done", "waiting_on": "", "archive_id": sid,
                "reason": "finished before the split", "created": "2026-11-15T09:00:00+00:00",
                "updated": "2026-11-15T09:00:00+00:00", "slug": "history"}
        (closed / f"{sid}-2" / "effort.json").write_text(json.dumps(meta), encoding="utf-8")
        before = {p.relative_to(closed).as_posix(): p.read_bytes() for p in closed.rglob("*") if p.is_file()}
        prop = self.propose()
        self.assertTrue(prop["efforts"])
        self.assertEqual({e["status"] for e in prop["efforts"]}, {"active"})
        self.assertIn("sections", prop["history"])
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = {p.relative_to(closed).as_posix(): p.read_bytes() for p in closed.rglob("*") if p.is_file()}
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)

    def test_a_2_9_0_shaped_proposal_is_refused(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Old thing \u2014 done\n- [x] a\n"))
        prop = self.propose()
        old = {"version": 1, "source": prop["source"],
               "efforts": [{"slug": e["slug"], "title": e["title"], "status": "parked" if e["slug"] == "search" else "active",
                            "waiting_on": "", "plan": e["plan"], "execution": e["execution"]}
                           for e in prop["efforts"][:1]],
               "history": {"slug": "history", "title": "Finished work before the split",
                           "plan": [[1, 2], [6, 7]], "execution": [], "units": [{"name": "Old thing", "plan": [6, 7], "basis": "x"}]},
               "notes": [], "fact_candidates": []}
        r = self.apply(old)
        self.assertEqual(r.returncode, 1)
        self.assertIn("made by Synapse 2.9.0", r.stderr)
        self.assertEqual(self.efforts_names(), [])


class ReviewFixTests(MigrateBase):
    """Review of 0840acd: nothing from PLAN.md or EXECUTION.md reaches history unlisted."""

    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()

    def secs(self, plan):
        self.put("PLAN.md", plan.encode("utf-8"))
        prop = self.propose()
        return prop, prop["history"]["sections"]

    def test_item1_heading_only_runs_are_listed_per_section(self):
        cases = [
            ("## Search\n- [x] a\n## Backlog\n### Dark mode\n### TODO: SSO rewrite\n", {4, 5}),
            ("# Plan\n### Search \u2014 remaining: ranking\n### Export\n## Search2\n- x\n", {2, 3}),
            ("## Roadmap\n#### Search\n#### Export\n## A\n- x\n", {2, 3}),
            ("# PLAN \u2014 Billing rewrite (phase 3 remaining)\n\n## Phase 1\n- x\n", {1}),
        ]
        for plan, must in cases:
            with self.subTest(plan=plan):
                prop, secs = self.secs(plan)
                lines = plan.splitlines()
                listed = {n for x in secs for n in range(x["lines"][0], x["lines"][1] + 1)}
                for a, b in prop["history"]["plan"]:
                    for n in range(a, b + 1):
                        if lines[n - 1].strip():
                            self.assertIn(n, listed, (plan, n))
                self.assertTrue(must <= listed, (plan, must, listed))
        prop, secs = self.secs("## Search\n- [x] a\n## Backlog\n### Dark mode\n### TODO: SSO rewrite\n")
        by = {x["section"]: x for x in secs}
        self.assertTrue(by["TODO: SSO rewrite"]["open_work"])
        self.assertTrue(by["Dark mode"]["open_work"])   # under Backlog

    def test_item5_each_history_section_is_its_own_entry(self):
        plan = ("## Purpose\nWhy.\n## Constraints\n- keep it small\n## Backlog\n- [ ] export\n"
                "## Progress\n- [ ] ship\n")
        prop, secs = self.secs(plan)
        self.assertEqual(secs, [
            {"lines": [1, 2], "section": "Purpose", "open_work": False},
            {"lines": [3, 4], "section": "Constraints", "open_work": False},
            {"lines": [5, 6], "section": "Backlog", "open_work": True},
            {"lines": [7, 8], "section": "Progress", "open_work": True}])
        self.assertEqual(prop["history"]["plan"], [[1, 8]])

    def test_item2_a_2_9_0_proposal_is_refused(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Old thing \u2014 done\n- [x] a\n"))
        prop = self.propose()
        prop["history"].pop("sections")
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1)
        self.assertIn("made by Synapse 2.9.0", r.stderr)
        self.assertIn("run `synapse effort migrate` again", r.stderr)
        self.assertEqual(self.efforts_names(), [])

    def test_item2_an_edited_2_9_1_proposal_still_applies(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Old thing \u2014 done\n- [x] a\n\n## Export\n- [ ] z\n"))
        prop = self.propose()
        old = [e for e in prop["efforts"] if e["slug"] == "old-thing"][0]
        prop["history"]["sections"].append({"file": "PLAN.md", "lines": old["plan"][0], "section": old["title"],
                                            "open_work": False})
        prop["efforts"] = [e for e in prop["efforts"] if e["slug"] != "old-thing"]
        prop["efforts"][0]["plan"] += prop["efforts"][1]["plan"]   # merge Export into Search
        del prop["efforts"][1]
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_item3_every_section_open_words_and_backlog(self):
        plan = ("## Backlog\n- Add CSV export\n- need to migrate EU users\n"
                "## Decision Log\nOpen question: shard the index?\n")
        prop, secs = self.secs(plan)
        self.assertEqual([(x["section"], x["open_work"]) for x in secs],
                         [("Backlog", True), ("Decision Log", True)])
        prop, secs = self.secs("## Roadmap\n1. Search \u2014 planned\n2. Export \u2014 not finished\n")
        self.assertTrue(secs and all(x["open_work"] for x in secs), secs)
        for word in ("to do", "to-do", "unfinished", "not finished", "incomplete", "need to", "needs", "awaiting",
                     "waiting on", "planned", "upcoming", "open question", "\u23f3", "\U0001F6A7"):
            with self.subTest(word=word):
                self.assertTrue(effort_migrate._open_work([f"x {word} y"]), word)
        prop, secs = self.secs("## Decision Log\nPlain text.\n")
        self.assertEqual([x["open_work"] for x in secs], [False])

    def test_item3b_the_note_names_every_section_and_caps_at_15(self):
        plan = "## Decision Log\n" + "".join(f"### Topic {i}\nline {i}\n" for i in range(20)) + "## Backlog\n- [ ] z\n"
        prop, secs = self.secs(plan)
        self.assertEqual(len(secs), 22)
        note = [n for n in prop["notes"] if "outside every effort" in n][0]
        self.assertIn("Backlog 42-43 (open work)", note)
        self.assertIn("and 7 more", note)
        self.assertEqual(note.count("Topic"), 13)   # 15 named in all: Backlog first, then Decision Log
        prop, secs = self.secs("## Decision Log\nPlain.\n## Backlog\n- [ ] z\n")
        note = [n for n in prop["notes"] if "outside every effort" in n][0]
        self.assertIn("Decision Log 1-2", note)
        self.assertIn("Backlog 3-4 (open work)", note)
        self.assertNotIn("more", note)

    def test_item4_utf16_files_are_refused(self):
        for name in ("PLAN.md", "EXECUTION.md"):
            with self.subTest(name=name):
                self.put("PLAN.md", b"## Search\n- [ ] y\n")
                self.put("EXECUTION.md", b"# EXECUTION\n")
                self.put(name, "## Search\nNext: tune\n".encode("utf-16"))
                r = self.cli_migrate()
                self.assertEqual(r.returncode, 1)
                self.assertIn(f"{name} is not UTF-8", r.stderr)
                self.assertIn("PowerShell 5", r.stderr)
        self.put("PLAN.md", b"## Search\n- [ ] y\n")
        self.put("EXECUTION.md", b"# EXECUTION\n")
        prop = self.propose()
        self.put("PLAN.md", "## Search\nNext: tune\n".encode("utf-16-be"))
        prop["source"]["PLAN.md"]["sha256"] = hashlib.sha256(self.cur.joinpath("PLAN.md").read_bytes()).hexdigest()
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not UTF-8", r.stderr)

    def test_item6_an_unreadable_file_is_refused_not_dropped(self):
        self.put("EXECUTION.md", b"# EXECUTION \u2014 Search\n")
        self.put("PLAN.md", b"## Search\n- [ ] y\n")
        real = Path.read_bytes

        def fake(path):
            if path.name == "EXECUTION.md":
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        with mock.patch.object(Path, "read_bytes", fake):
            with self.assertRaises(effort_migrate.EffortError) as cm:
                effort_migrate.propose(self.proj)
        self.assertIn("EXECUTION.md", str(cm.exception))
        self.assertIn("Permission denied", str(cm.exception))
        self.assertEqual(effort_migrate.propose(self.proj)["source"].keys(), {"PLAN.md", "EXECUTION.md", "NOTES.md"})

    def test_item6_a_note_says_notes_md_is_copied_whole(self):
        self.put("PLAN.md", b"## Search\n- [ ] y\n")
        self.assertTrue(any("current/NOTES.md is copied whole into the history effort" in n
                            for n in self.propose()["notes"]))
        (self.cur / "NOTES.md").unlink()
        self.assertFalse(any("NOTES.md" in n for n in self.propose()["notes"]))


class WindowsReportFixTests(MigrateBase):
    """No line reaches history unreported on the edited path; wrong keys and types are refused;
    an inline ```...``` is not a fence; NOTES.md is hashed."""

    BODY = "## Search\n- [ ] y\n\n## Old thing \u2014 done\n- [x] a\n\n## Export\n- [ ] z\n"

    def setUp(self):
        super().setUp()
        self.put("PLAN.md", _plan(self.BODY))
        self.put("EXECUTION.md", "# EXECUTION \u2014 Search (2026-10-20)\n\n## Next\n- step\n".encode())

    def refused(self, prop, *needles):
        r = self.apply(prop)
        self.assertEqual(r.returncode, 1, r.stdout)
        for n in needles:
            self.assertIn(n, r.stderr)
        self.assertEqual(self.efforts_names(), [])
        return r

    def old(self, prop):
        return next(e for e in prop["efforts"] if e["slug"] == "old-thing")

    def test_unedited_proposal_applies(self):
        self.assertEqual(self.apply(self.propose()).returncode, 0)

    def test_deleted_effort_without_a_sections_entry_is_refused_with_guidance(self):
        prop = self.propose()
        a, b = self.old(prop)["plan"][0]
        prop["efforts"].remove(self.old(prop))
        self.refused(prop, f'PLAN.md lines {a}-{b - 1} ("Old thing', '"file": "PLAN.md"', f'"lines": [{a}, {b - 1}]',
                     "history.sections", "give the lines to an effort")

    def test_deleted_effort_with_its_sections_entry_applies(self):
        prop = self.propose()
        old = self.old(prop)
        prop["efforts"].remove(old)
        prop["history"]["sections"].append({"file": "PLAN.md", "lines": old["plan"][0], "section": old["title"],
                                            "open_work": False})
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (paths.effort_dir(self.proj, "history") / "PLAN.md").read_text(encoding="utf-8")
        self.assertIn("## Old thing", text)

    def test_execution_lines_given_up_need_a_sections_entry_with_file(self):
        prop = self.propose()
        search = next(e for e in prop["efforts"] if e["slug"] == "search")
        n = len(self.cur.joinpath("EXECUTION.md").read_bytes().splitlines())
        search["execution"] = []
        self.refused(prop, "EXECUTION.md lines", '"file": "EXECUTION.md"')
        prop["history"]["sections"].append({"file": "EXECUTION.md", "lines": [1, n], "section": "x", "open_work": True})
        self.assertEqual(self.apply(prop).returncode, 0)

    def test_section_entries_are_validated(self):
        for bad in ({"lines": [1, 99], "section": "x"}, {"lines": [3, 2], "section": "x"}, {"lines": "1-2"},
                    {"lines": [True, 2]}, {"file": "NOTES.md", "lines": [1, 2]}, {"lines": [1, 2], "extra": 1}, "text"):
            prop = self.propose()
            prop["history"]["sections"].append(bad)
            self.refused(prop, "history.sections")

    def test_wrong_key_or_type_for_ranges_is_refused(self):
        for key, val in (("plan", "Plan"), ("plan", {}), ("plan", ""), ("plan", 0), ("plan", None),
                         ("execution", "x"), ("execution", {}), ("plan", [[1, 2], "x"])):
            prop = self.propose()
            prop["efforts"][0][key] = val
            self.refused(prop, "'search'", key)
        prop = self.propose()
        prop["efforts"][0]["Plan"] = prop["efforts"][0].pop("plan")   # a wrong key is not "no ranges"
        self.refused(prop, "'search'", "Plan")
        prop = self.propose()
        prop["history"]["Execution"] = []
        self.refused(prop, "history", "Execution")

    def test_an_absent_range_key_means_no_ranges(self):
        prop = self.propose()
        gone = prop["efforts"][0].pop("execution")
        self.assertTrue(gone)
        prop["history"]["sections"].append({"file": "EXECUTION.md", "lines": gone[0], "section": "x", "open_work": True})
        self.assertEqual(self.apply(prop).returncode, 0)

    def test_an_inline_triple_backtick_is_not_a_fence(self):
        self.put("PLAN.md", _plan("## Decision log\n```npm test``` gates every merge.\n## Search\n"
                                   "Ship the ranker for EU.\n## Export\nCSV files for finance.\n"))
        self.assertEqual([e["slug"] for e in self.propose()["efforts"][:2]], ["search", "export"])

    def test_real_fences_still_hide_headings(self):
        lines = ["```", "## Fake", "```", "## Real", "~~~~", "## Also fake", "~~~", "still code", "~~~~", "## After",
                 "> ```sh", "> ## Quoted fake", "> ```", "- ```", "  ## Listed fake", "  ```", "```js extra", "## Js", "```"]
        mask = effort_migrate._code_mask(lines)
        heads = [l for l, c in zip(lines, mask) if l.startswith("## ") and not c]
        self.assertEqual(heads, ["## Real", "## After"])

    def test_notes_md_changes_are_refused(self):
        prop = self.propose()
        self.assertIsNone(self.propose()["source"].get("x"))
        self.put("NOTES.md", b"# NOTES\n\n- another\n")
        self.refused(prop, "NOTES.md changed")
        self.cur.joinpath("NOTES.md").unlink()
        self.refused(prop, "NOTES.md changed")

    def test_a_proposal_without_the_notes_key_is_not_checked(self):
        prop = self.propose()
        del prop["source"]["NOTES.md"]
        self.put("NOTES.md", b"changed\n")
        self.assertEqual(self.apply(prop).returncode, 0)

    def test_a_section_entry_covering_a_line_an_effort_keeps_is_refused(self):
        prop = self.propose()
        n = len(self.cur.joinpath("PLAN.md").read_bytes().splitlines())
        prop["history"]["sections"].append({"file": "PLAN.md", "lines": [1, n], "section": "all", "open_work": True})
        r = self.refused(prop, "history.sections", f'"lines": [1, {n}]', "narrow", "remove")
        self.assertIn("PLAN.md lines", r.stderr)

    def test_one_section_entry_may_cover_several_adjacent_history_sections(self):
        prop = self.propose()
        old = self.old(prop)
        a, b = old["plan"][0]
        prop["efforts"].remove(old)
        prop["history"]["sections"] = [s for s in prop["history"]["sections"] if not (a <= s["lines"][0] <= b)]
        prop["history"]["sections"].append({"file": "PLAN.md", "lines": [a, b], "section": "x", "open_work": False})
        self.assertEqual(self.apply(prop).returncode, 0)

    def test_a_version_that_is_not_the_integer_is_refused(self):
        for bad in (True, 1.0):
            prop = self.propose()
            prop["version"] = bad
            self.refused(prop, "version")

    def test_unicode_space_lines_are_not_blank_for_history_listing(self):
        for line in ("\xa0", "\u3000", "\u2028", "\x1c", "\x0b"):
            ents = effort_migrate._history_sections([line, " \t"], [[1, 2]])
            self.assertEqual([e["lines"] for e in ents], [[1, 2]], repr(line))
        self.assertEqual(effort_migrate._history_sections([" ", "\t", ""], [[1, 3]]), [])

    def test_apply_refuses_unlisted_unicode_space_lines_in_history(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\xa0\n\u3000\n## Export\n- [ ] z\n"))
        prop = self.propose()
        search = next(e for e in prop["efforts"] if e["slug"] == "search")
        a, b = search["plan"][0]
        search["plan"] = [[a, a + 1]]
        self.refused(prop, f"PLAN.md lines {a + 2}-{a + 3}", "history.sections")

    def test_a_unicode_space_execution_file_is_live(self):
        self.put("EXECUTION.md", "\xa0\n".encode())
        prop = self.propose()
        self.assertEqual(prop["history"]["execution"], [])
        self.assertTrue(any(e["execution"] for e in prop["efforts"]))


if __name__ == "__main__":
    unittest.main()
