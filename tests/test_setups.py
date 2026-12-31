"""The setups in the settings, what the empty wall tells a newcomer, keys that say why they do nothing here, and a
Claude Code that isn't there. No real CLI."""

import asyncio

import pytest
from conftest import plain
from test_tui import entry, make_projects, run_app, until
from textual.widgets import Checkbox, Select, Static

from agentlens import config as config_mod, live, setups
from agentlens.live import BACKGROUND
from agentlens.tui import AgentlensApp
from agentlens.tui_settings import OWN_SETUP, SettingsScreen, SetupList


def app_with(projects, tmp_path, entries, **settings):
    cfg = config_mod.Config(path=tmp_path / "config.yaml", usage_minutes=0, **settings)
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60, config=cfg)
    app.told = []
    notify = app.notify
    app.notify = lambda message, **kw: (app.told.append((kw.get("title", ""), message)), notify(message, **kw))[1]
    return app


async def open_settings(app, pilot):
    app.push_screen(SettingsScreen())
    await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen.query_one(SetupList).value)
    await pilot.pause(0.1)
    return app.screen


async def pick(pilot, screen, id):
    """As a person does: arrows to it, then Enter."""
    listing = screen.query_one(SetupList)
    listing.focus()
    await pilot.press("home", *["down"] * listing.get_option_index(id), "enter")


def shown_setups(screen):
    listing = screen.query_one(SetupList)
    return "\n".join(listing.render_line(y).text.rstrip() for y in range(listing.size.height))


def test_every_setup_is_explained_at_once_with_the_one_thats_on_marked(projects, tmp_path):
    make_projects(projects)

    async def steps(app, pilot):
        screen = await open_settings(app, pilot)
        shown = shown_setups(screen)
        assert screen.focused is screen.query_one("#settings-topics")  # the first one, Setup
        await pilot.press("right")
        assert screen.focused is screen.query_one(SetupList)
        assert shown.count("●") == 1 and f"● {setups.SETUPS['watch'].name}" in shown
        assert "Your own mix" not in shown  # only once you have one
        for setup in setups.SETUPS.values():
            assert setup.name in shown and " ".join(setup.about.split()[:3]) in shown
        assert "uses some of your plan" in " ".join(shown.split()) and "{" not in shown
        await pilot.press("down")
        assert setups.of(app.config) == "watch"  # looking changes nothing
        await pilot.press("enter")
        await until(pilot, lambda: "● Collect" in shown_setups(screen))
        assert setups.of(app.config) == "list"

    run_app(app_with(projects, tmp_path, [entry("waiting", "idle", 0)]), steps)


def test_in_a_low_window_the_settings_open_at_the_top_and_follow_the_choice(projects, tmp_path):
    app = app_with(projects, tmp_path, [], autopilot="autonomous")

    async def steps():
        async with app.run_test(size=(60, 24)) as pilot:
            screen = await open_settings(app, pilot)
            assert screen.query_one("#page-setup").scroll_y == 0
            await pilot.press("right", "home")
            for _ in range(3):
                await pilot.press("down")
            await until(pilot, lambda: any("Your own mix" in line.text for line in screen._compositor.render_strips()))

    asyncio.run(steps())


def test_a_new_agentlens_just_watches_and_every_setup_sets_the_same_settings():
    assert setups.of(config_mod.Config()) == "watch"
    for id, setup in setups.SETUPS.items():
        assert set(setup.settings) == set(setups.WATCHING)
        assert setups.of(config_mod.Config(**setup.settings)) == id
    assert setups.of(config_mod.Config(autopilot="autonomous")) is None


def test_picking_a_setup_turns_on_what_belongs_together_and_the_switches_follow(projects, tmp_path):
    make_projects(projects)
    app = app_with(projects, tmp_path, [entry("waiting", "idle", 0)], notice=True)

    async def steps(app, pilot):
        screen = await open_settings(app, pilot)
        assert screen.query_one(SetupList).value == "watch"
        await pick(pilot, screen, "run")
        await until(pilot, lambda: app.config.goals_not_sessions)
        await until(pilot, lambda: screen.query_one("#set-journey", Checkbox).value)
        saved = config_mod.load(app.config.path)
        assert setups.of(saved) == "run" and saved.notice  # what's no part of a setup stays
        assert screen.query_one("#set-autopilot", Select).value == "balanced"
        assert screen.query_one("#set-batch", Select).value == "quiet"

        assert screen.query_one("#set-goals", Select).value == "lines"

        # A setting changed by itself makes it a mix of your own.
        screen.query_one("#set-journey", Checkbox).value = False
        await until(pilot, lambda: screen.query_one(SetupList).value == OWN_SETUP)
        assert not app.config.journey and app.config.coordinator

        await pick(pilot, screen, "watch")
        await until(pilot, lambda: setups.of(app.config) == "watch")

    run_app(app, steps)


def test_a_mix_of_your_own_is_kept_and_comes_back_after_trying_a_setup(projects, tmp_path):
    make_projects(projects)
    app = app_with(projects, tmp_path, [entry("waiting", "idle", 0)], autopilot="autonomous", decision_cards=True,
                   batch_minutes=30)

    async def steps(app, pilot):
        mine = setups.current(app.config)
        screen = await open_settings(app, pilot)
        assert screen.query_one(SetupList).value == OWN_SETUP
        assert setups.current(app.config) == mine  # looking changes nothing
        await pick(pilot, screen, "list")
        await until(pilot, lambda: setups.of(app.config) == "list")
        await until(pilot, lambda: screen.query_one(SetupList).value == "list")
        await pilot.pause(0.2)
        await pick(pilot, screen, OWN_SETUP)
        await until(pilot, lambda: setups.current(app.config) == mine)
        await until(pilot, lambda: screen.query_one("#set-batch", Select).value == 30)

    run_app(app, steps)


def test_the_empty_wall_says_how_to_start(projects, tmp_path):
    async def steps(app, pilot):
        shown = plain(app.query_one("#empty", Static).render())
        assert "n starts one here" in shown and ", sets what happens when a session needs you" in shown
        assert "? lists every key" in shown

    run_app(app_with(projects, tmp_path, []), steps)


def test_keys_that_cant_do_anything_here_say_why(projects, tmp_path):
    make_projects(projects)

    async def steps(app, pilot):
        async def told(key):
            app.told.clear()
            await pilot.press(key)
            await pilot.pause(0.05)
            return app.told

        for key in ("i", "x", "1", "d", "a", "o"):  # a session in a terminal
            [(_, message)] = await told(key)
            assert "open in a terminal or an editor" in message and "o in History (H)" in message
        [(title, message)] = await told("p")
        assert title == "Not one agentlens runs" and "o in History (H)" in message
        assert (await told("b"))[0][0] == "Decision cards are off"
        assert (await told("J"))[0][0] == "The journey is off"
        assert await told("R") == []  # hidden on purpose

        session = app.sessions["waiting"]
        session.kind, session.state = "background", BACKGROUND
        assert "o brings it here" in (await told("i"))[0][1]
        assert "already" in (await told("d"))[0][1]

        await pilot.press("question_mark")
        await pilot.pause(0.1)
        assert await told("b") == []  # not over a dialog

    run_app(app_with(projects, tmp_path, [entry("waiting", "idle", 0)]), steps)


@pytest.mark.parametrize("resumed", [False, True])
def test_a_missing_claude_code_says_how_to_get_it_not_to_press_what_needs_it(projects, tmp_path, resumed):
    from agentlens.tui_driven import request_card

    folder = tmp_path / "work"
    folder.mkdir()
    app = app_with(projects, tmp_path, [])

    class Missing:
        async def connect(self):
            from claude_agent_sdk import CLINotFoundError
            raise CLINotFoundError("Claude Code not found at: nowhere")

        async def disconnect(self):
            pass

    app.client_factory = lambda options: Missing()

    async def steps(app, pilot):
        driven = app.open_driven(str(folder), resume="abc" if resumed else None)
        if resumed:
            await driven.start()
        await until(pilot, lambda: driven.program_missing)
        await until(pilot, lambda: driven.error)
        shown = plain(request_card(driven, app.palette))
        assert live.INSTALL in shown and "settings (,), under Sessions" in " ".join(shown.split())
        assert "open it in Claude Code" not in shown
        await pilot.pause(0.3)  # its pane is up

    run_app(app, steps)


def test_the_settings_are_a_page_for_each_topic_and_explain_only_the_row_youre_on(projects, tmp_path):
    app = app_with(projects, tmp_path, [])

    def explained(screen):
        return " ".join(str(note.render()) for note in screen.query(".settings-note") if note.display)

    def page(screen):
        [shown] = [p.id for p in screen.query("Page") if p.display]
        return shown

    async def steps(app, pilot):
        screen = await open_settings(app, pilot)
        topics = screen.query_one("#settings-topics")
        assert page(screen) == "page-setup" and explained(screen).startswith("Setup")
        await pilot.press("down", "down", "down")
        await until(pilot, lambda: page(screen) == "page-autopilot")
        assert explained(screen).startswith("Autopilot and goals")
        await pilot.press("right")
        assert screen.focused is screen.query_one("#set-autopilot")
        assert "When a turn ends" in explained(screen) and "starts a goal" not in explained(screen)
        await pilot.press("tab", "tab")
        assert screen.focused is screen.query_one("#set-goals")
        assert "starts a goal" in explained(screen) and "When a turn ends" not in explained(screen)
        await pilot.press("left")
        assert screen.focused is topics

        # What does nothing until another is on shows once it is.
        screen.open_topic("questions")
        assert not screen.query_one("#set-batch-row").display
        screen.query_one("#set-decision-cards", Checkbox).value = True
        await until(pilot, lambda: screen.query_one("#set-batch-row").display)

        await pilot.press("escape")
        screen = await open_settings(app, pilot)
        assert page(screen) == "page-questions"  # where you left them

    run_app(app, steps)


def test_every_setting_is_on_a_page_and_has_an_explanation(projects, tmp_path):
    async def steps(app, pilot):
        screen = await open_settings(app, pilot)
        ids = {note.id for note in screen.query(".settings-note") if note.id}
        for made in screen.query("Row"):
            assert made.about in ids, made
        for topic in [option.id for option in screen.query_one("#settings-topics").options]:
            screen.open_topic(topic)
            await pilot.pause(0.05)
            assert [widget for widget in screen.query_one(f"#page-{topic}").query("*") if widget.focusable], topic

    run_app(app_with(projects, tmp_path, []), steps)
