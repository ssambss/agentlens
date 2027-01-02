"""Goals, not sessions: a goal on the wall as its lead's pane with a line for each task, its sessions' panes only
while they need you, a lead that asks only for real decisions, and the goal's summary as a card at its end. No real
CLI: a fake Claude Code, and the lead's tool calls made here, as it would make them."""

import asyncio
import io
import re
from datetime import datetime, timedelta, timezone

import pytest
from conftest import plain, settings_filled
from rich.console import Console
from rich.style import Style
from rich.text import Text
from test_coordinator import Panes, Prefixes, said, tasks
from test_driver import app_with_session, done, text, until
from textual.geometry import Size
from textual.widgets import Select, Static

from agentlens import coordinator, decisions, goal_wall, tui as tui_mod
from agentlens.coordinator import DONE, RUNNING
from agentlens.driver import BACKGROUND, PAUSED, QUESTION, WAITING, WORKING

LONG = ("Split parser.py into lexer.py and parser.py, kept the old import path working through a shim, and added "
        "tests for both halves.\nThe CLI now reads files through the new lexer, which halves the time on big inputs.")
PARTS = {"delivered": [{"what": "Parser split", "where": "merged into attention-load"},
                       {"what": "CLI change", "where": "sent for review as change 4512"}],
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
    assert kept.summary["to_check"] == PARTS["to_check"]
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
    kept = goal_wall.summary_from("  Done.  ", {"delivered": "- Parser split\n- Docs", "to_check": "- one\n\n- two",
                                                "assumptions": ["a lead told before still lists these"]},
                                  datetime.now(timezone.utc))
    assert kept["done"] == "Done."
    assert kept["delivered"] == [{"what": "Parser split", "where": ""}, {"what": "Docs", "where": ""}]
    assert kept["to_check"] == ["one", "two"]
    assert "assumptions" not in kept  # the summary has no such part now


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
    told = coordinator.lead_instructions(True)
    assert told == [coordinator.LEAD_DECIDES, coordinator.GOALS_NOT_SESSIONS]
    decides, goals = told
    assert "answer it yourself with message_task, as autopilot would" in decides
    assert "On balanced and autonomous" in decides and "On off, as without this" in decides
    assert "ask_you only what can't easily be undone" in decides
    # It lists nothing for the user to review: what really matters goes in the summary, under what's left to check.
    assert "Don't list those answers and choices" in decides and "under what's left for them to check" in decides
    assert "Assumptions" not in decides + goals and "assumption" not in decides + goals
    assert "Use ask_you only for real decisions" in goals and "can't easily be undone" in goals
    assert "what their autopilot level leaves to them" in goals  # the levels are as they were
    for part in ("summary", "delivered", "to_check"):
        assert part in goals
    assert "really matters to them" in goals and "really matters to them" in goal_wall.FIELDS["to_check"]["description"]
    assert set(goal_wall.FIELDS) == {"delivered", "to_check"}


@pytest.mark.parametrize("level, on, answers", [
    ("off", True, False),  # off stays as it was: every reply that needs an answer is the user's
    ("balanced", True, True),
    ("autonomous", True, True),
    ("balanced", False, False),  # goals, not sessions off: as before
    ("autonomous", False, False),
])
def test_the_lead_answers_what_can_be_undone_itself_on_balanced_and_autonomous(tmp_path, level, on, answers):
    panes = Panes(level)
    c, goal = panes.coordinator(tmp_path)
    c.goals_not_sessions = lambda: on
    c.add_tasks(goal, tasks("Parser"))
    panes.yours["lead"] = datetime.now(timezone.utc) + timedelta(seconds=1)  # you've seen the plan
    c.start_task(goal, 1)
    c.link("k1", goal, goal.task(1))
    assert c.turn_ended("k1", False, "Split it. Keep the old names, or rename them?") == (
        True, "the coordinator is reading this")
    key, told, _, _ = panes.sent[-1]
    assert key == "lead" and f"The user's autopilot level: {level}." in told
    assert ("answer it yourself with message_task rather than asking the user." in told) == answers
    assert "Assumptions" not in told  # nothing to list


def test_the_summary_card_has_every_part(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.goal_done(goal, LONG, PARTS)
    card = goal_wall.summary_card(goal, key="lead", title="◆ Split the parser")
    assert card.kind == goal_wall.KIND and card.question == LONG and card.key == "lead"
    assert card.sections == [
        ("Delivered", ["Parser split → merged into attention-load", "CLI change → sent for review as change 4512"]),
        ("For you to check", PARTS["to_check"])]
    assert [o.label for o in card.options] == [goal_wall.REVIEWED_LABEL, goal_wall.CLOSE_LABEL]
    assert decisions.KINDS[goal_wall.KIND] == "Goal done"

    # A summary kept from before, with its assumptions part: shown without it.
    goal.summary = {**goal.summary, "assumptions": ["kept the shim"]}
    card = goal_wall.summary_card(goal, key="lead", title="◆ Split the parser")
    assert "Assumed" not in [label for label, _ in card.sections]


# What shows on the wall ----------------------------------------------------------------------------------------

def test_each_task_has_a_line_that_says_what_it_is_doing(tmp_path):
    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.add_tasks(goal, tasks("Parser", "CLI", "Docs", after={"CLI": [1], "Docs": [1, 2]}))
    parser, cli, docs = goal.tasks
    # What a line says beside its title, the most first: a narrower pane takes a shorter one (below). An empty one
    # says nothing, as its glyph says how the task stands.
    assert goal_wall.task_line(goal, cli, None) == ("○", ("planned, after 1", ""), "planned")
    assert goal_wall.task_line(goal, docs, None) == ("○", ("planned, after 1 and 2", ""), "planned")
    parser.status = RUNNING
    working = goal_wall.TaskView(BACKGROUND, "the coordinator is reading this")  # ● says it's under way
    assert goal_wall.task_line(goal, parser, working) == ("●", ("the coordinator is reading this", ""), "running")
    bash = goal_wall.TaskView(WORKING, "running Bash: make docs")
    assert goal_wall.task_line(goal, parser, bash) == (
        "●", ("running Bash: make docs", "running Bash", ""), "running")  # the details go first
    paused = goal_wall.TaskView(PAUSED, "from last time · type to continue")
    assert goal_wall.task_line(goal, parser, paused) == (
        "●", ("paused: from last time · type to continue", "paused", ""), "running")
    asking = goal_wall.TaskView(QUESTION, "asked you a question", needs_you=True, waiting=True)
    assert goal_wall.task_line(goal, parser, asking) == (
        "●", ("waits on you: asked you a question", "waits on you"), "you")  # never nothing
    yours = goal_wall.TaskView(WORKING, "thinking", needs_you=True)  # you wrote to it: its pane is on the wall
    assert goal_wall.task_line(goal, parser, yours) == ("●", ("thinking · yours", "yours"), "you")
    assert goal_wall.task_line(goal, parser, None) == ("●", ("closed", ""), "planned")  # you closed its session
    parser.status, parser.report = DONE, "Split it, with tests."
    assert goal_wall.task_line(goal, parser, None) == ("✓", ("Split it, with tests", ""), "done")  # ✓ says done
    parser.report = ""
    assert goal_wall.task_line(goal, parser, None) == ("✓", ("",), "done")
    assert goal_wall.task_line(goal, cli, None) == ("○", ("planned", ""), "planned")  # what it waited for is done


def test_a_done_tasks_line_says_its_report_to_the_first_clause_without_paths_or_commits():
    assert goal_wall.short_report("merged into main") == "merged into main"
    # As leads wrote them before they were asked for a few words.
    assert goal_wall.short_report(
        "Attention log (~/.agentlens/attention.jsonl, always on) and the M measures screen delivered into "
        "attention-load at 754cbde; worktree and branch cleaned up.") == (
        "Attention log and the M measures screen delivered into attention-load")
    assert goal_wall.short_report("New card layout (e73baab) and removal of assume and flag (869f2ad) delivered into "
                                  "attention-load; worktree, branch and C:\\tmp\\cardwork removed.") == (
        "New card layout and removal of assume and flag delivered into attention-load")
    assert goal_wall.short_report("Fixed it. Also tidied the tests.") == "Fixed it"
    assert goal_wall.short_report("Added the f(x) helper") == "Added the f(x) helper"  # a word's brackets stay
    assert goal_wall.short_report("Sent for review as change 4512") == "Sent for review as change 4512"
    assert goal_wall.short_report("") == ""


SOME = [goal_wall.Row("✓", 1, "Parser", ("merged into main", ""), "done"),
        goal_wall.Row("●", 2, "Command line", ("waits on you: asked you a question", "waits on you"), "you"),
        goal_wall.Row("●", 3, "Docs", ("running Bash: make docs", "running Bash", ""), "running"),
        goal_wall.Row("○", 4, "Release notes", ("planned, after 2 and 3", ""), "planned")]


@pytest.mark.parametrize("width, read", [
    # Wide: all of it, what they say lined up after the longest title.
    (80, ["✓ 1 Parser         merged into main",
          "● 2 Command line   waits on you: asked you a question",
          "● 3 Docs           running Bash: make docs",
          "○ 4 Release notes  planned, after 2 and 3"]),
    # Narrower, each says the most that fits whole: the details go first.
    (44, ["✓ 1 Parser         merged into main",
          "● 2 Command line   waits on you",
          "● 3 Docs           running Bash: make docs",
          "○ 4 Release notes  planned, after 2 and 3"]),
    # Lined up, the first would say nothing: each goes two spaces after its own title instead.
    (32, ["✓ 1 Parser  merged into main",
          "● 2 Command line  waits on you",
          "● 3 Docs  running Bash",
          "○ 4 Release notes"]),
    # Narrow: the titles, and one that waits on you says so under its title.
    (20, ["✓ 1 Parser",
          "● 2 Command line",
          "    waits on you",
          "● 3 Docs",
          "○ 4 Release notes"]),
    # Too narrow for a title: cut at a word.
    (16, ["✓ 1 Parser",
          "● 2 Command line",
          "    waits on you",
          "● 3 Docs",
          "○ 4 Release…"]),
])
def test_task_lines_fit_the_width_they_are_shown_at_saying_what_fits_whole(width, read):
    lines = goal_wall.TaskLines(SOME, {})
    assert lines.plain(width) == read
    assert all(len(line) <= width for line in lines.plain(width))
    console = Console(width=width, record=True, file=io.StringIO())
    console.print(lines)  # as the pane draws it, at its width
    assert [line.rstrip() for line in console.export_text().splitlines()] == read


def test_task_numbers_line_up_and_a_line_opens_its_session_in_the_needs_you_colour():
    waiting = Style(color="yellow", bold=True)
    opens = Style(meta={"@click": "app.open_session('k2')"})
    rows = [goal_wall.Row("✓", 9, "Parser", ("merged", ""), "done"),
            goal_wall.Row("●", 10, "CLI", ("waits on you", ), "you", opens)]
    lines = goal_wall.TaskLines(rows, {"you": waiting})
    assert lines.plain(40) == ["✓  9 Parser  merged", "● 10 CLI     waits on you"]
    said = [Text.assemble(*[(text, style) for text, style in [(s.text, s.style) for s in line]])
            for line in Console(width=40).render_lines(lines, pad=False)]
    words = next(span for span in said[1].spans if said[1].plain[span.start:span.end] == "waits on you")
    assert words.style.color == waiting.color and words.style.meta == opens.meta
    title = next(span for span in said[1].spans if said[1].plain[span.start:span.end] == "CLI")
    assert title.style.meta == opens.meta and title.style.bold


def test_with_it_on_the_lead_is_asked_for_short_titles_and_reports(tmp_path, monkeypatch):
    import claude_agent_sdk

    made = []
    real = claude_agent_sdk.create_sdk_mcp_server
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server",
                        lambda name, tools: made.append(tools) or real(name, tools=tools))

    def asked():
        schemas = {t.name: t.input_schema["properties"] for t in made[-1]}
        return (schemas["add_tasks"]["tasks"]["items"]["properties"]["title"].get("description"),
                schemas["finish_task"]["report"]["description"])

    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    c.lead_options(goal)
    assert asked() == (None, "One line on what it did")  # off: as before
    c.goals_not_sessions = lambda: True
    c.lead_options(goal)
    assert asked() == (coordinator.SHORT_TITLE, coordinator.SHORT_REPORT)
    assert "keep both to a few words" in coordinator.GOALS_NOT_SESSIONS


# In the app ----------------------------------------------------------------------------------------------------

def shown(app) -> set[str]:
    """The panes on the wall."""
    return {p.session_id for p in app.query(tui_mod.SessionPane) if p.display}


def lines(app, key) -> list[str]:
    """The lines under a pane's conversation, as they read at the width they're shown at: a goal's lead's tasks."""
    widget = app.query_one(f"#s-{key}").query_one(".goal-tasks", Static)
    return widget.content.plain(widget.content_size.width) if widget.display else []


def drawn(app, key) -> list[str]:
    """A goal's lead's task lines as the screen shows them, under the line above them."""
    box = app.query_one(f"#s-{key}").query_one(".goal-tasks", Static)
    strips = app.screen._compositor.render_strips(Size(*app.size))
    r = box.content_region
    return [strips[y].crop(r.x, r.right).text.rstrip() for y in range(r.y, r.bottom)]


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
            await until(pilot, lambda: lines(app, lead.key)[:1] == ["● 1 Parser  the coordinator is reading this"])
            assert lines(app, lead.key)[1:] == ["○ 2 CLI     planned", "○ 3 Docs    planned, after 1"]
            assert drawn(app, lead.key) == lines(app, lead.key)  # as the screen shows them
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
            await until(pilot, lambda: lines(app, lead.key)[1] == "● 2 CLI     waits on you: asked you a question")
            cli.choose(1)  # answered: it goes on, and its reply goes to the lead
            await until(pilot, lambda: cli.key not in shown(app))

            # One you've written to is yours: it stays.
            await parser.send("keep going")
            await until(pilot, lambda: parser.key in shown(app) and parser.events[-1].text == "Going on.")
            await pilot.pause(0.2)
            assert parser.key in shown(app)
            await until(pilot, lambda: lines(app, lead.key)[0].startswith("● 1 Parser  waits on you"))

    asyncio.run(go())


def test_in_a_narrow_pane_one_that_waits_on_you_says_so_under_its_title_and_opens_from_there(projects, tmp_path):
    scripts = Prefixes({
        "Split the parser": [text("I'll plan it."), done()],
        "Do Command line.": [text("Looking."), ("ask", "AskUserQuestion", QUESTION_ASKED), text("Kept."), done()],
    })
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions, app.config.autopilot = True, True, "autonomous"
    app.config.columns = 3  # in a window that isn't full screen

    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            goal = app.coordinator.role(lead.key)[0]
            app.coordinator.add_tasks(goal, tasks("Parser", "Command line"))
            app.coordinator.start_task(goal, 2)
            cli = next(d for d in app.driven.values() if d is not lead)
            await until(pilot, lambda: cli.state == QUESTION and cli.key in shown(app))
            await until(pilot, lambda: lines(app, lead.key)[1:] == ["● 2 Command line", "    waits on you"])
            assert drawn(app, lead.key) == lines(app, lead.key)  # as the screen shows them, nothing cut
            box = app.query_one(f"#s-{lead.key}").query_one(".goal-tasks", Static).content_region
            await pilot.click(offset=(box.x + 6, box.y + 2))  # on "waits on you"
            await until(pilot, lambda: isinstance(app.screen, tui_mod.ZoomScreen))
            assert app.screen.session_id == cli.key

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
                "  Split parser.py into lexer.py and parser.py, kept the old import path working through a shim, "
                "and added tests for both halves.",
                "  The CLI now reads files through the new lexer, which halves the time on big inputs.",
                "  Delivered         - Parser split → merged into attention-load",
                "                    - CLI change → sent for review as change 4512",
                "  For you to check  - Whether the shim should stay past the next release",
                "                    - The review of change 4512",
                "",
                "  1  Reviewed        it leaves the list; the lead's pane stays until you close it",
                "  2  Close its lead  it leaves the list, and the lead's pane closes as w closes one; History "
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
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.2)
            goals = app.screen.query_one("#set-goals", Select)
            assert goals.value == "off"
            goals.value = "panes"
            await pilot.pause(0.1)
            assert app.config.coordinator and not app.config.goals_not_sessions
            await pilot.press("escape")
            await pilot.pause(0.1)

            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            assert lead.instructions() == [] and goal_done_takes() == {"summary"}
            await pilot.press("comma")
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.2)
            app.screen.query_one("#set-goals", Select).value = "lines"
            await pilot.pause(0.1)
            assert app.config.goals_not_sessions and config_mod.load(app.config.path).goals_not_sessions
            # From when its Claude Code next starts: it's told now, for then, and its tools take the new parts.
            assert lead.instructions() == [coordinator.LEAD_DECIDES, coordinator.GOALS_NOT_SESSIONS,
                                           coordinator.CARD_INSTRUCTIONS]
            assert goal_done_takes() == {"summary", *goal_wall.FIELDS}
            app.screen.query_one("#set-goals", Select).value = "panes"
            await pilot.pause(0.1)
            assert lead.instructions() == [] and goal_done_takes() == {"summary"}

    asyncio.run(go())


def test_nothing_is_kept_for_review_from_a_list_of_what_a_lead_or_session_assumed(projects, tmp_path,
                                                                                 isolated_home):
    """Assume and flag is gone: no session or lead is told to list what it assumed, a reply that lists some anyway
    makes no card, and the file it kept them in is neither read nor written, but left as it is."""
    kept = isolated_home / "assumptions.json"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text('[{"id": "a", "text": "from before"}]', encoding="utf-8")
    listed = "\n\nAssumptions:\n- Task 1: told it to keep the shim, not drop it\n- Split it in two"
    scripts = Prefixes({"Split the parser": [("pause", 0.3), text("Started it." + listed), done()],
                        "Do Parser.": [text("Split." + listed), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.goals_not_sessions, app.config.decision_cards = True, True, True
    app.config.autopilot = "autonomous"

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            goal = app.coordinator.role(lead.key)[0]
            await until(pilot, lambda: lead.state == WAITING)
            app.coordinator.add_tasks(goal, tasks("Parser"))
            app.coordinator.start_task(goal, 1)
            await until(pilot, lambda: len(fakes) == 2 and any("Split." in m for m in fakes[0].sent))
            await pilot.pause(0.2)
            for fake in fakes:  # the lead and its session: nothing asks for the list
                assert "Assumptions" not in fake.options.system_prompt.get("append", "")
            assert "Assumptions" not in next(m for m in fakes[0].sent if "Split." in m).split("Its reply")[0]
            assert app.open_cards() == []
            assert not hasattr(app, "assumed")
            assert kept.read_text(encoding="utf-8") == '[{"id": "a", "text": "from before"}]'

    asyncio.run(go())


# A task handed over (agentlens.handoffs), with goals, not sessions on ------------------------------------------

def test_a_task_handed_over_shows_as_it_has_no_lead_and_whoever_takes_it_over_keeps_its_replies(projects, tmp_path,
                                                                                                 monkeypatch):
    """No lead's pane says how it's going, so its own pane is on the wall, and under no coordinator. You type in it: what
    it had asked is answered as yours, its reply is yours, and the program that handed it over can't answer it any more.
    With tasks turned off after, it's a session of yours like any other, on the wall still."""
    from test_workers_app import ASK, Try

    from agentlens import tasks
    from agentlens.handoffs import BLOCKED, IN_ITS_SESSION, RUNNING, USER

    repo = tmp_path / "demo"
    (repo / ".git").mkdir(parents=True)
    at = Try(projects, repo, monkeypatch, [[ASK], [], []], {"coordinator": True, "goals_not_sessions": True})

    async def steps():
        app = at.app
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        key = at.worker.key
        assert app.goal_mode() and key in shown(app) and app.goal_views() == []
        assert at.worker.detail == "asks codex: Keep the old name?"

        app.composer_submit(key, "Keep it, and go on.")  # you take it over
        await at.until(lambda: len(at.fakes[0].sent) == 2 and at.waits())
        assert at.worker.events[-1].text == "That's it for now." and at.worker.detail == "turn finished"
        question = at.task.questions[0]
        assert (question.reply, question.replied_by, at.task.state) == (IN_ITS_SESSION, USER, RUNNING)
        said = (await at.ask("status"))["task"]
        assert said["questions"][0]["replied_by"] == USER and said["waiting_on"] == USER
        assert await at.ask("reply", number=1, text="Drop it") == {"error": tasks.REFUSED}
        app.action_refresh()
        await at.pilot.pause(0.2)
        assert key in shown(app) and len(at.fakes) == 1

        app.change_setting("handoffs", False)  # turned off: the session is yours, and stays
        app.action_refresh()
        await at.pilot.pause(0.2)
        assert key in shown(app) and app.goal_views() == [] and app.on_wall(key, tui_mod.ALL)
        app.composer_submit(key, "Add a test too.")
        await at.until(lambda: len(at.fakes[0].sent) == 3 and app.driven[key].state == WAITING)
        assert at.worker is None and app.driven[key].events[-1].text == "That's it for now."  # yours, read by no one
        assert key in shown(app) and len(at.fakes) == 1

    at.run(steps)
