"""Autopilot learns from the answers you mark wrong: the rules, what it asks Claude for one, how they're
kept, and what reaches autopilot's prompt. No real CLI: `claude -p` is a fake that answers at once."""

import asyncio
import json
from datetime import datetime, timezone

from test_autopilot import by_autopilot, ev, fake_check
from test_driver import app_with_session, done, started, text, until

from agentlens import attention, autopilot, learned, tui as tui_mod
from agentlens.autopilot import Decision
from agentlens.driver import DrivenSession
from agentlens.learned import Case, Rule
from agentlens.tui_learned import LearnedScreen
from agentlens.tui_settings import SettingsScreen

CASE = Case("Claude asked whether to push the fix", "Yes, push it.", "pushes are mine here", "Parser", "agentlens")


def answers(rule, scope="repo", replaces=()):
    """What Claude says to a case, as `claude -p --output-format json` prints it."""
    return json.dumps({"type": "result", "subtype": "success", "is_error": False,
                       "structured_output": {"rule": rule, "scope": scope, "replaces": list(replaces)}})


def fake_claude(monkeypatch, module, *outputs, meanwhile=lambda: None):
    """`claude -p` run by `module`, answering `outputs` in turn; `meanwhile` happens while it runs, as you might
    change a rule then. Returns what each run was given: its command, its prompt and where it ran."""
    runs = []

    class Done:
        returncode, stderr = 0, ""

    def run(cmd, **kwargs):
        runs.append({"cmd": cmd, "prompt": kwargs.get("input", ""), "cwd": kwargs.get("cwd")})
        meanwhile()
        done = Done()
        done.stdout = outputs[min(len(runs), len(outputs)) - 1]
        return done

    monkeypatch.setattr(module.subprocess, "run", run)
    return runs


# The rules autopilot gets ------------------------------------------------------------------------

def test_without_rules_autopilots_prompt_is_as_before_and_with_them_they_come_after_its_own():
    events = [ev("you", "fix the parser"), ev("claude", "Fixed it. Shall I push?")]
    before = autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?")
    assert autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?", learned=[]) == before
    assert autopilot.LEARNED not in before
    rules = ["pushes in this repo are always mine", "never pick between libraries for me"]
    asked = autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?", card=True, learned=rules)
    shown = f"{autopilot.LEARNED}\n- pushes in this repo are always mine\n- never pick between libraries for me"
    assert shown in asked
    # After its own rules, which they can say otherwise than, and before how to answer.
    assert asked.index(autopilot.ALWAYS_YOURS["autonomous"]) < asked.index(shown) < asked.index("Answer with action")
    assert asked.replace("\n\n" + shown, "") == autopilot.prompt("autonomous", "Parser", events,
                                                                  "Fixed it. Shall I push?", card=True)


def test_a_session_passes_the_rules_it_gets_to_autopilots_check(monkeypatch, tmp_path):
    runs = fake_claude(monkeypatch, autopilot, json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "structured_output": {"action": "ask", "message": "", "reason": "Claude asks whether to push"}}))
    d = DrivenSession(str(tmp_path), cli_path="claude")
    events = [ev("you", "fix it"), ev("claude", "Shall I push?")]
    asyncio.run(d._decide("balanced", "Fix", events, "Shall I push?"))
    assert autopilot.LEARNED not in runs[-1]["prompt"]  # none, as a session has until the app gives it some
    d.learned = lambda: ["pushes in this repo are always mine"]
    asyncio.run(d._decide("balanced", "Fix", events, "Shall I push?"))
    assert f"{autopilot.LEARNED}\n- pushes in this repo are always mine" in runs[-1]["prompt"]


def test_a_session_gets_the_rules_only_while_learning_is_on_and_only_its_repositorys(projects, tmp_path):
    app, folder, _ = app_with_session(projects, tmp_path)
    learned.save([Rule("never pick between libraries for me"), Rule("pushes are mine", "repo"),
                  Rule("deploys are mine", "elsewhere")])

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder)
            assert app.config.autopilot_learns is False  # off unless you turn it on
            assert driven.learned() == []
            app.change_setting("autopilot_learns", True)
            assert driven.learned() == ["never pick between libraries for me", "pushes are mine"]

    asyncio.run(go())


# Learning a rule -----------------------------------------------------------------------------------

def test_a_marked_case_turns_into_a_rule_in_place_of_those_it_merges(monkeypatch, isolated_home):
    learned.save([Rule("always run the tests before pushing"), Rule("pushes are mine", "agentlens"),
                  Rule("never pick between libraries for me")])
    runs = fake_claude(monkeypatch, learned, answers("pushes in this repo are always mine", "repo", [2]))
    got = learned.learn(CASE, cli_path="claude")
    assert got.rule == Rule("pushes in this repo are always mine", "agentlens")
    assert got.replaced == [Rule("pushes are mine", "agentlens")] and got.dropped == []
    assert learned.load() == [Rule("always run the tests before pushing"), Rule("never pick between libraries for me"),
                              Rule("pushes in this repo are always mine", "agentlens")]
    kept = learned.path().read_text(encoding="utf-8")
    assert kept.startswith("# What autopilot learned") and "\n[agentlens] pushes in this repo are always mine\n" in kept
    # What it asked: the case, and the rules there were, numbered, through your claude with no tools, in
    # autopilot's own empty folder, under its name so the wall leaves the run off.
    [run] = runs
    for part in ("Session: Parser, in the repository agentlens", "Claude asked whether to push the fix",
                 "What autopilot answered for them: Yes, push it.",
                 "What the developer says it should have done: pushes are mine here",
                 "1. always run the tests before pushing\n2. pushes are mine  (only in agentlens)\n3. never pick"):
        assert part in run["prompt"]
    cmd = run["cmd"]
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("-n") + 1] == autopilot.SESSION_NAME
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == learned.SCHEMA
    assert run["cwd"] == autopilot.workdir()
    # One for every session, given the same as one there is: it merges, and stays one.
    fake_claude(monkeypatch, learned, answers("never pick between libraries for me", "everywhere", [2]))
    assert learned.learn(CASE, cli_path="claude").rule == Rule("never pick between libraries for me")
    assert learned.load()[-1] == Rule("never pick between libraries for me") and len(learned.load()) == 3


def test_a_rule_you_change_while_it_learns_stays_as_you_left_it(monkeypatch, isolated_home):
    learned.save([Rule("always run the tests first"), Rule("pushes are mine", "agentlens")])
    fake_claude(monkeypatch, learned, answers("pushes in this repo are always mine", "repo", [2]),
                meanwhile=lambda: learned.change(Rule("always run the tests first"), Rule("run the tests first")))
    learned.learn(CASE, cli_path="claude")
    assert learned.load() == [Rule("run the tests first"), Rule("pushes in this repo are always mine", "agentlens")]


def test_what_it_cant_use_from_claude_changes_nothing(monkeypatch, isolated_home):
    learned.save([Rule("pushes are mine")])
    for output in (json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "out of credit"}),
                   answers("   "), json.dumps({"type": "result", "subtype": "success", "structured_output": None})):
        fake_claude(monkeypatch, learned, output)
        try:
            learned.learn(CASE, cli_path="claude")
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"learned from {output}")
    assert learned.load() == [Rule("pushes are mine")]
    # Numbers that aren't rules' are left out; a rule too long is cut short.
    rule, replaced = learned.parse(answers("x" * 500, "repo", [0, 1, 7, "2"]), [Rule("pushes are mine")], "")
    assert rule == Rule("x" * learned.RULE_CHARS) and replaced == [Rule("pushes are mine")]


def test_the_list_stays_short(monkeypatch, isolated_home):
    learned.save([Rule(f"rule {n}") for n in range(learned.MOST)])
    fake_claude(monkeypatch, learned, answers("one more", "everywhere"))
    got = learned.learn(CASE, cli_path="claude")
    assert got.dropped == [Rule("rule 0")]  # the oldest
    assert learned.load() == [*(Rule(f"rule {n}") for n in range(1, learned.MOST)), Rule("one more")]
    learned.save([Rule(f"rule {n}") for n in range(learned.MOST + 5)])  # however many you write in the file
    assert len(learned.load()) == learned.MOST and learned.load()[0] == Rule("rule 5")
    # Its prompt asks it to merge when the list is full.
    assert f"with {learned.MOST} rules there already" in learned.prompt(CASE, [])


def test_the_file_reads_as_you_write_it(isolated_home):
    learned.path().parent.mkdir(parents=True, exist_ok=True)
    learned.path().write_text("# a note\n\n[agentlens] pushes are mine\n- never pick for me\n[everywhere] ask first\n"
                              "[ ]  \n[agentlens]   pushes are mine\n", encoding="utf-8")
    assert learned.load() == [Rule("pushes are mine", "agentlens"), Rule("never pick for me"), Rule("ask first")]
    assert learned.for_session(str(isolated_home / "elsewhere")) == ["never pick for me", "ask first"]
    agentlens = isolated_home / "agentlens"
    (agentlens / ".git").mkdir(parents=True)
    worktree = agentlens / ".claude" / "worktrees" / "fix"
    assert learned.for_session(str(worktree)) == ["pushes are mine", "never pick for me", "ask first"]
    # Changed where it was, deleted, added at the end; changed to one there is, it's that one.
    rules = learned.change(Rule("never pick for me"), Rule("never pick between libraries for me"))
    assert rules[1] == Rule("never pick between libraries for me")
    assert learned.change(Rule("ask first"), None) == rules[:2]
    assert learned.change(None, Rule("deploys are mine", "agentlens"))[-1] == Rule("deploys are mine", "agentlens")
    assert learned.change(Rule("deploys are mine", "agentlens"), Rule("pushes are mine", "agentlens")) == rules[:2]
    assert learned.change(rules[0], rules[0]) == rules[:2]


def test_your_line_is_kept_with_the_mark_and_taking_the_mark_back_drops_it(isolated_home):
    at = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
    attention.mark("s@1", attention.WRONG, True, answered=at, why="pushes are mine")
    attention.mark("s@2", attention.WRONG, True, answered=at)
    attention.mark("s@3", attention.WRONG, True, answered=at, why="ask me first")
    attention.mark("s@3", attention.WRONG, False, answered=at)
    attention.mark("a1", attention.REVERTED, True)
    assert learned.why_marked(attention.load()) == {"s@1": "pushes are mine", "s@2": "", "s@3": ""}


# In the app ------------------------------------------------------------------------------------------

def test_marking_an_answer_wrong_with_a_line_teaches_it_a_rule_you_can_change_and_delete(
        projects, tmp_path, isolated_home, monkeypatch):
    app, folder, _ = app_with_session(projects, tmp_path, {
        "go": [text("Fixed parser.py. Should I push it?"), done()],
        by_autopilot("Yes, push it."): [text("Pushed."), done()]})
    app.decide, _ = fake_check(Decision("Yes, push it.", "Claude asked whether to push the fix"),
                               Decision("", "Claude pushed the fix"))
    runs = fake_claude(monkeypatch, learned, answers("pushes in this repo are always mine", "repo"))

    def answer():
        return app.screen.query_one("#pilot-answers").get_option_at_index(0).prompt.plain

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            app.config.autopilot, app.config.cli_path = "balanced", "claude"
            await started(app, pilot, folder, "go")
            await until(pilot, lambda: len(app.pilot_log) == 2)
            # Turned on in the settings, under Experimental.
            await pilot.press("comma")
            await until(pilot, lambda: isinstance(app.screen, SettingsScreen))
            box = app.screen.query_one("#set-autopilot-learns")
            assert box.value is False
            box.value = True
            await pilot.pause(0.1)
            assert app.config.autopilot_learns and "autopilot_learns: true" in app.config.path.read_text("utf-8")
            await pilot.press("escape", "D")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.AutopilotScreen))
            assert "autopilot learns a rule from it" in app.screen.query_one("#pilot-head").content.plain
            # x asks for a line first; Esc leaves the answer as it was.
            await pilot.press("x")
            await pilot.pause(0.1)
            assert app.screen.query_one("#pilot-why").display
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert isinstance(app.screen, tui_mod.AutopilotScreen) and "marked this wrong" not in answer()
            await pilot.press("x")
            await pilot.pause(0.1)
            await pilot.press(*"i push myself here", "enter")
            await until(pilot, lambda: learned.load() != [])
            assert "✗ you marked this wrong: i push myself here" in answer()
            [mark] = [e for e in attention.load() if e["kind"] == attention.MARKED]
            assert mark["on"] and mark["why"] == "i push myself here"
            [run] = runs
            assert "Claude asked whether to push the fix" in run["prompt"] and "Yes, push it." in run["prompt"]
            assert "should have done: i push myself here" in run["prompt"] and "the repository repo" in run["prompt"]
            assert learned.load() == [Rule("pushes in this repo are always mine", "repo")]
            await until(pilot, lambda: app.jobs.get("learn-1") is None)
            # L lists them; Enter changes the one you're on, x deletes it.
            await pilot.press("L")
            await until(pilot, lambda: isinstance(app.screen, LearnedScreen))
            listing = app.screen.query_one("#learned-list")
            assert listing.get_option_at_index(0).prompt.plain == "pushes in this repo are always mine  in repo only"
            assert "Every autopilot check gets the ones for its session" in app.screen.query_one("#learned-head").content.plain
            await pilot.press("enter")
            await pilot.pause(0.1)
            edit = app.screen.query_one("#learned-edit")
            assert edit.display and edit.value == "[repo] pushes in this repo are always mine"
            edit.value = "[repo] pushes and merges here are mine"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert learned.load() == [Rule("pushes and merges here are mine", "repo")]
            assert listing.get_option_at_index(0).prompt.plain.startswith("pushes and merges here are mine")
            await pilot.press("n", *"never pick", "enter")
            await pilot.pause(0.1)
            assert learned.load()[-1] == Rule("never pick")
            await pilot.press("x")  # on the one just written
            await pilot.pause(0.1)
            assert learned.load() == [Rule("pushes and merges here are mine", "repo")]
            # Enter alone only marks it: nothing goes to Claude.
            await pilot.press("escape", "x")  # the mark taken back: the rule stays, and a toast says so
            await pilot.pause(0.1)
            assert "marked this wrong" not in answer() and learned.load() != []
            assert any(n.title == "Mark taken back" for n in app._notifications)
            await pilot.press("x", "enter")
            await pilot.pause(0.2)
            assert answer().endswith("✗ you marked this wrong") and len(runs) == 1

    asyncio.run(go())


def test_with_learning_off_x_marks_at_once_and_the_rules_say_its_off(projects, tmp_path, isolated_home, monkeypatch):
    app, folder, _ = app_with_session(projects, tmp_path, {
        "go": [text("Should I go on?"), done()], by_autopilot("Yes."): [text("Done."), done()]})
    app.decide, _ = fake_check(Decision("Yes.", "Claude asked whether to go on"), Decision("", "Claude is done"))
    runs = fake_claude(monkeypatch, learned, answers("never"))

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            app.config.autopilot = "balanced"
            await started(app, pilot, folder, "go")
            await until(pilot, lambda: len(app.pilot_log) == 2)
            await pilot.press("D", "x")
            await pilot.pause(0.1)
            assert not app.screen.query_one("#pilot-why").display
            assert "✗ you marked this wrong" in app.screen.query_one("#pilot-answers").get_option_at_index(0).prompt.plain
            assert "learns a rule" not in app.screen.query_one("#pilot-head").content.plain
            await pilot.press("L")
            await until(pilot, lambda: isinstance(app.screen, LearnedScreen))
            head = app.screen.query_one("#learned-head").content.plain
            assert head.startswith("What autopilot learned") and "Off: autopilot's checks don't get these" in head
            assert "None yet." in head and runs == []

    asyncio.run(go())
