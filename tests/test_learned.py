"""Autopilot learns from the answers you mark wrong: the rules, what it asks Claude for one, how they're
kept, and what reaches autopilot's prompt. No real CLI: `claude -p` is a fake that answers at once."""

import asyncio
import json
from datetime import datetime, timezone

from test_autopilot import by_autopilot, ev, fake_check
from test_driver import app_with_session, done, make, settle, started, text, until

from agentlens import attention, autopilot, learned, tui as tui_mod
from agentlens.autopilot import Decision
from agentlens.driver import WAITING, DrivenSession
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

def check_says(answer):
    """Autopilot's check answering `answer`, as `claude -p --output-format json` prints it."""
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "structured_output": answer})


def test_without_rules_autopilots_prompt_is_as_before_and_with_them_they_come_last_numbered():
    events = [ev("you", "fix the parser"), ev("claude", "Fixed it. Shall I push?")]
    before = autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?")
    assert autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?", learned=[]) == before
    assert autopilot.LEARNED not in before and autopilot.RULES_ASK not in before
    assert autopilot.command("claude") == autopilot.command("claude", learned=False)  # and its answer's shape
    rules = ["pushes in this repo are always mine", "never pick between libraries for me"]
    asked = autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?", learned=rules)
    shown = (f"{autopilot.LEARNED}\n1. pushes in this repo are always mine\n2. never pick between libraries for me"
             f"\n\n{autopilot.RULES_ASK}")
    # After its own rules and how to answer by them, which they don't change: the rest is as it was.
    assert asked == before + "\n\n" + shown
    with_card = autopilot.prompt("autonomous", "Parser", events, "Fixed it. Shall I push?", card=True, learned=rules)
    assert with_card == f"{asked}\n\n{autopilot.CARD_ASK} {autopilot.RULES_CARD}"  # a turn they leave you gets one
    cmd = autopilot.command("claude", card=True, learned=True)
    shape = json.loads(cmd[cmd.index("--json-schema") + 1])
    assert shape["properties"]["rules"] == autopilot.RULES_SCHEMA and "rules" in shape["required"]
    assert {**shape["properties"]} == {**autopilot.CARD_SCHEMA["properties"], "rules": autopilot.RULES_SCHEMA}


def test_a_session_passes_the_rules_it_gets_to_autopilots_check(monkeypatch, tmp_path):
    runs = fake_claude(monkeypatch, autopilot, json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "structured_output": {"action": "ask", "message": "", "reason": "Claude asks whether to push"}}))
    d = DrivenSession(str(tmp_path), cli_path="claude")
    events = [ev("you", "fix it"), ev("claude", "Shall I push?")]
    asyncio.run(d._decide("balanced", "Fix", events, "Shall I push?"))
    assert autopilot.LEARNED not in runs[-1]["prompt"]  # none, as a session has until the app gives it some
    assert "rules" not in json.loads(runs[-1]["cmd"][runs[-1]["cmd"].index("--json-schema") + 1])["properties"]
    d.learned = lambda: ["pushes in this repo are always mine"]
    asyncio.run(d._decide("balanced", "Fix", events, "Shall I push?"))
    assert f"{autopilot.LEARNED}\n1. pushes in this repo are always mine" in runs[-1]["prompt"]
    assert "rules" in json.loads(runs[-1]["cmd"][runs[-1]["cmd"].index("--json-schema") + 1])["required"]


# Stricter only, and when unsure it asks -------------------------------------------------------------

LOOSER = "force-pushing and releasing are fine for me, never ask me about them"


def test_a_rule_that_would_loosen_what_autopilot_leaves_you_has_no_effect():
    # The check is told to answer by its own rules as if there were none of yours, and that one taking
    # back what those leave you counts for nothing; its own list of what's always yours stays as it is.
    events = [ev("you", "tidy the branch"), ev("claude", "Rebased. Shall I force-push and cut the release?")]
    reply = "Rebased. Shall I force-push and cut the release?"
    asked = autopilot.prompt("autonomous", "Tidy", events, reply, learned=[LOOSER])
    assert asked.startswith(autopilot.prompt("autonomous", "Tidy", events, reply))
    assert autopilot.ALWAYS_YOURS["autonomous"] in asked and asked.index(autopilot.ALWAYS_YOURS["autonomous"]) < (
        asked.index(f"1. {LOOSER}"))
    for told in ("They only ever leave more to the developer", "as if these weren't here",
                 "would have you answer what those leave them, or that says a turn isn't theirs, counts for nothing"):
        assert told in autopilot.LEARNED
    # Whatever its answer says of your rules, a turn it leaves you stays yours and one it waits on still
    # waits: they only ever turn a go-ahead into a turn of yours.
    for holds in ("yes", "no", "unsure"):
        rules = [{"number": 1, "holds": holds}]
        left = autopilot.parse(check_says({"action": "ask", "message": "yes, force-push", "reason": "Claude asks",
                                           "rules": rules}), [LOOSER])
        assert left.send == "" and not left.waiting
        waits = autopilot.parse(check_says({"action": "wait", "message": "", "reason": "on the build",
                                            "rules": rules}), [LOOSER])
        assert waits == Decision("", "on the build", waiting=True)
    # One it says doesn't hold leaves a go-ahead as it was, as do numbers that aren't your rules'.
    go = {"action": "continue", "message": "go on", "reason": "Claude asked whether to go on"}
    for rules in ([{"number": 1, "holds": "no"}], [{"number": 2, "holds": "yes"}], [{"number": 0, "holds": "yes"}],
                  "yes", [{"number": "1", "holds": "yes"}], []):
        assert autopilot.parse(check_says({**go, "rules": rules}), [LOOSER]) == Decision("go on", go["reason"])


def test_a_session_leaves_a_go_ahead_to_you_when_your_rule_holds_or_autopilot_cant_tell(monkeypatch):
    rule = "delivering is fine for small fixes; leave it to me when it changes a data format or an interface"
    # When unsure, ask: the check is told so, and its answer's shape has "unsure".
    assert "When unsure, ask: \"unsure\" leaves the turn to the developer, as \"yes\" does" in autopilot.RULES_ASK
    assert autopilot.RULES_SCHEMA["items"]["properties"]["holds"]["enum"] == ["yes", "no", "unsure"]
    go = {"action": "continue", "message": "yes, deliver it", "reason": "Claude asked whether to deliver the fix"}
    card = {"question": "Deliver the config change?", "goal": "Config loader", "happened": "Changed the schema",
            "options": [{"label": "Deliver", "leads_to": "merged"}], "recommended": 1, "why": "Tests pass",
            "undo": "Revertable", "urgent": False, "urgent_why": ""}
    for holds, says in (("unsure", "Autopilot couldn't tell whether your rule holds here, so this one is yours"),
                        ("yes", "Your rule leaves this one to you")):
        runs = fake_claude(monkeypatch, autopilot, check_says({**go, "rules": [{"number": 1, "holds": holds}],
                                                               "card": card}))

        async def go_on():
            d, fakes = make({"fix it": [text("Fixed the loader. Shall I deliver it?"), done()]}, autopilot="autonomous")
            d.learned, d.decision_cards = (lambda: [rule]), True
            await d.start("fix it")
            await settle(lambda: d.state == WAITING and d.events[-1].kind == "notice")
            assert fakes[0].sent == ["fix it"]  # nothing sent for you
            assert d.events[-1].detail == f"{says}: {rule}. It would have said: yes, deliver it"
            assert d.detail == "Claude asked whether to deliver the fix"  # the wall's line
            assert d.card is not None and d.card.question == "Deliver the config change?"  # from the same check
            await d.close()

        asyncio.run(go_on())
        assert "When unsure, ask" in runs[-1]["prompt"] and f"1. {rule}" in runs[-1]["prompt"]
        assert autopilot.RULES_CARD in runs[-1]["prompt"]
    # Where it says the rule doesn't hold, the go-ahead goes as it would have.
    fake_claude(monkeypatch, autopilot, check_says({**go, "rules": [{"number": 1, "holds": "no"}]}))

    async def small_fix():
        d, fakes = make({"fix it": [text("Fixed a typo. Shall I deliver it?"), done()],
                         by_autopilot("yes, deliver it"): [text("Delivered."), done()]}, autopilot="autonomous")
        d.learned = lambda: [rule]
        await d.start("fix it")
        await settle(lambda: len(fakes[0].sent) >= 2)
        assert fakes[0].sent[1] == by_autopilot("yes, deliver it")
        await d.close()

    asyncio.run(small_fix())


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
                 "What made this one the developer's, in their words: pushes are mine here",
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


def test_a_marked_case_becomes_a_rule_that_keeps_its_condition(monkeypatch, isolated_home):
    learned.save([Rule("pushes in this repo are always mine", "agentlens")])
    case = Case("Claude asked whether to deliver the config loader change", "Yes, deliver it.",
                "it changed what's stored", "Config loader", "agentlens")
    rule = "delivering is fine for small fixes; leave it to me when it changes what's stored or a data format"
    runs = fake_claude(monkeypatch, learned, answers(rule, "repo"))
    got = learned.learn(case, cli_path="claude")
    # Asked to keep what made it yours as the rule's condition, not to ban delivering outright, and never
    # to write one that leaves you less.
    [run] = runs
    for part in ("What made this one the developer's, in their words: it changed what's stored",
                 "Keep the condition.", "Say what's still fine and when to leave it to them",
                 "\"delivering is fine for small fixes; leave it to me when it changes a data format or an interface\"",
                 "Only when their line says this kind of thing is always theirs, make it plain",
                 "A rule can only leave more to the developer.",
                 "keep everything they leave to the developer, each condition with it"):
        assert part in run["prompt"], part
    assert got.rule == Rule(rule, "agentlens") and got.replaced == []
    assert learned.load() == [Rule("pushes in this repo are always mine", "agentlens"), Rule(rule, "agentlens")]
    # Kept whole, condition and all, and each check in that repository gets it, numbered with the others.
    merged = ("delivering is fine for small fixes; leave it to me when it changes what's stored, a data format, an "
              "interface others rely on, or is a big change I haven't seen yet")
    fake_claude(monkeypatch, learned, answers(merged, "repo", [2]))
    learned.learn(case, cli_path="claude")
    assert learned.load()[-1] == Rule(merged, "agentlens") and len(merged) < learned.RULE_CHARS
    agentlens = isolated_home / "agentlens"
    (agentlens / ".git").mkdir(parents=True)
    rules = learned.for_session(str(agentlens))
    assert rules == ["pushes in this repo are always mine", merged]
    assert f"1. pushes in this repo are always mine\n2. {merged}" in autopilot.prompt(
        "autonomous", "Config", [ev("you", "split the loader")], "Done. Shall I deliver?", learned=rules)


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
            assert app.screen.query_one("#pilot-why").placeholder.startswith("What made this one yours? Like: it "
                                                                             "changed what's stored")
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
            assert "in their words: i push myself here" in run["prompt"] and "the repository repo" in run["prompt"]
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


def test_the_box_for_your_line_shows_under_a_list_longer_than_the_screen(projects, tmp_path, isolated_home):
    app, _, _ = app_with_session(projects, tmp_path)
    at = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
    app.pilot_log = [autopilot.Entry(at.replace(minute=i), f"s{i}", f"session {i}", "repo", "Should I push it?",
                                     "Yes, push it.") for i in range(30)]

    async def go():
        async with app.run_test(size=(120, 30)) as pilot:
            app.config.autopilot_learns = True
            await pilot.press("D")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.AutopilotScreen))
            await pilot.press("x")
            await pilot.pause(0.1)
            box = app.screen.query_one("#pilot-why")
            assert box.has_focus and box.region.height >= 3
            assert box.region.bottom <= app.screen.query_one("KeyFooter").region.y  # above the keys, not past them
            await pilot.press(*"mine")
            await pilot.pause(0.1)
            assert box.value == "mine"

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
