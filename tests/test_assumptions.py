"""Assume and flag: what the sessions agentlens runs are told, the assumptions read from their replies, a goal's
lead answering what can be undone, and the review of them. No real CLI: a fake Claude Code says what it's given."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from claude_agent_sdk import ResultMessage
from conftest import plain
from test_coordinator import Panes, Prefixes, tasks
from test_driver import app_with_session, done, started, text, until
from textual.widgets import Checkbox

from agentlens import assumptions, attention, config as config_mod, coordinator, decisions
from agentlens.assumptions import CHANGED, FINE, OPEN, Book
from agentlens.driver import BACKGROUND, WAITING, DrivenSession
from agentlens.tui import DecisionsScreen
from agentlens.tui_settings import SettingsScreen

REPLY = """Added the cache, and its tests pass.

**Assumptions:**
- Kept the cache in memory rather than on disk
- Named the setting `cache_minutes`, not `cache_ttl`
"""
IN_MEMORY = "Kept the cache in memory rather than on disk"
NAMED = "Named the setting `cache_minutes`, not `cache_ttl`"


# What they're told ---------------------------------------------------------------------------

def test_what_a_session_is_told_goes_after_claude_codes_system_prompt_and_the_leads_instructions():
    d = DrivenSession("D:/work/demo", cli_path="claude")
    assert d.options().system_prompt == {"type": "preset", "preset": "claude_code"}  # as without it
    d.instructions = lambda: ["Decide what can be undone.", ""]
    assert d.options().system_prompt == {"type": "preset", "preset": "claude_code",
                                         "append": "Decide what can be undone."}
    d.options_extra = {"system_prompt": {"type": "preset", "preset": "claude_code", "append": "You lead."}}
    assert d.options().system_prompt["append"] == "You lead.\n\nDecide what can be undone."
    assert d.options_extra["system_prompt"]["append"] == "You lead."  # read each start, never added up


def test_the_instruction_reaches_the_sessions_system_prompt_only_when_on(projects, tmp_path):
    scripts = Prefixes({"hi": [text("Hello."), done()], "Split the parser": [text("I'll plan it."), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            first = await started(app, pilot, folder, prompt="hi")
            assert fakes[0].options.system_prompt == {"type": "preset", "preset": "claude_code"}

            app.change_setting("assume_and_flag", True)
            await started(app, pilot, folder, prompt="hi")
            assert fakes[1].options.system_prompt["append"] == assumptions.INSTRUCTION
            # One that was running already gets it the next time its Claude Code starts, which reads it then.
            assert first.options().system_prompt["append"] == assumptions.INSTRUCTION

            # A goal's lead gets its own version after its instructions, not the sessions'.
            app.config.coordinator = True
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            assert fakes[2].options.system_prompt["append"] == (
                f"{coordinator.INSTRUCTIONS}\n\n{coordinator.LEAD_ASSUMES}")

            # Decision cards' instruction is its own: each switches on and off alone.
            app.change_setting("decision_cards", True)
            assert first.options().system_prompt["append"] == f"{assumptions.INSTRUCTION}\n\n{decisions.INSTRUCTION}"
            app.change_setting("assume_and_flag", False)
            assert first.options().system_prompt["append"] == decisions.INSTRUCTION
            app.change_setting("decision_cards", False)
            assert first.options().system_prompt == {"type": "preset", "preset": "claude_code"}
            assert lead.options().system_prompt["append"] == coordinator.INSTRUCTIONS
            await first.close()
            await lead.close()

    asyncio.run(go())


def test_the_instruction_gives_the_shape_the_parser_reads():
    # Its own example, filled in, reads back; and "none" is none.
    shape = assumptions.INSTRUCTION.split("in exactly this shape", 1)[1]
    assert "Assumptions:\n- <" in shape and assumptions.parse(shape.replace("<", "").replace(">", "")) == [
        "what you chose, and the alternative you passed over"]
    assert "can't easily be undone" in assumptions.INSTRUCTION and "AskUserQuestion" in assumptions.INSTRUCTION
    assert assumptions.parse(f'Done.\n\n{assumptions.HEADING}: {assumptions.NONE}') == []


# Reading them from a reply ----------------------------------------------------------------------

@pytest.mark.parametrize("reply, found", [
    (REPLY, [IN_MEMORY, NAMED]),
    ("Done.\n\nAssumptions:\n- One\n- Two", ["One", "Two"]),
    ("Done.\n\n## Assumptions\n1. Used YAML over TOML\n2) Named it Book\n\nThat's all.",
     ["Used YAML over TOML", "Named it Book"]),
    ("Done.\n\n**Assumptions**:\n* Kept **both** flags\n  as aliases, for now", ["Kept both flags as aliases, for now"]),
    ("Done.\n\nAssumptions: kept the old names", ["kept the old names"]),
    ("Done.\n\nAssumptions: none", []),
    ("Done.\n\nAssumptions: None.", []),
    ("Done.\n\nAssumptions:\n- none", []),
    ("Assumptions aside, it works.", []),  # a sentence, not the list
    ("No list here.", []),
    ("", []),
    # The last list is the report's: one quoted earlier isn't.
    ("Assumptions:\n- Old one\n\nThen more work.\n\nAssumptions:\n- New one", ["New one"]),
])
def test_assumptions_parse_from_a_reply(reply, found):
    assert assumptions.parse(reply) == found


def test_a_leads_assumption_says_which_task_it_answered():
    assert assumptions.of_task("Task 2: told it to keep one file") == (2, "told it to keep one file")
    assert assumptions.of_task("task 3 - kept the old names") == (3, "kept the old names")
    assert assumptions.of_task("Split by format, not by stage") == (0, "Split by format, not by stage")


# Keeping them -----------------------------------------------------------------------------------

def test_assumptions_are_kept_once_each_with_what_you_said_and_counted(tmp_path):
    book = Book(tmp_path / "assumptions.json")
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    book.add(["Used YAML"], session_id="s0", title="Old", at=yesterday)
    made = book.add([IN_MEMORY, NAMED], session_id="s1", title="Cache", where="agentlens", cwd="D:/work/demo")
    assert [a.text for a in made] == [IN_MEMORY, NAMED] and all(a.status == OPEN for a in made)
    # A later report that lists one again doesn't make it twice; another session's alike one is its own.
    assert book.add(["kept the cache in memory, rather than on disk."], session_id="s1", title="Cache") == []
    assert len(book.add([IN_MEMORY], session_id="s2", title="Other")) == 1

    book.decide(made[0].id, FINE)
    book.decide(made[1].id, CHANGED, "cache_ttl after all ")
    assert book.get(made[1].id).change == "cache_ttl after all" and book.get(made[1].id).decided is not None
    assert [a.title for a in book.to_review()] == ["Old", "Other"]
    counts = book.counts()
    assert (counts.made, counts.changed, counts.fine, counts.open) == (4, 1, 1, 2)
    today = book.counts(since=datetime.now(timezone.utc) - timedelta(hours=1))
    assert (today.made, today.changed, today.fine, today.open) == (3, 1, 1, 1)

    again = Book.load(tmp_path / "assumptions.json")  # as a restart reads them
    assert [(a.text, a.status, a.cwd, a.at) for a in again.items] == [(a.text, a.status, a.cwd, a.at)
                                                                       for a in book.items]
    # Once you've said what it is, the same assumption made again is a new one to review.
    assert len(again.add([IN_MEMORY], session_id="s1", title="Cache")) == 1


def test_what_change_this_sends_says_what_was_assumed_and_what_you_want(tmp_path):
    book = Book(tmp_path / "assumptions.json")
    [own] = book.add([IN_MEMORY], session_id="s1", title="Cache")
    [answered] = book.add(["told it to keep the old names"], session_id="lead", title="Parser", goal="g1", task=2,
                          by_lead=True)
    assert assumptions.change_message(own, "on disk") == f"You assumed: {IN_MEMORY}\nChange that: on disk"
    assert "undo it, and ask me" in assumptions.change_message(own, "  ")
    told = assumptions.change_message(answered, "rename them")
    assert told.startswith("You answered task 2 (Parser) yourself, assuming: told it to keep the old names")
    assert "Change that: rename them" in told and "Pass it on" in told


# A goal's lead ----------------------------------------------------------------------------------

@pytest.mark.parametrize("level, on, answers", [
    ("off", True, False),  # off stays as it was: every reply that needs an answer is the user's
    ("balanced", True, True),
    ("autonomous", True, True),
    ("balanced", False, False),
    ("autonomous", False, False),
])
def test_the_lead_answers_what_can_be_undone_itself_on_balanced_and_autonomous(tmp_path, level, on, answers):
    panes = Panes(level)
    c, goal = panes.coordinator(tmp_path)
    c.assume = lambda: on
    c.add_tasks(goal, tasks("Parser"))
    panes.yours["lead"] = datetime.now(timezone.utc) + timedelta(seconds=1)  # you've seen the plan
    c.start_task(goal, 1)
    c.link("k1", goal, goal.task(1))
    assert c.turn_ended("k1", False, "Split it. Keep the old names, or rename them?") == (
        True, "the coordinator is reading this")
    key, told, _, _ = panes.sent[-1]
    assert key == "lead" and f"The user's autopilot level: {level}." in told
    assert ("answer it yourself" in told) == answers
    if answers:
        assert '"- Task 1: <what you told it' in told  # how to list it, for the task it answered
    assert coordinator.lead_instructions(on) == ([coordinator.LEAD_ASSUMES] if on else [])


def test_the_leads_own_instructions_keep_off_as_it_was_and_list_its_answers_by_task():
    told = coordinator.LEAD_ASSUMES
    assert "On balanced and autonomous" in told and "On off, as without this" in told
    assert "ask_you only what can't easily be undone" in told
    assert assumptions.parse(told.split("in exactly this shape", 1)[1]) == [
        "Task <number>: <what you told it, and the alternative you passed over>",
        "<a choice of your own, and the alternative you passed over>"]
    assert "the developer" not in told


# In the app -----------------------------------------------------------------------------------

def cards(app) -> str:
    """The decisions screen's list, as text."""
    return "\n".join(plain(option.prompt).rstrip() for option in app.screen.query_one("#decisions-list").options)


def test_a_sessions_assumptions_are_reviewed_on_the_decisions_screen(projects, tmp_path):
    change = f"You assumed: {IN_MEMORY}\nChange that: on disk, under ~/.agentlens"
    scripts = {"add a cache": [text(REPLY), done()], change: [text("Moved it.\n\nAssumptions: none"), done()]}
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            # Off, nothing is told or read, nothing shows, and b (decision cards are off too) opens nothing.
            off = await started(app, pilot, folder, prompt="add a cache")
            await until(pilot, lambda: off.state == WAITING and off.events[-1].kind == "claude")
            assert app.assumed.items == [] and "to review" not in plain(app._summary_text)
            assert not [e for e in attention.load() if e["kind"] == attention.ASSUMED]
            await pilot.press("b")
            await pilot.pause(0.1)
            assert not isinstance(app.screen, DecisionsScreen)
            await off.close()

            # On, from the settings screen.
            await pilot.press("comma")
            await pilot.pause(0.2)
            assert isinstance(app.screen, SettingsScreen)
            box = app.screen.query_one("#set-assume", Checkbox)
            assert box.value is False
            box.value = True
            await pilot.pause(0.1)
            assert app.config.assume_and_flag and config_mod.load(app.config.path).assume_and_flag
            await pilot.press("escape")
            await pilot.pause(0.1)

            d = await started(app, pilot, folder, prompt="add a cache")
            await until(pilot, lambda: len(app.assumed.to_review()) == 2)
            assert fakes[-1].options.system_prompt["append"] == assumptions.INSTRUCTION
            assert [(a.text, a.session_id, a.title, a.cwd) for a in app.assumed.to_review()] == [
                (IN_MEMORY, d.session_id, d.title, str(folder)), (NAMED, d.session_id, d.title, str(folder))]
            await until(pilot, lambda: "2 assumptions to review" in plain(app._summary_text))
            assert "to decide" not in plain(app._summary_text)  # they're counted apart from the decisions

            # b lists them, with decision cards off: as cards, in the order they were made.
            await pilot.press("b")
            await pilot.pause(0.2)
            assert isinstance(app.screen, DecisionsScreen)
            listed = cards(app)
            assert listed.startswith(f"Assumption  {d.title}") and listed.index(IN_MEMORY) < listed.index(NAMED)
            first = [line.rstrip() for line in listed.split(IN_MEMORY)[0].splitlines()]
            assert first[1:] == ["  You asked  add a cache", "", ""]  # what the session is working on, then it
            assert "What happened" not in listed  # "Assumption" says it went on with it rather than ask you
            assert "1  Fine         it stays as it is" in listed and "2  Change this  Claude undoes it" in listed

            await pilot.press("down", "1")  # the second is fine
            await pilot.pause(0.2)
            assert [a.status for a in app.assumed.items] == [OPEN, FINE]
            assert NAMED not in cards(app) and "1 assumption to review" in plain(app._summary_text)
            assert not fakes[-1].sent[1:]  # nothing went to the session

            await pilot.press("i")  # the first, changed: you type what you want instead
            await pilot.press(*"on disk, under ~/.agentlens", "enter")
            await until(pilot, lambda: fakes[-1].sent[-1] == change)
            mine = next(e for e in reversed(d.events) if e.kind == "you")
            assert mine.tag == "" and mine.text.startswith("You assumed:")  # your message, as you'd type it
            assert app.assumed.items[0].status == CHANGED and app.assumed.items[0].change == "on disk, under ~/.agentlens"
            assert any(n.title == f"Sent to {d.title}" for n in app._notifications)
            await until(pilot, lambda: d.state == WAITING and d.events[-1].text == "Moved it.")
            assert isinstance(app.screen, DecisionsScreen) and not app.screen.shown
            assert "What the sessions assume shows here too" in plain(app.screen.query_one("#decisions-head").render())
            assert "to review" not in plain(app._summary_text)
            counts = app.assumed.counts()
            assert (counts.made, counts.changed, counts.fine, counts.open) == (2, 1, 1, 0)

            # The measures (M) have them: each made, and the one you changed, by the ref it was made under.
            events = attention.load()
            made = [e for e in events if e["kind"] == attention.ASSUMED]
            assert [(e["what"], e["session"], e["title"]) for e in made] == [(IN_MEMORY, d.key, d.title),
                                                                             (NAMED, d.key, d.title)]
            [changed] = [e for e in events if e["kind"] == attention.ASSUMPTION_CHANGED]
            assert changed["ref"] == made[0]["ref"] == app.assumed.items[0].ref
            assert changed["what"] == "on disk, under ~/.agentlens" and changed["session"] == d.key
            now = datetime.now(timezone.utc)
            measured = attention.measure(events, now - timedelta(hours=1), now + timedelta(minutes=1))
            assert (measured.assumed, measured.assumptions_changed) == (2, 1)
            # A pick on an assumption isn't a decision you approved.
            assert not [e for e in events if e["kind"] == attention.APPROVED]
            await d.close()

    asyncio.run(go())


def test_assumptions_and_decisions_share_the_list_and_are_counted_apart(projects, tmp_path):
    reply = (f"{REPLY}\n**Decision:** Which cache should the parser use?\n**Goal:** Faster parsing.\n"
             "**Options:**\n1. **Redis**: shared\n2. **In-memory**: no setup\n**Recommendation:** 2")
    app, folder, fakes = app_with_session(projects, tmp_path, {"add a cache": [text(reply), done()]})
    app.config.assume_and_flag = app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            d = await started(app, pilot, folder, prompt="add a cache")
            await until(pilot, lambda: len(app.assumed.to_review()) == 2 and d.card is not None)
            app.cards_changed()
            assert "1 to decide" in plain(app._summary_text) and "2 assumptions to review" in plain(app._summary_text)
            await pilot.press("b")
            await pilot.pause(0.2)
            listed = cards(app)
            assert "Decision  " in listed and "Which cache should the parser use?" in listed
            assert listed.count("Assumption  ") == 2
            # The screen counts them apart too, in the words the wall uses.
            assert "1 to decide, 2 assumptions to review, oldest first." in plain(
                app.screen.query_one("#decisions-head").render())
            assert fakes[0].options.system_prompt["append"] == f"{assumptions.INSTRUCTION}\n\n{decisions.INSTRUCTION}"
            await d.close()

    asyncio.run(go())


def test_a_leads_answers_are_its_goals_by_task_and_changing_one_goes_to_the_lead(projects, tmp_path):
    lead_done = ResultMessage("success", 10, 10, False, 1, "sess-lead", total_cost_usd=0.01)
    scripts = Prefixes({
        "Split the parser": [text("I'll plan it.\n\nAssumptions: none"), lead_done],
        "Do Parser.": [text("Split it. Keep the old names, or rename them?"), done()],
        "Parser (task 1) ended a turn": [
            text("Told it to keep them.\n\nAssumptions:\n- Task 1: told it to keep the old names rather than rename "
                 "them\n- Split it by format, not by stage"), lead_done],
        "You answered task 1": [text("Passed it on."), lead_done],
    })
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.autopilot, app.config.assume_and_flag = True, "autonomous", True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING and lead.session_id == "sess-lead")
            goal = app.coordinator.role(lead.key)[0]
            app.coordinator.add_tasks(goal, tasks("Parser"))
            app.coordinator.start_task(goal, 1)
            worker = next(d for d in app.driven.values() if d is not lead)
            await until(pilot, lambda: worker.state == BACKGROUND and len(app.assumed.items) == 2)
            assert fakes[1].options.system_prompt["append"] == assumptions.INSTRUCTION  # its session's own
            assert "answer it yourself" in fakes[0].sent[1]  # autonomous, with the setting on

            answered, own = app.assumed.items
            assert (answered.text, answered.title, answered.task, answered.by_lead, answered.session_id,
                    answered.goal) == ("told it to keep the old names rather than rename them", "Parser", 1, True,
                                       "sess-lead", goal.id)
            assert (own.text, own.title, own.task, own.by_lead) == (
                "Split it by format, not by stage", "Split the parser", 0, False)

            await pilot.press("b")
            await pilot.pause(0.2)
            listed = cards(app)
            assert "Assumption  ◆ Split the parser · coordinator, answering task 1 (Parser)" in listed
            assert "Assumption  ◆ Split the parser · coordinator  " in listed
            assert "The coordinator answered task 1 with this, rather than ask you." in listed

            await pilot.press("2")  # changed, without saying how: the lead undoes it and asks you
            await until(pilot, lambda: fakes[0].sent[-1].startswith("You answered task 1 (Parser) yourself"))
            assert "Change that: undo it, and ask me what I want instead." in fakes[0].sent[-1]
            assert not any(s.startswith("You answered") for s in fakes[1].sent)  # the lead passes it on
            assert app.assumed.items[0].status == CHANGED
            [changed] = [e for e in attention.load() if e["kind"] == attention.ASSUMPTION_CHANGED]
            assert changed["ref"] == answered.ref and changed["session"] == lead.key
            await until(pilot, lambda: lead.events[-1].text == "Passed it on.")

    asyncio.run(go())
