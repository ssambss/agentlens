"""Decision cards: reading them, building them from each source, and answering them from the decisions
screen. No real CLI: a fake Claude Code, and autopilot's check faked."""

import asyncio
import io
import json
import re
from dataclasses import replace
from datetime import datetime, timezone

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
from conftest import plain, settings_filled
from rich.console import Console
from test_autopilot import command, fake_check, parsed, result
from test_coordinator import Panes, Prefixes, said
from test_driver import app_with_session, done, make, settle, started, text, until
from textual.widgets import Checkbox

from agentlens import attention, autopilot, coordinator, decisions, tui as tui_mod
from agentlens.autopilot import Decision
from agentlens.decisions import AUTOPILOT, CLAUDE, COORDINATOR, REQUEST, Card, Option
from agentlens.driver import APPROVAL, PERMISSION, QUESTION, WAITING, WORKING, PendingRequest
from agentlens.feed import Palette
from agentlens.model import AUTOPILOT as BY_AUTOPILOT, Event

CARD = """Profiling done: the schema is read again for every file.

**Decision:** Which cache should the parser use?
**Working on:** Make parsing large files fast enough for the CI run.
**What happened:** Profiling shows 70% of the time goes to reading the schema again;
caching it fixes that.
**Options:**
1. **Redis**: shared between workers; needs a Redis server in CI
2. **In-memory** - no setup; each worker warms its own cache
**Recommendation:** 2, because CI runs one worker.
**Can be undone:** Yes, easily: the cache sits behind one function."""


# Reading a card out of a reply ------------------------------------------------------------------------

def test_a_card_at_the_end_of_a_reply_is_read_field_by_field():
    card = decisions.parse(CARD)
    assert card == Card(
        "Which cache should the parser use?", goal="Make parsing large files fast enough for the CI run.",
        happened="Profiling shows 70% of the time goes to reading the schema again; caching it fixes that.",
        options=[Option("Redis", "shared between workers; needs a Redis server in CI"),
                 Option("In-memory", "no setup; each worker warms its own cache")],
        recommended=2, why="2, because CI runs one worker.",
        undo="Yes, easily: the cache sits behind one function.", by=CLAUDE)
    assert not card.urgent


def test_the_writer_marks_a_card_urgent_and_says_why():
    card = decisions.parse(CARD + "\n**Urgent:** yes, the release branch waits on it")
    assert card.urgent and card.urgent_why == "the release branch waits on it"
    assert not decisions.parse(CARD + "\n**Urgent:** no").urgent


def test_a_recommendation_can_name_its_option_instead_of_numbering_it():
    card = decisions.parse(CARD.replace("**Recommendation:** 2, because", "**Recommendation:** In-memory, as"))
    assert card.recommended == 2


def test_fields_written_other_ways_still_read():
    # "Goal" too: what sessions were told before "Working on", which they keep until their Claude Code starts again.
    reply = ("## Decision: Merge now or wait for review?\nGoal: ship the fix\nOptions:\n- Merge now - it ships tonight\n"
             "- Wait: it ships tomorrow\nRecommendation: Wait")
    card = decisions.parse(reply)
    assert card.question == "Merge now or wait for review?" and card.goal == "ship the fix"
    assert [o.label for o in card.options] == ["Merge now", "Wait"] and card.recommended == 2


def test_the_shape_sessions_are_told_is_the_one_read():
    shape = decisions.INSTRUCTION.split("\n\n")[1]  # the card, as the instruction gives it
    card = decisions.parse(shape)
    assert card.question == "the question, in one line"
    assert card.goal.startswith("what this session is working on") and card.happened.startswith("what you did")
    assert [o.label for o in card.options] == ["A short name for the first option",
                                               "A short name for the second option"]
    assert card.options[0].leads_to == "what picking it leads to, in a sentence"
    assert card.why and card.undo and card.urgent and card.urgent_why == "and why"


def test_what_follows_the_card_under_another_name_is_not_part_of_it():
    """Another list that ends replies, like the assumptions a session made, comes after the card."""
    card = decisions.parse(CARD + "\n\nAssumptions:\n- used pytest-benchmark, not timeit")
    assert card.undo == "Yes, easily: the cache sits behind one function."
    assert "pytest" not in json.dumps(card.fields())


def test_a_reply_without_a_card_has_none():
    assert decisions.parse("Done: the parser caches the schema now.") is None
    # The word on its own, with none of the card's other lines, isn't one.
    assert decisions.parse("Decision: we went with in-memory, as you said.") is None
    assert decisions.parse("**Goal:** faster parsing\n**Options:**\n1. Redis") is None  # no question


def test_the_last_card_in_a_reply_is_the_one():
    first = CARD.replace("Which cache should the parser use?", "Which parser?")
    assert decisions.parse(first + "\n\nOn second thought:\n\n" + CARD).question == "Which cache should the parser use?"


# From the other sources ------------------------------------------------------------------------------

def test_a_card_from_its_fields_keeps_only_what_makes_sense():
    card = decisions.from_fields({
        "question": "Merge the parser change?", "goal": "Split the parser", "happened": "Its tests pass.",
        "options": [{"label": "Merge it", "leads_to": "it ships tonight"}, {"label": "", "leads_to": "nothing"},
                    {"label": "Wait for review", "leads_to": "tomorrow"}],
        "recommended": 7, "why": "", "undo": "Reverting is one commit", "urgent": "yes", "urgent_why": "x",
    }, COORDINATOR)
    assert [o.label for o in card.options] == ["Merge it", "Wait for review"]  # one without a name dropped
    assert card.recommended == 0  # no option 7
    assert not card.urgent and card.urgent_why == ""  # only true is urgent
    assert card.by == COORDINATOR
    assert decisions.from_fields({"goal": "no question"}, COORDINATOR) is None
    assert decisions.from_fields(None, AUTOPILOT) is None
    many = decisions.from_fields({"question": "Which?", "options": [{"label": str(n)} for n in range(12)]}, CLAUDE)
    assert len(many.options) == decisions.OPTIONS  # a number key picks each


def test_a_card_kept_reads_back_the_same():
    card = decisions.parse(CARD + "\n**Urgent:** yes, CI is blocked")
    card.at = datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)
    back = decisions.from_fields(json.loads(json.dumps(card.fields())), CLAUDE)
    assert back == card


def test_questions_plans_and_permission_prompts_are_cards_from_what_they_carry():
    asked = PendingRequest("question", "AskUserQuestion", {"questions": [
        {"question": "Which colour?", "options": [{"label": "Red", "description": "matches the logo"},
                                                  {"label": "Blue (Recommended)", "description": "reads on dark"}]},
        {"question": "Which size?", "options": [{"label": "S"}, {"label": "L"}]}]}, "")
    card = decisions.from_request(asked, "I need a colour for the badge.")
    assert card.question == "Which colour? (question 1 of 2)" and card.happened == "I need a colour for the badge."
    assert card.options == [Option("Red", "matches the logo"), Option("Blue", "reads on dark")]
    assert card.recommended == 2 and card.by == REQUEST
    asked.answers["Which colour?"] = "Blue"
    assert decisions.from_request(asked).question == "Which size? (question 2 of 2)"
    asked.answers["Which size?"] = "L"
    assert decisions.from_request(asked) is None  # nothing left to ask

    plan = decisions.from_request(PendingRequest("plan", "ExitPlanMode", {"plan": "# Cache the schema\n1. ..."}, ""))
    assert plan.question == "Approve Claude's plan?" and plan.happened == "Claude planned: Cache the schema"
    assert [o.label for o in plan.options] == ["Approve and start", "Keep planning"]

    allow = decisions.from_request(PendingRequest("permission", "Bash", {"command": "make"}, "make"), "Building it.")
    assert allow.question == "Allow Bash: make?" and allow.happened == "Building it."
    assert [o.label for o in allow.options] == ["Allow", "Allow, and don't ask again", "Deny"]


def test_what_claude_said_before_it_asked_is_its_last_paragraph():
    assert decisions.last_said("Read the code.\n\nThe badge needs a **colour**.\n") == "The badge needs a colour."
    assert decisions.last_said("") == ""


# What sessions are told, and autopilot asked ----------------------------------------------------------

def test_what_a_session_is_told_goes_after_claude_codes_prompt_and_a_leads_instructions():
    d, _ = make({})
    assert d.engine.options(d).system_prompt == {"type": "preset", "preset": "claude_code"}  # nothing on top, as before
    told = ["Cards.", "", "Another."]
    d.instructions = lambda: told  # read as Claude Code starts
    assert d.engine.options(d).system_prompt == {"type": "preset", "preset": "claude_code", "append": "Cards.\n\nAnother."}
    d.options_extra = {"system_prompt": {"type": "preset", "preset": "claude_code", "append": "Lead."}}
    assert d.engine.options(d).system_prompt["append"] == "Lead.\n\nCards.\n\nAnother."
    told.remove("Cards.")  # each switches off alone
    assert d.engine.options(d).system_prompt["append"] == "Lead.\n\nAnother."
    told.clear()
    assert d.engine.options(d).system_prompt == {"type": "preset", "preset": "claude_code", "append": "Lead."}


def test_autopilot_is_asked_for_a_card_only_when_it_may_leave_you_a_turn_without_one():
    events = [decisions_event("you", "speed up the parser")]
    plain_prompt = autopilot.prompt("balanced", "Parser", events, "Redis or in-memory?")
    assert autopilot.CARD_ASK not in plain_prompt
    assert autopilot.prompt("balanced", "Parser", events, "Redis or in-memory?", card=True) == (
        plain_prompt + "\n\n" + autopilot.CARD_ASK)  # the same session and reply: nothing more is sent
    cmd = command(autopilot.schema(card=True))
    schema = json.loads(cmd[cmd.index("--json-schema") + 1])
    assert schema == autopilot.CARD_SCHEMA and schema["required"] == autopilot.SCHEMA["required"]  # card optional
    assert set(schema["properties"]["card"]["properties"]) == {"question", *decisions.FIELDS}


def decisions_event(kind, text):
    from agentlens.model import Event

    return Event(datetime(2026, 12, 2, tzinfo=timezone.utc), kind, text, text)


def test_autopilots_card_comes_with_a_turn_it_leaves_you_only():
    card = {"question": "Redis or in-memory?", "goal": "Faster parsing", "happened": "Profiled it",
            "options": [{"label": "Redis", "leads_to": "shared"}, {"label": "In-memory", "leads_to": "no setup"}],
            "recommended": 2, "why": "One worker in CI", "undo": "Easy", "urgent": False, "urgent_why": ""}
    left = parsed(result({"action": "ask", "message": "", "reason": "Claude wants you to pick", "card": card}))
    assert left.card.question == "Redis or in-memory?" and left.card.by == AUTOPILOT and left.card.recommended == 2
    went_on = parsed(result({"action": "continue", "message": "go on", "reason": "x", "card": card}))
    assert went_on.card is None
    assert parsed(result({"action": "ask", "message": "", "reason": "x"})).card is None


def test_a_session_asks_autopilot_for_a_card_when_its_reply_has_none(monkeypatch):
    asked = []
    monkeypatch.setattr(autopilot, "decide", lambda *args, **kw: asked.append(kw.get("card")) or Decision("", "x"))

    async def go():
        d, _ = make({})
        await d._decide("balanced", "", [], "Redis or in-memory?")
        d.decision_cards = True
        await d._decide("balanced", "", [], "Redis or in-memory?")
        d.card = decisions.parse(CARD)
        await d._decide("balanced", "", [], CARD)
    asyncio.run(go())
    assert asked == [False, True, False]  # off; on, with no card in the reply; on, with one


def test_a_leads_ask_you_takes_a_cards_fields_while_cards_are_on(tmp_path, monkeypatch):
    import claude_agent_sdk

    made = []
    real = claude_agent_sdk.create_sdk_mcp_server
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server",
                        lambda name, tools: made.append(tools) or real(name, tools=tools))

    def asks_with():
        return set(next(t for t in made[-1] if t.name == "ask_you").input_schema["properties"])

    def question():
        return next(t for t in made[-1] if t.name == "ask_you").input_schema["properties"]["question"]

    panes = Panes()
    c, goal = panes.coordinator(tmp_path)
    options = c.lead_options(goal)
    assert options["system_prompt"]["append"] == coordinator.INSTRUCTIONS and asks_with() == {"question"}  # as before
    assert question() == {"type": "string"}  # all they read
    cards = [True]
    c.cards = lambda: cards[0]
    options = c.lead_options(goal)
    assert asks_with() == {"question", *decisions.FIELDS}
    assert question()["description"] == coordinator.ASK_CARD_QUESTION  # the decision in a line: the card has the rest
    assert options["system_prompt"]["append"] == coordinator.INSTRUCTIONS  # what it's told on top comes as it starts

    question = "Should the parser keep the old API? " + "It has three callers outside this repository. " * 6
    said(c.ask_you(goal, question, {"question": question, "options": [
        {"label": "Keep it", "leads_to": "the callers go on working"},
        {"label": "Drop it", "leads_to": "the three callers break"}], "recommended": 1, "why": "Callers",
        "undo": "Dropping it later is easy; bringing it back isn't", "urgent": True, "urgent_why": "two tasks wait"}))
    assert len(goal.asking) == 200  # the line under its title
    kept = coordinator.load(tmp_path / "goals.json")[goal.id].card  # after a restart too
    card = decisions.from_fields(kept, COORDINATOR)
    assert card.question == " ".join(question.split())  # the card has all of it
    assert [o.label for o in card.options] == ["Keep it", "Drop it"] and card.urgent and card.at is not None
    c.turn_ended("lead", True, "")  # its turn, which asked you
    c.turn_ended("lead", True, "")  # your answer
    assert goal.card == {} and goal.asking == ""
    cards[0] = False
    c.ask_you(goal, "Merge it?")
    assert goal.card == {}  # off: no card


# How a card reads ---------------------------------------------------------------------------------------

def test_a_cards_parts_wrap_under_their_own_start_in_a_narrow_window_too():
    """Which session it's from first, then each part under its label: a line that wraps goes on under where its text
    starts, never back at the left edge, and the option recommended says so under its name."""
    asked = datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)
    card = replace(decisions.parse(CARD + "\n**Urgent:** yes, the release waits on it"), title="Parser speed-up",
                   at=asked)
    console = Console(width=64, record=True, file=io.StringIO())
    console.print(tui_mod.card_text(card, "parser-cache · agentlens", Palette(), asked.astimezone().date()))
    assert [line.rstrip() for line in console.export_text().splitlines()] == [
        f"Decision  Parser speed-up  parser-cache · agentlens        {asked.astimezone():%H:%M}",
        "  Urgent         the release waits on it",
        "  Working on     Make parsing large files fast enough for the CI",
        "                 run.",
        "  What happened  Profiling shows 70% of the time goes to reading",
        "                 the schema again; caching it fixes that.",
        "",
        "  Which cache should the parser use?",
        "  1  Redis        shared between workers; needs a Redis server",
        "                  in CI",
        "  2  In-memory    no setup; each worker warms its own cache",
        "     recommended",
        "",
        "  Recommended    2, because CI runs one worker.",
        "  Can be undone  Yes, easily: the cache sits behind one",
        "                 function."]


def test_a_card_without_what_its_session_works_on_says_what_you_asked_it():
    card = Card("Allow Bash: make?", asked="Build the release notes for 2.4",
                options=list(decisions.PERMISSION_OPTIONS))
    text = plain(tui_mod.card_text(card, "", Palette(), datetime.now().date()))
    assert "  You asked  Build the release notes for 2.4" in text
    assert "You asked" not in plain(tui_mod.card_text(replace(card, goal="Release 2.4"), "", Palette(),
                                                      datetime.now().date()))  # its own words come first

    class Session:
        events = [Event(None, "you", "/model opus"), Event(None, "you", "Build the release notes for 2.4"),
                  Event(None, "you", "yes")]

    assert tui_mod.first_asked(Session()) == "Build the release notes for 2.4"  # not a slash command


# In the app --------------------------------------------------------------------------------------------

def approvals() -> list[tuple[str, str, str]]:
    """The approvals the attention log has (M's measures): how, what, and by whom."""
    return [(e["how"], e.get("what", ""), e["by"]) for e in attention.load() if e["kind"] == attention.APPROVED]


def shown(app) -> list[str]:
    """The decisions screen's cards, as they read."""
    listing = app.screen.query_one("#decisions-list")
    return [plain(option.prompt) for option in listing.options]


def test_a_card_in_a_reply_is_answered_from_the_decisions_screen(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {
        "speed up the parser": [("pause", 0.5), text(CARD + "\n**Urgent:** yes, the release waits on it"), done()],
        "In-memory": [text("Using in-memory."), done()]})
    app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)  # you're on another session when it asks
            assert decisions.INSTRUCTION in fakes[0].options.system_prompt["append"]
            await until(pilot, lambda: driven.state == WAITING and app.sessions[driven.key].state == WAITING)
            # Its alert names the decision.
            alert = next(n for n in app._notifications if "waiting on you" in n.title)
            assert alert.message.startswith("[b]Urgent: Which cache should the parser use?[/b]\n")
            assert "b lists your decisions" in alert.message
            assert any("1 to decide" in str(s.render()) for s in app.query("#summary"))

            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen))
            (card,) = shown(app)
            lines = [line.rstrip() for line in card.splitlines()]
            # Which session, where and since when; then what it's working on and what happened, the question and
            # its options, and the advice: each part's text wraps under itself.
            assert lines[0].startswith("Decision  speed up the parser  repo")
            assert re.search(r"\s{2}\d\d:\d\d$", lines[0])  # when it asked, at the right
            assert lines[1:] == [
                "  Urgent         the release waits on it",
                "  Working on     Make parsing large files fast enough for the CI run.",
                "  What happened  Profiling shows 70% of the time goes to reading the schema again; caching it fixes "
                "that.",
                "",
                "  Which cache should the parser use?",
                "  1  Redis        shared between workers; needs a Redis server in CI",
                "  2  In-memory    no setup; each worker warms its own cache",
                "     recommended",
                "",
                "  Recommended    2, because CI runs one worker.",
                "  Can be undone  Yes, easily: the cache sits behind one function."]

            await pilot.press("2")  # sent as your answer, as if you'd typed it in its box
            await until(pilot, lambda: fakes[0].sent[-1] == "In-memory")
            assert approvals() == [(attention.DECISION, "In-memory", "you")]  # a decision you picked
            assert [(e.text, e.tag) for e in driven.events if e.kind == "you"][-1] == ("In-memory", "")
            await until(pilot, lambda: app.screen.shown == [])  # answered: it leaves the list
            assert "Nothing to decide" in plain(app.screen.query_one("#decisions-head").render())
            assert any(n.title == "Sent to speed up the parser" and n.message == "In-memory" for n in app._notifications)

            await pilot.press("b")  # b again: back where you were
            await until(pilot, lambda: not isinstance(app.screen, tui_mod.DecisionsScreen))

    asyncio.run(go())


def test_a_card_its_session_moved_on_from_leaves_the_list(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {
        "speed up the parser": [text(CARD), done()], "use redis": [text("On it."), done()]})
    app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed up the parser")
            await until(pilot, lambda: driven.card is not None and driven.state == WAITING)
            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            card = app.screen.shown[0]
            app.composer_submit(driven.key, "use redis")  # you answered it in its pane
            await until(pilot, lambda: app.screen.shown == [])
            assert not app.answer_card(card, number=1)  # a pick from before goes nowhere
            await pilot.pause(0.1)
            assert fakes[0].sent[-1] == "use redis"
            assert any(n.message == "Its session has moved on from it, so nothing was sent."
                       for n in app._notifications)

    asyncio.run(go())


def test_your_own_answer_typed_on_the_decisions_screen_goes_to_a_leads_question(projects, tmp_path):
    scripts = Prefixes({"Split the parser": [("pause", 0.5), text("I've asked you."), done()],
                        "Keep it, but mark it deprecated": [text("Noted."), done()]})
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.coordinator, app.config.decision_cards = True, True
    question = "Should the parser keep the old API? " + "Three callers outside this repository use it. " * 5

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            goal = app.coordinator.role(lead.key)[0]
            # Its ask_you, as the lead's tool call gives it, before its turn ends.
            app.coordinator.ask_you(goal, question, {"question": question, "goal": "Split the parser by format",
                                                     "options": [{"label": "Keep it", "leads_to": "callers work"},
                                                                 {"label": "Drop it", "leads_to": "three break"}],
                                                     "recommended": 1, "why": "the callers", "urgent": True,
                                                     "urgent_why": "both tasks wait on it"})
            await until(pilot, lambda: lead.state == WAITING and lead.detail.startswith("Should the parser"))
            assert decisions.INSTRUCTION not in fakes[0].options.system_prompt["append"]  # it asks with ask_you
            assert coordinator.CARD_INSTRUCTIONS in fakes[0].options.system_prompt["append"]

            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            (card,) = shown(app)
            lines = [line.rstrip() for line in card.splitlines()]
            assert "◆ Split the parser" in lines[0] and "the coordinator asks" in lines[0]
            assert lines[1:3] == ["  Urgent       both tasks wait on it", "  Working on   Split the parser by format"]
            assert " ".join(question.split()) in " ".join(card.split())  # all of it, not the 200 under its title

            await pilot.press("i")  # your own answer
            box = app.screen.query_one("#decisions-answer")
            assert box.display and app.screen.focused is box
            await pilot.press("1")  # in the box, a number types
            assert box.value == "1" and fakes[0].sent == ["Split the parser"]
            box.value = "Keep it, but mark it deprecated"
            await pilot.press("enter")
            await until(pilot, lambda: fakes[0].sent[-1] == "Keep it, but mark it deprecated")
            assert approvals() == []  # your own words: a message of yours, not a pick
            assert lead.events[-1].tag == ""  # yours, not the coordinator's
            await until(pilot, lambda: app.screen.shown == [] and not box.display)
            await until(pilot, lambda: lead.state == WAITING and goal.asking == "" and goal.card == {})

    asyncio.run(go())


def test_autopilot_fills_in_a_card_for_a_turn_it_leaves_you(projects, tmp_path):
    card = Card("Redis or in-memory for the parser cache?", goal="Faster parsing",
                options=[Option("Redis", "shared by workers"), Option("In-memory", "no setup")], recommended=2,
                why="CI runs one worker", undo="Easy to change: one function")
    # Its next turn, after your pick, it leaves you with no card.
    decide, asked = fake_check(Decision("", "Claude wants you to pick: Redis or in-memory", card=card),
                               Decision("", "Claude went with Redis"))
    app, folder, fakes = app_with_session(projects, tmp_path, {
        "speed it up": [text("Which cache: Redis or in-memory?"), done()], "Redis": [text("Redis it is."), done()]})
    app.config.decision_cards, app.config.autopilot = True, "balanced"
    app.decide = decide

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed it up")
            await until(pilot, lambda: driven.state == WAITING and driven.card is not None)
            assert driven.detail == "Claude wants you to pick: Redis or in-memory"
            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            (shown_card,) = shown(app)
            assert "card by autopilot" in shown_card.splitlines()[0]
            await pilot.press("1")
            await until(pilot, lambda: fakes[0].sent[-1] == "Redis")
            assert approvals() == [(attention.DECISION, "Redis", "you")]
            you = [e for e in driven.events if e.kind == "you"][-1]
            assert you.tag != BY_AUTOPILOT and you.tag == ""  # your pick, not autopilot's answer
            assert driven.piloted == 0  # and autopilot counts again from it
            await until(pilot, lambda: app.screen.shown == [])

    asyncio.run(go())


def test_questions_permission_prompts_and_plans_are_answered_from_their_cards(projects, tmp_path):
    question = {"questions": [{"question": "Which colour?", "options": [
        {"label": "Red", "description": "matches the logo"}, {"label": "Blue (Recommended)", "description": "reads on dark"}]}]}
    app, folder, fakes = app_with_session(projects, tmp_path, {
        "ask me": [text("The badge needs a colour."), ("ask", "AskUserQuestion", question), text("Blue."), done()],
        "build it": [("ask", "Bash", {"command": "make"}), text("Not built."), done()],
        "plan it": [("ask", "ExitPlanMode", {"plan": "# Cache the schema\n1. Add the cache"}), text("Going."), done()]})
    app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            asking = await started(app, pilot, folder, prompt="ask me")
            await until(pilot, lambda: asking.state == QUESTION)
            building = await started(app, pilot, folder, prompt="build it")
            await until(pilot, lambda: building.state == PERMISSION)
            planning = await started(app, pilot, folder, prompt="plan it")
            await until(pilot, lambda: planning.state == APPROVAL)
            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and len(app.screen.shown) == 3)
            cards = shown(app)  # oldest first
            # Claude's question says nothing of what the session is working on: the card says what you asked it.
            assert [line.rstrip() for line in cards[0].splitlines()[1:]] == [
                "  You asked      ask me",
                "  What happened  The badge needs a colour.",
                "",
                "  Which colour?",
                "  1  Red          matches the logo",
                "  2  Blue         reads on dark",
                "     recommended"]
            assert "(Recommended)" not in cards[0]
            assert "Allow Bash: make?" in cards[1] and "Approve Claude's plan?" in cards[2]

            await pilot.press("2")  # Blue, as Claude Code takes it: its label as Claude gave it
            await settle(lambda: fakes[0].decisions)
            assert fakes[0].decisions[0].updated_input["answers"] == {"Which colour?": "Blue (Recommended)"}
            await until(pilot, lambda: len(app.screen.shown) == 2)
            await pilot.press("3")  # deny, on the permission card that's in its place now
            await settle(lambda: fakes[1].decisions)
            assert isinstance(fakes[1].decisions[0], PermissionResultDeny)
            await until(pilot, lambda: len(app.screen.shown) == 1)
            await pilot.press("5")  # no such option: nothing's sent
            await pilot.pause(0.1)
            assert fakes[2].decisions == [] and len(app.screen.shown) == 1
            await pilot.press("1")  # approve the plan
            await settle(lambda: fakes[2].decisions)
            assert isinstance(fakes[2].decisions[0], PermissionResultAllow)
            # Each pick an approval, once: the plan as a plan you approved.
            assert approvals() == [(attention.DECISION, "Blue", "you"), (attention.DECISION, "Deny", "you"),
                                   (attention.PLAN, "", "you")]
            await until(pilot, lambda: app.screen.shown == [])

    asyncio.run(go())


def test_enter_on_a_card_opens_its_session(projects, tmp_path):
    app, folder, _ = app_with_session(projects, tmp_path, {"speed up the parser": [text(CARD), done()]})
    app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: driven.card is not None and driven.state == WAITING)
            await pilot.press("b")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            await pilot.press("i", "x", "escape")  # Esc leaves the box, not the list
            await pilot.pause(0.1)
            box = app.screen.query_one("#decisions-answer")
            assert isinstance(app.screen, tui_mod.DecisionsScreen) and not box.display
            assert app.screen.focused is app.screen.query_one("#decisions-list")
            await pilot.press("enter")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.ZoomScreen))
            assert app.screen.session_id == driven.key

    asyncio.run(go())


def test_with_decision_cards_off_sessions_are_told_nothing_and_b_does_nothing(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {"speed up the parser": [text(CARD), done()]})

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed up the parser")
            await until(pilot, lambda: driven.state == WAITING)
            assert fakes[0].options.system_prompt == {"type": "preset", "preset": "claude_code"}
            assert driven.card is None and app.open_cards() == []
            await pilot.press("b")
            await pilot.pause(0.1)
            assert app.screen is app.screen_stack[0]
            assert "Decisions" not in [command.title for command in app.get_system_commands(app.screen)]

    asyncio.run(go())


def test_the_setting_turns_cards_on_for_the_sessions_here(projects, tmp_path, isolated_home):
    from agentlens import config as config_mod

    app, folder, fakes = app_with_session(projects, tmp_path, {"hi": [text("Hello."), done()]})
    app.config.path = isolated_home / "config.yaml"

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            driven = await started(app, pilot, folder, prompt="hi")
            assert driven.instructions() == []
            await pilot.press("comma")
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.2)
            box = app.screen.query_one("#set-decision-cards", Checkbox)
            assert not box.value
            box.value = True
            await pilot.pause(0.1)
            assert app.config.decision_cards and config_mod.load(app.config.path).decision_cards
            # From when its Claude Code next starts: it's told now, for then.
            assert driven.instructions() == [decisions.INSTRUCTION] and driven.decision_cards
            assert decisions.INSTRUCTION in driven.engine.options(driven).system_prompt["append"]
            box.value = False
            await pilot.pause(0.1)
            assert driven.instructions() == [] and not driven.decision_cards

    asyncio.run(go())
