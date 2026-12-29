import json
import os
import subprocess
import sys
import tempfile
import time
import multiprocessing
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from helpers import LIB, ROOT

import nudge

from test_hooks import BASH
from test_prompts import MACHINE, NOTICE, TASK

PY_SH = ROOT / "lib" / "py.sh"
CLI = ROOT / "lib" / "synapse" / "cli.py"
MATCHER = "Bash|PowerShell|Edit|Write|MultiEdit|NotebookEdit|Agent|Task"


def run(stdin, home, **env):
    data = stdin if isinstance(stdin, bytes) else json.dumps(stdin).encode()
    e = dict(os.environ, SYNAPSE_HOME=str(home), SYNAPSE_OPTIONAL="1", **env)
    cmd = [BASH, str(PY_SH), str(CLI), "nudge", "--hook"] if BASH else \
        [sys.executable, str(CLI), "nudge", "--hook"]
    return subprocess.run(cmd, input=data, capture_output=True, env=e)


def stress_worker(args):
    home, n = args
    os.environ["SYNAPSE_HOME"] = home
    if str(LIB) not in sys.path:
        sys.path.insert(0, str(LIB))
    import nudge
    import paths
    return [nudge.count_call(paths, "stress") for _ in range(n)]


PLAN = ".claude-work/current/EXECUTION.md"
EFFORT = ".claude-work/efforts/x/PLAN.md"
WIN = ".claude-work\\current\\EXECUTION.md"

PLANNING_BASH = [
    f"cat >> {PLAN} <<'EOF'\n- ran `npm test` && git push; $(x) (done)\nEOF",
    f"cat > {PLAN} <<EOF\nplain text\nEOF\n",
    f"cat <<-'EOF' >> \"/repo/{PLAN}\"\n\tx\n\tEOF",
    f"tee {PLAN} <<'EOF'\nx\nEOF",
    f"tee -a '{EFFORT}' > /dev/null <<'EOF'\nx\nEOF",
    f"cd /repo && python3 - <<'E'\np='{PLAN}'\ns=open(p).read()\n"
    f"s=s.replace('a b', 'see lib/a.py, it\\'s done')\nopen(p,'w').write(s)\nE\ngrep -n 'x|y' {PLAN} | head",
    f"python3 -c \"p='{PLAN}'; open(p, 'a').write('x\\n')\"",
    f"sed -i '' 's/a/b/' {EFFORT}",
    f"sed -i 's|a/b|c;d|g' {EFFORT}",
    f"sed -i.bak -e 's/a/b/' -e 's/c/d/' {EFFORT}",
    f"printf -- '- %s\\n' done >> {PLAN}",
    f"echo '- `make` passed' >> {PLAN}",
    f"echo \"## $(date +%F)\" >> {PLAN} && synapse checkpoint --stamp",
    f"mkdir -p .claude-work/efforts/x && touch {EFFORT}",
    f"cat {PLAN}",
    f"cat {PLAN} {EFFORT} 2>/dev/null | head -n 40",
    f"sed -n '1,40p' {PLAN}",
    f"head -20 /abs/repo/{PLAN}; tail -n 5 {EFFORT}",
    f"grep -n -A 3 -e '## Resume' {PLAN}",
    f"wc -l {PLAN} # length",
    f"cd /repo &&\n  cat \\\n  {PLAN}",
    'cat "C:\\x\\.claude-work\\current\\PLAN.md"',
    f"cat {WIN}",
    # a literal cd into a planning folder, then bare names
    "cd /r/.claude-work/efforts/x && cat >> EXECUTION.md <<'E'\nx\nE",
    "cd /r/.claude-work/current; cat PLAN.md | head -n 5",
    "cd /r/.claude-work && cd efforts/x && sed -i '' 's/a/b/' PLAN.md",
    "cd /r/.claude-work/current && python3 - <<'E'\np='EXECUTION.md'; open(p,'a').write('x')\nE\ncd /r && ls "
    ".claude-work/current",
    # a planning folder in a string, bare names beside it
    "python3 - <<'E'\nd='/r/.claude-work/efforts/x/'\nopen(d+'PLAN.md','a'); open(f\"{d}/NOTES.md\")\nE",
    "python3 - <<'E'\nfrom pathlib import Path\nd = Path('.claude-work/efforts/x')\n(d / 'PLAN.md').touch()\nE",
    # interpreter flags
    f"python3 -I - <<'E'\nopen('{PLAN}')\nE",
    f"python3 -I -B -X utf8 -c \"open('{PLAN}')\"",
    # harmless subshells and pipe filters
    f"echo x >> {PLAN}\n(cd /r && synapse checkpoint --stamp > /dev/null 2>&1)",
    f"(cat {PLAN}; echo) | tail -n 1",
    f"grep -n x {PLAN} | cut -c1-80 | tr a b",
    # strings that are content, not files
    f"python3 - <<'E'\np='{PLAN}'\nE=open(p,encoding=\"utf-8\").read().split(\"\\n\")\n"
    f"t='%Y-%m-%d %H:%M'\nE.insert(1,f\"- ran `tools/a.sh` and \"\n  'see `src/a.py`, subprocess')\n"
    f"E.append(\"\"\"\nedit \"docs/a.md\" (subprocess)\n\"\"\")\nopen(p,'w').write(\"\\n\".join(E))  # don't\nE",
    # literal assignments, and NAME=value before a command
    "R=/r; W=$R/.claude-work/current\ncat >> $W/EXECUTION.md <<'E'\nx\nE",
    f"f={PLAN} && sed -n 1p \"${{f}}\"",
    "NOW=\"$(date +%H:%M)\" python3 - <<'E'\n"
    f"import os\nopen('{PLAN}','a').write(os.environ['NOW'])\nE",
]

COUNTED_BASH = [
    f"echo x >> {PLAN} && npm test",
    f"echo x >> {PLAN}; git commit -m x",
    f"cat {PLAN} && git push",
    f"cat {PLAN} | sh",
    f"cat {PLAN} src/a.py",
    f"cat {PLAN} > src/a.py",
    f"cat src/a.py >> {PLAN}",
    f"echo x >> {PLAN} && sed -i 's/a/b/' src/a.py",
    f"echo x | tee {PLAN} src/a.py",
    f"echo x >> {PLAN} &",
    f"echo \"$(make)\" >> {PLAN}",
    f"echo `make` >> {PLAN}",
    f"(make) >> {PLAN}",
    f"cat <(make) >> {PLAN}",
    f"cat >> {PLAN} <<EOF\n$(make)\nEOF",
    f"cat >> {PLAN} <<'EOF'\nx\nEOF\nmake",
    f"git commit -m \"update {PLAN}\"",
    "grep -r foo . --exclude-dir=.claude-work/current",
    "grep -r .claude-work/current",
    f"grep -rn x && cat {PLAN}",
    f"grep -f {PLAN} src/a.py",
    f"cat > src/a.py <<'E'\n{PLAN}\ncat {PLAN}\nE",
    f"echo {PLAN}",
    f"cd .claude-work/current && make",
    "cat .claude-work/../src/a.py",
    "cat .claude-work-old/current/PLAN.md",
    f"bash <<'E'\ncat {PLAN}\nE",
    f"python3 tool.py {PLAN}",
    f"python3 - <<'E'\nimport subprocess\nsubprocess.run(['make']); open('{PLAN}')\nE",
    f"python3 - <<'E'\nimport os\nos.system('make'); open('{PLAN}')\nE",
    f"python3 - <<'E'\nopen('src/a.py','w').write(open('{PLAN}').read())\nE",
    f"python3 - <<'E'\nopen('setup.py','w'); open('{PLAN}')\nE",
    f"python3 - <<'E'\nprint('the {PLAN} file')\nE",
    f"python3 - src/a.py <<'E'\nopen('{PLAN}')\nE",
    f"perl gen.pl {PLAN}",
    f"perl -pi -e 's/a/b/' {EFFORT}",
    f"node -e \"require('fs').appendFileSync('{PLAN}', 'x')\"",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen('package.json','w'); open(d+'PLAN.md','a')\nE",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen('INSTALL.md','w'); open(d+'PLAN.md','a')\nE",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen('Contributing.md','w'); open(d+'PLAN.md','a')\nE",
    f"python3 - <<'E'\nimport shutil\nshutil.rmtree('build'); open('{PLAN}')\nE",
    f"python3 - <<'E'\nimport os\nos.remove('a'); open('{PLAN}')\nE",
    f"python3 - <<'E'\nimport os\nos.rmdir('build'); open('{PLAN}')\nE",
    f"python3 - <<'E'\nimport pytest\npytest.main(['-q']); open('{PLAN}')\nE",
    f"python3 - <<'E'\nimport urllib.request\nopen('{PLAN}')\nE",
    f"python3 - <<'E'\nimport requests\nrequests.post(u); open('{PLAN}')\nE",
    f"python3 - <<'E'\nfrom pathlib import Path\nPath('build').unlink(); open('{PLAN}')\nE",
    "cd /r/.claude-work/current && cd - && echo x >> a.py",
    f"grep -f src/patterns {PLAN}",
    f"sed -f src/edit {PLAN}",
    "R=/r/.claude-work; cat $R/" + "x" * 1000,
    "R=.claude-work/" + "x" * 1000 + "; cat $R",
    f"X=1 make > {PLAN}",
    f"find {PLAN} -delete",
    "cd /r/.claude-work/current && make",
    "cd /r/.claude-work/current && cd /r && cat a.py >> PLAN.md",
    "cd /r/.claude-work/current && cd .. && cd .. && echo x > a.py",
    "(cd /r/.claude-work/current) && echo x >> a.py",
    f"cat {PLAN}\n(cd /r && make)",
    f"(cat {PLAN}) > src/a.py",
    f"cat {PLAN} | (make)",
    f"cat {PLAN})",
    f"(cat {PLAN}",
    f"cut -c1-9 src/a.py > {PLAN}",
    f"R=src/a.py; cat {PLAN} $R",
    f"R=$(make); cat {PLAN}",
    f"PATH=x make {PLAN}",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen(d+'lib.rs','w')\nE",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen('README.md','w')\nE",
    "python3 - <<'E'\nd='.claude-work/x/'\nopen(f'{d}/src/a.py','w')\nE",
    f"python3 -I - <<'E'\nopen('{PLAN}'); open('docs/a.md','w')\nE",
    f"python3 -m tool {PLAN}",
    "cd /r/.claude-work/current && python3 - <<'E'\nopen('/r/src/a.md','w')\nE",
    # malformed
    f"cat '{PLAN}",
    f"cat \"{PLAN}",
    f"cat >> {PLAN} <<'EOF'\nnever closed",
    f"cat >> {PLAN} <<",
    f"cat {PLAN} >",
    f"cat > > {PLAN}",
    "",
    ".claude-work",
]

PLANNING_PS = [
    f"Set-Content -Path {WIN} -Value 'x; make'",
    f"Set-Content {WIN} \"done\"",
    f"Add-Content -LiteralPath \"C:\\x\\{WIN}\" -Value \"a `\"b`\"\" -Encoding utf8",
    f"'- x' | Out-File -FilePath {WIN} -Append",
    f"@'\nmake && git push\n'@ | Set-Content {WIN}",
    f"Add-Content {PLAN} @\"\nline\n\"@",
    f"\"x\" >> {WIN}",
    f"Write-Output x > {WIN}",
    f"Get-Content {WIN} -Tail 20",
    f"cd C:\\repo; Select-String -Pattern 'Resume' -Path {WIN}",
    f"type {WIN} 2>$null",
]

COUNTED_PS = [
    f"Add-Content {WIN} x; npm test",
    "Set-Content -Path src\\a.py -Value '.claude-work\\current\\PLAN.md'",
    f"Get-Content src\\a.py | Set-Content {WIN}",
    f"Add-Content {WIN} \"$(make)\"",
    f"Add-Content {WIN} (make)",
    f"& make > {WIN}",
    f"Remove-Item {WIN}",
    f"Set-Content -Unknown {WIN}",
    f"Get-Content {WIN},src\\a.py",
    f"@'\nnever closed {WIN}",
    f"git commit -m 'update {PLAN}'",
]


class PlanningShellTests(unittest.TestCase):
    def test_bash(self):
        for want, table in ((True, PLANNING_BASH), (False, COUNTED_BASH)):
            for cmd in table:
                with self.subTest(cmd=cmd):
                    self.assertEqual(nudge.exempt("Bash", {"command": cmd}), want)

    def test_powershell(self):
        for want, table in ((True, PLANNING_PS), (False, COUNTED_PS)):
            for cmd in table:
                with self.subTest(cmd=cmd):
                    self.assertEqual(nudge.exempt("PowerShell", {"command": cmd}), want)

    def test_crlf(self):
        cmd = f"cat >> {PLAN} <<'EOF'\r\nx\r\nEOF\r\n"
        self.assertTrue(nudge.exempt("Bash", {"command": cmd}))

    def test_not_text_is_counted_and_nothing_raises(self):
        for cmd in (None, 5, [], {}, b"cat .claude-work/x"):
            self.assertFalse(nudge.exempt("Bash", {"command": cmd}), cmd)
        for cmd in (None, 5, "\0.claude-work/\\", ".claude-work/\\"):
            self.assertIn(nudge.planning_only(cmd), (True, False))

    def timed(self, tool, cmd, limit):
        start = time.perf_counter()
        result = nudge.exempt(tool, {"command": cmd})
        self.assertLess(time.perf_counter() - start, limit, (tool, cmd[:80]))
        return result

    def test_a_command_over_the_limit_is_counted_at_once(self):
        head = f"cat {PLAN} # "
        at = head + "x" * (nudge._LONGEST - len(head))
        self.assertTrue(self.timed("Bash", at, 2.0))
        self.assertFalse(self.timed("Bash", at + "x", 0.05))
        for tool, cmd in (("Bash", "a=b " * 250000 + f"cat {PLAN}"), ("PowerShell", "@'\nx\n" * 200000 + PLAN)):
            self.assertFalse(self.timed(tool, cmd, 0.05))

    def test_large_commands_under_the_limit_are_fast(self):
        size = nudge._LONGEST - 200
        fill = lambda unit: unit * (size // len(unit))
        big = fill("- a line with `ticks`, 'quotes and \"more\n")
        cases = [f"cat >> {PLAN} <<'EOF'\n{big}EOF",
                 f"python3 - <<'E'\np='{PLAN}'\n{big}E",
                 fill("a=b ") + f"cat {PLAN}",
                 f"python3 " + fill("-I ") + f"-c \"open('{PLAN}')\"",
                 f"cat {PLAN}" + fill("; cd x"),
                 fill("@'\nx\n") + PLAN,
                 fill('@"\nx\n') + PLAN,
                 f"echo {fill(chr(92))} {PLAN}",
                 f"cat \"{PLAN}" + fill("\\a"),
                 f"python3 - <<'E'\n{fill(chr(39))}\nE\n# {PLAN}",
                 ".claude-work/" + fill("<<'"),
                 f"python3 - <<'E'\np='{PLAN}'\n" + fill("\\'''") + "\nE",
                 f"python3 - <<'E'\np='{PLAN}'\n" + fill('\\"') + "\nE"]
        for cmd in cases:
            self.assertLessEqual(len(cmd), nudge._LONGEST, cmd[:80])
            for tool in ("Bash", "PowerShell"):
                self.timed(tool, cmd, 2.0)


class NudgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def call(self, tool="Bash", event="PostToolUse", sid="s1", **extra):
        stdin = {"session_id": sid, "hook_event_name": event, "tool_name": tool,
                 "tool_input": {}, **extra}
        return self.send(stdin)

    def send(self, stdin, **env):
        r = run(stdin, self.home, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = r.stdout.decode().strip()
        if not text:
            return None
        out = json.loads(text)
        self.assertEqual(set(out), {"hookSpecificOutput"})
        return out["hookSpecificOutput"]

    def run_calls(self, n, **kw):
        """Counts at which a nudge appeared over n calls."""
        return [i for i in range(1, n + 1) if self.call(**kw)]

    def state(self, sid="s1"):
        return self.home / "state" / f"nudge-{sid}.count"

    def test_nudges_at_5_10_20_only(self):
        self.assertEqual(self.run_calls(25), [5, 10, 20])

    def test_output_shape_for_both_events(self):
        for event in ("PostToolUse", "PostToolUseFailure"):
            with self.subTest(event=event):
                self.setUp()
                out = None
                for _ in range(5):
                    out = self.call(event=event)
                self.assertEqual(out["hookEventName"], event)
                self.assertIn("5 hands-on calls", out["additionalContext"])
                self.assertIn("synapse:implementer", out["additionalContext"])
                self.assertIn("synapse:scout", out["additionalContext"])
                self.assertEqual(set(out), {"hookEventName", "additionalContext"})

    def test_agent_call_resets(self):
        self.assertEqual(self.run_calls(4), [])
        self.assertIsNone(self.call(tool="Agent"))
        self.assertFalse(self.state().exists())
        self.assertEqual(self.run_calls(5), [5])
        self.call(tool="Task")
        self.assertFalse(self.state().exists())

    def test_user_prompt_resets(self):
        self.run_calls(4)
        r = self.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        self.assertIn("brief for a role", r["additionalContext"])
        self.assertEqual(self.run_calls(5), [5])

    def prompt(self, text="x"):
        return self.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": text})

    def test_machine_prompts_print_nothing_and_keep_the_count(self):
        self.run_calls(3)
        for name, text in MACHINE.items():
            with self.subTest(name):
                self.assertIsNone(self.prompt(text))
                self.assertEqual(self.state().stat().st_size, 3)
        self.assertEqual(self.run_calls(2), [2])   # the fifth call, hand-ins between
        self.assertIsNone(self.prompt(TASK))
        self.call(tool="Agent")                    # a dispatch still resets
        self.assertFalse(self.state().exists())

    def test_notice_before_a_persons_words_is_a_persons_prompt(self):
        self.run_calls(3)
        self.assertIn("brief for a role", self.prompt(NOTICE + "\nMerge both")["additionalContext"])
        self.assertFalse(self.state().exists())

    def test_prompt_missing_or_not_text_is_a_persons(self):
        for extra in ({}, {"prompt": None}, {"prompt": [TASK]}):
            self.run_calls(2)
            out = self.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit", **extra})
            self.assertIn("brief for a role", out["additionalContext"])
            self.assertFalse(self.state().exists())

    def test_digest_on_by_default(self):
        out = self.prompt()
        self.assertEqual(out["hookEventName"], "UserPromptSubmit")
        self.assertIn("Stop hook checks your final message", out["additionalContext"])

    def test_digest_off_by_config(self):
        (self.home / "config.toml").write_text("[nudge]\ndigest = false\n")
        self.assertIsNone(self.prompt())
        (self.home / "config.toml").write_text("[nudge]\ndigest = true\n")
        self.assertIsNotNone(self.prompt())

    def test_digest_is_one_short_line(self):
        text = self.prompt()["additionalContext"]
        self.assertNotIn("\n", text)
        self.assertLess(len(text), 200)

    def test_digest_not_on_post_tool_use(self):
        for _ in range(5):
            out = self.call()
        self.assertNotIn("brief for a role, not work", out["additionalContext"])
        self.assertIsNone(self.call(tool="Read"))

    def test_sub_agent_calls_are_ignored(self):
        for _ in range(7):
            self.assertIsNone(self.call(agent_id="a1"))
        self.assertFalse(self.state().exists())
        self.run_calls(2)
        self.assertEqual(self.state().stat().st_size, 2)
        self.call(tool="Agent", agent_id="a1")
        self.assertEqual(self.state().stat().st_size, 2)

    def test_reviewer_helper_nudge(self):
        rev = dict(agent_id="r1", agent_type="synapse:reviewer")
        self.assertEqual([i for i in range(1, 25) if self.call(**rev)], [10, 20])
        out = None
        self.setUp()
        for _ in range(10):
            out = self.call(**rev)
        self.assertEqual(out["additionalContext"],
                         "Synapse: 10 shell calls in a row in this review. If you have the Agent tool "
                         "and sweeps or test runs remain, brief a helper that runs on a cheaper model "
                         "than yours: synapse:scout (Haiku) for inventories and searches, "
                         "synapse:verifier (Sonnet) for test runs. Keep the judgment here.")
        self.assertFalse(self.state().exists())   # the main session's count is untouched

    def test_reviewer_nudge_reset_exempt_and_other_agents(self):
        rev = dict(agent_id="r1", agent_type="synapse:reviewer")
        for _ in range(9):
            self.call(**rev)
        self.assertIsNone(self.call(tool="Agent", **rev))
        self.assertIsNone(self.call(**rev))   # count restarted: 1, not 10
        for _ in range(8):
            self.call(**rev)
        self.assertIsNotNone(self.call(**rev))   # 10th since the dispatch
        self.setUp()
        for _ in range(12):
            self.assertIsNone(self.call(tool="Bash", agent_id="r1", agent_type="synapse:reviewer",
                                        tool_input={"command": "synapse where"}))
        for kind in ("synapse:implementer", "synapse:scout", "general-purpose", None):
            extra = {} if kind is None else {"agent_type": kind}
            self.assertEqual([i for i in range(1, 25) if self.call(agent_id="x1", **extra)], [], kind)
        self.assertIsNone(self.call(tool="Edit", **rev))

    def test_reviewer_nudge_settings_and_hostile_id(self):
        rev = dict(agent_id="r1", agent_type="synapse:reviewer")
        for cfg in ("[agents]\ndelegate = false\n", "[agents]\nmax_helpers = 0\n", "[nudge]\ncalls = 0\n"):
            (self.home / "config.toml").write_text(cfg)
            self.assertEqual([i for i in range(1, 25) if self.call(**rev)], [], cfg)
        (self.home / "config.toml").write_text("[nudge]\ncalls = 2\n")
        self.assertEqual([i for i in range(1, 10) if self.call(**rev)], [4, 8])
        st = self.home / "state"
        for _ in range(8):
            self.call(agent_id="../../x", agent_type="synapse:reviewer")
        self.assertEqual((st / "nudge-s1.shells-x").stat().st_size, 8)
        self.call(agent_id="x" * 500, agent_type="synapse:reviewer")
        long = [f for f in st.iterdir() if f.name.startswith("nudge-s1.shells-x")
                and f.name != "nudge-s1.shells-x"]
        self.assertEqual([len(f.name) - len("nudge-s1.shells-") for f in long], [64])
        outside = [f for f in self.home.parent.rglob("*x*")
                   if f.is_file() and st not in f.parents and f.name != "config.toml"]
        self.assertEqual(outside, [])

    def test_reviewer_nudge_ids_that_sanitize_to_nothing_are_counted(self):
        (self.home / "config.toml").write_text("[nudge]\ncalls = 2\n")
        for aid in (7, True, "///", "\u00e9\u00e8"):
            with self.subTest(aid=aid):
                for f in (self.home / "state").glob("nudge-s1.shells-*"):
                    f.unlink()
                got = [i for i in range(1, 6)
                       if self.call(agent_id=aid, agent_type="synapse:reviewer")]
                self.assertEqual(got, [4])
                files = list((self.home / "state").glob("nudge-s1.shells-h-*"))
                self.assertEqual([f.stat().st_size for f in files], [5])
                self.assertEqual(len(files[0].name) - len("nudge-s1.shells-h-"), 16)

    def test_reviewer_line_off_once_the_cap_is_spent(self):
        rev = dict(agent_id="r1", agent_type="synapse:reviewer")
        (self.home / "config.toml").write_text("[agents]\nmax_helpers = 2\n")
        st = self.home / "state"
        st.mkdir(parents=True, exist_ok=True)
        (st / "nudge-s1.helpers-r1").write_bytes(b"..")
        self.assertEqual([i for i in range(1, 25) if self.call(**rev)], [])
        self.assertEqual((st / "nudge-s1.shells-r1").stat().st_size, 24)   # still counted
        (st / "nudge-s1.helpers-r1").write_bytes(b".")
        (st / "nudge-s1.shells-r1").unlink()
        self.assertEqual([i for i in range(1, 25) if self.call(**rev)], [10, 20])

    def test_reviewer_count_resets_on_dispatch_not_on_failure(self):
        rev = dict(agent_id="r1", agent_type="synapse:reviewer")
        f = self.home / "state" / "nudge-s1.shells-r1"
        for _ in range(5):
            self.call(**rev)
        self.call(tool="Agent", event="PostToolUseFailure", **rev)
        self.assertEqual(f.stat().st_size, 5)
        self.call(tool="Agent", event="PostToolUse", **rev)
        self.assertFalse(f.exists())

    def keeper(self, ctx, aid="k1", kind="synapse:keeper", name=None, side=True, **extra):
        """One tool call inside an agent whose own transcript ends with a request of ctx tokens."""
        main = self.home / "p" / "s1.jsonl"
        own = main.with_suffix("") / "subagents" / (name or f"agent-{aid}.jsonl")
        own.parent.mkdir(parents=True, exist_ok=True)
        # The main session is far above the cap: its size must not be mistaken for the agent's.
        main.write_text(json.dumps({"type": "assistant", "isSidechain": False, "message": {
            "model": "claude-opus-5-6", "usage": {"input_tokens": 900000}}}) + "\n", "utf-8")
        with own.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "isSidechain": side, "message": {
                "model": "claude-sonnet-5-6",
                "usage": {"input_tokens": 2, "cache_read_input_tokens": ctx - 1002,
                          "cache_creation_input_tokens": 1000}}}) + "\n")
        return self.call(tool="Edit", agent_id=aid, agent_type=kind, transcript_path=str(main), **extra)

    def test_keeper_is_told_at_its_cap_and_each_further_quarter(self):
        sizes = (20000, 59999, 60000, 61000, 74000, 75000, 76000, 90000)
        self.assertEqual([c for c in sizes if self.keeper(c)], [60000, 75000, 90000])
        self.setUp()
        line = self.keeper(62400)["additionalContext"]
        self.assertEqual(line, "Synapse: your context is about 62k tokens, at or past the 60k cap for your role. "
                               "Finish what is in hand, with any workers that still run, start nothing new, write your state file, and end your "
                               "report with the `Replace me:` line.")
        self.assertIsNotNone(self.keeper(62400, aid="k2"))   # another keeper has its own markers
        self.assertFalse(self.state().exists())              # the main session's count is untouched

    def test_keeper_cap_line_is_armed_again_after_a_compaction(self):
        self.assertIsNotNone(self.keeper(62000, aid="k2"))
        self.assertEqual([c for c in (60000, 76000, 15000, 40000, 60000, 61000, 76000) if self.keeper(c)],
                         [60000, 76000, 60000, 76000])
        self.assertIsNone(self.keeper(62000, aid="k2"))      # another keeper's markers stay
        self.assertIsNotNone(self.keeper(62000, aid="a-k2"))
        self.assertIsNone(self.keeper(10000, aid="k2"))
        self.assertIsNone(self.keeper(62000, aid="a-k2"))    # also one whose id ends in this one's

    def test_a_small_cap_does_not_draw_a_line_on_every_call(self):
        (self.home / "config.toml").write_text("[agents]\nkeeper_context = 10\n")
        self.assertEqual([c for c in range(8000, 20000, 1000) if self.keeper(c)], [8000, 11000, 16000])

    def test_keeper_cap_setting(self):
        (self.home / "config.toml").write_text("[agents]\nkeeper_context = 0\n")
        self.assertIsNone(self.keeper(500000))
        (self.home / "config.toml").write_text("[agents]\nkeeper_context = 10000\n")
        self.assertIsNotNone(self.keeper(10000))
        (self.home / "config.toml").write_text("[agents]\nkeeper_context = -1\n")
        self.assertIsNone(self.keeper(500000))

    def test_deputy_has_its_own_cap(self):
        def deputy(ctx, aid="d1"):
            return self.keeper(ctx, aid=aid, kind="synapse:deputy")
        self.assertEqual([c for c in (60000, 119999, 120000, 149000, 150000) if deputy(c)], [120000, 150000])
        (self.home / "config.toml").write_text("[agents]\ndeputy_context = 0\n")
        self.assertIsNone(deputy(500000, "d2"))
        (self.home / "config.toml").write_text("[agents]\ndeputy_context = 80000\n")
        self.assertIn("80k cap", deputy(80000, "d3")["additionalContext"])

    def test_no_cap_line_for_other_roles_or_without_the_agents_transcript(self):
        for kind in ("synapse:implementer", "general-purpose", None, ["synapse:keeper"]):
            self.assertIsNone(self.keeper(500000, kind=kind), kind)
        self.assertIsNone(self.keeper(500000, name="elsewhere.jsonl", aid="k9"))
        self.assertIsNone(self.keeper(500000, side=False, aid="k8"))   # not a sub-agent's entries
        for aid in ("../agent-k1", "a/b", "a\\b", 7):
            self.assertIsNone(self.keeper(500000, aid=aid, name="agent-x.jsonl"), aid)
        self.assertIsNone(self.call(agent_id="k1", agent_type="synapse:keeper"))   # no transcript_path

    def test_prune_keeps_this_sessions_agent_files(self):
        st = self.home / "state"
        st.mkdir(parents=True, exist_ok=True)
        old = time.time() - 3 * 24 * 3600
        keep = [st / "nudge-s1.helpers-a1", st / "nudge-s1.shells-a1"]
        gone = [st / "nudge-s2.helpers-a1", st / "nudge-s2.shells-a1", st / "nudge-s10.helpers-a1"]
        for f in keep + gone:
            f.write_bytes(b"...")
            os.utime(f, (old, old))
        self.send({"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup"})
        self.assertTrue(all(f.exists() for f in keep))
        self.assertFalse(any(f.exists() for f in gone))

    def test_other_tools_ignored(self):
        for tool in ("Read", "Grep", "Glob", "WebFetch"):
            self.assertIsNone(self.call(tool=tool))
        self.assertFalse(self.state().exists())

    def test_sessions_are_independent(self):
        self.run_calls(4, sid="a")
        self.assertEqual(self.run_calls(5, sid="b"), [5])
        self.assertIsNotNone(self.call(sid="a"))

    def test_custom_budget(self):
        (self.home / "config.toml").write_text("[nudge]\ncalls = 3\n")
        self.assertEqual(self.run_calls(13), [3, 6, 12])

    def test_zero_turns_it_off(self):
        (self.home / "config.toml").write_text("[nudge]\ncalls = 0\n")
        self.assertEqual(self.run_calls(10), [])
        self.assertFalse((self.home / "state").exists())

    def test_malformed_config(self):
        (self.home / "config.toml").write_text('[nudge]\ncalls = "x"\n')
        self.assertEqual(self.run_calls(6), [])
        (self.home / "config.toml").write_text("[nudge\n")
        self.assertEqual(self.run_calls(6), [])

    def test_bad_input(self):
        for stdin in (b"{not json", b"", b"[]", b"null", b"\xff\xfe", b"5",
                      {"hook_event_name": "PostToolUse", "tool_name": "Bash"},
                      {"session_id": "", "hook_event_name": "PostToolUse", "tool_name": "Bash"},
                      {"session_id": "!!!", "hook_event_name": "PostToolUse", "tool_name": "Bash"},
                      {"session_id": 5, "hook_event_name": "PostToolUse", "tool_name": "Bash"},
                      {"session_id": "s", "hook_event_name": "Stop"}):
            with self.subTest(stdin=stdin):
                self.assertIsNone(self.send(stdin))
        self.assertFalse((self.home / "state").exists())

    def test_without_hook_flag_prints_docstring(self):
        r = subprocess.run([sys.executable, str(CLI), "nudge"], capture_output=True,
                           env=dict(os.environ, SYNAPSE_HOME=str(self.home)))
        self.assertEqual(r.returncode, 0)
        self.assertIn("never block", r.stdout.decode())

    def test_unwritable_home(self):
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x")
        self.home = blocker / "sub"
        self.assertEqual(self.run_calls(6), [])

    def test_session_start_prunes_old_counters(self):
        state = self.home / "state"
        state.mkdir()
        old, fresh, own = state / "nudge-old.count", state / "nudge-new.count", state / "nudge-s1.count"
        other = state / "hints-old.json"
        for f in (old, fresh, own, other):
            f.write_bytes(b"...")
        past = time.time() - 2 * 86400
        for f in (old, other):
            os.utime(f, (past, past))
        self.assertIsNone(self.send({"session_id": "s1", "hook_event_name": "SessionStart"}))
        self.assertFalse(old.exists())
        self.assertFalse(own.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(other.exists())

    def test_synapse_cli_calls_do_not_count(self):
        for _ in range(6):
            self.assertIsNone(self.call(tool_input={"command": "synapse vault create-note x"}))
        self.assertIsNone(self.call(tool="PowerShell", tool_input={"command": "  synapse"}))
        self.assertFalse(self.state().exists())
        self.assertIsNone(self.call(tool_input={"command": "synapsex y"}))
        self.assertEqual(self.state().stat().st_size, 1)

    def test_claude_work_edits_do_not_count(self):
        plan = os.path.join(self.tmp.name, "x", ".claude-work", "current", "EXECUTION.md")
        win = "C:\\x\\.claude-work\\current\\PLAN.md"
        for tool, key, path in (("Edit", "file_path", plan), ("Write", "file_path", win),
                                ("NotebookEdit", "notebook_path", plan)):
            self.assertIsNone(self.call(tool=tool, tool_input={key: path}))
        self.assertFalse(self.state().exists())
        self.call()
        self.assertEqual(self.state().stat().st_size, 1)
        self.call(tool="Edit", tool_input={"file_path": "/x/src/a.py"})
        self.assertEqual(self.state().stat().st_size, 2)

    def test_odd_tool_input_counts(self):
        for ti in (None, "str", [], 5):
            self.call(tool_input=ti)
        self.assertEqual(self.state().stat().st_size, 4)

    @unittest.skipIf(sys.platform == "win32",
                     "UCRT emulates O_APPEND as seek-then-write, so counts may race; a doubled or missed nudge is the worst case")
    def test_parallel_calls_count_exactly(self):
        with ThreadPoolExecutor(20) as ex:
            outs = list(ex.map(lambda _: self.call(), range(20)))
        self.assertEqual(self.state().stat().st_size, 20)
        self.assertEqual(len([o for o in outs if o]), 3)

    @unittest.skipIf(sys.platform == "win32", "UCRT emulates O_APPEND as seek-then-write")
    def test_stress_counts_are_unique(self):
        workers, per = 16, 500
        with multiprocessing.get_context("spawn").Pool(workers) as pool:
            got = pool.map(stress_worker, [(str(self.home), per)] * workers)
        counts = [c for g in got for c in g]
        self.assertEqual(sorted(counts), list(range(1, workers * per + 1)))
        self.assertEqual(self.state("stress").stat().st_size, workers * per)

    def test_hooks_json_registers_post_tool_events(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        # only a delivered SendMessage can draw the blocked-recipient line
        for event, matcher in (("PostToolUse", MATCHER + "|SendMessage|mcp__ccd_session__start_session"), ("PostToolUseFailure", MATCHER)):
            with self.subTest(event=event):
                self.assertEqual(len(hooks[event]), 1)
                self.assertEqual(hooks[event][0]["matcher"], matcher)
                h = hooks[event][0]["hooks"][0]
                self.assertTrue("py.sh\" --optional " in h["command"])
                self.assertTrue(h["command"].endswith("nudge --hook"))
                self.assertEqual(h["timeout"], 10)
        for event in ("UserPromptSubmit", "SessionStart"):
            cmds = [h["command"] for g in hooks[event] for h in g["hooks"]]
            self.assertTrue(any(c.endswith("nudge --hook") for c in cmds), event)
            for g in hooks[event]:
                for h in g["hooks"]:
                    if h["command"].endswith("nudge --hook"):
                        self.assertEqual(h["timeout"], 10)


def make_effort(proj, slug, status="active", resume=None, title="T"):
    """An effort folder under proj with effort.json; `resume` is EXECUTION.md's text."""
    d = Path(proj) / ".claude-work" / "efforts" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "effort.json").write_text(json.dumps({"slug": slug, "title": title, "status": status}), "utf-8")
    (d / "PLAN.md").write_text("# Plan\n", "utf-8")
    if resume is not None:
        (d / "EXECUTION.md").write_text(resume, "utf-8")
    (Path(proj) / ".git").mkdir(exist_ok=True)
    return d


def bind_session(home, sid, proj, slug):
    st = Path(home) / "state"
    st.mkdir(parents=True, exist_ok=True)
    f = st / f"effort-{sid}.json"
    f.write_text(json.dumps({"root": os.path.abspath(str(proj)), "slug": slug, "time": "x"}), "utf-8")
    return f


def write_handoff(home, proj, slug, frm="old", ago=1.0):
    import hashlib
    h = hashlib.sha256(os.path.normcase(str(Path(proj).resolve())).encode("utf-8")).hexdigest()[:16]
    st = Path(home) / "state"
    st.mkdir(parents=True, exist_ok=True)
    f = st / f"effort-handoff-{h}-{frm}.json"
    f.write_text(json.dumps({"slug": slug, "from": frm, "time": time.time() - ago}), "utf-8")
    return f


class EffortNudgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"
        self.home.mkdir()
        self.proj = self.dir / "proj"
        self.proj.mkdir()

    def send(self, **ev):
        r = run(ev, self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, b"")
        text = r.stdout.decode().strip()
        return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""

    def start(self, source="startup", sid="s1"):
        return self.send(session_id=sid, hook_event_name="SessionStart", source=source, cwd=str(self.proj))

    def post(self, path, sid="s1", tool="Edit", **extra):
        return self.send(session_id=sid, hook_event_name="PostToolUse", tool_name=tool,
                         tool_input={"file_path": str(path)}, cwd=str(self.proj), **extra)

    def bound(self, sid="s1"):
        f = self.home / "state" / f"effort-{sid}.json"
        return json.loads(f.read_text("utf-8"))["slug"] if f.is_file() else None

    def test_index_printed_on_every_source(self):
        make_effort(self.proj, "alpha")
        for source in ("startup", "resume", "clear", "compact"):
            self.assertIn("Synapse efforts in this project: 1 open", self.start(source))

    def test_one_effort_binds_session_at_start(self):
        make_effort(self.proj, "alpha")
        text = self.start("startup", sid="n1")
        self.assertEqual(self.bound("n1"), "alpha")
        self.assertIn("This session is on alpha.", text)
        self.assertIn("(this session)", text)
        self.assertIn("unrelated new work gets `synapse effort start", text)

    def test_two_efforts_do_not_bind_at_start(self):
        make_effort(self.proj, "alpha")
        make_effort(self.proj, "beta")
        text = self.start("startup", sid="n1")
        self.assertIsNone(self.bound("n1"))
        self.assertIn("This session is on none yet.", text)

    def test_one_effort_with_current_plan_does_not_bind(self):
        make_effort(self.proj, "alpha")
        cur = self.proj / ".claude-work" / "current"
        cur.mkdir(parents=True)
        (cur / "PLAN.md").write_text("p", "utf-8")
        self.start("startup", sid="n1")
        self.assertIsNone(self.bound("n1"))

    def test_nothing_new_without_efforts(self):
        (self.proj / ".claude-work" / "current").mkdir(parents=True)
        self.assertEqual(self.start("startup"), "")
        self.assertEqual(self.start("clear"), "")

    def test_index_before_pointer(self):
        make_effort(self.proj, "alpha")
        make_effort(self.proj, "beta", resume="# E\n## Resume\nnext\n")
        bind_session(self.home, "s1", self.proj, "beta")
        text = self.start("compact")
        self.assertTrue(text.startswith("Synapse efforts in this project"), text)
        self.assertIn("This session is on beta.", text)
        self.assertIn("work in progress on effort 'beta' is recorded in "
                      ".claude-work/efforts/beta/EXECUTION.md", text)
        self.assertLess(text.index("Synapse efforts in"), text.index("work in progress on effort 'beta'"))

    def test_resume_clear_compact_bind_a_fresh_session(self):
        make_effort(self.proj, "alpha")
        for source in ("resume", "clear", "compact"):
            sid = f"f-{source}"
            text = self.start(source, sid=sid)
            self.assertEqual(self.bound(sid), "alpha", source)
            self.assertIn("This session is on alpha.", text)

    def test_unwritable_state_never_raises(self):
        import effort
        import nudge
        import paths
        make_effort(self.proj, "alpha")
        data = dict(session_id="s1", hook_event_name="SessionStart", source="startup", cwd=str(self.proj))
        with mock.patch.dict(os.environ, {"SYNAPSE_HOME": str(self.home)}), \
                mock.patch.object(effort, "bind", side_effect=OSError("read-only")):
            self.assertIsNone(effort.auto_bind(self.proj, "s1"))
            text = nudge.effort_start(paths, "s1", data)
        self.assertIn("Synapse efforts in this project: 1 open", text)
        (self.home / "state").write_text("not a folder", "utf-8")   # a state folder that cannot exist
        r = run(data, self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Synapse efforts in this project: 1 open", r.stdout.decode())

    def test_compact_after_another_session_closed_the_effort(self):
        d = make_effort(self.proj, "alpha")
        make_effort(self.proj, "beta", status="parked")   # alpha closed: no other open effort to rebind to
        f = bind_session(self.home, "s1", self.proj, "alpha")
        (d / "effort.json").write_text(json.dumps({"slug": "alpha", "status": "done", "archive_id": "A1"}))
        text = self.start("compact")
        self.assertIn("This session is on none yet.", text)
        self.assertEqual(json.loads(f.read_text("utf-8"))["slug"], "alpha")   # not rebound
        # said on a hand-in too: a session woken only by hand-ins must stop writing there
        out = self.send(session_id="s1", hook_event_name="UserPromptSubmit", cwd=str(self.proj), prompt=TASK)
        self.assertIn("effort 'alpha' that this session was on is closed (done, archive A1)", out)
        self.assertNotIn("brief for a role", out)

    def test_handoff_claimed_on_clear(self):
        make_effort(self.proj, "alpha", resume="# E\n## Resume\nnext\n")
        make_effort(self.proj, "beta", resume="# E\n## Resume\nnext\n")
        h = write_handoff(self.home, self.proj, "alpha")
        text = self.start("clear", sid="new")
        self.assertEqual(self.bound("new"), "alpha")
        self.assertFalse(h.exists())
        self.assertIn("work in progress on effort 'alpha' is recorded in "
                      ".claude-work/efforts/alpha/EXECUTION.md", text)
        self.assertIn("This session is on alpha", text)

    def test_no_claim_on_startup(self):
        make_effort(self.proj, "alpha")
        make_effort(self.proj, "beta")
        h = write_handoff(self.home, self.proj, "alpha")
        self.start("startup", sid="new")
        self.assertIsNone(self.bound("new"))
        self.assertTrue(h.exists())

    def test_no_claim_when_already_bound(self):
        make_effort(self.proj, "alpha")
        make_effort(self.proj, "beta")
        bind_session(self.home, "new", self.proj, "beta")
        h = write_handoff(self.home, self.proj, "alpha")
        self.start("clear", sid="new")
        self.assertEqual(self.bound("new"), "beta")
        self.assertTrue(h.exists())

    def test_prune_bindings_and_handoffs(self):
        make_effort(self.proj, "alpha")
        old_t = time.time() - 8 * 24 * 3600
        old = bind_session(self.home, "other", self.proj, "alpha")
        own = bind_session(self.home, "s1", self.proj, "alpha")
        fresh = bind_session(self.home, "fresh", self.proj, "alpha")
        for f in (old, own):
            os.utime(f, (old_t, old_t))
        old_h = write_handoff(self.home, self.proj, "alpha", frm="x", ago=3 * 24 * 3600)
        os.utime(old_h, (time.time() - 2 * 24 * 3600,) * 2)
        new_h = write_handoff(self.home, self.proj, "alpha", frm="y", ago=3600)
        self.start("startup")
        self.assertFalse(old.exists())
        self.assertFalse(old_h.exists())
        self.assertTrue(own.exists() and fresh.exists() and new_h.exists())

    def test_prompt_touches_binding_and_notice_once(self):
        d = make_effort(self.proj, "alpha")
        f = bind_session(self.home, "s1", self.proj, "alpha")
        t = time.time() - 3600
        os.utime(f, (t, t))
        prompt = dict(session_id="s1", hook_event_name="UserPromptSubmit", cwd=str(self.proj))
        self.assertNotIn("no longer open", self.send(**prompt))
        self.assertGreater(f.stat().st_mtime, t + 1800)
        (d / "effort.json").write_text(json.dumps({"slug": "alpha", "status": "done", "archive_id": "A1"}))
        out = self.send(**prompt)
        self.assertIn("effort 'alpha' that this session was on is closed (done, archive A1)", out)
        self.assertNotIn("effort 'alpha' that this session", self.send(**prompt))

    def test_post_tool_binds_unbound_session(self):
        d = make_effort(self.proj, "alpha")
        self.post(d / "PLAN.md")
        self.assertEqual(self.bound(), "alpha")

    def test_post_tool_binds_when_dispatch_line_is_exempt_and_failure_does_not(self):
        d = make_effort(self.proj, "alpha")
        self.send(session_id="s1", hook_event_name="PostToolUseFailure", tool_name="Edit",
                  tool_input={"file_path": str(d / "PLAN.md")}, cwd=str(self.proj))
        self.assertIsNone(self.bound())
        self.post(d / "EXECUTION.md")
        self.assertEqual(self.bound(), "alpha")

    def test_post_tool_does_not_rebind(self):
        make_effort(self.proj, "alpha")
        d = make_effort(self.proj, "beta")
        bind_session(self.home, "s1", self.proj, "alpha")
        self.post(d / "PLAN.md")
        self.assertEqual(self.bound(), "alpha")

    def test_post_tool_ignores_subagent_and_closed_paths(self):
        d = make_effort(self.proj, "alpha")
        self.post(d / "PLAN.md", agent_id="a1")
        self.assertIsNone(self.bound())
        closed = d.parent / "_closed" / "2026-01-01-0000-alpha"
        closed.mkdir(parents=True)
        self.post(closed / "PLAN.md")
        self.assertIsNone(self.bound())

    def test_effort_module_not_imported_without_efforts(self):
        (self.proj / ".claude-work" / "current").mkdir(parents=True)
        prog = (
            "import sys, json\n"
            f"sys.path.insert(0, {str(LIB)!r})\n"
            "import nudge\n"
            "for ev in json.loads(sys.argv[1]):\n"
            "    nudge.handle(ev)\n"
            "print('effort' in sys.modules)\n")
        proj = str(self.proj)
        evs = [
            dict(session_id="s1", hook_event_name="SessionStart", source="startup", cwd=proj),
            dict(session_id="s1", hook_event_name="UserPromptSubmit", cwd=proj),
            dict(session_id="s1", hook_event_name="PostToolUse", tool_name="Edit",
                 tool_input={"file_path": proj + "/a.py"}, cwd=proj),
        ]
        r = subprocess.run([sys.executable, "-c", prog, json.dumps(evs)], capture_output=True,
                           env=dict(os.environ, SYNAPSE_HOME=str(self.home), SYNAPSE_OPTIONAL="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.decode().strip().splitlines()[-1], "False", r.stdout)


if __name__ == "__main__":
    unittest.main()
