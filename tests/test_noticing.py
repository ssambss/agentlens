"""What agentlens notices about how you work with agents: what it reads, what it keeps, and what you do with it."""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from codex_records import FakeServer, said as replied, thread, turn, you as typed
from conftest import settings_filled
from test_driver import app_with_session, until
from textual.widgets import Checkbox, Static

from agentlens import adaptations, autopilot, config, coordinator, journey, noticing, providers
from agentlens.adaptations import Adaptation
from agentlens.adapters.codex import Codex
from agentlens.model import AUTOPILOT, Event
from agentlens.noticing import Case, Noticed, Quote, Said
from agentlens.textbox import MessageBox
from agentlens.tui import AdaptationsScreen

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
FOUND = Noticed("claude", "You say it late.", "Say it first.", "Ask the user first.", [Quote("2026-12-29", "no, I meant")],
                NOW.isoformat(), what="Ask first", why="It comes late.",
                like="“no, I meant”")


def messages(count, sessions=2):
    return [Said(NOW - timedelta(hours=count - n), f"No, I meant thing {n}", "Done.", f"s{n % sessions}")
            for n in range(count)]


def answer(*numbers, quote="No, I meant thing {}"):
    return {"found": [{"insight": "You say it late.", "tip": "Say it first.", "adaptation": "Ask first.",
                       "evidence": [{"message": n, "quote": quote.format(n - 1)} for n in numbers]}]}


def framed(*pairs):
    return {"stuck": [{"first": a, "first_quote": f"I meant thing {a - 1}", "turn": b, "turn_quote": f"I meant thing {b - 1}",
                       "better": "Say the goal."} for a, b in pairs],
            "straight": [{"message": 5, "quote": "thing 4"}, {"message": 5, "quote": "never said"}],
            "learning": "You start from a fix.", "ask_yourself": "What do I want?", "adaptation": "Ask for the goal."}


def keep(*noticed):
    noticing.save(noticing.Record(list(noticed)))


def test_only_what_you_typed_is_read():
    def you(text, tag=""):
        return Event(NOW, "you", text.splitlines()[0], text, tag=tag)

    said = noticing.typed([
        Event(NOW, "claude", "Which one?", "Which one?"), you("the second"), you("go on", AUTOPILOT),
        you(f"do it\n\n{autopilot.NOTE}"), you(f"do it\n\n{coordinator.NOTE}"), you(journey.SUM_UP), you("/model"),
        you("[Request interrupted by user]"), you('look:\n<pasted_content id="1">secret log</pasted_content id="1">'),
        you("and this", "queued")], "s")
    assert [s.text for s in said] == ["the second", "look:\n[pasted]", "and this"] and said[0].before == "Which one?"
    script = "Build it.\n\n(Sent by another Claude Code session, not by the user. If something needs them, stop.)"
    assert noticing.typed([you("hello"), you(script)], "s") == []  # a session somebody's script talks to


def test_a_pattern_needs_quotes_that_are_really_yours_from_more_than_one_session():
    said = messages(6)

    def kept(found):
        return noticing.proven(found, said, "claude", NOW)

    (found,) = kept(answer(1, 2, 3))
    assert [q.text for q in found.quotes] == [f"No, I meant thing {n}" for n in range(3)] and found.state == noticing.NEW
    assert kept(answer(1, 2)) == []  # too few
    assert kept(answer(1, 1, 1)) == []  # one message, three times
    assert kept(answer(1, 3, 5)) == []  # one session
    assert kept(answer(1, 2, 3, quote="I never wrote this {}")) == []
    assert kept(answer(1, 2, 99)) == [] and kept({}) == [] and kept(None) == []


def test_a_lesson_on_framing_needs_two_turns_of_your_own_you_havent_been_shown(isolated_home):
    said = messages(6)

    def kept(found, before=()):
        return noticing.lesson(found, said, "claude", NOW, before)

    (found,) = kept(framed((1, 3), (2, 4)))
    assert [(c.first, c.turn) for c in found.cases] == [("I meant thing 0", "I meant thing 2"),
                                                       ("I meant thing 1", "I meant thing 3")]
    assert [q.text for q in found.quotes] == ["thing 4"] and found.tip == "What do I want?" and found.shared
    assert found.like == "“I meant thing 0” → “I meant thing 2”"  # nothing given for it: the first case
    (short,) = kept({**framed((1, 3), (2, 4)), "what": "Ask", "why": "x", "example": "meant thing 1", "then": "thing 3"})
    assert short.like == "“meant thing 1” → “thing 3”"
    (short,) = kept({**framed((1, 3), (2, 4)), "example": "meant thing 1", "then": "thing 2"})  # another case's
    assert short.like == "“meant thing 1”"
    assert kept(framed((1, 3))) == []  # once
    assert kept(framed((1, 3), (3, 1))) == []  # it got moving before it was asked
    assert kept(framed((1, 3), (2, 3))) == []  # in another session
    assert kept(framed((1, 3), (2, 99))) == [] and kept({}) == [] and kept(None) == []
    assert kept(framed((1, 3), (2, 4)), [found]) == []  # a month is read each week: the same cases aren't news
    keep(found)
    assert noticing.load().noticed == [found]


def test_a_look_waits_until_youve_written_enough_and_says_what_it_knows(isolated_home):
    asked = []

    def ask(text, schema):
        asked.append(text)
        return answer(1, 2, 3) if schema is noticing.SCHEMA else framed((1, 3), (2, 4))

    def look(said, now=NOW, provider="claude"):
        return noticing.look(provider, lambda since: said, ask, now)

    assert look(messages(noticing.ENOUGH - 1)) == [] and not asked
    assert not noticing.due("claude", NOW + timedelta(hours=1)) and noticing.due("claude", NOW + timedelta(days=1))
    adaptations.change(None, Adaptation("Be brief."))
    keep(Noticed("claude", "Dismissed before", "t", "a", state=noticing.DISMISSED), Noticed("codex", "Codex's insight", "Codex's tip", "Codex's rule", [Quote("2026-12-29", "Codex's quote")], shared=True),
         Noticed("codex", "i", "t", "Held back"))
    framing, found = look(messages(noticing.ENOUGH))
    assert len(framing.cases) == 2 and "Ask for the goal." in asked[1] and "Be brief." in asked[1]  # it knows the first's
    assert "Be brief." in asked[0] and "Dismissed before" in asked[0]
    # Of what the other provider's program found, only the instruction, and not one that names a project.
    assert "Codex's rule" in asked[0] and "Held back" not in asked[0]
    assert not any(part in asked[0] for part in ("Codex's insight", "Codex's tip", "Codex's quote"))
    assert found in noticing.waiting()
    assert not noticing.due("claude", NOW + timedelta(days=6)) and noticing.due("claude", NOW + timedelta(days=7))
    assert noticing.due("codex", NOW)
    assert look(messages(noticing.ENOUGH), NOW + timedelta(days=7)) == [] and len(asked) == 2  # nothing new since


def test_an_instruction_that_names_a_project_isnt_shared():
    cwds = ["D:\\Games\\moon-harbor", "/home/ana/projects/TideTable"]
    for text in ("In Moon Harbor, ask first.", "Check moonharbor.", "Ask what Harbor needs.", "Run tide_table first.",
                 "In TideTable, ask."):
        assert noticing.names_a_project(text, cwds), text
    for text in ("When the user asks for work on a project, ask first.", "Look at the table of results."):
        assert not noticing.names_a_project(text, cwds), text
    said = [Said(s.at, s.text, s.before, s.session, "D:/ask") for s in messages(6)]
    assert not noticing.proven(answer(1, 2, 3), said, "codex", NOW)[0].shared  # "Ask first."
    assert noticing.proven(answer(1, 2, 3), messages(6), "codex", NOW)[0].shared


def test_a_look_that_fails_says_why_and_is_tried_again_the_next_day(isolated_home):
    def broken(text, schema):
        raise RuntimeError("no answer")

    with pytest.raises(RuntimeError):
        noticing.look("codex", lambda since: messages(noticing.ENOUGH), broken, NOW)
    record = noticing.load()
    assert record.failed == {"codex": "no answer"} and not record.looked
    assert noticing.due("codex", NOW + timedelta(days=1))


def test_suggestions_from_before_are_named_by_their_own_providers_program(isolated_home):
    old, codex = replace(FOUND, what="", why="", like=""), replace(FOUND, provider="codex", insight="Codex's", what="")
    keep(old, codex)
    asked = []

    def ask(text, schema):
        asked.append(text)
        return {"names": [{"number": 1, "what": "Ask first", "why": "It comes late.",
                           "example": "I never wrote this", "then": ""}, {"number": 9, "what": "x", "why": "y"}]}

    noticing.name("claude", ask)
    assert "Codex's" not in asked[0] and noticing.load().noticed == [FOUND, codex]
    assert noticing.unnamed("claude") == [] and noticing.unnamed("codex") == [codex]
    data = json.loads(noticing.path().read_text(encoding="utf-8"))  # what a newer agentlens keeps doesn't lose the file
    noticing.path().write_text(json.dumps({**data, "noticed": [{**n, "later": 1} for n in data["noticed"]]}), encoding="utf-8")
    assert noticing.load().noticed == [FOUND, codex]


def test_codexs_conversations_are_read_whole_through_codex():
    server, now = FakeServer(), datetime.now(timezone.utc)
    items = [item for n in range(400) for item in (typed(f"thing {n}"), replied("Done."))]  # more than the wall shows
    server.add(thread("t-1", now, now), [turn("a", now, now) | {"items": items}])
    said = noticing.read(Codex("codex", connect=server), now - timedelta(days=1))
    assert len(said) == 400 and {s.session for s in said} == {"codex-t-1"} and said[1].before == "Done."
    assert {method for method, _ in server.asked} == {"thread/list", "thread/turns/list"}


def test_each_provider_is_asked_through_its_own_program(monkeypatch, isolated_home):
    ran = []

    def run(command, text, **_):
        ran.append(command)
        if "-o" in command:
            open(command[command.index("-o") + 1], "w").write('{"found": []}')
        return json.dumps({"structured_output": {"found": []}})

    monkeypatch.setattr(noticing.asking, "run", run)
    assert noticing.ask("claude", "x", {"a": 1}, "my-claude") == noticing.ask("codex", "x", {"a": 1}, "my-codex") == {"found": []}
    claude, codex = ran
    assert claude[claude.index("--json-schema") + 1] == '{"a": 1}'
    assert claude[0] == "my-claude" and claude[claude.index("--tools") + 1] == "" and "--no-session-persistence" in claude
    assert codex[0] == "my-codex" and "--ephemeral" in codex and codex[codex.index("-s") + 1] == "read-only"


def test_it_looks_only_when_its_on_and_only_at_the_providers_you_show(projects, tmp_path, isolated_home):
    app, _, _ = app_with_session(projects, tmp_path, {})
    looks = []

    async def look(command):
        looks.append(command[3])
        noticing.save(noticing.Record([FOUND], tried={p: datetime.now(timezone.utc).isoformat() for p in looks}))
        return 1

    app._look = look

    async def go():
        async with app.run_test(size=(140, 40)) as pilot:
            await app._notice().wait()
            assert looks == [] and not config.Config().notice and "notice" not in config.PORTABLE
            await pilot.press("comma")
            await until(pilot, lambda: settings_filled(app))
            app.screen.query_one("#set-notice", Checkbox).value = True  # ticking it looks at once
            await until(pilot, lambda: looks == [providers.CLAUDE])
            app.config.providers = [providers.CLAUDE, providers.CODEX]
            await until(pilot, lambda: not app._noticing)
            await app._notice().wait()
            assert looks == [providers.CLAUDE, providers.CODEX]

    asyncio.run(go())


def test_a_lesson_shows_both_wordings_and_is_accepted_as_any_suggestion(projects, tmp_path, isolated_home):
    app, _, _ = app_with_session(projects, tmp_path, {})
    keep(Noticed("claude", "You start from a fix.", "What do I want?", "Ask for the goal.", [Quote("2026-12-29", "how is")],
                 NOW.isoformat(), cases=[Case("2026-12-28", "which cars", "no shifter", "How do I drive these?")],
                 like="“which cars” → “no shifter”"))

    async def go():
        async with app.run_test(size=(140, 50)) as pilot:
            app.push_screen(AdaptationsScreen())
            await until(pilot, lambda: isinstance(app.screen, AdaptationsScreen) and app.screen.suggested)
            listed = str(app.screen.query_one("#adaptations-list").get_option_at_index(1).prompt)
            assert listed.split("\n")[2:] == ["     Like: “which cars”", "     Then: “no shifter”", ""]
            await pilot.press("d")
            await until(pilot, lambda: "which cars" in str(app.screen.query_one("#adaptations-full", Static).render()))
            shown = str(app.screen.query_one("#adaptations-full", Static).render())
            assert all(part in shown for part in ("Ask yourself before you send\nWhat do I want?", "began: which cars",
                                                  "moving: no shifter", "How do I drive these?", "Worked at once"))
            await pilot.press("space")
            await until(pilot, lambda: adaptations.load() == [Adaptation("Ask for the goal.", "You start from a fix.")])

    asyncio.run(go())


def test_a_suggestion_is_accepted_changed_first_or_dismissed_for_good(projects, tmp_path, isolated_home):
    app, _, _ = app_with_session(projects, tmp_path, {})
    second, third = (Noticed("codex", f"You {n}.", "Tip.", f"Do {n}.", [], NOW.isoformat(), what=n) for n in ("two", "three"))
    keep(FOUND, second, third)
    adaptations.change(None, Adaptation("Be brief."))

    async def go():
        async with app.run_test(size=(140, 50)) as pilot:
            app.push_screen(AdaptationsScreen())
            await until(pilot, lambda: isinstance(app.screen, AdaptationsScreen) and app.screen.suggested)
            listed = str(app.screen.query_one("#adaptations-list").get_option_at_index(1).prompt)
            assert listed.split("\n") == [f"     {FOUND.what}", f"     {FOUND.why}", f"     Like: {FOUND.like}", ""]
            details = app.screen.query_one("#adaptations-details")
            assert not details.display
            await pilot.press("d")
            await until(pilot, lambda: details.display)
            shown = str(app.screen.query_one("#adaptations-full", Static).render())
            assert all(part in shown for part in (FOUND.insight, FOUND.tip, FOUND.adaptation, "no, I meant", "Claude Code"))
            assert "Ask the user" not in adaptations.instruction()  # nobody is told until you accept it
            await pilot.press("space")
            await until(pilot, lambda: adaptations.load()[1:] == [Adaptation(FOUND.adaptation, FOUND.why, name=FOUND.what)])
            await pilot.press("enter")
            await until(pilot, lambda: app.screen.editing)
            app.screen.query_one("#adaptations-text", MessageBox).value = "Do it my way."
            await pilot.press("enter")
            await until(pilot, lambda: adaptations.load()[2:] == [Adaptation("Do it my way.", second.insight, name="two")])
            await pilot.press("x")
            await until(pilot, lambda: not noticing.waiting())
            assert len(adaptations.load()) == 3
            assert [n.state for n in noticing.load().noticed] == ["accepted", "accepted", "dismissed"]
            await pilot.press("space")  # with no suggestions left, the keys are the list's again
            await until(pilot, lambda: not adaptations.load()[0].on)

    asyncio.run(go())
