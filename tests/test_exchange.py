"""Sessions of different programs handing each other work, or talking something through, when you ask."""

import asyncio

import pytest
from conftest import settings_filled
from test_codex_panes import StandIn, closed, driving_app
from test_driver import FakeClaude, done, text
from test_providers import no_real_codex  # noqa: F401
from test_tui import make_projects
from textual.widgets import Checkbox, Input, Static

from agentlens import config as config_mod, coordinator, exchange, journey, providers
from agentlens.driver import BACKGROUND, WAITING, WORKING
from agentlens.exchange import DISCUSS, DISCUSS_NOTE, DO, DO_NOTE, LAST_NOTE, REPLY_NOTE, ROUNDS, Exchanges, parse
from agentlens.tui_settings import SettingsScreen

TO_CODEX = "Asking Codex which it would pick.\n\n**To Codex, to discuss:**\nOne table or two?"
TO_CLAUDE = "Handing it over.\n\n**To Claude Code, to do:**\nWrite the tests."


# What a reply says -----------------------------------------------------------------------------


def test_a_reply_that_ends_with_a_message_for_another_program_is_read():
    assert parse(TO_CODEX) == exchange.Ask("Codex", DISCUSS, "One table or two?")
    assert parse("**To Claude, to do:** Write it.\n\nAnd **test** it.") == exchange.Ask(
        "Claude", DO, "Write it.\n\nAnd **test** it.")


@pytest.mark.parametrize("reply", [
    "", "I could ask Codex.", "**To Codex, to discuss:**", "Write `**To Codex, to do:**` on a line.",
    "As in:\n```\n**To Codex, to do:**\nfix it\n```\nThat's the shape."])
def test_a_reply_that_only_mentions_it_sends_nothing(reply):
    assert parse(reply) is None


def test_transcripts_tell_its_messages_from_yours():
    for note in exchange.NOTES:
        assert coordinator.said_by_it(f"Two tables.\n\n{note}\n") == (exchange.TAG, "Two tables.")
    assert coordinator.said_by_it("Two tables.") is None


def test_only_listed_projects_and_what_is_in_them(tmp_path):
    (tmp_path / "game" / "src").mkdir(parents=True)
    (tmp_path / "game-notes").mkdir()
    allowed = [str(tmp_path / "game"), "relative"]
    assert exchange.listed(str(tmp_path / "game" / "src"), allowed) and exchange.listed(str(tmp_path / "game"), allowed)
    assert not exchange.listed(str(tmp_path / "game-notes"), allowed) and not exchange.listed(str(tmp_path), [])


# Who talks to whom -----------------------------------------------------------------------------


class Host:
    def __init__(self, others=("codex",)):
        self.opened, self.sent, self.called = [], [], []
        self.can_open = True
        self.gone = set()
        self.x = Exchanges(lambda key: list(others) if key == "me" else [], self.open, self.send,
                           lambda key, why: self.called.append((key, why)))

    def open(self, key, provider, message, note, tell):
        if self.can_open:
            tell(f"{provider}-{len(self.opened) + 1}")
            self.opened.append((provider, message, note))
        return self.can_open

    def send(self, key, message, note):
        if key in self.gone:
            return False
        self.sent.append((key, message, note))
        return True


def test_they_go_back_and_forth_until_the_one_you_asked_answers_you():
    h = Host()
    assert h.x.turn_ended("me", TO_CODEX, asked=True) == (True, "waiting for Codex")
    assert h.opened == [("codex", "One table or two?", DISCUSS_NOTE)]
    assert h.x.turn_ended("codex-1", "Two.", asked=False) == (True, "answered the session that asked")
    assert h.sent == [("me", "Two.", REPLY_NOTE)]
    assert h.x.turn_ended("me", TO_CODEX, asked=False) == (True, "waiting for Codex")
    assert h.sent[-1] == ("codex-1", "One table or two?", DISCUSS_NOTE)  # the same session goes on
    h.x.turn_ended("codex-1", "Still two.", asked=False)
    assert h.x.turn_ended("me", "We agree: two tables.", asked=False) is None  # yours, as any turn
    assert h.x.turn_ended("codex-1", "Later, to you.", asked=True) is None  # an ordinary session now
    assert h.x.turn_ended("me", TO_CODEX, asked=True) == (True, "waiting for Codex") and len(h.opened) == 1


def test_only_a_turn_you_started_begins_one():
    h = Host()
    quiet, why = h.x.turn_ended("me", TO_CODEX, asked=False)
    assert not quiet and "tell it to go ahead" in why and h.opened == []


def test_it_stops_at_the_limit_until_you_let_it_go_on():
    h = Host()
    h.x.turn_ended("me", TO_CODEX, asked=True)
    for _ in range(ROUNDS - 1):
        h.x.turn_ended("codex-1", "No.", asked=False)
        assert h.sent[-1][2] == REPLY_NOTE
        assert h.x.turn_ended("me", TO_CODEX, asked=False)[0]
    h.x.turn_ended("codex-1", "No.", asked=False)
    assert h.sent[-1] == ("me", "No.", LAST_NOTE)
    quiet, why = h.x.turn_ended("me", TO_CODEX, asked=False)
    assert not quiet and f"{ROUNDS} messages" in why
    assert not h.x.turn_ended("me", TO_CODEX, asked=False)[0]  # nor on another turn of its own
    assert h.x.turn_ended("me", TO_CODEX, asked=True)[0]


def test_what_goes_wrong_reaches_the_one_you_asked_or_you():
    h = Host()
    h.x.turn_ended("me", TO_CODEX, asked=True)
    assert h.x.turn_ended("codex-1", "", asked=False, working=True) == (True, "")  # not done yet
    h.x.turn_ended("codex-1", "", asked=False, failed="out of credits")
    assert h.sent == [("me", "(Its turn failed: out of credits)", REPLY_NOTE)]
    h.x.turn_ended("me", TO_CODEX, asked=False)
    assert h.x.turn_ended("codex-1", "", asked=False, stopped=True) is None
    assert h.called == [("me", "you stopped Codex · type to go on")]
    h.x.turn_ended("me", TO_CODEX, asked=True)
    h.x.left("codex-1", "was closed")
    assert h.called[-1] == ("me", "Codex was closed · type to go on")
    h.x.turn_ended("me", TO_CODEX, asked=True)
    assert len(h.opened) == 2  # another, as that one is gone
    h.x.left("me", "was closed")
    assert h.x.turn_ended("codex-2", "Two.", asked=False) is None  # nobody left to tell: yours


def test_one_that_cannot_start_or_is_not_allowed_calls_you():
    h = Host()
    h.can_open = False
    assert h.x.turn_ended("me", TO_CODEX, asked=True) == (False, "couldn't start Codex")
    assert h.x.turn_ended("me", TO_CODEX.replace("Codex", "Gemini"), asked=True) == (
        False, "wanted to ask Gemini, which it can't from here")
    assert h.x.turn_ended("other", TO_CODEX, asked=True) is None  # never told how: just what it wrote


def test_you_can_write_to_the_one_you_asked_while_it_waits():
    h = Host()
    h.x.turn_ended("me", TO_CODEX, asked=True)
    assert h.x.turn_ended("me", "Sure.", asked=True) == (False, "turn ended · Codex hasn't answered yet")
    assert h.x.turn_ended("me", "Tests passed.", asked=False) == (True, "waiting for Codex")
    h.x.turn_ended("codex-1", "Two.", asked=False)
    assert h.sent == [("me", "Two.", REPLY_NOTE)]


# In the app ------------------------------------------------------------------------------------


def both(projects, tmp_path, claude, codex, **settings):
    make_projects(projects)
    folder = tmp_path / "repo"
    folder.mkdir()
    stand_in = StandIn(tmp_path, turns=codex)
    settings = {"exchanges": True, "exchange_projects": [str(folder)], **settings}
    app, _ = driving_app(projects, tmp_path, stand_in, **settings)
    fakes = []

    def factory(options):
        fakes.append(FakeClaude(options, claude))
        return fakes[-1]

    app.client_factory = factory
    return app, str(folder), fakes, stand_in


def play(app, steps):
    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            async def until(condition):
                for _ in range(500):
                    if condition():
                        return
                    await pilot.pause(0.02)
                raise AssertionError("condition never became true")
            try:
                await steps(pilot, until)
            finally:
                await closed(app)
    asyncio.run(go())


def last(driven) -> str:
    return next((e.text for e in reversed(driven.events) if e.kind == "claude"), "")


def test_claude_talks_it_through_with_codex(projects, tmp_path):
    app, folder, fakes, stand_in = both(
        projects, tmp_path,
        {"ask codex": [text(TO_CODEX), done()], f"Two.\n\n{REPLY_NOTE}": [text("Two tables: we agree."), done()]},
        {f"One table or two?\n\n{DISCUSS_NOTE}": [{"say": "Two."}]}, journey=True, decision_cards=True)

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="ask codex")
        await until(lambda: last(asked) == "Two tables: we agree." and asked.state == WAITING)
        partner = next(d for d in app.driven.values() if d is not asked)
        assert partner.provider == providers.CODEX and partner.cwd == folder and partner.title == "For Claude: ask codex"
        assert partner.state == BACKGROUND and last(partner) == "Two."
        assert [e.tag for e in partner.events if e.kind == "you"] == [exchange.TAG]
        assert [e.tag for e in asked.events if e.kind == "you"] == ["", exchange.TAG]
        told = str(fakes[0].options.system_prompt)
        assert "to Codex, or to talk something through with it" in told
        (started,) = stand_in.asked("thread/start")  # it's told none of what's for sessions that answer you
        assert journey.INSTRUCTION not in (started.get("developerInstructions") or "")
        assert "**To Claude" not in (started.get("developerInstructions") or "")
    play(app, steps)


def test_codex_hands_work_to_claude(projects, tmp_path):
    app, folder, fakes, stand_in = both(
        projects, tmp_path, {f"Write the tests.\n\n{DO_NOTE}": [text("Wrote them."), done()]},
        {"have claude do it": [{"say": TO_CLAUDE}], f"Wrote them.\n\n{REPLY_NOTE}": [{"say": "The tests are there."}]})

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="have claude do it", provider=providers.CODEX)
        await until(lambda: last(asked) == "The tests are there." and asked.state == WAITING)
        assert fakes[0].sent == [f"Write the tests.\n\n{DO_NOTE}"]
        (started,) = stand_in.asked("thread/start")
        assert "hand work to Claude Code" in started["developerInstructions"]
    play(app, steps)


def test_autopilot_reads_neither_while_they_talk(projects, tmp_path):
    app, folder, fakes, _ = both(
        projects, tmp_path, {"ask codex": [text(TO_CODEX), done()]},
        {f"One table or two?\n\n{DISCUSS_NOTE}": [{"say": "Two."}]}, autopilot="autonomous")
    read = []

    async def decide(*args, **kw):
        read.append(args)

    app.decide = decide

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="ask codex")
        await until(lambda: asked.state == WORKING and len(fakes[0].sent) == 2)
        assert fakes[0].sent[1] == f"Two.\n\n{REPLY_NOTE}" and read == []
    play(app, steps)


@pytest.mark.parametrize("settings", [{"exchanges": False}, {"exchange_projects": []}])
def test_off_or_in_another_project_nothing_is_told_or_sent(projects, tmp_path, settings):
    app, folder, fakes, stand_in = both(projects, tmp_path, {"ask codex": [text(TO_CODEX), done()]}, {}, **settings)

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="ask codex")
        await until(lambda: asked.state == WAITING and last(asked))
        await pilot.pause(0.2)
        assert len(app.driven) == 1 and stand_in.runs == 0
        assert "to Codex" not in str(fakes[0].options.system_prompt)
    play(app, steps)


def test_closing_the_other_session_calls_you_at_the_one_you_asked(projects, tmp_path):
    app, folder, _, _ = both(projects, tmp_path, {"ask codex": [text(TO_CODEX), done()]},
                             {f"One table or two?\n\n{DISCUSS_NOTE}": [{"hang": True}]})

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="ask codex")
        await until(lambda: asked.state == BACKGROUND and len(app.driven) == 2)
        partner = next(d for d in app.driven.values() if d is not asked)
        await until(lambda: partner.state == WORKING and partner.session_id)
        await app._end_driven(partner)
        assert asked.state == WAITING and asked.detail == "Codex was closed · type to go on"
    play(app, steps)


def test_a_partner_that_never_starts_calls_you_too(projects, tmp_path):
    app, folder, _, _ = both(projects, tmp_path, {"ask codex": [text(TO_CODEX), done()]}, {})

    def broken(*args):
        raise RuntimeError("no Codex here")

    app.client_factories["codex"] = broken

    async def steps(pilot, until):
        asked = app.open_driven(folder, prompt="ask codex")
        await until(lambda: asked.state == WAITING and "couldn't start" in asked.detail)
    play(app, steps)


def test_the_setting_is_picked_in_the_app_and_stays_on_this_pc(projects, tmp_path):
    app, folder, _, _ = both(projects, tmp_path, {}, {}, exchanges=False, exchange_projects=[])

    async def steps(pilot, until):
        app.push_screen(SettingsScreen())
        await until(lambda: settings_filled(app))
        screen = app.screen
        assert not screen.query_one("#set-exchange-own").display
        screen.query_one("#set-exchanges", Checkbox).value = True
        await until(lambda: app.config.exchanges and screen.query_one("#set-exchange-own").display)
        assert str(screen.query_one("#set-exchange-note", Static).content).startswith("No projects yet")
        screen.query_one("#set-exchange-projects", Input).value = folder
        screen._exchange_projects()
        assert app.config.exchange_projects == [folder]
        kept = config_mod.load(app.config.path)
        assert kept.exchanges and kept.exchange_projects == [folder]
    play(app, steps)
    assert not {"exchanges", "exchange_projects"} & set(config_mod.PORTABLE)
