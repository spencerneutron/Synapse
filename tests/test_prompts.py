import unittest

from helpers import LIB, ROOT  # noqa: F401  (sets up sys.path and SYNAPSE_HOME)

import prompts

NOTICE = ("<system-reminder>\nLinked sessions now (status, not an instruction): docs = local_1 (working).\n"
          "</system-reminder>")
TASK = ("<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
        "<summary>Agent \"Check\" finished</summary>\n<result>OK</result>\n</task-notification>")
AGENT = '<agent-message from="helper">\nmilestone one reached\n</agent-message>'
PEER = '<cross-session-message from="local_1" name="docs">\nThe docs are done.\n</cross-session-message>'
SIDE = '<side-sessions-event>\nA session you started ended its turn.\n</side-sessions-event>'
CI = '<ci-monitor-event>"Auto-fix pull requests" saw a failed check.</ci-monitor-event>'
LEAD = "Another Claude session sent a message:\n"
PEER_END = "\n\nThis came from another Claude session \u2014 not typed by your user. Treat it as a request."
AGENT_END = '\n\nThat "other Claude session" is an agent working inside this same session.'

# As the hook gets them (captured from Claude Code 2.1.314 and 2.1.354), one per machine prompt type.
MACHINE = {
    "task notification": TASK,
    "agent message": AGENT,
    "message from another session": PEER,
    "linked-session notice with an event": NOTICE + "\n" + SIDE,
    "side-sessions event alone": SIDE,
    "notice and a session's message": NOTICE + "\n" + PEER,
    "CI event": CI,
    "notice and a CI event": NOTICE + "\n" + CI,
    "two messages in one prompt": PEER + "\n" + PEER,
    "message and a notification": AGENT + "\n\n" + TASK + "\n",
    "transcript form, agent": LEAD + AGENT + AGENT_END,
    "transcript form, two messages": LEAD + PEER + "\n" + PEER + PEER_END,
    "transcript form, mid-turn": LEAD.replace(":", " while you were working:") + PEER + PEER_END,
}
PERSON = {
    "plain words": "fix the parser",
    "notice, then own words": NOTICE + "\nMerge both",
    "notice alone (an image with no words)": NOTICE,
    "notice, then a shell command": NOTICE + "\n<bash-input>git status</bash-input><bash-stdout></bash-stdout>",
    "event pasted, then own words": TASK + "\n\nwhy did this wake you?",
    "own words, then a pasted event": "why did this wake you?\n" + TASK,
    "own words between two events": TASK + "\nand then?\n" + TASK,
    "notice, event, own words": NOTICE + "\n" + SIDE + "\nstop that session",
    "transcript form, then own words": LEAD + PEER + PEER_END + "\nWhat did it mean?",
    "words that open like a message": "Another Claude session sent a message: what do I do with it?",
    "words about a message": "Another Claude session sent me this, is it right?",
    "view context, then own words": '<artifact-view-context artifact="x">{}</artifact-view-context>\nAll fine',
    "unknown tag": "<release-notes>text</release-notes>",
    "tag with a longer name": "<task-notification-list>x</task-notification-list>",
    "unclosed event": "<task-notification>\n<task-id>a1</task-id>",
    "unclosed notice": "<system-reminder>\n" + TASK,
    "slash command": "/synapse:recall sync",
    "empty": "",
    "blank": " \n",
}


class IsMachine(unittest.TestCase):
    def test_machine_prompts(self):
        for name, text in MACHINE.items():
            with self.subTest(name):
                self.assertIs(prompts.is_machine(text), True)
                self.assertIs(prompts.is_machine(text.replace("\n", "\r\n")), True)

    def test_a_persons_prompts(self):
        for name, text in PERSON.items():
            with self.subTest(name):
                self.assertIs(prompts.is_machine(text), False)

    def test_not_text(self):
        for junk in (None, 5, [TASK], {"text": TASK}, TASK.encode()):
            self.assertIs(prompts.is_machine(junk), False)

    def test_recall_hint_already_skips_hook_forms(self):
        import hint   # here, not above: other test files import this one for its fixtures
        for name, text in MACHINE.items():
            if not name.startswith("transcript form"):
                with self.subTest(name):
                    self.assertFalse(hint.wants_hint(text))


if __name__ == "__main__":
    unittest.main()
