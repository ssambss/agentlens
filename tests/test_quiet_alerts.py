"""Quiet alerts: a session agentlens runs calls you only when something waits on you, once you pause, and one that's
just done gets a mark; z puts one in front while the rest wait. No real CLI: a fake Claude Code."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import plain
from test_batching import DOCS_CARD, URGENT, alerts, rings
from test_coordinator import Prefixes, tasks
from test_decisions import CARD
from test_driver import app_with_session, done, make, settle, started, text, until
from test_goal_wall import QUESTION_ASKED, shown
from textual import events
from textual.widgets import Select, Static

from agentlens import attention, autopilot, batching, config as config_mod, decisions, tui as tui_mod
from agentlens.autopilot import Decision
from agentlens.driver import QUESTION, WAITING, WORKING
from agentlens.tui_driven import ComposerInput

DONE = "The parser is faster now, and all the tests pass."


# The rules --------------------------------------------------------------------------------------------

def test_youre_on_another_session_for_a_few_minutes_after_writing_to_it():
    now = datetime.now(timezone.utc)
    just = ("a", now - timedelta(minutes=1))
    assert batching.writing_elsewhere(just, "b", now)
    assert not batching.writing_elsewhere(just, "a", now)  # its own answer is no interruption
    assert not batching.writing_elsewhere(("a", now - batching.PAUSE), "b", now)
    assert not batching.writing_elsewhere(None, "b", now)


@pytest.mark.parametrize("reply, asks", [
    (DONE, False),
    ("It works. Want me to commit it?", True),
    ("Shall I commit it?\n\nAll the tests pass.", True),
    ("Fixed. See https://example.com/a?b=c and `x ? y : z`.\n\n```\nwhat?\n```", False),
    ("Why was it slow? The schema was read again.\n\nOne.\n\nTwo.\n\nThree.", False),
])
def test_a_reply_without_a_card_asks_by_its_last_paragraphs(reply, asks):
    assert decisions.asks(reply) is asks


def test_autopilot_says_whether_anything_waits_on_you_only_when_asked():
    assert "done" not in autopilot.schema(card=True)["properties"]
    assert autopilot.DONE_ASK not in autopilot.prompt("balanced", "", [], DONE, card=True)
    shape = autopilot.schema(card=True, learned=True, done=True)
    assert {"done", "rules"} <= set(shape["required"]) and "done" not in autopilot.CARD_SCHEMA["properties"]
    assert autopilot.prompt("balanced", "", [], DONE, card=True, done=True).endswith(autopilot.DONE_ASK)

    def parsed(**answer):
        return autopilot.read({"action": "ask", "message": "", "reason": "It's done", **answer})

    assert parsed(done=True).done and not parsed(done=False).done and not parsed().done
    assert not parsed(done=True, action="continue", message="go on").done
    card = {"question": "Which?", "goal": "g", "happened": "h", "options": [], "recommended": 0, "why": "", "undo": "",
            "urgent": False}
    assert not parsed(done=True, card=card).done  # it says both: the decision goes first


def test_the_setting_is_kept(tmp_path):
    path = tmp_path / "config.yaml"
    config_mod.save(config_mod.Config(path=path, quiet_alerts=True))
    assert config_mod.load(path).quiet_alerts and not config_mod.Config().quiet_alerts
    assert "quiet_alerts" in config_mod.PORTABLE


# A session's turn -------------------------------------------------------------------------------------

def ended(reply, isolated_home, pilot=None, **kwargs):
    """A session whose turn has ended with this reply. `pilot`: what autopilot makes of it."""
    async def go():
        async def decide(*_):
            if isinstance(pilot, Exception):
                raise pilot
            return pilot
        d, _ = make({"go": [text(reply), done()]}, **({"autopilot": "autonomous", "decide": decide} if pilot else {}))
        d.decision_cards = d.quiet_alerts = True
        await d.start("go")
        await settle(lambda: d.state == WAITING and d.detail != "ready")
        needs = [e for e in attention.load() if e["kind"] == attention.NEEDS]
        finished = d.finished
        d.call_you("over to you")
        assert not d.finished  # the coordinator's call is one
        await d.close()
        return finished, len(needs)
    return asyncio.run(go())


@pytest.mark.parametrize("reply, pilot, finished", [
    (DONE, None, True),
    (CARD, None, False),
    ("Shall I commit it?", None, False),
    (DONE, Decision("", "It's done", done=True), True),
    ("Done. Anything else?", Decision("", "It's done", done=True), True),  # autopilot read it: no guessing
    (DONE, Decision("", "It wants you to sign in"), False),
    (DONE, RuntimeError("no answer"), False),
    (DONE, Decision("", "It asks to push", rule="Pushes are mine", would_say="go on", done=True), True),
])
def test_a_turn_with_nothing_that_waits_on_you_is_finished_and_isnt_counted_as_needing_you(
        reply, pilot, finished, isolated_home):
    if pilot is not None and getattr(pilot, "rule", ""):
        pilot, finished = Decision("", "It asks to push", rule="Pushes are mine", would_say="go on"), False
    assert ended(reply, isolated_home, pilot) == (finished, 0 if finished else 1)


# In the app -------------------------------------------------------------------------------------------

def quiet_app(projects, tmp_path, scripts):
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.decision_cards = app.config.quiet_alerts = True
    rang = []
    app.bell = lambda: rang.append(1)
    return app, folder, rang


def top(app) -> str:
    return plain(app.query_one("#summary", Static).render())


def where(app) -> str:
    return plain(app.query_one("#where", Static).render())


SCRIPTS = {"build it": [("pause", 20)],
           "speed up the parser": [("pause", 1.0), text(CARD), done()],
           "speed it up slowly": [("pause", 3.0), text(CARD), done()],
           "move the docs": [("pause", 1.0), text(DOCS_CARD), done()],
           "fix the typo": [("pause", 0.6), text(DONE), done()],
           "ship it": [("pause", 1.0), text(CARD + URGENT), done()]}


def test_one_thats_done_gets_a_mark_and_no_ring_and_j_goes_to_it_last(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            typo = await started(app, pilot, folder, prompt="fix the typo")
            assert typo.instructions() == [decisions.INSTRUCTION, decisions.QUIET]
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            build = await started(app, pilot, folder, prompt="build it")
            await until(pilot, lambda: rang)  # the parser's card: you aren't writing to anything
            await until(pilot, lambda: "✓ 1 finished" in top(app))
            assert len(rings()) == 1 and rings()[0]["sessions"] == [parser.key]
            assert "1 need you" in top(app) and "1 to decide" in top(app)
            pane = next(p for p in app.query(tui_mod.SessionPane) if p.session_id == typo.key)
            assert plain(pane.border_subtitle).startswith("✓ finished") and pane.has_class("st-other")

            app.action_jump()
            await until(pilot, lambda: isinstance(app.screen, tui_mod.ZoomScreen))
            assert app.screen.session_id == parser.key  # what waits on you goes first
            await pilot.pause(0.2)
            app.action_jump()
            await until(pilot, lambda: app.screen.session_id == typo.key)
            await until(pilot, lambda: not app._finished)  # read
            app.pop_screen()
            await pilot.pause(0.2)
            assert "finished" not in top(app) and plain(pane.border_subtitle).startswith("finished")
            assert build.state == WORKING and len(rang) == 1

    asyncio.run(go())


def test_while_you_write_to_one_the_others_wait_and_one_ring_calls_you_once_you_pause(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            mine = await started(app, pilot, folder)
            await pilot.press("i", "h", "i")  # you're typing to it
            assert app._wrote[0] == mine.key
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            docs = await started(app, pilot, folder, prompt="move the docs")
            app.query_one(f"#s-{mine.key}").focus()  # one you're looking at has nothing to call you for
            await until(pilot, lambda: {parser.key, docs.key} <= set(app._held))
            assert rang == [] and alerts(app) == [] and rings() == []
            assert len(app.open_cards()) == 2 and app.batch_line() == "2 held until you pause"
            app._batch_check()
            assert rang == []  # still at it
            app._batch_check(datetime.now(timezone.utc) + batching.PAUSE)
            assert rang == [1] and not app._held and set(rings()[0]["sessions"]) == {parser.key, docs.key}
            await until(pilot, lambda: alerts(app))
            assert alerts(app)[0].title == "2 decisions waiting"

    asyncio.run(go())


def test_the_one_you_wrote_to_calls_you_when_it_answers_and_an_urgent_one_always(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            app.wrote(parser.key)
            await started(app, pilot, folder)  # you've moved on to another pane
            await until(pilot, lambda: rang)
            assert rings()[0]["sessions"] == [parser.key]
            ship = await started(app, pilot, folder, prompt="ship it")
            mine = await started(app, pilot, folder)
            app.wrote(mine.key)
            await until(pilot, lambda: len(rang) == 2)
            assert rings()[1]["sessions"] == [ship.key]

    asyncio.run(go())


def test_in_front_only_that_shows_and_the_rest_wait_until_youre_done_with_it(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            parser = await started(app, pilot, folder, prompt="speed it up slowly")
            build = await started(app, pilot, folder, prompt="build it")
            await pilot.press("z")
            await until(pilot, lambda: shown(app) == {build.key})
            assert app.front == build.key and where(app).startswith("in front: build it")
            await until(pilot, lambda: parser.key in app._held, steps=300)
            app._batch_check(datetime.now(timezone.utc) + timedelta(hours=2))  # however long you take
            assert rang == [] and "until you're done with build it" in app.batch_line()
            await until(pilot, lambda: "1 waiting" in where(app))
            await pilot.press("z")
            await until(pilot, lambda: rang == [1])  # at once: you've said you're done
            assert shown(app) == {parser.key, build.key} and "in front" not in where(app)

            # Going to another, or starting one, lets the rest back too.
            await pilot.press("z")
            assert app.front == build.key
            app.action_open_session(parser.key)
            await pilot.pause(0.2)
            assert app.front == "" and app.screen.session_id == parser.key
            app.pop_screen()
            await pilot.pause(0.2)
            app.action_in_front()
            assert app.front
            await started(app, pilot, folder)
            assert app.front == "" and len(shown(app)) == 3

    asyncio.run(go())


def test_zoomed_in_it_goes_in_front_from_its_box_or_outside_it_and_the_top_line_says_so(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)

    def head() -> str:
        return plain(app.screen.query_one("#zoom-where", Static).render())

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            parser = await started(app, pilot, folder, prompt="speed it up slowly")
            build = await started(app, pilot, folder, prompt="build it")
            app.action_open_session(build.key)
            await until(pilot, lambda: isinstance(app.focused, ComposerInput))
            assert "in front" not in head()
            assert "Alt+Z" in plain(app.screen.query_one(".composer-hint", Static).render())
            box = app.focused
            await pilot.press("z")
            app.post_message(events.Key("alt+z", "z"))  # as a terminal sends it, with the letter
            await until(pilot, lambda: app.front)
            assert box.value == "z" and app.focused is box  # z is a letter there, and you go on typing
            assert app.front == build.key and head().startswith("in front") and "alt+z lets the rest back" in head()
            await until(pilot, lambda: parser.key in app._held, steps=300)
            await until(pilot, lambda: "1 waiting" in head())
            assert rang == []
            await pilot.press("alt+z")
            assert app.front == "" and "in front" not in head() and rang == [1] and box.value == "z"

            await pilot.press("escape", "z")  # out of the box, still zoomed in
            assert isinstance(app.screen, tui_mod.ZoomScreen)
            assert app.front == build.key and head().startswith("in front")
            app.pop_screen()
            await pilot.pause(0.2)
            assert shown(app) == {build.key} and where(app).startswith("in front: build it")

    asyncio.run(go())


def test_without_it_a_done_session_rings_as_always_and_z_says_where_to_turn_it_on(projects, tmp_path):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)
    app.config.quiet_alerts = False

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            typo = await started(app, pilot, folder, prompt="fix the typo")
            assert typo.instructions() == [decisions.INSTRUCTION]
            await started(app, pilot, folder, prompt="build it")
            await until(pilot, lambda: rang)
            await until(pilot, lambda: "1 need you" in top(app))
            assert "finished" not in top(app)
            await pilot.press("z")
            await pilot.pause(0.1)
            assert app.front == "" and any(n.title == "Nothing put in front" for n in app._notifications)

    asyncio.run(go())


def test_the_settings_screen_picks_it_and_off_again_what_was_held_rings(projects, tmp_path, isolated_home):
    app, folder, rang = quiet_app(projects, tmp_path, SCRIPTS)
    app.config.quiet_alerts = False

    async def go():
        async with app.run_test(size=(160, 60)) as pilot:
            parser = await started(app, pilot, folder, prompt="speed it up slowly")
            mine = await started(app, pilot, folder)
            app.push_screen(tui_mod.SettingsScreen())
            await until(pilot, lambda: isinstance(app.screen, tui_mod.SettingsScreen) and app.screen.query("#set-batch"))
            select = app.screen.query_one("#set-batch", Select)
            select.value = "quiet"
            await until(pilot, lambda: app.config.quiet_alerts)
            assert parser.quiet_alerts and app.config.batch_minutes == 0
            assert "3 minutes" in plain(app.screen.query_one("#set-batch-note", Static).render())
            app.wrote(mine.key)
            await until(pilot, lambda: parser.key in app._held, steps=300)
            assert rang == []
            select.value = 0
            await until(pilot, lambda: rang == [1])
            assert not app.config.quiet_alerts and not parser.quiet_alerts

    asyncio.run(go())


def test_a_goal_in_front_shows_as_it_did_and_its_own_sessions_call_you(projects, tmp_path):
    scripts = Prefixes({
        "Split the parser": [text("I'll plan it."), done()],
        "Do Parser.": [("pause", 1.0), ("ask", "AskUserQuestion", QUESTION_ASKED), text("Kept."), done()],
        "Parser (task 1) ended a turn": [text("Good."), done()],
        "speed it up slowly": SCRIPTS["speed it up slowly"],
    })
    app, folder, rang = quiet_app(projects, tmp_path, scripts)
    app.config.coordinator = app.config.goals_not_sessions = True

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            other = await started(app, pilot, folder, prompt="speed it up slowly")
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING and lead.key in shown(app))
            goal = app.coordinator.role(lead.key)[0]
            app.action_open_session(lead.key)
            await pilot.pause(0.2)
            app.action_in_front()
            assert app.front == tui_mod.GOAL_VIEW + goal.id and app.front_name().startswith("◆ ")
            app.pop_screen()
            app.coordinator.add_tasks(goal, tasks("Parser"))
            app.config.autopilot = "autonomous"  # it needs no yes to start tasks
            app.coordinator.start_task(goal, 1)
            parser = next(d for d in app.driven.values() if d not in (lead, other))
            await until(pilot, lambda: shown(app) == {lead.key})  # its session, only once it needs you
            await until(pilot, lambda: parser.state == QUESTION and shown(app) == {lead.key, parser.key})
            await until(pilot, lambda: other.key in app._held, steps=300)
            assert not app.held_back(parser.key) and app.held_back(other.key)

    asyncio.run(go())
