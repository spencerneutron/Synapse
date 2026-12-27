import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates SYNAPSE_HOME, sets sys.path)
import autocompact
import doctor

GITHUB = {"source": "github", "repo": "spencerneutron/Synapse"}
VARS = (*doctor.UPDATE_BLOCKERS, "FORCE_AUTOUPDATE_PLUGINS", "CLAUDE_CODE_ENTRYPOINT")
NONESSENTIAL = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
DESKTOP = {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}


def market(auto=None, source=GITHUB):
    entry = {"source": source}
    if auto is not None:
        entry["autoUpdate"] = auto
    return entry


def settings(auto=None, env=None):
    data = {"extraKnownMarketplaces": {"synapse": market(auto)}} if auto is not None else {}
    if env is not None:
        data["env"] = env
    return data


class DoctorAutoUpdateTests(unittest.TestCase):
    def run_check(self, known=None, user=None, project=None, local=None, managed=None, env=None):
        """Each file argument is a dict (written as JSON), a str (written as is) or None (absent)."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            home, work = t / "claude", t / "project"
            files = {home / "plugins" / "known_marketplaces.json": known,
                     home / "settings.json": user,
                     work / ".claude" / "settings.json": project,
                     work / ".claude" / "settings.local.json": local,
                     t / "managed.json": managed}
            for path, data in files.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                if data is not None:
                    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
            rep = doctor.Report()
            with mock.patch.dict(os.environ), mock.patch.dict(
                    autocompact.MANAGED_SETTINGS, {k: t / "managed.json" for k in ("darwin", "linux", "win32")}):
                for var in VARS:
                    os.environ.pop(var, None)
                os.environ.update(env or {}, CLAUDE_CONFIG_DIR=str(home))
                doctor.check_auto_update(rep, work)
            self.assertEqual([i for i in rep.items if i["check"] != "auto-update"], [])
            return rep.items

    def one(self, **kw):
        found = self.run_check(**kw)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_unset_is_off_info(self):
        row = self.one(known={"synapse": market()})
        self.assertEqual(row["level"], "info")
        self.assertIn("default", row["detail"])
        self.assertIn("/plugin > Marketplaces > synapse", row["fix"])
        self.assertIn("claude plugin update synapse@synapse", row["fix"])

    def test_on_in_known_marketplaces(self):
        row = self.one(known={"synapse": market(True)})
        self.assertEqual(row["level"], "ok")
        self.assertIn("known_marketplaces.json", row["detail"])

    def test_settings_beat_known_marketplaces(self):
        self.assertEqual(self.one(known={"synapse": market(False)}, user=settings(True))["level"], "ok")
        row = self.one(known={"synapse": market(True)}, user=settings(False))
        self.assertEqual(row["level"], "info")
        self.assertIn("settings.json", row["detail"])

    def test_settings_entry_alone_is_enough(self):
        self.assertEqual(self.one(user=settings(True))["level"], "ok")

    def test_layer_precedence(self):
        order = ("user", "project", "local", "managed")   # lowest first
        for low, high in zip(order, order[1:]):
            for value, level in ((True, "ok"), (False, "info")):
                row = self.one(**{low: settings(not value), high: settings(value)})
                self.assertEqual(row["level"], level, (low, high, value))

    def test_only_a_boolean_counts(self):
        row = self.one(known={"synapse": market(True)}, user=settings("false"))
        self.assertEqual(row["level"], "ok")
        self.assertEqual(self.one(known={"synapse": market(1)})["level"], "info")

    def test_each_variable_blocks_from_environment_and_settings(self):
        for var in doctor.UPDATE_BLOCKERS:
            for kw, source in (({"env": {var: "1"}}, "the environment"),
                               ({"user": settings(env={var: "1"})}, "settings.json")):
                row = self.one(known={"synapse": market(True)}, **kw)
                self.assertEqual(row["level"], "info", (var, source))
                self.assertIn(var, row["detail"])
                self.assertIn(source, row["detail"])

    def test_force_overrides_a_block(self):
        row = self.one(known={"synapse": market(True)}, env={"DISABLE_AUTOUPDATER": "1"},
                       user=settings(env={"FORCE_AUTOUPDATE_PLUGINS": "1"}))
        self.assertEqual(row["level"], "ok")

    def test_unknown_marketplace_is_silent(self):
        self.assertEqual(self.run_check(), [])
        self.assertEqual(self.run_check(known={"other": market(True)}, env={"DISABLE_UPDATES": "1"}), [])

    def test_directory_source_is_silent(self):
        local = {"source": "directory", "path": "somewhere"}
        self.assertEqual(self.run_check(known={"synapse": market(source=local)}), [])
        self.assertEqual(self.run_check(user={"extraKnownMarketplaces": {"synapse": market(source=local)}}), [])

    def test_malformed_files_are_silent(self):
        for bad in ("{not json", "[1]", '"text"', {"synapse": 3}, {"extraKnownMarketplaces": []}):
            self.assertEqual(self.run_check(known=bad, user=bad), [], bad)
        row = self.one(known={"synapse": market(True)}, user={"extraKnownMarketplaces": {"synapse": None},
                                                             "env": "x"}, project="{not json")
        self.assertEqual(row["level"], "ok")

    def blocked(self, **kw):
        row = self.one(known={"synapse": market(True)}, **kw)
        return "blocked" in row["detail"]

    def test_zero_blocks_only_for_nonessential(self):
        self.assertFalse(self.blocked(env={"DISABLE_UPDATES": "0"}))
        self.assertFalse(self.blocked(env={"DISABLE_AUTOUPDATER": "0"}))
        self.assertTrue(self.blocked(env={NONESSENTIAL: "0"}))
        self.assertFalse(self.blocked(env={NONESSENTIAL: ""}))

    def test_higher_layer_zero_wins(self):
        self.assertFalse(self.blocked(user=settings(env={"DISABLE_UPDATES": "1"}),
                                      project=settings(env={"DISABLE_UPDATES": "0"})))
        self.assertFalse(self.blocked(user=settings(env={"DISABLE_UPDATES": "0"}),
                                      env={"DISABLE_UPDATES": "1"}))
        self.assertTrue(self.blocked(env={"DISABLE_UPDATES": "1"},
                                     user=settings(env={"FORCE_AUTOUPDATE_PLUGINS": "1"}),
                                     local=settings(env={"FORCE_AUTOUPDATE_PLUGINS": "0"})))

    def test_settings_source_is_named_over_the_process(self):
        row = self.one(known={"synapse": market(True)}, env={"DISABLE_UPDATES": "1"},
                       user=settings(env={"DISABLE_UPDATES": "1"}))
        self.assertIn("settings.json", row["detail"])
        self.assertNotIn("the environment", row["detail"])

    def test_desktop_sets_its_own_disable_autoupdater(self):
        var = {"DISABLE_AUTOUPDATER": "1"}
        self.assertFalse(self.blocked(env={**DESKTOP, **var}))
        self.assertTrue(self.blocked(env=var))
        self.assertTrue(self.blocked(env={**DESKTOP, **var}, user=settings(env=var)))
        self.assertTrue(self.blocked(env={**DESKTOP, "DISABLE_UPDATES": "1"}))

    def test_blocked_and_not_on_names_both(self):
        row = self.one(known={"synapse": market()}, env={"DISABLE_UPDATES": "1"})
        self.assertEqual(row["level"], "info")
        self.assertIn("off (Claude Code's default), and blocked by DISABLE_UPDATES", row["detail"])
        fix = row["fix"]
        self.assertLess(fix.index("DISABLE_UPDATES"), fix.index("/plugin > Marketplaces"))
        self.assertIn("claude plugin update synapse@synapse", fix)

    def test_blocked_and_on(self):
        row = self.one(known={"synapse": market(True)}, env={"DISABLE_UPDATES": "1"})
        self.assertEqual(row["level"], "info")
        self.assertIn("on (set in", row["detail"])
        self.assertIn("but blocked by DISABLE_UPDATES", row["detail"])
        self.assertNotIn("Marketplaces", row["fix"])
        self.assertIn("claude plugin update synapse@synapse", row["fix"])

    def test_managed_entry_without_a_value(self):
        managed = {"extraKnownMarketplaces": {"synapse": market()}}
        row = self.one(managed=managed)
        self.assertEqual(row["level"], "info")
        self.assertIn("2.1.331", row["detail"])
        self.assertNotIn("off (", row["detail"])
        self.assertEqual(self.one(managed=managed, known={"synapse": market(True)})["level"], "ok")

    def test_source_comes_from_known_marketplaces(self):
        local = {"source": "directory", "path": "somewhere"}
        entry = lambda source: {"extraKnownMarketplaces": {"synapse": market(source=source)}}
        self.assertEqual(self.run_check(known={"synapse": market(source=local)}, user=entry(GITHUB)), [])
        self.assertEqual(len(self.run_check(known={"synapse": market()}, user=entry(local))), 1)

    def test_non_dict_source(self):
        self.assertEqual(self.one(known={"synapse": market(True, source="directory")})["level"], "ok")

    def test_run_includes_the_row(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "plugins").mkdir()
            (t / "plugins" / "known_marketplaces.json").write_text(
                json.dumps({"synapse": market(True)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(t)}), \
                    mock.patch.object(doctor, "check_runtime"), mock.patch.object(doctor, "check_launch"):
                rep = doctor.run(t)
        self.assertIn("auto-update", [i["check"] for i in rep.items])


if __name__ == "__main__":
    unittest.main()
