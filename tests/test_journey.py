"""A session's journey: reading its blocks out of replies, and the screen that gathers them. No real CLI."""

import asyncio
import json
from datetime import timedelta

from conftest import T0, plain, settings_filled, text as record, write_jsonl
from test_driver import app_with_session, done, started, text, until
from textual.widgets import Checkbox

from agentlens import decisions, journey
from agentlens.clipboard import PastedImage
from agentlens.driver import WAITING, PendingRequest
from agentlens.feed import Palette
from agentlens.journey import DISCUSSION, HOW, LEFT, NOTE, PICTURE
from agentlens.model import Event
from agentlens.tui import JourneyScreen, journey_parts

HOW_1 = """Here's my plan.

## How: faster parsing

**Structure**
A new cache, used by the parser.

**Flow**
Open → read the schema once → parse"""
HOW_2 = HOW_1.replace("A new cache", "The old cache")
NOTE_1 = """## Note: the cache is in

**Structure**
The parser reads the schema through the cache.

**Different from the plan**
Nothing."""
PICTURE_1 = """## Full picture: faster parsing

**Before**
Each file read the schema again.

**Now**
The schema is read once.

### More
- a list under a lower heading stays

**Dropped**
Sharing the cache."""

TALK = """## Discussion: where to keep the schema

**Path**
1. A file each: 40 ms a read
2. You asked about two workers

**Decided**
In memory."""


def kinds(work):
    return [e.kind for e in work.entries]


# Reading blocks ----------------------------------------------------------------------------------------

def test_a_block_runs_to_the_next_heading_rule_or_decision_card():
    for after in ("## Next\nother words", "---\nother words", "**Decision:** Which one?\nother words",
                  "### Decision: Which one?\nother words", "**Decision for you:** Which one?\nother words"):
        [entry] = journey.parse(f"{PICTURE_1}\n\n{after}")
        assert (entry.kind, entry.title) == (PICTURE, "faster parsing")
        assert entry.body.startswith("**Before**") and entry.body.endswith("Sharing the cache.")
        assert "a list under a lower heading stays" in entry.body
    two = journey.parse(f"{NOTE_1}\n\n{PICTURE_1}")
    assert [e.kind for e in two] == [NOTE, PICTURE] and two[0].body.endswith("Nothing.")


def test_other_headings_and_code_are_no_blocks():
    assert journey.parse("## Note: the tests are slow\nThey take a minute.") == []  # no label under it
    assert journey.parse("## How it works\n**Flow**\na → b") == []
    assert journey.parse(f"The shape is:\n```\n{NOTE_1}\n```\nThat's all.") == []
    [entry] = journey.parse(NOTE_1.replace("Nothing.", "```\n# a comment\n---\n```\nNothing."))
    assert "# a comment" in entry.body and entry.body.endswith("Nothing.")
    assert journey.parse("") == [] and journey.parse(None) == []


def test_text_beside_a_label_and_a_plain_line_about_a_decision_stay_in_the_block():
    [entry] = journey.parse("## Note: the cache\n**Structure:** the parser uses it\nDecision: kept small.\n**Flow** a → b")
    assert entry.body.endswith("Decision: kept small.\n**Flow** a → b")


def test_the_shapes_sessions_are_told_are_the_ones_read():
    found = journey.parse(journey.INSTRUCTION)
    assert [e.kind for e in found] == [PICTURE]  # the how is plain lines, not a block, and there are no notes
    assert [e.kind for e in journey.parse(journey.SUM_UP)] == [LEFT, DISCUSSION]
    for label in ("Before", "Now", "Architecture", "Different from the plan", "Still open"):
        assert f"**{label}**" in found[0].body
    assert "**Flow**" not in found[0].body  # the map's numbered arrows have it


def test_the_map_sessions_are_shown_keeps_to_the_size_they_are_told():
    drawn = journey.INSTRUCTION.split("```")[1].strip("\n").splitlines()
    assert "under 64 columns and 25 lines" in " ".join(journey.INSTRUCTION.split())
    assert len(drawn) < 25 and max(map(len, drawn)) < 64


def test_the_how_is_asked_for_before_any_tool():
    told = " ".join(journey.INSTRUCTION.split())
    # Between two tool calls Claude Code hands it on as thinking, which the conversation doesn't show.
    assert "open your first reply, before you use any tool, with how you'll build it" in told


def test_a_block_and_a_decision_card_in_one_reply_are_both_read():
    reply = f"{NOTE_1}\n\n**Decision:** Merge it?\n**What happened:** The cache is in.\n**Recommendation:** Yes."
    assert decisions.parse(reply).question == "Merge it?"
    assert journey.parse(reply)[0].body.endswith("Nothing.")


def test_a_full_picture_ends_a_work_and_the_newest_work_is_first():
    replies = [HOW_1, HOW_2, NOTE_1, PICTURE_1, PICTURE_1.replace("once", "one time"), NOTE_1, HOW_1]
    works = journey.works(e for r in replies for e in journey.parse(r))
    assert [kinds(w) for w in works] == [[NOTE, HOW], [HOW, HOW, NOTE, PICTURE, PICTURE]]
    assert "one time" in works[1].picture.body and works[0].picture is None  # the corrected one
    assert works[1].title == works[0].title == "faster parsing"
    assert journey.works([]) == []


def test_a_discussion_goes_with_the_work_it_leads_to_or_stands_alone_and_the_newest_wording_counts():
    def of(*replies):
        return journey.works(e for r in replies for e in journey.parse(r))

    other = TALK.replace("where to keep the schema", "naming")
    again = TALK.replace("In memory", "On disk")
    assert [w.title for w in of(TALK, other)] == ["naming", "where to keep the schema"]
    assert [kinds(w) for w in of(TALK, HOW_1, other, PICTURE_1, TALK)] == [[DISCUSSION], [DISCUSSION, HOW, DISCUSSION,
                                                                                         PICTURE]]
    [work] = of(TALK, HOW_1, again)
    assert kinds(work) == [HOW, DISCUSSION] and "On disk" in work.entries[1].body
    assert [w.title for w in of(TALK, other, again)] == ["where to keep the schema", "naming"]
    from rich.console import Group

    assert "Not finished" not in plain(Group(*journey_parts(of(TALK), Palette(), T0.date())))


# Where they come from ----------------------------------------------------------------------------------

def test_the_whole_transcript_is_read_and_what_it_has_not_yet_comes_from_the_wall(tmp_path):
    side = {**record(3, HOW_2), "isSidechain": True}
    path = write_jsonl(tmp_path / "p" / "s1.jsonl",
                       [record(0, HOW_1), *[record(1 + n / 1000, "ok") for n in range(400)], side, record(5, NOTE_1)])
    with path.open("a", encoding="utf-8") as f:
        f.write('{"type": "assistant", "message": {"content": [{"type": "text", "text": "## Note: cut o')
    feed = [Event(T0 + timedelta(minutes=5), "claude", "## Note", NOTE_1),
            Event(T0 + timedelta(minutes=6), "claude", "## Full", PICTURE_1),
            Event(T0 + timedelta(minutes=7), "you", HOW_2, HOW_2)]
    [work] = journey.read(path, feed)
    assert kinds(work) == [HOW, NOTE, PICTURE]
    assert work.entries[0].at == T0 and "A new cache" in work.entries[0].body
    assert kinds(journey.read(None, feed)[0]) == [NOTE, PICTURE]  # no transcript here: Codex's, another machine's
    assert kinds(journey.read(tmp_path / "gone.jsonl", feed)[0]) == [NOTE, PICTURE]
    assert journey.transcript(tmp_path, "s1") == path
    assert journey.transcript(tmp_path, "") is None and journey.transcript(tmp_path, "s2") is None


def test_what_was_said_before_a_clear_stays_before_what_the_new_transcript_has(tmp_path):
    path = write_jsonl(tmp_path / "p" / "s2.jsonl", [record(60, HOW_2)])
    feed = [Event(T0 + timedelta(minutes=n), "claude", "", reply)
            for n, reply in ((0, HOW_1), (5, PICTURE_1), (60, HOW_2), (61, NOTE_1))]
    assert [kinds(w) for w in journey.read(path, feed)] == [[HOW, NOTE], [HOW, PICTURE]]


def test_where_you_left_off_is_on_top_until_the_session_gets_another_message(tmp_path):
    left = "## Left off: the cache\n\n**Next**\nMeasure it."

    def at(minute, kind, said):
        return Event(T0 + timedelta(minutes=minute), kind, said, said)

    feed = [at(0, "claude", HOW_1), at(1, "you", "sum up"), at(2, "claude", f"{left}\n\n{TALK}")]
    assert [kinds(w) for w in journey.read(None, feed)] == [[LEFT], [HOW, DISCUSSION]]
    from rich.console import Group

    shown = plain(Group(*journey_parts(journey.read(None, feed), Palette(), T0.date())))
    assert shown.index("Left off") < shown.index("Measure it") < shown.index("faster parsing")
    assert [kinds(w) for w in journey.read(None, [*feed, at(3, "you", "go on")])] == [[HOW, DISCUSSION]]
    path = write_jsonl(tmp_path / "p" / "s3.jsonl", [record(0, HOW_1), record(2, left)])
    assert [kinds(w) for w in journey.read(path, feed)] == [[LEFT], [HOW, DISCUSSION]]
    late = [at(9, "tool", "Bash")]  # so long a turn since that the wall no longer has your message
    assert [kinds(w) for w in journey.read(path, late)] == [[HOW]]


def test_records_of_an_unexpected_shape_are_passed_over(tmp_path):
    odd = [{"type": "assistant", "message": body, "note": "## how"} for body in
           (None, "## Note", {"content": "## Note"}, {"content": [None, {"type": "text", "text": 3}]})]
    path = write_jsonl(tmp_path / "p" / "s1.jsonl", [*odd, {**record(1, NOTE_1), "timestamp": "never"}])
    path.write_text(path.read_text(encoding="utf-8") + json.dumps(["assistant", "## how"]) + "\n", encoding="utf-8")
    [work] = journey.read(path)
    assert kinds(work) == [NOTE] and work.entries[0].at is None


# The screen --------------------------------------------------------------------------------------------

def test_a_work_shows_its_full_picture_first_then_the_how_the_notes_and_the_earlier_hows():
    works = journey.works(e for r in (HOW_1, HOW_2, NOTE_1, PICTURE_1) for e in journey.parse(r, T0))
    from rich.console import Group

    shown = plain(Group(*journey_parts(works, Palette(), T0.date())))
    order = [shown.index(words) for words in ("Full picture", "Each file read", "The how", "The old cache", "Note",
                                              "through the cache", "An earlier how", "A new cache")]
    assert order == sorted(order) and "Not finished" not in shown
    assert "Before" in [line.strip() for line in shown.splitlines()]  # a label has its line to itself
    unfinished = plain(Group(*journey_parts(journey.works(journey.parse(HOW_1)), Palette(), T0.date())))
    assert "Not finished" in unfinished


def test_j_gathers_a_sessions_blocks_and_follows_it(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {"speed it up": [text(HOW_1), done()],
                                                              "go on": [text(PICTURE_1), done()]})
    app.config.journey = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="speed it up")
            await until(pilot, lambda: driven.state == WAITING)
            assert fakes[0].options.system_prompt["append"] == journey.INSTRUCTION
            app.set_focus(None)
            app._last_key = driven.key
            app.action_journey()
            await until(pilot, lambda: isinstance(app.screen, JourneyScreen) and app.screen.works)
            screen = app.screen
            await until(pilot, lambda: "A new cache" in screen.query_one("#journey-body").text)
            app.composer_submit(driven.key, "go on")
            await until(pilot, lambda: driven.state == WAITING and any("Full" in e.text for e in driven.events))
            screen.look()
            await until(pilot, lambda: "Each file read the schema" in screen.query_one("#journey-body").text)
            await pilot.press("J")  # its key closes it too
            await pilot.pause(0.1)
            assert not isinstance(app.screen, JourneyScreen)

    asyncio.run(go())


def test_s_asks_for_a_summary_unless_the_session_has_a_question_open(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {"let's think": [text("Sure."), done()],
                                                              journey.SUM_UP: [text(TALK), done()]})
    app.config.journey = True

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="let's think")
            await until(pilot, lambda: driven.state == WAITING)
            app.set_focus(None)
            app._last_key = driven.key
            app.action_journey()
            await until(pilot, lambda: isinstance(app.screen, JourneyScreen) and app.screen.works == [])
            driven.pending = PendingRequest("question", "", {}, "Which?")
            await pilot.press("s")
            await pilot.pause(0.1)
            assert not any(e.text.startswith("Sum up") for e in driven.events)
            driven.pending = None
            pasted = driven.images = [PastedImage("image/png", b"", 1, 1)]
            await pilot.press("s", "s")  # a second press while it answers asks nothing more
            screen = app.screen
            await until(pilot, lambda: driven.state == WAITING and any("Discussion" in e.text for e in driven.events))
            screen.look()
            await until(pilot, lambda: "In memory" in screen.query_one("#journey-body").text)
            assert sum(e.kind == "you" and e.text.startswith("Sum up") for e in driven.events) == 1
            assert driven.images is pasted and screen._asked is not None
            screen.SENT_WITHIN = 0
            screen.look()  # its turn has ended, whether or not it gave a block
            assert screen._asked is None
            driven.images = []

    asyncio.run(go())


def test_off_sessions_are_told_nothing_and_j_does_nothing_and_the_setting_turns_it_on(projects, tmp_path, isolated_home):
    from agentlens import config as config_mod

    app, folder, fakes = app_with_session(projects, tmp_path, {"hi": [text(HOW_1), done()]})
    app.config.path = isolated_home / "config.yaml"

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            driven = await started(app, pilot, folder, prompt="hi")
            assert driven.instructions() == []
            await pilot.press("escape", "J")
            await pilot.pause(0.1)
            assert app.screen is app.screen_stack[0]
            assert "Journey" not in [command.title for command in app.get_system_commands(app.screen)]
            await pilot.press("comma")
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.2)
            app.screen.query_one("#set-journey", Checkbox).value = True
            await pilot.pause(0.1)
            assert app.config.journey and config_mod.load(app.config.path).journey
            assert driven.instructions() == [journey.INSTRUCTION]  # from when its Claude Code next starts
            app.coordinator.role = lambda key: (None, None)  # a goal's lead reports with goal_done instead
            app._handed_over = lambda key: ""
            assert app._journey_instructions(driven) == []

    asyncio.run(go())
