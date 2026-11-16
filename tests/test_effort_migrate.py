import hashlib
import json
import os
import re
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

    def test_open_and_finished_units(self):
        prop = self.propose()
        self.assertEqual([e["slug"] for e in prop["efforts"]],
                         ["phase-a-ledger-schema", "phase-aa-tax-tables", "phase-ad-billing-export", "phase-ae-ci-cache",
                          "phase-h-webhooks", "phase-i-retry-queue", "billing-platform-rework"])
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertTrue(by["phase-a-ledger-schema"]["status_basis"].startswith("looks finished"))
        self.assertEqual(by["phase-ad-billing-export"]["title"], "Billing export")
        self.assertEqual(by["phase-ad-billing-export"]["status"], "active")
        start = self.plan_line("- **Phase AD")
        self.assertEqual(by["phase-ad-billing-export"]["plan"], [[start, self.plan_line("- **Phase AE") - 1]])
        hist = {n for a, b in prop["history"]["plan"] for n in range(a, b + 1)}
        # finished: B (done mark), F (boxes), G (check mark); Phase A is only listed done in Progress,
        # which is a hint, so it stays an effort
        for prefix in ("- **Phase B", "## Phase F", "## Phase G", "## Purpose",
                       "## Constraints", "## Decision Log", "### Rejected", "## Backlog", "## Progress",
                       "## Outcome", "# PLAN"):
            self.assertIn(self.plan_line(prefix), hist, prefix)
        for prefix in ("- **Phase A —", "- **Phase AA", "## Phase H", "## Phase I"):
            self.assertNotIn(self.plan_line(prefix), hist, prefix)
        self.assertEqual(prop["history"]["slug"], "history")
        # EXECUTION.md is the active task: its own effort (empty plan), not history
        self.assertEqual(prop["history"]["execution"], [])
        self.assertEqual(by["billing-platform-rework"]["plan"], [])
        self.assertEqual(by["billing-platform-rework"]["execution"], [[1, len(EXEC.splitlines())]])
        self.assertTrue(any("Resume" in n for n in prop["notes"]))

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
        self.assertEqual(len(effort.open_efforts(self.proj)), 7)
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
        self.assertNotEqual(again["snapshot_id"], out["snapshot_id"])
        self.assertTrue(again["snapshot_id"].startswith(out["snapshot_id"]))   # -v2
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


class StatusTests(MigrateBase):
    def setUp(self):
        super().setUp()
        (self.cur / "EXECUTION.md").unlink()
        self.put("PLAN.md", STATUS_PLAN.encode())

    def test_status_words_set_history_parked_and_active(self):
        prop = self.propose()
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertEqual({k: v["status"] for k, v in by.items()}, {
            "phase-c-valve-mapper": "parked", "phase-d-drip-plan": "parked",
            "phase-o-wind-vane": "parked",
            "phase-f-rain-gauge": "active", "phase-g-hose-reel": "active", "phase-i-seed-tray": "active",
            "phase-j-greenhouse-fan": "active", "phase-k-compost-bin": "active",
            "phase-l-definition-of-done": "active", "phase-p-ladder": "active"})
        finished = [u["name"] for u in prop["history"]["units"]]
        for want in ("Phase A — Soil sensor", "Phase B — Pump timer", "Phase E — Leaf scanner",
                     "Phase H — Fence lights", "Phase M — Shed door", "Phase N — Birdbath, done"):
            self.assertIn(want, finished)
        self.assertEqual(len(finished), 6, finished)

    def test_basis_and_history_units_shape(self):
        prop = self.propose()
        for e in prop["efforts"]:
            self.assertTrue(e["status_basis"], e["slug"])
        by = {e["slug"]: e for e in prop["efforts"]}
        self.assertIn("not started", by["phase-d-drip-plan"]["status_basis"])
        self.assertIn("no status found", by["phase-j-greenhouse-fan"]["status_basis"])
        n = prop["history"]["units"][0]
        self.assertEqual(set(n), {"name", "plan", "basis"})
        self.assertEqual(len(n["plan"]), 2)
        self.assertTrue(n["basis"])
        status_unit = [u for u in prop["history"]["units"] if u["name"].startswith("Phase E")][0]
        self.assertIn("Status", status_unit["basis"])

    def test_negated_done_words_are_not_done(self):
        for text in ("- **Phase X — Net** — not complete", "- **Phase X — Net** — not done",
                     "- **Phase X — Net** (not yet shipped)", "- **Phase X — Net** — incomplete",
                     "- **Phase X — Net — not complete**", "- **Phase X — Net — NOT DONE**"):
            self.put("PLAN.md", f"# P\n\n## Strategy\n{text}\n".encode())
            prop = self.propose()
            self.assertEqual(len(prop["efforts"]), 1, text)
            self.assertEqual(prop["efforts"][0]["status"], "active", text)
            self.assertEqual(prop["history"]["units"], [], text)

    def test_ambiguous_text_stays_active(self):
        for text in ("- **Phase X — Net** blocked until the vendor ships",
                     "- **Phase X — Net** done criteria: tests pass",
                     "- **Phase X — Net** Definition of done below",
                     "## Phase X — Net: done criteria", "## Phase X — Definition of done"):
            body = "## Strategy\n" + text + "\n" if text.startswith("-") else text + "\n"
            self.put("PLAN.md", f"# P\n\n{body}- [ ] todo\n".encode())
            prop = self.propose()
            self.assertEqual([e["status"] for e in prop["efforts"]], ["active"], text)
            self.assertEqual(prop["history"]["units"], [], text)

    def test_2_9_proposal_without_new_keys_still_applies(self):
        prop = self.propose()
        for e in prop["efforts"]:
            e.pop("status_basis")
        prop["history"].pop("units")
        r = self.apply(prop)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(effort.read(self.proj, "phase-c-valve-mapper")["status"], "parked")

    def test_parked_effort_applies_as_parked(self):
        self.apply(self.propose())
        self.assertEqual([e["slug"] for e in effort.parked_efforts(self.proj)],
                         ["phase-c-valve-mapper", "phase-d-drip-plan", "phase-o-wind-vane"])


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

    def test_placeholder_title_goes_to_history_with_a_note(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        for ex in (b"# EXECUTION \xe2\x80\x94 <active task> (<YYYY-MM-DD>)\n\nbody\n",
                   b"# EXECUTION \xe2\x80\x94 <anything at all>\n\nbody\n"):
            self.put("EXECUTION.md", ex)
            prop = self.propose()
            self.assertEqual([e["slug"] for e in prop["efforts"]], ["phase-a-importer", "phase-b-exporter"], ex)
            self.assertEqual(prop["history"]["execution"], [[1, 3]], ex)
            self.assertTrue(any("placeholder" in n and "assign" in n for n in prop["notes"]), prop["notes"])

    def test_blank_execution_stays_in_history(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", b"\n\n")
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 2)
        self.assertEqual(prop["history"]["execution"], [[1, 2]])

    def test_done_title_sends_execution_to_history(self):
        self.put("PLAN.md", EXEC_PLAN.encode())
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Exporter \xe2\x80\x94 done\n\nbody\n")
        prop = self.propose()
        self.assertEqual(len(prop["efforts"]), 2)
        self.assertTrue(all(e["execution"] == [] for e in prop["efforts"]))
        self.assertEqual(prop["history"]["execution"], [[1, 3]])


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
        return prop, [e["status"] for e in prop["efforts"]], [u["name"] for u in prop["history"]["units"]]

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
            self.assertEqual((status, hist), (["active"], []), v)
            self.assertTrue(prop["efforts"][0]["status_basis"].startswith("looks finished"), v)
        for v in ("done criteria", "Unfinished", "Incomplete", "in progress"):
            _, status, hist = self.result(f"## Payments\nStatus: {v}\n- [ ] a\n")
            self.assertEqual((status, hist), (["active"], []), v)
        _, status, hist = self.result("## Payments\nStatus: Not started yet\n- [ ] a\n")
        self.assertEqual((status, hist), (["parked"], []))

    def test_heading_forms_after_a_separator(self):
        for h in ("## Payments \u2014 merged in #123", "## Payments: done, see PR 12"):   # hints only
            prop, status, hist = self.result(f"{h}\n\nbody\n")
            self.assertEqual((status, hist), (["active"], []), h)
            self.assertTrue(prop["efforts"][0]["status_basis"].startswith("looks finished"), h)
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
                         [("payments", "parked"), ("search", "active")])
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
        return prop, [e["status"] for e in prop["efforts"]], [u["name"] for u in prop["history"]["units"]]

    def test_done_word_heading_with_notes_and_open_boxes_stays_open(self):
        plan = ("## Done \u2014 remaining polish\n- [ ] fix x\n## Shipped \u2014 follow-ups\n- [ ] y\n"
                "## Kanban \u2014 Done, Doing, Todo\n- [ ] z\n## Launch checklist (done, todo, blocked)\n- [ ] q\n")
        prop, status, hist = self.result(plan)
        self.assertEqual((status, hist), (["active"] * 4, []))
        self.assertEqual(prop["history"]["units"], [])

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
        self.assertEqual(self.propose()["history"]["execution"], [[1, 3]])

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
        self.assertEqual(prop["history"]["units"], [])

    def test_a_finished_unit_matching_the_title_is_moved_out_of_history(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n\n## Phase 2 \u2014 Payments\n- [x] a\n- [x] b\n\n## Outcome\nz\n"))
        self.put("EXECUTION.md", b"# EXECUTION \xe2\x80\x94 Payments (2026-11-10)\n\nbody\n")
        prop = self.propose()
        by = {e["slug"]: e for e in prop["efforts"]}
        e = by["phase-2-payments"]
        self.assertEqual((e["status"], e["status_basis"], e["execution"], e["plan"]),
                         ("active", "the active task in EXECUTION.md", [[1, 3]], [[6, 9]]))
        self.assertEqual(prop["history"]["units"], [])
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
        return prop, [e["status"] for e in prop["efforts"]], [u["name"] for u in prop["history"]["units"]]

    def test_progress_does_not_close_a_phase_with_open_boxes(self):
        prop, status, hist = self.result("## Phase 2 \u2014 Seed trays\n- [ ] water them\n- [ ] label them\n"
                                         "## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual(prop["history"]["units"], [])
        self.assertEqual(hist, [])
        self.assertIn("active", status)

    def test_lower_case_word_with_number_is_not_a_reference(self):
        for text in ("## Trellis \u2014 done, phase-1\n\nbody\n", "## Trellis: shipped round-2\n\nbody\n",
                     "## Trellis \u2014 merged, step-2\n\nbody\n", "## Trellis\nStatus: done, part-1\n",
                     "## Trellis \u2014 done 10\n\nbody\n", "## Trellis \u2014 shipped in 2\n\nbody\n"):
            with self.subTest(text=text):
                prop, _, hist = self.result(text)
                self.assertEqual(prop["history"]["units"], [])

    def test_ticket_keys_versions_and_branches_are_hints_only(self):
        for text in ("## Trellis \u2014 done via GARD-12\n\nbody\n", "## Trellis \u2014 shipped in v1.4\n\nbody\n",
                     "## Trellis \u2014 released in 2.9.0\n\nbody\n", "## Trellis \u2014 merged to main\n\nbody\n",
                     "## Trellis\nStatus: shipped to production\n", "## Trellis\nStatus: done, see PR 4\n"):
            with self.subTest(text=text):
                prop, status, hist = self.result(text)
                self.assertEqual((status, hist), (["active"], []))
                self.assertTrue(prop["efforts"][0]["status_basis"].startswith("looks finished"))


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
        self.assertEqual([u["name"] for u in prop["history"]["units"]], [], why or text)
        self.assertTrue(prop["efforts"], why or text)
        return prop

    def assertDone(self, text, why=None):
        prop = self.propose_text(text)
        self.assertEqual(len(prop["history"]["units"]), 1, why or text)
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

    def test_done_words_with_a_note_or_tail_are_not_done(self):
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
                self.assertOpen(f"{h}\nnotes\n")
        for v in ("complete in v2.1", "DONE, STEP-2"):
            with self.subTest(status=v):
                self.assertOpen(f"## Trellis\nStatus: {v}\nnotes\n")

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
        self.assertOpen("## Cleanup after Phase 1\nnotes\n\n## Progress\n- [x] Phase 1\n")
        self.assertOpen("## Phase out legacy API\nnotes\n\n## Progress\n- [x] Announced: phase out starts in March\n")
        self.assertOpen("## Phase 2 — Payments\n- [ ] x\n\n## Phase 2 — Payments\nnotes\n\n"
                        "## Progress\n- [x] Phase 2 kickoff\n")

    def test_an_execution_title_with_a_tail_stays_with_an_effort(self):
        self.put("PLAN.md", _plan("## Search\n- [ ] y\n"))
        self.put("EXECUTION.md", "# EXECUTION — Trellis hotfix: merged to main (2026-11-10)\n\nbody\n".encode("utf-8"))
        prop = self.propose()
        self.assertEqual(prop["history"]["execution"], [])
        self.assertEqual([e["execution"] for e in prop["efforts"]], [[], [[1, 3]]])
        self.put("EXECUTION.md", "# EXECUTION — Trellis hotfix — done (2026-11-10)\n\nbody\n".encode("utf-8"))
        self.assertEqual(self.propose()["history"]["execution"], [[1, 3]])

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

    def test_weak_signals_only_change_the_basis(self):
        for v in ("done, see PR 4", "merged in #12", "shipped in v1.4"):
            for text in (f"## Payments — {v}\nnotes\n", f"## Payments\nStatus: {v}\nnotes\n"):
                with self.subTest(text=text):
                    prop = self.assertOpen(text)
                    self.assertEqual(prop["efforts"][0]["status"], "active")
                    self.assertTrue(prop["efforts"][0]["status_basis"].startswith("looks finished"), text)
        prop = self.assertOpen("## Phase 2 — Payments\nnotes\n\n## Progress\n- [x] Phase 2 kickoff\n")
        self.assertEqual(prop["efforts"][0]["status"], "active")
        self.assertTrue(prop["efforts"][0]["status_basis"].startswith("looks finished"))

    def test_a_status_line_that_is_not_done_cancels_the_marks(self):
        for head in ("## Payments ✅", "## Payments — done", "## Payments (done)"):
            prop = self.assertOpen(f"{head}\nStatus: in review\n- [x] a\n")
            self.assertEqual(prop["efforts"][0]["status_basis"], "its Status line does not say done; confirm with the user")

    def test_crossed_marks_give_no_strong_evidence(self):
        for text in ("## Payments ✅ ❌\nnotes\n", "## Payments — ~~done~~\nnotes\n",
                     "## Payments\nStatus: done ✗\nnotes\n"):
            with self.subTest(text=text):
                self.assertOpen(text)


if __name__ == "__main__":
    unittest.main()
