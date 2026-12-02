"""Goals, not sessions: a goal on the wall as its lead's pane with a line for each task, its sessions' panes only
while they need you, a lead that asks only for real decisions, and the goal's summary as a card at its end. No real
CLI: a fake Claude Code, and the lead's tool calls made here, as it would make them."""

import asyncio
import re
from datetime import datetime, timezone

from conftest import plain
from test_coordinator import Panes, Prefixes, said, tasks
from test_driver import app_with_session, done, text, until
from textual.widgets import Checkbox, Static

from agentlens import assumptions, coordinator, decisions, goal_wall, tui as tui_mod
from agentlens.assumptions import Assumption
from agentlens.coordinator import DONE, RUNNING
from agentlens.driver import BACKGROUND, QUESTION, WAITING

LONG = ("Split parser.py into lexer.py and parser.py, kept the old import path working through a shim, and added "
        "tests for both halves.\nThe CLI now reads files through the new lexer, which halves the time on big inputs.")
PARTS = {"delivered": [{"what": "Parser split", "where": "merged into attention-load"},
                       {"what": "CLI change", "where": "sent for review as change 4512"}],
         "assumptions": ["Task 1: kept the old import path as a shim rather than breaking callers",
                         "Ran the tasks one after the other, not side by side"],
         "to_check": ["Whether the shim should stay past the next release", "The review of change 4512"]}


# The summary ---------------------------------------------------------------------------------------------------

def test_with_the_setting_on_goal_done_keeps_the_whole_summary_in_its_parts(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.add_tasks(goal, tasks("Parser"))
    said(c.goal_done(goal, LONG, PARTS))
    assert len(LONG) > 200
    kept = coordinator.load(tmp_path / "goals.json")[goal.id]  # after a restart too
    assert kept.summary["done"] == LONG and not kept.reviewed  # whole, with its own lines
    assert kept.summary["delivered"] == PARTS["delivered"]
    assert kept.summary["assumptions"] == PARTS["assumptions"] and kept.summary["to_check"] == PARTS["to_check"]
    assert datetime.fromisoformat(kept.summary["at"]) <= datetime.now(timezone.utc)
    # The line under the lead's title: where it starts, and where the rest is.
    assert goal.finished == ("Split parser.py into lexer.py and parser.py, kept the old import path working through "
                             "a shim, and added tests for both… · its summary is in Decisions (b)")
    line = f"Goal done: {goal.finished}"
    assert c.turn_ended("lead", False, "") == (False, line)

    # Given more work, it's open again, and the summary from before goes with it: a new one comes at its end.
    c.add_tasks(goal, tasks("Docs"))
    assert not goal.done and goal.summary == {} and not goal.reviewed


def test_a_summary_given_as_lines_rather_than_lists_is_read_as_lists(tmp_path):
    kept = goal_wall.summary_from("  Done.  ", {"delivered": "- Parser split\n- Docs", "assumptions": "- one\n\n- two",
                                                "to_check": None}, datetime.now(timezone.utc))
    assert kept["done"] == "Done."
    assert kept["delivered"] == [{"what": "Parser split", "where": ""}, {"what": "Docs", "where": ""}]
    assert kept["assumptions"] == ["one", "two"] and kept["to_check"] == []


def test_with_the_setting_off_goal_done_is_as_before(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.goal_done(goal, LONG)
    assert goal.finished == " ".join(LONG.split())[:200] and goal.summary == {}


def test_the_leads_tools_take_the_summary_in_parts_and_ask_with_cards_while_it_is_on(tmp_path, monkeypatch):
    import claude_agent_sdk

    made = []
    real = claude_agent_sdk.create_sdk_mcp_server
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server",
                        lambda name, tools: made.append(tools) or real(name, tools=tools))

    def takes(name):
        return set(next(t for t in made[-1] if t.name == name).input_schema["properties"])

    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.lead_options(goal)
    assert takes("goal_done") == {"summary"} and takes("ask_you") == {"question"}  # off: as before
    c.goals_not_sessions = lambda: True
    c.lead_options(goal)  # decision cards off, still: it asks with cards
    assert takes("goal_done") == {"summary", *goal_wall.FIELDS}
    assert takes("ask_you") == {"question", *decisions.FIELDS}


def test_a_lead_handles_the_details_and_asks_only_for_real_decisions_while_it_is_on():
    assert coordinator.lead_instructions(False) == []  # off: as before
    assert coordinator.lead_instructions(True) == [coordinator.LEAD_ASSUMES]
    # Whatever assume and flag says, it handles the details: told so as assume and flag tells it, without what that
    # says of its sessions, which are told nothing new.
    told = coordinator.lead_instructions(False, goals=True)
    assert told == [coordinator.LEAD_DECIDES, coordinator.GOALS_NOT_SESSIONS]
    decides = coordinator.LEAD_DECIDES
    assert decides != coordinator.LEAD_ASSUMES and "Your sessions are told" not in decides
    assert "the user sees those" not in decides and "answer it yourself with message_task" in decides
    assert coordinator.lead_instructions(True, goals=True) == [coordinator.LEAD_ASSUMES, coordinator.GOALS_NOT_SESSIONS]


def test_the_note_with_each_reply_is_right_whichever_setting_has_the_lead_answer_itself(tmp_path):
    panes = Panes()  # autonomous: balanced has the same note
    c, goal = panes.coordinator(tmp_path)
    c.assume = lambda: True  # as the app has it with goals, not sessions on, and assume and flag off
    c.add_tasks(goal, tasks("Parser"))
    c.start_task(goal, 1)
    c.link("k1", goal, goal.task(1))
    c.turn_ended("k1", False, "Split it. Should the lexer keep its old name?")
    told = panes.sent[-1][1]
    assert "answer it yourself with message_task" in told and "- Task 1: <what you told it" in told
    assert "Assume and flag" not in told and "assume and flag" not in told
    assert coordinator.answer_yourself(True, "off", goal.task(1)) == ""  # off: every reply that needs it is yours
    goals = coordinator.GOALS_NOT_SESSIONS
    assert "Use ask_you only for real decisions" in goals and "can't easily be undone" in goals
    assert "what their autopilot level leaves to them" in goals  # the levels are as they were
    for part in ("summary", "delivered", "assumptions", "to_check"):
        assert part in goals


def test_the_summary_card_has_every_part_and_the_goals_assumptions_when_the_lead_gave_none(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.goal_done(goal, LONG, PARTS)
    card = goal_wall.summary_card(goal, key="lead", title="◆ Split the parser", book=[])
    assert card.kind == goal_wall.KIND and card.question == LONG and card.key == "lead"
    assert card.sections == [
        ("Delivered", ["Parser split → merged into attention-load", "CLI change → sent for review as change 4512"]),
        ("Assumed", PARTS["assumptions"]), ("For you to check", PARTS["to_check"])]
    assert [o.label for o in card.options] == [goal_wall.REVIEWED_LABEL, goal_wall.CLOSE_LABEL]
    assert decisions.KINDS[goal_wall.KIND] == "Goal done"

    c.goal_done(goal, "Done.", {})
    book = [Assumption("a", datetime.now(timezone.utc), "s", "Parser", "", "kept the shim", goal=goal.id, task=1),
            Assumption("b", datetime.now(timezone.utc), "s", "Split", "", "one task at a time", goal=goal.id)]
    card = goal_wall.summary_card(goal, key="", title="◆ Split the parser", book=book)
    assert card.sections == [("Assumed", ["Task 1: kept the shim", "one task at a time"])]


# What shows on the wall ----------------------------------------------------------------------------------------

def test_each_task_has_a_line_that_says_what_it_is_doing(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.add_tasks(goal, tasks("Parser", "CLI", "Docs", after={"CLI": [1], "Docs": [1, 2]}))
    parser, cli, docs = goal.tasks
    assert goal_wall.task_line(goal, cli, None) == ("○", "planned, after 1", "planned")
    assert goal_wall.task_line(goal, docs, None) == ("○", "planned, after 1 and 2", "planned")
    parser.status = RUNNING
    working = goal_wall.TaskView(BACKGROUND, "the coordinator is reading this")
    assert goal_wall.task_line(goal, parser, working) == (
        "●", "waiting on agents: the coordinator is reading this", "running")
    asking = goal_wall.TaskView(QUESTION, "asked you a question", needs_you=True, waiting=True)
    assert goal_wall.task_line(goal, parser, asking) == ("●", "waits on you: asked you a question", "you")
    yours = goal_wall.TaskView("working", "", needs_you=True)  # you wrote to it: its pane is on the wall
    assert goal_wall.task_line(goal, parser, yours) == ("●", "working · yours", "you")
    assert goal_wall.task_line(goal, parser, None) == ("●", "closed", "planned")  # you closed its session
    parser.status, parser.report = DONE, "split, with tests"
    assert goal_wall.task_line(goal, parser, None) == ("✓", "done: split, with tests", "done")
    assert goal_wall.task_line(goal, cli, None) == ("○", "planned", "planned")  # what it waited for is done


# In the app ----------------------------------------------------------------------------------------------------

def shown(app) -> set[str]:
    """The panes on the wall."""
    return {p.session_id for p in app.query(tui_mod.SessionPane) if p.display}


def lines(app, key) -> list[str]:
    """The lines under a pane's conversation, as they read: a goal's lead's tasks."""
    widget = app.query_one(f"#s-{key}").query_one(".goal-tasks", Static)
    return plain(widget.render()).rstrip().splitlines() if widget.display else []


def counts(app) -> list[str]:
    """The spaces list's lines, without how many need you: that comes and goes as the lead calls you."""
    return [re.sub(r"  ● \d+$", "", node.label.plain) for node in app.query_one(tui_mod.SpacesTree).root.children]


QUESTION_ASKED = {"questions": [{"question": "Keep the old names?", "options": [
    {"label": "Keep them", "description": "callers go on working"}, {"label": "Rename", "description": "cleaner"}]}]}


def test_a_goals_sessions_stay_off_the_wall_until_one_needs_you(projects, tmp_path):
    scripts = Prefixes({
        "Split the parser": [text("I'll plan it."), done()],
        "Do Parser.": [text("Split it."), done()],
        "Do CLI.": [text("Looking at the CLI."), ("ask", "AskUserQuestion", QUESTION_ASKED), text("Kept."), done()],
        "Parser (task 1) ended a turn": [text("Good."), done()],
        "CLI (task 2) ended a turn": [text("Fine."), done()],
        "keep going": [text("Going on."), done()],
    })
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions, app.config.autopilot = True, True, "autonomous"

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            goal = app.coordinator.role(lead.key)[0]
            assert lines(app, lead.key) == []  # no tasks yet
            app.coordinator.add_tasks(goal, tasks("Parser", "CLI", "Docs", after={"Docs": [1]}))
            app.coordinator.start_task(goal, 1)
            parser = next(d for d in app.driven.values() if d is not lead)
            await until(pilot, lambda: parser.state == BACKGROUND and len(fakes[0].sent) == 2)
            await until(pilot, lambda: app.sessions[parser.key].state == BACKGROUND)
            app.action_refresh()
            await pilot.pause(0.2)

            # Its reply went to the lead: its pane stays off the wall, and the lead's has a line for each task.
            assert shown(app) == {lead.key}
            await until(pilot, lambda: lines(app, lead.key)[:1] == [
                "● 1 Parser  waiting on agents: the coordinator is reading this"])
            assert lines(app, lead.key)[1:] == ["○ 2 CLI  planned", "○ 3 Docs  planned, after 1"]
            # The lead's own system prompt says so, and how it ends the goal.
            told = fakes[0].options.system_prompt["append"]
            assert coordinator.GOALS_NOT_SESSIONS in told and coordinator.LEAD_DECIDES in told
            assert coordinator.CARD_INSTRUCTIONS in told
            # The spaces list counts what shows; the goal's own entry shows all of it.
            assert counts(app)[:2] == ["▶ All sessions  1", "  repo  1"]
            await pilot.press("right_square_bracket", "right_square_bracket")
            assert app.current_space == f"{tui_mod.GOAL_VIEW}{goal.id}"
            assert shown(app) == {lead.key, parser.key}
            await pilot.press("left_square_bracket", "left_square_bracket")
            assert app.current_space == tui_mod.ALL and shown(app) == {lead.key}

            # A session that asks you something shows, at once, and its line says so.
            app.coordinator.start_task(goal, 2)
            cli = next(d for d in app.driven.values() if d not in (lead, parser))
            await until(pilot, lambda: cli.state == QUESTION and cli.key in shown(app))
            assert shown(app) == {lead.key, cli.key}
            await until(pilot, lambda: lines(app, lead.key)[1] == "● 2 CLI  waits on you: asked you a question")
            cli.choose(1)  # answered: it goes on, and its reply goes to the lead
            await until(pilot, lambda: cli.key not in shown(app))

            # One you've written to is yours: it stays.
            await parser.send("keep going")
            await until(pilot, lambda: parser.key in shown(app) and parser.events[-1].text == "Going on.")
            await pilot.pause(0.2)
            assert parser.key in shown(app)
            await until(pilot, lambda: lines(app, lead.key)[0].startswith("● 1 Parser  waits on you"))

    asyncio.run(go())


def test_with_the_setting_off_a_goals_sessions_show_as_before(projects, tmp_path):
    scripts = Prefixes({"Split the parser": [text("I'll plan it."), done()], "Do Parser.": [text("Split it."), done()],
                        "Parser (task 1) ended a turn": [text("Good."), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.autopilot = True, "autonomous"

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            goal = app.coordinator.role(lead.key)[0]
            app.coordinator.add_tasks(goal, tasks("Parser"))
            app.coordinator.start_task(goal, 1)
            parser = next(d for d in app.driven.values() if d is not lead)
            await until(pilot, lambda: parser.state == BACKGROUND and len(fakes[0].sent) == 2)
            app.action_refresh()
            await pilot.pause(0.2)
            assert shown(app) == {lead.key, parser.key} and lines(app, lead.key) == []
            assert coordinator.GOALS_NOT_SESSIONS not in fakes[0].options.system_prompt["append"]
            app.coordinator.goal_done(goal, "Parser split")
            assert goal.summary == {} and app.open_cards() == []

    asyncio.run(go())


def test_the_goals_summary_shows_as_a_card_in_decisions_at_its_end(projects, tmp_path):
    scripts = Prefixes({
        "Split the parser": [("pause", 0.6), text("Every task is done."), done()],
        "Ship the shim too": [text("I'll add a task for it."), done()],
    })
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions, app.config.autopilot = True, True, "autonomous"

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            goal = app.coordinator.role(lead.key)[0]
            # Its goal_done, as the lead's tool call gives it, before its turn ends.
            app.coordinator.goal_done(goal, LONG, PARTS)
            await until(pilot, lambda: lead.state == WAITING and lead.detail.startswith("Goal done: "))
            assert lead.detail.endswith("· its summary is in Decisions (b)")
            await until(pilot, lambda: any("1 goal done" in str(s.render()) for s in app.query("#summary")))
            assert not any("to decide" in str(s.render()) for s in app.query("#summary"))

            await pilot.press("b")  # with decision cards off too
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            (card,) = [plain(option.prompt) for option in app.screen.query_one("#decisions-list").options]
            got = [line.rstrip() for line in card.splitlines()]
            assert got[0].startswith("Goal done  ◆ Split the parser")
            assert got[1:] == [
                "    Split parser.py into lexer.py and parser.py, kept the old import path working through a shim, "
                "and added tests for both halves.",
                "    The CLI now reads files through the new lexer, which halves the time on big inputs.",
                "    Delivered:",
                "      - Parser split → merged into attention-load",
                "      - CLI change → sent for review as change 4512",
                "    Assumed:",
                "      - Task 1: kept the old import path as a shim rather than breaking callers",
                "      - Ran the tasks one after the other, not side by side",
                "    For you to check:",
                "      - Whether the shim should stay past the next release",
                "      - The review of change 4512",
                "    1  Reviewed  it leaves the list; the lead's pane stays until you close it",
                "    2  Close its lead  it leaves the list, and the lead's pane closes as w closes one; History "
                "keeps its conversation"]

            # What you type goes to the lead as your message, and the card leaves the list.
            await pilot.press("i")
            app.screen.query_one("#decisions-answer").value = "Ship the shim too"
            await pilot.press("enter")
            await until(pilot, lambda: fakes[0].sent[-1] == "Ship the shim too" and app.screen.shown == [])
            assert [e for e in lead.events if e.kind == "you"][-1].tag == ""  # yours
            assert coordinator.load(app.coordinator.file)[goal.id].reviewed

    asyncio.run(go())


def test_reviewed_takes_the_summary_off_the_list_and_a_leads_question_is_a_card(projects, tmp_path):
    scripts = Prefixes({"Split the parser": [("pause", 0.6), text("Asked you."), done()],
                        "Keep it": [("pause", 0.6), text("Done."), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions, app.config.autopilot = True, True, "balanced"

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            goal = app.coordinator.role(lead.key)[0]
            question = "Should the parser keep the old API? " + "Three callers outside this repository use it. " * 5
            app.coordinator.ask_you(goal, question, {"question": question, "options": [
                {"label": "Keep it", "leads_to": "callers work"}, {"label": "Drop it", "leads_to": "three break"}]})
            await until(pilot, lambda: lead.state == WAITING and goal.asking)
            await pilot.press("b")  # decision cards off: the lead's question is a card all the same
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            assert app.screen.shown[0].question == " ".join(question.split())  # all of it
            await pilot.press("1")
            await until(pilot, lambda: fakes[0].sent[-1] == "Keep it" and app.screen.shown == [])

            app.coordinator.goal_done(goal, "Parser split.", PARTS)  # in the turn your answer started
            await until(pilot, lambda: app.screen.shown and app.screen.shown[0].kind == goal_wall.KIND)
            await pilot.press("1")  # reviewed
            await until(pilot, lambda: app.screen.shown == [])
            assert goal.reviewed and lead.key in app.driven  # its pane stays
            assert coordinator.load(app.coordinator.file)[goal.id].reviewed

    asyncio.run(go())


def test_the_setting_is_off_by_default_and_needs_the_coordinator(projects, tmp_path, isolated_home, monkeypatch):
    import claude_agent_sdk

    from agentlens import config as config_mod

    made = []
    real = claude_agent_sdk.create_sdk_mcp_server
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server",
                        lambda name, tools: made.append(tools) or real(name, tools=tools))

    def goal_done_takes():
        return set(next(t for t in made[-1] if t.name == "goal_done").input_schema["properties"])

    scripts = Prefixes({"Split the parser": [text("I'll plan it."), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.path = isolated_home / "config.yaml"

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            assert not app.config.goals_not_sessions and not config_mod.Config().goals_not_sessions
            await pilot.press("comma")
            await pilot.pause(0.2)
            box = app.screen.query_one("#set-goal-wall", Checkbox)
            assert not box.value and box.disabled  # the coordinator is off
            app.screen.query_one("#set-coordinator", Checkbox).value = True
            await pilot.pause(0.1)
            assert not box.disabled
            await pilot.press("escape")
            await pilot.pause(0.1)

            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            assert lead.instructions() == [] and goal_done_takes() == {"summary"}
            await pilot.press("comma")
            await pilot.pause(0.2)
            app.screen.query_one("#set-goal-wall", Checkbox).value = True
            await pilot.pause(0.1)
            assert app.config.goals_not_sessions and config_mod.load(app.config.path).goals_not_sessions
            # From when its Claude Code next starts: it's told now, for then, and its tools take the new parts.
            assert lead.instructions() == [coordinator.LEAD_DECIDES, coordinator.GOALS_NOT_SESSIONS,
                                           coordinator.CARD_INSTRUCTIONS]
            assert goal_done_takes() == {"summary", *goal_wall.FIELDS}
            app.screen.query_one("#set-goal-wall", Checkbox).value = False
            await pilot.pause(0.1)
            assert lead.instructions() == [] and goal_done_takes() == {"summary"}

    asyncio.run(go())


def test_a_leads_assumptions_are_kept_for_review_with_the_setting_on_and_assume_and_flag_off(projects, tmp_path):
    reply = "Started both.\n\nAssumptions:\n- Task 1: told it to keep the shim, not drop it\n- Split it in two"
    scripts = Prefixes({"Split the parser": [("pause", 0.3), text(reply), done()]})
    app, folder, _ = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions = True, True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            goal = app.coordinator.role(lead.key)[0]
            app.coordinator.add_tasks(goal, tasks("Parser"))
            await until(pilot, lambda: lead.state == WAITING and len(app.assumed.items) == 2)
            first, second = app.assumed.items
            assert (first.by_lead, first.task, first.text) == (True, 1, "told it to keep the shim, not drop it")
            assert (second.goal, second.task, second.text) == (goal.id, 0, "Split it in two")
            assert [c.kind for c in app.open_cards()] == [assumptions.KIND, assumptions.KIND]

    asyncio.run(go())
