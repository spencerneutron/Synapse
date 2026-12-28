"""The role agents' contracts: frontmatter, models, tool limits, size, and that
the core rules name every role."""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT

AGENTS = ROOT / "agents"
MODELS = {"sonnet", "opus", "haiku", "fable", "inherit"}
WRITE_TOOLS = {"Edit", "Write", "NotebookEdit"}

# role -> (model, tools allowlist, disallowed tools)
EXPECTED = {
    "implementer": ("sonnet", {"Read", "Edit", "Write", "NotebookEdit", "Bash", "PowerShell", "Grep", "Glob",
                               "Agent", "Monitor", "TaskStop"}, set()),
    "verifier": ("sonnet", {"Read", "Grep", "Glob", "Bash"}, set()),
    "researcher": ("sonnet", {"Read", "Grep", "Glob", "Bash", "WebFetch", "WebSearch", "ToolSearch"}, set()),
    "reviewer": ("inherit", {"Read", "Grep", "Glob", "Bash", "Agent"}, set()),
    "scout": ("haiku", {"Read", "Grep", "Glob", "Bash"}, set()),
    "extractor": ("sonnet", {"Read", "Write", "Grep", "Glob", "Bash"}, set()),
    "keeper": ("sonnet", {"Read", "Edit", "Write", "Bash", "PowerShell", "Grep", "Glob"}, set()),
    "deputy": ("opus", {"Read", "Edit", "Write", "Bash", "PowerShell", "Grep", "Glob", "Agent", "SendMessage"},
               set()),
}

# The extractor carries the extraction rules (sub-agents never see skills), so
# its body gets its own, larger cap. The keeper and the deputy carry the reporting
# contract and the state file's rules.
BODY_CAP = 3000
BODY_CAP_OVERRIDE = {"extractor": 8500, "keeper": 6500, "deputy": 8900}
# These wait on builds, tests and workers for longer than the 5 minutes their cache lasts by default.
HOUR_CACHE = {"implementer", "deputy", "verifier", "keeper"}
# Only the extract-session skill dispatches it; core.md's role table omits it.
NOT_IN_CORE = {"extractor"}


def frontmatter(path):
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    head, body = text[4:].split("\n---\n", 1)
    fields = {}
    for line in head.splitlines():
        key, _, value = line.partition(":")
        if line.startswith(" "):     # a key of the block above, such as experimental.cacheTtl
            fields[parent] = {**(fields[parent] or {}), key.strip(): value.strip()}
        else:
            parent = key.strip()
            fields[parent] = value.strip()
    return fields, body


def tool_set(value):
    return {t.strip() for t in value.split(",") if t.strip()} if value else None


class AgentTests(unittest.TestCase):
    def test_exactly_these_roles_ship(self):
        self.assertEqual({p.stem for p in AGENTS.glob("*.md")}, set(EXPECTED))

    def test_each_role_has_its_contract(self):
        for role, (model, tools, disallowed) in EXPECTED.items():
            fields, body = frontmatter(AGENTS / f"{role}.md")
            with self.subTest(role=role):
                self.assertEqual(fields.get("name"), role)
                self.assertGreater(len(fields.get("description", "")), 40)
                self.assertIn(fields.get("model"), MODELS)
                self.assertEqual(fields.get("model"), model)
                self.assertEqual(tool_set(fields.get("tools")), tools)
                self.assertEqual(tool_set(fields.get("disallowedTools")) or set(), disallowed)
                self.assertIn("## Report", body)
                self.assertIn("session rules are not in your context", " ".join(body.split()))
                self.assertLess(len(body), BODY_CAP_OVERRIDE.get(role, BODY_CAP))

    def test_only_writing_roles_can_edit(self):
        for role in EXPECTED:
            fields, body = frontmatter(AGENTS / f"{role}.md")
            if role in {"implementer", "keeper", "deputy"}:
                continue
            with self.subTest(role=role):
                # The extractor writes its spec files with Write (shell writes are denied headless).
                allowed = WRITE_TOOLS - {"Write"} if role == "extractor" else WRITE_TOOLS
                self.assertFalse((tool_set(fields.get("tools")) or set()) & allowed)
                text = " ".join(body.split())
                self.assertRegex(text, r"(?i)(never modify|do not edit), create, or delete")
                if role != "extractor":
                    self.assertIn("where they exist; otherwise use read-only shell search through Bash", text)

    def test_read_only_roles_can_search_without_grep_tools(self):
        # Some Claude Code builds ship no Grep/Glob tools; search then goes through Bash.
        for role, (_, tools, _) in EXPECTED.items():
            self.assertIn("Bash", tools, role)

    def test_every_role_has_an_allowlist_without_session_tools(self):
        # No list means every tool, deferred name and skill of the session (a median 47k tokens
        # for an implementer). Skill and ToolSearch bring the listings back; MCP and browser tool
        # names differ per machine. The researcher needs ToolSearch to load the web tools.
        for role in EXPECTED:
            fields, _ = frontmatter(AGENTS / f"{role}.md")
            tools = tool_set(fields.get("tools"))
            with self.subTest(role=role):
                self.assertTrue(tools, "no tools allowlist")
                self.assertFalse(tools & ({"*", "Skill"} | (set() if role == "researcher" else {"ToolSearch"})))
                self.assertEqual([t for t in tools if t.startswith("mcp__")], [])

    def test_editing_roles_have_a_shell_on_every_platform(self):
        # A Windows session can have PowerShell beside Git Bash or as its only shell, and a
        # Bash entry does not bring it in. Where the tool is missing the name is dropped.
        for role in ("implementer", "keeper", "deputy"):
            fields, _ = frontmatter(AGENTS / f"{role}.md")
            with self.subTest(role=role):
                self.assertLessEqual({"Bash", "PowerShell"}, tool_set(fields["tools"]))

    def test_implementer_can_edit_every_file_type(self):
        # Edit refuses .ipynb files, and the keeper edits only its own record.
        fields, _ = frontmatter(AGENTS / "implementer.md")
        self.assertLessEqual(WRITE_TOOLS, tool_set(fields["tools"]))

    def test_browser_and_mcp_checks_have_an_owner(self):
        # Key terms only, so the wording stays free to change.
        def bullets(text):
            return [" ".join(b.split()) for b in text.split("\n- ")]
        _, body = frontmatter(AGENTS / "implementer.md")
        self.assertTrue([b for b in bullets(body) if "browser" in b and "MCP" in b and "Unverified" in b])
        for path in ("instructions/core.md", "skills/plan-session/SKILL.md"):
            text = (ROOT / path).read_text(encoding="utf-8").replace("\n   - ", "\n- ")
            with self.subTest(path=path):
                self.assertTrue([b for b in bullets(text)
                                 if "browser" in b and "MCP" in b and "general-purpose" in b])

    def test_plugin_ignored_fields_are_not_relied_on(self):
        for path in AGENTS.glob("*.md"):
            fields, _ = frontmatter(path)
            self.assertFalse({"permissionMode", "hooks", "mcpServers"} & set(fields), path.name)

    def test_exactly_the_waiting_roles_ask_for_the_hour_cache(self):
        # `claude plugin validate --strict` passes a typo in the key or the value, so this must not.
        for role in EXPECTED:
            fields, _ = frontmatter(AGENTS / f"{role}.md")
            head = (AGENTS / f"{role}.md").read_text(encoding="utf-8")[3:].split("\n---\n", 1)[0]
            with self.subTest(role=role):
                self.assertNotIn("cacheTtl", fields)
                if role in HOUR_CACHE:
                    self.assertEqual(fields.get("experimental"), {"cacheTtl": "1h"})
                    self.assertIn("\nexperimental:\n  cacheTtl: 1h", head)
                else:
                    self.assertNotIn("experimental", fields)

    def test_core_rules_name_every_role_with_its_model(self):
        core = (ROOT / "instructions" / "core.md").read_text(encoding="utf-8")
        shown = {"sonnet": "Sonnet", "haiku": "Haiku", "opus": "Opus", "inherit": "Inherits yours"}
        for role, (model, _, _) in EXPECTED.items():
            if role in NOT_IN_CORE:
                continue
            row = next((line for line in core.splitlines() if f"`synapse:{role}`" in line and line.startswith("|")), None)
            with self.subTest(role=role):
                self.assertIsNotNone(row, "no table row in core.md")
                self.assertIn(shown[model], row)

    def test_only_deputy_reviewer_and_implementer_can_dispatch(self):
        for role in EXPECTED:
            fields, _ = frontmatter(AGENTS / f"{role}.md")
            tools = tool_set(fields.get("tools"))
            disallowed = tool_set(fields.get("disallowedTools")) or set()
            with self.subTest(role=role):
                if role in {"deputy", "reviewer", "implementer"}:
                    self.assertFalse({"Agent", "Task"} & disallowed)
                    self.assertIn("Agent", tools or set())
                else:
                    self.assertIsNotNone(tools, "a leaf role needs a tools allowlist")
                    self.assertFalse({"Agent", "Task"} & tools)

    def test_helper_limit_word_matches_the_code_default(self):
        import paths
        with tempfile.TemporaryDirectory() as home:
            old = os.environ.get("SYNAPSE_HOME")
            os.environ["SYNAPSE_HOME"] = home
            try:
                self.assertEqual(paths.settings()["agents_max_helpers"], 6)
            finally:
                if old is None:
                    del os.environ["SYNAPSE_HOME"]
                else:
                    os.environ["SYNAPSE_HOME"] = old
        for role in ("reviewer", "implementer"):
            _, body = frontmatter(AGENTS / f"{role}.md")
            with self.subTest(role=role):
                self.assertIn("six by default", " ".join(body.split()))

    def test_delegation_sections_name_the_helpers(self):
        _, reviewer = frontmatter(AGENTS / "reviewer.md")
        _, implementer = frontmatter(AGENTS / "implementer.md")
        for body in (reviewer, implementer):
            self.assertIn("## Delegation", body)
            self.assertIn("synapse:scout", body)
        self.assertIn("synapse:verifier", reviewer)
        self.assertNotIn("synapse:verifier", implementer)

    def test_delegation_rules_are_stated_not_only_enforced(self):
        _, reviewer = frontmatter(AGENTS / "reviewer.md")
        _, implementer = frontmatter(AGENTS / "implementer.md")
        reviewer = " ".join(reviewer.split())
        implementer = " ".join(implementer.split())
        for text in ("Dispatch only these two", "never pass `model`",
                     '"none found" is not evidence'):
            self.assertIn(text, reviewer)
        for text in ("Dispatch only `synapse:scout`", "only writer"):
            self.assertIn(text, implementer)

    def test_helper_roles_do_not_tell_helpers_to_dispatch(self):
        for role in ("scout", "verifier", "researcher", "extractor", "keeper"):
            _, body = frontmatter(AGENTS / f"{role}.md")
            with self.subTest(role=role):
                self.assertNotIn("## Delegation", body)
                # The keeper's replacement line names the role the lead starts.
                self.assertNotIn("synapse:", body.replace("synapse:extractor", "").replace("synapse:keeper", ""))

    def test_reporting_contract_is_copied_word_for_word(self):
        # The skill holds the one text; a role that reports while it works carries it unchanged.
        def contract(text):
            text = " ".join(text.replace("\n> ", "\n").split())
            found = re.search(r"\*\*Reporting contract\.\*\*.*?write only `No change\.`", text)
            return found and found[0]
        skill = contract((ROOT / "skills" / "emission-contract" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue(skill)
        for term in ("milestone", "deliverable", "blocker", "failure", "question", "ive lines or fewer, 600 characters in all"):
            self.assertIn(term, skill)
        for role in EXPECTED:
            _, body = frontmatter(AGENTS / f"{role}.md")
            if "eporting contract" in body:
                with self.subTest(role=role):
                    self.assertEqual(contract(body), skill)

    def test_an_unanswered_question_goes_before_the_wait_everywhere(self):
        # core.md's copy: test_core_rules_keep_failures_and_questions_visible.
        spec = json.loads((ROOT / "hooks" / "emission_patterns.json").read_text(encoding="utf-8"))
        rule = next(d for d in spec["directive"] if d.startswith("Waiting on an agent:"))
        self.assertIn("any unanswered question to the user first, then one line naming what you wait for", rule)
        skill = " ".join((ROOT / "skills" / "emission-contract" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("put any unanswered question to the user first, then one line naming what you wait for", skill)
        self.assertIn("an unanswered question to the user goes first in each message that names a wait, "
                      "before what you wait for; a routine hand-in still gets only `No change.`", skill)

    def test_the_size_limit_drops_no_failure_or_question(self):
        for role in ("keeper", "deputy"):
            _, body = frontmatter(AGENTS / f"{role}.md")
            with self.subTest(role=role):
                text = " ".join(body.split())
                self.assertIn("The size limit never drops a failure or a question, and does not count "
                              "the `Replace me:` line.", text)

    def test_deputy_deliverable_example_has_the_size_it_asks_for(self):
        _, body = frontmatter(AGENTS / "deputy.md")
        report = body[body.index("## Report"):]
        examples = re.findall(r"```text\n(.*?)\n```", report, re.S)
        self.assertEqual(len(examples), 1)
        self.assertLessEqual(len(examples[0]), 600)
        self.assertLessEqual(len(examples[0].splitlines()), 5)

    def test_keeper_carries_the_lifecycle_rules(self):
        import nudge
        import paths
        _, body = frontmatter(AGENTS / "keeper.md")
        text = " ".join(body.split())
        self.assertIn("**Reporting contract.**", text)          # its wording: the test above
        self.assertIn("whole last message is `No change.`, even if the lead wrote", text)   # leads do (seen live)
        for section in ("## Brief", "## Applied", "## Open", "## Learned"):   # what a cold start reads
            self.assertIn(f"- `{section}`", body)
        for rule in ("Never create, edit, or delete anything else", "never add a second entry",
                     "never overwrites a newer one", "first the work, then the file",
                     # permissions: from the lead, or the lead's words in the state file
                     "never adds a permission", "The one exception is `## Brief` in your state file",
                     "grants or withdraws something goes into `## Brief` before you act",
                     # merges in a checkout that others may use
                     "Merge only what the brief authorizes", "into the branch it names", "switch no branch",
                     "git merge --no-ff --no-commit", "do neither, report it", "HEAD...<branch>", "Never force-push, `git reset --hard`",
                     "A merge left open (`MERGE_HEAD`) that `## Open` names",
                     # one writer after the hand-over
                     "From then on you are not the writer: apply nothing"):
            self.assertIn(rule, text)
        # The hook's line, the body and the role table name the same thing.
        self.assertIn("`Replace me:", nudge.CAP_LINE)
        self.assertIn("`Replace me: ", text)
        self.assertIn("Synapse line says your context reached its cap", text)
        self.assertIn("synapse:keeper", nudge.CAPS)
        self.assertIn("# keeper_context = 60000", paths.CONFIG_TEMPLATE)

    def test_deputy_carries_the_lifecycle_and_dispatch_rules(self):
        import gate
        import nudge
        import paths
        fields, body = frontmatter(AGENTS / "deputy.md")
        text = " ".join(body.split())
        self.assertIn("**Reporting contract.**", text)
        self.assertIn('even if the lead wrote "report briefly" or "keep me posted"', text)
        for section in ("## Brief", "## Tasks", "## Running", "## Decisions", "## Open", "## Escalations"):
            self.assertIn(f"- `{section}`", body)
        for role in gate.HELPERS[gate.DEPUTY]:     # the hook's table and the body name the same workers
            self.assertIn(f"`{role}`", body)
        self.assertNotIn("synapse:keeper", body)
        for rule in ("Your job is to brief and to judge",
                     # permissions, as for the keeper
                     "no commit, merge, push, release", "never adds a permission",
                     "The one exception is `## Brief` in your state file",
                     "grants or withdraws something goes into `## Brief` before you act",
                     # what the hook checks
                     "Dispatch no other type", "Never set `run_in_background` to true",
                     "Never resume a worker by message", "Never pass `model`, with one exception",
                     # both ways a dispatch can return
                     "the calls return together", '"Async agent launched"', "each result wakes you",
                     "never end with a deliverable or `Replace me:` while one runs", "wait for workers that still run",
                     "failed verification twice", "`Why Opus: <the reason>`",
                     # no message is read while a round runs
                     "You read no message until the round has returned",
                     "do your own checks and notes before you start a round", "tasks of similar length in one round",
                     "A call not run because a message came first: dispatch it again if the message leaves it valid",
                     # honest results
                     "A report is a claim", "Never weaken a test", "Name every open failure",
                     # workers over a replacement
                     "Add it before the dispatch", "do not start over", "One writer per set of files",
                     "nothing under `## Running`", "you are not the owner: change nothing",
                     "routine handover", "and anything you told me since", "start one only if none runs",
                     "what in the message the state file does not hold"):
            self.assertIn(rule, text)
        self.assertIn("Synapse line says your context reached its cap", text)
        self.assertIn("`Replace me: ", text)
        self.assertIn("`Replace me:`", gate.DEPUTY_FULL)
        for line in (gate.DEPUTY_FULL, nudge.CAP_LINE):    # as the body: no handover while a worker runs
            self.assertIn("workers that still run", line)
        self.assertIn(gate.DEPUTY, nudge.CAPS)
        self.assertIn("# deputy_context = 120000", paths.CONFIG_TEMPLATE)
        self.assertIn("# deputy_dispatches = 30", paths.CONFIG_TEMPLATE)
        self.assertIsNone(re.search(r"\d+ dispatches", text))   # the limit is a setting; the hook names it
        # What the lead reads when `Replace me:` comes.
        self.assertIn("a routine step", fields["description"])
        self.assertIn("a question above the line does", fields["description"])
        self.assertIn("It reads messages only between rounds.", fields["description"])

    def test_when_to_use_a_deputy_is_the_same_everywhere(self):
        import paths
        def flat(path):
            return " ".join((ROOT / path).read_text(encoding="utf-8").split())
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, SYNAPSE_HOME=home):
            s = paths.settings(cwd=Path(home))
        fable, opus, floor = (s[f"nudge_deputy_{k}"] for k in ("after_fable", "after_opus", "min_context"))
        core, skill = flat("instructions/core.md"), flat("skills/plan-session/SKILL.md")
        self.assertIn(f"when it will take {fable} or more verified briefs ({opus} if you run on Opus) or repeated "
                      "fix rounds, or when 3 or more, each of several briefs, run at once: one deputy each, "
                      "at most 4 at a time", core)
        self.assertIn("No separate app session for implementation unless the user asks", core)
        self.assertIn("A repetitive stream goes to a keeper", core)
        self.assertIn("Take the first row that fits", skill)   # so that small streams at once have one answer
        self.assertIn(f"| {fable} or more verified briefs ({opus} if you run on Opus), or repeated fix rounds |", skill)
        self.assertIn("| 3 or more workstreams at once, each of several briefs (3 or more) |", skill)
        self.assertIn(f"{fable} or more verified briefs ({opus} for an Opus lead) or repeated fix rounds, or for each "
                      "of 3 or more workstreams of several briefs that run at once",
                      frontmatter(AGENTS / "deputy.md")[0]["description"])
        for doc in ("README.md", "docs/architecture.md"):
            text = flat(doc)
            self.assertIn(f"{fable} or more verified briefs ({opus} ", text, doc)
            self.assertIn("workstreams of several briefs that run at once", text, doc)
            self.assertIn("app session", text, doc)
        self.assertIn(f"after more than {fable} implementer briefs on Fable or {opus} on Opus, and from {floor:,} "
                      "tokens of context on", flat("README.md"))
        for line in (f"deputy_after_fable = {fable} ", f"deputy_after_opus = {opus} ", f"deputy_min_context = {floor} "):
            self.assertIn(line, flat("INSTALL.md"))

    def test_core_rules_keep_failures_and_questions_visible(self):
        core = " ".join((ROOT / "instructions" / "core.md").read_text(encoding="utf-8").split())
        rule = core[core.index("- Relaying:"):].split(" - ")[0]
        self.assertIn("failure, blocker or question always reaches them", rule)
        self.assertIn("`No change.`", rule)
        self.assertIn("an unanswered question to the user goes first, before what you wait for", rule)
        self.assertIn("in five lines or fewer, 600 characters in all, paths over pasted content", core)
        self.assertIn("reporting contract in `synapse:emission-contract`", core)

    def test_extract_session_skill_dispatches_the_extractor(self):
        skill = (ROOT / "skills" / "extract-session" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLess(len(skill), 5500)
        self.assertIn("synapse:extractor", skill)
        _, body = frontmatter(AGENTS / "extractor.md")
        self.assertIn("check-candidates", body)


class ReplacementNameTests(unittest.TestCase):
    def test_the_fresh_agents_name_goes_into_the_state_file(self):
        for role in ("deputy", "keeper"):
            with self.subTest(role=role):
                text = " ".join((ROOT / "agents" / f"{role}.md").read_text("utf-8").split())
                self.assertIn(f"put the fresh {role}'s name into `## Brief` in place of yours", text)
                self.assertIn(f'fresh synapse:{role}, named "<that name>"', text)
                self.assertIn("your name: the one your predecessor wrote there, else the brief's, else one from", text)


if __name__ == "__main__":
    unittest.main()
