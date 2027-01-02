"""The settings screen opens with the page you're on, and fills the others after: no key waits for them or is lost."""

import asyncio

import pytest
from conftest import settings_filled
from test_tui import run_app, until
from textual import events
from textual.widgets import Checkbox, OptionList, Select

from agentlens import config as config_mod, setups
from agentlens.tui import AgentlensApp
from agentlens.tui_settings import PAGES, Page, SettingsScreen

TOPICS = [topic for topic in PAGES if topic != "findings"]


def make(projects, tmp_path, **settings):
    cfg = config_mod.Config(path=tmp_path / "config.yaml", usage_minutes=0, **settings)
    return AgentlensApp(provider=lambda: [], root=projects, interval=60, config=cfg)


def post(app, *keys):
    """All at once, without waiting for what one does before the next, as a quick hand on a busy PC."""
    for key in keys:
        app.post_message(events.Key(key, None))


def slowly_filled(monkeypatch):
    """Every page but the first takes a while, so what you press comes before it."""
    fill = SettingsScreen._fill

    async def slowly(screen):
        await asyncio.sleep(0.05)
        await fill(screen)

    monkeypatch.setattr(SettingsScreen, "_fill", slowly)


def page_of(widget):
    return next((node.id for node in widget.ancestors if isinstance(node, Page)), None)


def shown(screen):
    """What's on the screen, styles included."""
    return [[(segment.text, segment.style) for segment in strip] for strip in screen._compositor.render_strips()]


def test_it_opens_with_only_the_page_youre_on_and_the_rest_come_after(projects, tmp_path):
    app = make(projects, tmp_path)
    first = []

    async def steps(app, pilot):
        display = app._display

        def frame(screen, renderable):
            if isinstance(screen, SettingsScreen) and not first:
                first.append({page.id: len(page.children) for page in screen.query(Page)})
            display(screen, renderable)

        app._display = frame
        app.settings_topic = "pc"
        saved = app.config.path.read_text("utf-8") if app.config.path.exists() else None
        app.push_screen(SettingsScreen())
        await until(pilot, lambda: settings_filled(app))
        assert first[0]["page-pc"] and not any(n for id, n in first[0].items() if id != "page-pc")
        screen = app.screen
        assert all(screen.query_one(f"#page-{topic}").children for topic in TOPICS)
        assert [page.id for page in screen.query(Page) if page.display] == ["page-pc"]
        await pilot.pause(0.1)  # what they first show changes no setting
        assert (app.config.path.read_text("utf-8") if app.config.path.exists() else None) == saved

    run_app(app, steps)


@pytest.mark.parametrize("slow", [False, True])
def test_keys_pressed_before_a_page_is_there_do_what_they_would_have(projects, tmp_path, monkeypatch, slow):
    if slow:
        slowly_filled(monkeypatch)

    async def steps(app, pilot):
        for at, topic in enumerate(TOPICS):
            for into in ("right", "enter", "tab"):
                app.settings_topic = "setup"
                app.push_screen(SettingsScreen())
                await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen.focused is not None)
                screen = app.screen
                post(app, *["down"] * at, into)
                await until(pilot, lambda: screen.focused.id != "settings-topics")
                assert page_of(screen.focused) == f"page-{topic}", (topic, into)
                assert [page.id for page in screen.query(Page) if page.display] == [f"page-{topic}"]
                there = [w for w in screen.focus_chain if page_of(w) == f"page-{topic}"]
                assert screen.focused is there[0]
                await pilot.pause()
                post(app, "escape")
                await until(pilot, lambda: not isinstance(app.screen, SettingsScreen))

    run_app(make(projects, tmp_path), steps)


def test_what_you_press_after_going_into_a_page_goes_to_it_once_its_there(projects, tmp_path, monkeypatch):
    slowly_filled(monkeypatch)

    async def steps(app, pilot):
        app.push_screen(SettingsScreen())
        await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen.focused is not None)
        screen = app.screen
        post(app, *["down"] * 4, "right", "space")  # Questions and alerts: ticks Decision cards
        await until(pilot, lambda: app.config.decision_cards)
        assert screen.focused is screen.query_one("#set-decision-cards") and app.settings_topic == "questions"
        post(app, "left")
        await until(pilot, lambda: screen.focused.id == "settings-topics")
        post(app, "up", "right", "tab")
        await until(pilot, lambda: screen.focused is screen.query_one("#set-autopilot-learns"))
        post(app, "left", *["down"] * 9, *["up"] * 9)  # past both ends, and back
        await until(pilot, lambda: screen.focused.id == "settings-topics")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause()
        listing = screen.query_one("#settings-topics", OptionList)
        assert listing.highlighted_option.id == app.settings_topic
        assert [page.id for page in screen.query(Page) if page.display] == [f"page-{app.settings_topic}"]

    run_app(make(projects, tmp_path), steps)


def test_a_setup_picked_while_the_pages_are_filled_shows_on_them_and_stays(projects, tmp_path):
    async def steps(app, pilot):
        for n in range(0, 60, 6):  # at one moment of it after another
            app.change_setup(setups.SETUPS["watch"].settings)
            app.push_screen(SettingsScreen())
            await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and "setup" in app.screen._filled)
            for _ in range(n):
                await asyncio.sleep(0)
            screen = app.screen
            picked = list(setups.SETUPS)[-1]
            app.change_setup(setups.SETUPS[picked].settings)
            screen._show_switches()
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.05)
            assert setups.of(app.config) == picked, n
            assert screen.query_one("#set-decision-cards", Checkbox).value == app.config.decision_cards
            assert screen.query_one("#set-journey", Checkbox).value == app.config.journey
            assert screen.query_one("#set-autopilot", Select).value == app.config.autopilot
            assert screen.query_one("#set-goals", Select).value == screen._goals()
            assert screen.query_one("#set-batch-row").display == app.config.decision_cards
            screen.action_close()
            await until(pilot, lambda: not isinstance(app.screen, SettingsScreen))

    run_app(make(projects, tmp_path), steps)


def test_closing_or_quitting_while_the_pages_are_filled_is_no_crash(projects, tmp_path):
    async def steps(app, pilot):
        for n in range(0, 240, 12):
            app.push_screen(SettingsScreen())
            await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen._filled)
            for _ in range(n):
                await asyncio.sleep(0)
            app.screen.action_close()
            assert not isinstance(app.screen, SettingsScreen)

    run_app(make(projects, tmp_path), steps)

    async def quits(n):
        app = make(projects, tmp_path)
        async with app.run_test(size=(160, 50)) as pilot:
            app.push_screen(SettingsScreen())
            await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen._filled)
            for _ in range(n):
                await asyncio.sleep(0)
            app.exit()

    for n in range(0, 200, 25):
        asyncio.run(quits(n))


async def turns(n):
    for _ in range(n):
        await asyncio.sleep(0)


async def quits(app, before):
    """Quit straight after `before`, which has the settings on the screen or on their way there."""
    async with app.run_test(size=(160, 50)) as pilot:
        await before(pilot)
        app.exit()


@pytest.mark.parametrize("topic", TOPICS)
def test_closing_in_the_instant_they_open_is_no_crash(projects, tmp_path, topic):
    async def steps(app, pilot):
        app.settings_topic = topic
        for n in range(12):
            app.push_screen(SettingsScreen())
            await turns(n)
            app.screen.action_close()
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)

    run_app(make(projects, tmp_path), steps)


@pytest.mark.parametrize("topic", TOPICS)
def test_quitting_in_the_instant_they_open_is_no_crash(projects, tmp_path, topic):
    for n in range(0, 12, 2):
        app = make(projects, tmp_path)
        app.settings_topic = topic

        async def opening(pilot):
            pilot.app.push_screen(SettingsScreen())
            await turns(n)

        asyncio.run(quits(app, opening))


def test_closing_or_quitting_as_they_take_what_you_changed_in_the_file_is_no_crash(projects, tmp_path):
    async def taking(app, pilot, n):
        app.settings_topic = "pc"
        app.push_screen(SettingsScreen())
        await until(pilot, lambda: settings_filled(app))
        app.screen.call_later(app.screen._show_file_changes)  # as its buttons do: in its own turn
        await turns(n)

    async def steps(app, pilot):
        for n in range(0, 40, 4):
            await taking(app, pilot, n)
            app.screen.action_close()
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)

    run_app(make(projects, tmp_path), steps)
    for n in range(0, 30, 10):
        app = make(projects, tmp_path)
        asyncio.run(quits(app, lambda pilot: taking(pilot.app, pilot, n)))


def test_going_back_to_the_topics_as_agentlens_quits_is_no_crash(projects, tmp_path):
    async def leaving(pilot):
        app = pilot.app
        app.push_screen(SettingsScreen())
        await until(pilot, lambda: settings_filled(app))
        screen = app.screen
        await screen.query("*").remove()  # taken away before it, as when agentlens closes under a key
        screen.action_to_topics()

    asyncio.run(quits(make(projects, tmp_path), leaving))


def test_a_page_looks_the_same_opened_on_or_filled_after(projects, tmp_path):
    everything = {**setups.SETUPS[list(setups.SETUPS)[-1]].settings, "handoffs": True, "exchanges": True,
                  "findings_and_advice": True}

    async def steps(app, pilot):
        app.screen.set_focus(None)
        for topic in PAGES:
            app.settings_topic = topic
            app.push_screen(SettingsScreen())
            await until(pilot, lambda: settings_filled(app))
            await pilot.pause(0.1)
            opened = shown(app.screen)
            app.screen.action_close()
            app.settings_topic = PAGES[PAGES.index(topic) - 1]
            app.push_screen(SettingsScreen())
            await until(pilot, lambda: settings_filled(app))
            app.screen.open_topic(topic)
            await pilot.pause(0.1)
            assert shown(app.screen) == opened, topic
            app.screen.action_close()
            await pilot.pause()

    run_app(make(projects, tmp_path, **everything), steps)


def test_importing_or_editing_the_file_fills_the_pages_again_with_whats_there(projects, tmp_path):
    async def steps(app, pilot):
        app.push_screen(SettingsScreen())
        await until(pilot, lambda: isinstance(app.screen, SettingsScreen) and app.screen._filled)
        screen = app.screen
        for days in (30, 3):  # the first one while the pages are still being filled
            app.change_setting("history_days", days)
            await screen._show_file_changes()
            await until(pilot, lambda: settings_filled(app))
            assert screen.query_one("#set-history", Select).value == days == app.config.history_days
            assert len(screen.query("#set-history")) == len(screen.query("#about-history")) == 1

    run_app(make(projects, tmp_path), steps)
