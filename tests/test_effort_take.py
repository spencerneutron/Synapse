import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolated SYNAPSE_HOME, lib on sys.path)
import effort
import effort_take
import paths
from helpers import ROOT
from test_effort import CLI, EffortBase


class TakeBase(EffortBase):
    def setUp(self):
        super().setUp()
        self.wt = self.worktree("work tree")   # a name with a space
        self.start("alpha", "Alpha work")
        self.src = paths.effort_dir(self.proj, "alpha")
        (self.src / "EXECUTION.md").write_bytes(b"# E\n\n## Resume\nnext\n")
        (self.src / "sub dir").mkdir()
        (self.src / "sub dir" / "a note.md").write_bytes(b"one\r\ntwo\r\n")
        (self.src / "NOTES.md").write_bytes(b"notes\n")

    def worktree(self, name, parent=None):
        wt = (parent or self.proj.parent) / name
        admin = self.proj / ".git" / "worktrees" / f"{name}-{len(list(self.proj.glob('.git/worktrees/*')))}"
        admin.mkdir(parents=True)
        wt.mkdir(parents=True)
        (admin / "gitdir").write_text(str(wt / ".git") + "\n", encoding="utf-8")
        (wt / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
        return wt

    def take(self, *extra, cwd=None, sid=None):
        return self.cli("take", "alpha", *extra, cwd=cwd or self.wt, sid=sid)

    def taken(self):
        r = self.take()
        self.assertEqual(r.returncode, 0, r.stderr)
        return paths.effort_dir(self.wt, "alpha")

    def stamp(self, cwd=None):
        env = dict(os.environ, SYNAPSE_HOME=str(self.home))
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        return subprocess.run([sys.executable, str(CLI), "checkpoint", "--stamp", "--effort", "alpha"],
                              cwd=cwd or self.wt, capture_output=True, env=env, encoding="utf-8")

    def tree(self, folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes()
                for p in sorted(folder.rglob("*")) if p.is_file()}

    def symlink(self, target, link):
        try:
            os.symlink(target, link, target_is_directory=Path(target).is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("cannot make a symlink here")


class TakeTests(TakeBase):
    def test_copies_bytes_and_marks_source(self):
        r = self.take(sid="s1")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[:3], ["Synapse effort resumed: alpha",
                                     "folder: .claude-work/efforts/alpha", "bound: this session"])
        copy = paths.effort_dir(self.wt, "alpha")
        for name in ("PLAN.md", "EXECUTION.md", "NOTES.md", "sub dir/a note.md"):
            self.assertEqual((copy / name).read_bytes(), (self.src / name).read_bytes(), name)
        self.assertEqual(effort.read(self.wt, "alpha")["taken_from"]["name"], "proj")
        self.assertEqual(self.meta("alpha")["in_use_by"]["name"], "work tree")
        self.assertEqual(paths.bound_effort(self.wt, "s1"), "alpha")
        self.assertEqual([p.name for p in paths.closed_dir(self.wt).iterdir()], [])

    def test_index_both_sides(self):
        self.assertIn("take an effort into this one with `synapse effort take <slug>`",
                      effort.index_text(self.proj) if effort.write(
                          self.wt, "other", {"title": "O", "status": "active"}) is None else "")
        self.taken()
        here = effort.index_text(self.wt)
        self.assertIn("; taken from proj)", here)
        self.assertNotIn("- proj: alpha", here)
        there = effort.index_text(self.proj)
        self.assertIn("; in use in work tree)", there)
        self.assertNotIn("- work tree: alpha", there)

    def test_auto_bind_and_resume_in_source(self):
        self.taken()
        self.assertIsNone(effort.auto_bind(self.proj, "s9"))
        r = self.cli("resume", "alpha")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: this effort is in use in work tree", r.stdout)

    def refused(self, r, text):
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(text, r.stderr)

    def test_errors(self):
        self.refused(self.cli("take", "nope", cwd=self.wt), "no other checkout")
        self.refused(self.take("--from", "zzz"), "does not name one checkout")
        self.taken()
        self.refused(self.take(), "already exists in this checkout")
        second = self.worktree("second")
        self.refused(self.take(cwd=second), "in use in work tree")
        self.assertFalse((second / ".claude-work").exists())

    def test_closed_here_is_an_error(self):
        effort.write(self.wt, "alpha", {"status": "done"})
        self.refused(self.take(), "already exists")

    def test_ambiguous_names(self):
        other = self.worktree("proj", self.proj.parent / "else")
        effort.write(other, "alpha", {"title": "A", "status": "active"})
        r = self.take()
        self.refused(r, "more than one checkout")
        self.assertIn('"proj@else"', r.stderr)
        r = self.take("--from", "proj@else")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_vanished_holder_is_allowed(self):
        self.taken()
        shutil.rmtree(self.wt)
        second = self.worktree("second")
        r = self.take(cwd=second)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no longer holds a copy; you have the last synced state", r.stdout)

    def hook(self, cwd):
        env = dict(os.environ, SYNAPSE_HOME=str(self.home))
        event = {"session_id": "s7", "hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd)}
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertTrue(any("nudge --hook" in h["command"] for h in hooks["SessionStart"][0]["hooks"]))
        r = subprocess.run(["bash", (ROOT / "lib" / "py.sh").as_posix(), "--optional", CLI.as_posix(),
                            "nudge", "--hook"], input=json.dumps(event), cwd=cwd, env=env,
                           capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""

    @unittest.skipIf(os.name == "nt", "bare bash on Windows may be WSL")
    def test_fresh_checkout_gets_the_hint_at_session_start(self):
        text = self.hook(self.wt)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Other checkouts of this repository (their own folders; take an effort "
                                   "into this one with `synapse effort take <slug>`):")
        self.assertEqual(lines[1:], ["- proj: alpha [active] Alpha work (just now)"])
        self.assertEqual(self.cli("list", cwd=self.wt).stdout.rstrip("\n"), text)
        self.assertEqual(sorted(p.name for p in self.wt.iterdir()), [".git"])
        plain = self.proj.parent / "plain"
        plain.mkdir()
        self.assertEqual(self.hook(plain), "")
        self.cli("park", "alpha")
        self.assertEqual(self.hook(self.wt), "")
        shutil.rmtree(self.proj / ".claude-work")
        (self.proj / ".claude-work" / "current").mkdir(parents=True)
        (self.proj / ".claude-work" / "current" / "PLAN.md").write_text("p")
        self.assertEqual(self.hook(self.wt), "")
        self.assertIn("No effort folders", self.cli("list", cwd=self.wt).stdout)

    def test_holder_without_the_copy_leaves_the_source_free(self):
        second = self.worktree("second")
        for lose in ("delete", "close", "replace"):
            with self.subTest(lose):
                copy = self.taken()
                self.assertEqual(self.take(cwd=second).returncode, 1)
                meta = effort.read(self.wt, "alpha")
                if lose == "close":
                    effort.write(self.wt, "alpha", {**meta, "status": "done"})
                elif lose == "replace":
                    effort.write(self.wt, "alpha", {"title": "another", "status": "active"})
                else:
                    shutil.rmtree(copy)
                self.assertNotIn("in use in", effort.index_text(self.proj))
                # the replacement is an effort of its own, so there are two to choose from
                r = self.take(*(["--from", "proj"] if lose == "replace" else []), cwd=second)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("which no longer holds a copy; you have the last synced state", r.stdout)
                self.assertEqual(self.cli("return", "alpha", cwd=second).returncode, 0)
                shutil.rmtree(self.wt / ".claude-work")

    def test_linked_claude_work_is_refused(self):
        self.symlink(self.proj / ".claude-work", self.wt / ".claude-work")
        before = self.tree(self.proj / ".claude-work")
        self.refused(self.take(), "remove the link first")
        self.assertEqual(self.tree(self.proj / ".claude-work"), before)

    def test_link_inside_is_skipped(self):
        outside = self.proj.parent / "secret"
        outside.write_text("s")
        self.symlink(outside, self.src / "link.md")
        r = self.take()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("links in the source were not copied: link.md", r.stdout)
        self.assertFalse(os.path.lexists(paths.effort_dir(self.wt, "alpha") / "link.md"))


class SyncTests(TakeBase):
    def test_every_row(self):
        for n in ("same", "mine", "theirs", "both-same", "gone-here", "gone-there"):
            (self.src / n).write_bytes(b"base")
        copy = self.taken()
        (copy / "mine").write_bytes(b"new\r\n")
        (self.src / "theirs").write_bytes(b"src")
        (copy / "both-same").write_bytes(b"x")
        (self.src / "both-same").write_bytes(b"x")
        (copy / "gone-here").unlink()
        (self.src / "gone-there").unlink()
        (copy / "created").write_bytes(b"c")
        (self.src / "added").write_bytes(b"a")
        out = effort_take.sync(self.wt, "alpha")
        self.assertEqual(out["state"], "ok")
        self.assertEqual(sorted(out["written"]), ["created", "mine"])
        self.assertEqual((self.src / "mine").read_bytes(), b"new\r\n")
        self.assertEqual((self.src / "theirs").read_bytes(), b"src")
        self.assertEqual((copy / "theirs").read_bytes(), b"base")
        self.assertEqual((self.src / "gone-here").read_bytes(), b"base")
        self.assertFalse((self.src / "gone-there").exists())
        self.assertEqual((out["changed"], out["added"], out["removed"], out["kept"]),
                         (["theirs"], ["added"], ["gone-there"], ["gone-here"]))
        again = effort_take.sync(self.wt, "alpha")
        self.assertEqual((again["state"], again["written"]), ("ok", []))

    def test_conflicts_write_nothing(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"mine")
        (self.src / "NOTES.md").write_bytes(b"theirs")
        (copy / "PLAN.md").write_bytes(b"my plan")
        (copy / "fresh").write_bytes(b"1")
        (self.src / "fresh").write_bytes(b"2")
        (self.src / "sub dir" / "a note.md").unlink()
        (copy / "sub dir" / "a note.md").write_bytes(b"changed")
        before = self.tree(self.src)
        r = self.stamp()
        self.assertEqual(r.returncode, 1, r.stdout)
        for name in ("NOTES.md", "fresh", "sub dir/a note.md"):
            self.assertIn(name, r.stderr)
        self.assertEqual(self.tree(self.src), before)
        for root in (self.wt, self.proj):
            lines = [l for l in effort.index_text(root).splitlines() if "SYNC CONFLICT" in l]
            self.assertEqual(len(lines), 1, root)
        # resolve: match the source, sync, then the line goes
        (copy / "NOTES.md").write_bytes(b"theirs")
        (copy / "fresh").write_bytes(b"2")
        (copy / "sub dir" / "a note.md").unlink()
        r = self.stamp()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.src / "PLAN.md").read_bytes(), b"my plan")
        self.assertNotIn("SYNC CONFLICT", effort.index_text(self.proj))

    def test_meta_fields(self):
        self.taken()
        self.assertEqual(self.cli("wait", "alpha", "--on", "me", cwd=self.wt).returncode, 0)
        self.assertEqual(self.stamp().returncode, 0)
        m = self.meta("alpha")
        self.assertEqual((m["status"], m["waiting_on"]), ("waiting", "me"))
        self.assertIn("in_use_by", m)
        self.assertNotIn("taken_from", m)
        self.cli("wait", "alpha", "--on", "theirs")
        self.cli("wait", "alpha", "--on", "mine again", cwd=self.wt)
        before = self.tree(self.src)
        r = self.stamp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("effort.json (waiting_on)", r.stderr)
        self.assertEqual(self.tree(self.src), before)

    def test_source_link_is_not_written_through(self):
        copy = self.taken()
        outside = self.proj.parent / "outside"
        outside.write_bytes(b"notes\n")
        (self.src / "NOTES.md").unlink()
        self.symlink(outside, self.src / "NOTES.md")
        (copy / "NOTES.md").write_bytes(b"mine")
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "conflict")
        self.assertEqual(outside.read_bytes(), b"notes\n")

    def test_interrupted_sync_is_finished_by_the_next(self):
        copy = self.taken()
        for after in (0, 1, 2, 3):   # killed before any write, between files, before the last base update
            names = [f"f{after}-{i}" for i in range(3)]
            for n in names:
                (copy / n).write_bytes(b"one " + n.encode())
            (copy / "NOTES.md").write_bytes(b"first %d" % after)
            real, count = effort._write_bytes, []

            def dying(path, data, mode=None):
                if self.src in path.parents:
                    if len(count) == after:
                        raise KeyboardInterrupt
                    count.append(path)
                elif path.name == ".base.json" and b'"pending"' not in data:
                    raise KeyboardInterrupt
                real(path, data, mode)

            with mock.patch.object(effort, "_write_bytes", dying), self.assertRaises(KeyboardInterrupt):
                effort_take.sync(self.wt, "alpha")
            (copy / "NOTES.md").write_bytes(b"second %d" % after)   # edited again before the next sync
            out = effort_take.sync(self.wt, "alpha")
            self.assertEqual((out["state"], out["conflicts"]), ("ok", []), after)
            self.assertEqual((self.src / "NOTES.md").read_bytes(), b"second %d" % after)
            for n in names:
                self.assertEqual((self.src / n).read_bytes(), b"one " + n.encode())

    def end(self, sid, **settings):
        env = dict(os.environ, SYNAPSE_HOME=str(self.home))
        env.pop("SYNAPSE_DETACHED", None)
        event = {"session_id": sid, "cwd": str(self.wt), "reason": "exit", **settings}
        return subprocess.run([sys.executable, str(CLI), "archive", "--auto", "--hook"],
                              input=json.dumps(event), capture_output=True, env=env, encoding="utf-8")

    def test_session_end_syncs_with_archive_off_and_marks_conflicts(self):
        (self.home / "config.toml").write_text("[archive]\non_exit = false\n", encoding="utf-8")
        self.assertEqual(self.take(sid="s1").returncode, 0)
        copy = paths.effort_dir(self.wt, "alpha")
        (copy / "NOTES.md").write_bytes(b"from the hook")
        r = self.end("s1")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"from the hook")
        (copy / "NOTES.md").write_bytes(b"mine")
        (self.src / "NOTES.md").write_bytes(b"theirs")
        self.assertEqual(self.end("s1").returncode, 0)
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"theirs")
        self.assertIn("SYNC CONFLICT on alpha", effort.index_text(self.proj))


class ReviewTests(TakeBase):
    """One test or more per finding of the review of 69304a7."""

    def test_printed_conflict_steps_work_for_execution(self):
        copy = self.taken()
        with (copy / "EXECUTION.md").open("ab") as f:
            f.write(b"mine\n")
        (copy / "NOTES.md").write_bytes(b"my notes\n")
        self.assertEqual(self.stamp(cwd=self.proj).returncode, 0)   # the source stamps after the take
        r = self.stamp()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Checkpoint stamped", r.stdout)
        self.assertIn("EXECUTION.md", r.stderr)
        self.assertIn("`synapse checkpoint --stamp --effort alpha` again", r.stderr)
        mine = (copy / "EXECUTION.md").read_bytes()
        (copy / "EXECUTION.md").write_bytes((self.src / "EXECUTION.md").read_bytes())
        r = self.stamp()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.src / "EXECUTION.md").read_bytes(), (copy / "EXECUTION.md").read_bytes())
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"my notes\n")
        (copy / "EXECUTION.md").write_bytes(mine)
        self.assertEqual(self.stamp().returncode, 0)
        self.assertIn(b"mine", (self.src / "EXECUTION.md").read_bytes())

    def test_deleted_on_both_sides_is_forgotten(self):
        copy = self.taken()
        (self.src / "NOTES.md").unlink()
        (copy / "NOTES.md").unlink()
        out = effort_take.sync(self.wt, "alpha")
        self.assertEqual((out["state"], out["kept"]), ("ok", []))
        (copy / "NOTES.md").write_bytes(b"again")
        out = effort_take.sync(self.wt, "alpha")
        self.assertEqual((out["state"], out["written"]), ("ok", ["NOTES.md"]))

    def move_away(self, path, name):
        outside = self.proj.parent / name
        os.rename(path, outside)
        self.symlink(outside, path)
        return outside

    def test_linked_source_claude_work_is_refused(self):
        outside = self.move_away(self.proj / ".claude-work", "elsewhere")
        r = self.take()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("is a link or leads out", r.stderr)
        self.assertFalse((outside / "efforts" / "alpha" / "effort.json").read_text().count("in_use_by"))

    def test_source_folder_linked_after_the_take_is_not_written(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"mine")
        outside = self.move_away(self.src, "moved-effort")
        before = self.tree(outside), self.tree(copy)
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "linked")
        for args in (("return", "alpha"), ("done", "alpha")):
            r = self.cli(*args, cwd=self.wt)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("a link or leads out", r.stderr)
        self.assertEqual((self.tree(outside), self.tree(copy)), before)

    def test_unreadable_copy_file_never_writes_through_a_source_link(self):
        copy = self.taken()
        outside = self.move_away(self.src / "sub dir", "linked-sub")
        note = copy / "sub dir" / "a note.md"
        note.write_bytes(b"unreadable")
        real = effort_take._state

        def state(folder, rel):
            return "?" if folder == copy and rel == "sub dir/a note.md" else real(folder, rel)

        with mock.patch.object(effort_take, "_state", state):
            out = effort_take.sync(self.wt, "alpha")
        self.assertEqual((out["state"], out["unreadable"]), ("ok", ["sub dir/a note.md"]))
        self.assertNotIn(b'"?"', paths.effort_base(copy).read_bytes())
        note.write_bytes(b"readable again")
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "conflict")
        self.assertEqual((outside / "a note.md").read_bytes(), b"one\r\ntwo\r\n")

    def test_moved_source_checkout_is_found_by_the_take(self):
        copy = self.taken()
        moved = self.proj.parent / "renamed"
        os.rename(self.proj, moved)
        admin = next((moved / ".git" / "worktrees").iterdir())
        (self.wt / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")   # git worktree repair
        (copy / "NOTES.md").write_bytes(b"after the move")
        r = self.stamp()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("synced to renamed", r.stdout)
        src = paths.effort_dir(moved, "alpha")
        self.assertEqual((src / "NOTES.md").read_bytes(), b"after the move")
        self.assertEqual(Path(effort.read(self.wt, "alpha")["taken_from"]["path"]), moved)

    def test_moved_worktree_still_holds_the_source(self):
        self.taken()
        moved = self.proj.parent / "moved tree"
        os.rename(self.wt, moved)
        admin = next((self.proj / ".git" / "worktrees").iterdir())
        (admin / "gitdir").write_text(str(moved / ".git") + "\n", encoding="utf-8")
        self.assertIn("in use in moved tree", effort.index_text(self.proj))
        (paths.effort_dir(moved, "alpha") / "NOTES.md").write_bytes(b"moved")
        self.assertEqual(self.stamp(cwd=moved).returncode, 0)
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"moved")
        self.assertEqual(Path(self.meta("alpha")["in_use_by"]["path"]), moved)

    def test_source_change_during_take_aborts_it(self):
        real = effort_take._copy

        def copy_then_park(source, dest):
            result = real(source, dest)
            effort.write(self.proj, "alpha", {**self.meta("alpha"), "status": "parked"})
            return result

        with mock.patch.object(effort_take, "_copy", copy_then_park), \
                self.assertRaisesRegex(effort.EffortError, "changed in proj while"):
            effort_take.take(self.wt, "alpha", None)
        self.assertEqual(self.meta("alpha")["status"], "parked")
        self.assertNotIn("in_use_by", self.meta("alpha"))
        self.assertFalse(paths.effort_dir(self.wt, "alpha").exists())

    def test_take_killed_around_the_rename_is_never_stuck(self):
        real = os.rename
        for after in (False, True):
            def dying(a, b, after=after):
                if Path(a).name.startswith(".take-"):
                    if after:
                        real(a, b)
                    raise KeyboardInterrupt
                real(a, b)

            with self.subTest(after=after):
                with mock.patch.object(os, "rename", dying), mock.patch.object(shutil, "rmtree"), \
                        self.assertRaises(KeyboardInterrupt):
                    effort_take.take(self.wt, "alpha", None)
                if not paths.effort_dir(self.wt, "alpha").exists():
                    self.assertIsNone(effort_take.holder(self.proj, "alpha", self.meta("alpha")))
                    self.taken()
                self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "ok")
                self.assertEqual(self.cli("return", "alpha", cwd=self.wt).returncode, 0)

    def test_conflict_line_goes_with_the_worktree(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"mine")
        (self.src / "NOTES.md").write_bytes(b"theirs")
        effort_take.sync(self.wt, "alpha")
        self.assertIn("SYNC CONFLICT", effort.index_text(self.proj))
        shutil.rmtree(self.wt)
        self.assertNotIn("SYNC CONFLICT", effort.index_text(self.proj))

    def test_slow_session_end_sync_is_named_until_it_finishes(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"mine")
        out = effort_take.sync(self.wt, "alpha", budget_s=-1)
        self.assertEqual(out["state"], "slow")
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"notes\n")
        for root in (self.wt, self.proj):
            self.assertIn("SYNC NOT FINISHED on alpha from work tree to proj; in work tree run "
                          "`synapse checkpoint --stamp --effort alpha`.", effort.index_text(root))
        self.assertEqual(self.stamp().returncode, 0)
        self.assertNotIn("SYNC NOT", effort.index_text(self.proj))

    def test_time_limit_stops_the_hashing(self):
        self.taken()
        with mock.patch.object(effort_take, "_state") as state:
            self.assertEqual(effort_take.sync(self.wt, "alpha", budget_s=-1)["state"], "slow")
        state.assert_not_called()

    def test_archive_runs_before_the_sync(self):
        self.assertEqual(self.take(sid="s1").returncode, 0)
        import archive
        seen = []
        with mock.patch.object(effort_take, "sync_quiet", lambda *a: seen.append(
                len(list(self.archive_dir().glob("EXECUTION_*.md"))))):
            old = os.getcwd()
            try:
                archive.auto_archive({"session_id": "s1", "cwd": str(self.wt), "reason": "exit"})
            finally:
                os.chdir(old)
        self.assertEqual(seen, [1])

    @unittest.skipIf(os.name == "nt", "no POSIX modes")
    def test_file_modes_are_kept(self):
        copy = self.taken()
        os.chmod(self.src / "NOTES.md", 0o600)
        (copy / "NOTES.md").write_bytes(b"mine")
        (copy / "run.sh").write_bytes(b"#!/bin/sh\n")
        os.chmod(copy / "run.sh", 0o755)
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "ok")
        self.assertEqual((self.src / "NOTES.md").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.src / "run.sh").stat().st_mode & 0o777, 0o755)

    def test_scratch_folder_does_not_hide_the_hint(self):
        (self.wt / ".claude-work" / ".tmp").mkdir(parents=True)
        self.assertIn("- proj: alpha", effort.fresh_index_text(self.wt))
        (self.wt / ".claude-work" / "current").mkdir()
        self.assertEqual(effort.fresh_index_text(self.wt), "")


    def test_take_id_wins_over_the_recorded_path(self):
        src = self.worktree("source tree")
        os.rename(self.proj / ".claude-work", src / ".claude-work")
        copy = self.taken()
        moved = self.proj.parent / "source moved"
        os.rename(src, moved)
        admins = self.proj / ".git" / "worktrees"
        admin = next(a for a in admins.iterdir() if a.name.startswith("source tree"))
        (admin / "gitdir").write_text(str(moved / ".git") + "\n", encoding="utf-8")
        self.worktree("source tree")   # a new worktree at the old path
        (copy / "NOTES.md").write_bytes(b"after")
        r = self.cli("return", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((paths.effort_dir(moved, "alpha") / "NOTES.md").read_bytes(), b"after")

    def test_moved_holder_with_a_new_worktree_at_its_old_path(self):
        self.taken()
        moved = self.proj.parent / "holder moved"
        os.rename(self.wt, moved)
        admin = next((self.proj / ".git" / "worktrees").iterdir())
        (admin / "gitdir").write_text(str(moved / ".git") + "\n", encoding="utf-8")
        self.worktree("work tree")
        mark = effort_take.holder(self.proj, "alpha", self.meta("alpha"))
        self.assertEqual(mark["name"], "holder moved")
        twin = self.worktree("twin")
        shutil.copytree(moved / ".claude-work", twin / ".claude-work")
        meta = self.meta("alpha")
        for at in (moved, twin):   # two with the id: the one at the recorded path
            recorded = {**meta, "in_use_by": {**meta["in_use_by"], "path": str(at)}}
            self.assertEqual(Path(effort_take.holder(self.proj, "alpha", recorded)["path"]), at)

    def test_an_unreadable_file_stops_return_and_done(self):
        copy = self.taken()
        (copy / "only.md").write_bytes(b"only version")
        real = effort_take._state

        def state(folder, rel):
            return "?" if folder == copy and rel == "only.md" else real(folder, rel)

        with mock.patch.object(effort_take, "_state", state):
            for call in (lambda: effort_take.release(self.wt, "alpha"),
                         lambda: effort_take.close_copy(self.wt, "alpha", "done", "")):
                with self.assertRaisesRegex(effort.EffortError, "could not read only.md"):
                    call()
            self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "ok")
        self.assertTrue((copy / "only.md").is_file())
        self.assertEqual(self.meta("alpha")["status"], "active")
        self.assertIn("in_use_by", self.meta("alpha"))

    def test_linked_source_is_not_offered_and_the_refusal_says_what_to_do(self):
        self.move_away(self.proj / ".claude-work", "elsewhere")
        text = effort.fresh_index_text(self.wt)
        self.assertNotIn("synapse effort take", text)
        self.assertIn("its folder is a link, so work there", text)
        self.assertIn("Replace the link in proj with the real folder, or work in that checkout",
                      self.take().stderr)


class ReturnAndCloseTests(TakeBase):
    def test_take_return_take(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"edited")
        r = self.cli("return", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"edited")
        self.assertNotIn("in_use_by", self.meta("alpha"))
        self.assertFalse(copy.exists())
        kept = list(paths.closed_dir(self.wt).iterdir())
        self.assertEqual((kept[0] / "NOTES.md").read_bytes(), b"edited")
        self.assertIn("- proj: alpha", effort.index_text(self.wt))
        self.assertEqual(effort.open_efforts(self.wt), [])
        self.taken()

    def test_return_uses_the_bound_effort(self):
        self.assertEqual(self.take(sid="s1").returncode, 0)
        r = self.cli("return", cwd=self.wt, sid="s1")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_return_on_conflict_changes_nothing(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"mine")
        (self.src / "NOTES.md").write_bytes(b"theirs")
        before = self.tree(self.src), self.tree(copy)
        r = self.cli("return", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 1)
        self.assertIn("To resolve", r.stderr)
        self.assertEqual((self.tree(self.src), self.tree(copy)), before)
        r = self.cli("done", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 1)
        self.assertEqual((self.tree(self.src), self.tree(copy)), before)

    def test_done_closes_both_with_one_archive(self):
        copy = self.taken()
        (copy / "NOTES.md").write_bytes(b"edited")
        r = self.cli("cancel", "alpha", "--reason", "dropped", cwd=self.wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("closed in proj too", r.stdout)
        a, b = self.meta("alpha"), effort.read(self.wt, "alpha")
        self.assertEqual((a["status"], a["reason"], a["archive_id"]), ("cancelled", "dropped", b["archive_id"]))
        self.assertNotIn("in_use_by", a)
        self.assertIn(b"Cancelled: dropped", (self.src / "PLAN.md").read_bytes())
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"edited")
        self.assertEqual(len(list(self.archive_dir().glob("PLAN_*.md"))), 1)

    def test_done_refuses_when_the_source_has_its_own_changes(self):
        copy = self.taken()
        (copy / "PLAN.md").write_bytes(b"mine")
        (self.src / "NOTES.md").write_bytes(b"theirs")
        (self.src / "added.md").write_bytes(b"a")
        (self.src / "sub dir" / "a note.md").unlink()
        before = self.tree(self.src), self.tree(copy)
        for args in (("done", "alpha"), ("cancel", "alpha", "--reason", "r")):
            r = self.cli(*args, cwd=self.wt)
            self.assertEqual(r.returncode, 1, r.stdout)
            for text in ("NOTES.md", "added.md", "sub dir/a note.md", "synapse effort return alpha",
                         "close the effort in proj"):
                self.assertIn(text, r.stderr)
            self.assertEqual((self.tree(self.src), self.tree(copy)), before)
        self.assertEqual(list(self.archive_dir().glob("PLAN_*.md")), [])

    def test_done_in_the_source_while_in_use_is_refused(self):
        self.taken()
        before = self.tree(self.src)
        for args in (("done", "alpha"), ("cancel", "alpha", "--reason", "r")):
            r = self.cli(*args)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("is in use in work tree", r.stderr)
            self.assertIn("`synapse effort return alpha` there, or close it there", r.stderr)
        self.assertEqual(self.tree(self.src), before)

    def test_source_gone(self):
        self.taken()
        effort.write(self.proj, "alpha", {**self.meta("alpha"), "status": "done"})
        self.assertIn("which no longer has it", effort.index_text(self.wt))
        r = self.cli("return", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 1)
        self.assertIn("nowhere to return it to", r.stderr)
        r = self.cli("done", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_replaced_holder_cannot_write(self):
        copy = self.taken()
        meta = self.meta("alpha")
        effort.write(self.proj, "alpha", {**meta, "in_use_by": {**meta["in_use_by"], "id": "other"}})
        (copy / "NOTES.md").write_bytes(b"stale")
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "released")
        self.assertEqual((self.src / "NOTES.md").read_bytes(), b"notes\n")

    def test_hand_copy_is_ordinary(self):
        dest = paths.effort_dir(self.wt, "alpha")
        dest.mkdir(parents=True)
        (dest / "effort.json").write_bytes((self.src / "effort.json").read_bytes())
        r = self.cli("return", "alpha", cwd=self.wt)
        self.assertEqual(r.returncode, 1)
        self.assertIn("was not taken", r.stderr)
        self.assertEqual(effort_take.sync(self.wt, "alpha")["state"], "ordinary")


if __name__ == "__main__":
    unittest.main()
