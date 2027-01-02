"""The wall's panes are looked up among its grid's own children, and it's the wall's grid also while a session is full
size on top: what changes then is on the wall when you go back."""

from __future__ import annotations

import asyncio

from test_driver import app_with_session, started, until
from textual.css.query import DOMQuery
from textual.widgets import Static

from agentlens import config as config_mod
from agentlens.driver import WAITING, WORKING
from agentlens.tui import DrivenPane, SessionPane, ZoomScreen


def zoomed(projects, tmp_path, steps, wall=config_mod.WALL_LINES):
    """Run `steps(app, pilot, one, two)` with two sessions on the wall and the first full size on top of it."""
    app, folder, _ = app_with_session(projects, tmp_path)
    app.config.wall = wall

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            one = await started(app, pilot, folder)
            two = await started(app, pilot, folder)
            app._focus_key(one.key)
            await until(pilot, lambda: getattr(app.focused, "session_id", None) == one.key)
            await pilot.press("enter")
            await until(pilot, lambda: isinstance(app.screen, ZoomScreen) and app.screen.session_id == one.key)
            await steps(app, pilot, one, two)

    asyncio.run(go())


def painted(monkeypatch) -> list[str]:
    """The sessions whose panes are painted from here on."""
    keys: list[str] = []
    real = SessionPane.paint
    monkeypatch.setattr(SessionPane, "paint",
                        lambda self, force=False: keys.append(self.session_id) or real(self, force))
    return keys


def test_the_walls_panes_are_found_from_a_zoom_as_a_query_of_the_wall_finds_them(projects, tmp_path):
    async def steps(app, pilot, one, two):
        wall = app.screen_stack[0]
        assert app.screen is not wall and not app.screen.query(SessionPane)
        assert app._wall_panes() == list(wall.query(SessionPane)) and len(app._wall_panes()) == 2
        app._wall_panes()[0].display = False
        assert len(app._wall_panes()) == 2 and app._visible_panes() == app._wall_panes()[1:]

    zoomed(projects, tmp_path, steps)


def test_a_session_changing_under_a_zoom_changes_its_pane_on_the_wall(projects, tmp_path):
    async def steps(app, pilot, one, two):
        two.state, two.partial = WORKING, "Said beneath the zoom"
        app._mark_dirty(two.key)
        app._flush_driven()
        pane = next(p for p in app._wall_panes() if p.session_id == two.key)
        assert pane.data.state == WORKING and "Said beneath the zoom" in pane.data.feed[-1].text
        assert isinstance(app.screen, ZoomScreen)
        two.state, two.partial = WAITING, ""
        app._mark_dirty(two.key)

    zoomed(projects, tmp_path, steps)


def test_what_repaints_the_wall_does_so_under_a_zoom(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, one, two):
        both = {one.key, two.key}
        keys = painted(monkeypatch)

        def paints(change) -> set[str]:
            keys.clear()
            change()
            return set(keys)

        assert paints(app._repaint) == both  # the colours, the keys, tool calls or times shown
        assert paints(app._batch_changed) == both  # what counts as needing you
        assert paints(lambda: app._repaint_pane(two.key)) == {two.key}  # an image pasted
        monkeypatch.setattr(app, "unread", lambda s: True)
        assert paints(lambda: app.mark_read(app.sessions[two.key])) == {two.key}
        tasks = []
        monkeypatch.setattr(DrivenPane, "paint_tasks", lambda self: tasks.append(self.session_id))
        app._goal_mode_changed()
        assert set(tasks) == both

    zoomed(projects, tmp_path, steps)


def test_a_view_with_nothing_in_it_says_so_on_the_wall_and_once_under_a_zoom(projects, tmp_path):
    async def steps(app, pilot, one, two):
        wall = app.screen_stack[0]
        app.only_working = True
        app._apply_visibility()
        await pilot.pause()
        app._summary()
        await pilot.pause()
        assert app._visible_panes() == [] and len(app._wall_panes()) == 2
        assert len(wall.query("#empty")) == 1 and not app.screen.query("#empty")
        assert "Nothing to show in this view" in str(wall.query_one("#empty", Static).render())
        app.only_working = False
        app._apply_visibility()
        await until(pilot, lambda: not wall.query("#empty"))
        assert len(app._visible_panes()) == 2

    zoomed(projects, tmp_path, steps)


def test_a_session_coming_and_going_under_a_zoom_has_one_pane_on_the_wall(projects, tmp_path):
    async def steps(app, pilot, one, two):
        three = app.open_driven(two.cwd, focus=False)
        await until(pilot, lambda: len(app._wall_panes()) == 3)
        assert isinstance(app.screen, ZoomScreen)
        app._apply([], two.since)
        assert [p.session_id for p in app._wall_panes()].count(three.key) == 1
        app.driven.pop(two.key)
        app._apply([], two.since)
        await until(pilot, lambda: {p.session_id for p in app._wall_panes()} == {one.key, three.key})
        app.driven[two.key] = two  # closed with the others

    zoomed(projects, tmp_path, steps)


def test_a_redraw_of_the_wall_doesnt_look_for_its_panes_by_css(projects, tmp_path, monkeypatch):
    asked: list[str | None] = []
    real = DOMQuery.__init__

    def init(self, node, *, filter=None, **kw):
        asked.append(filter)
        real(self, node, filter=filter, **kw)

    async def steps(app, pilot, one, two):
        for screen in ("zoom", "wall"):
            two.partial = f"More, under the {screen}"
            app._dirty.add(two.key)
            app._painted.clear()
            with monkeypatch.context() as patch:
                patch.setattr(DOMQuery, "__init__", init)
                app._flush_driven()
                app._apply_visibility()
            assert not {"SessionPane", "DrivenPane", "#empty"} & set(asked), asked
            if screen == "zoom":
                app.pop_screen()
                await until(pilot, lambda: app.screen is app.screen_stack[0])

    zoomed(projects, tmp_path, steps)


def test_there_are_no_panes_once_the_wall_is_gone(projects, tmp_path):
    async def steps(app, pilot, one, two):
        await app.screen_stack[0].query_one("#body-row").remove()
        assert app._wall_panes() == []
        app._repaint_pane(one.key)  # what comes in as agentlens closes finds nothing to paint
        app._focus_key(two.key)

    zoomed(projects, tmp_path, steps)
