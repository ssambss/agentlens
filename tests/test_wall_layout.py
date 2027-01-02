"""The ways the wall lays your sessions out (agentlens.wall_layout)."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from rich.text import Text
from textual import events
from textual._compositor import Compositor
from conftest import settings_filled
from test_driver import FakeClaude, app_with_session, done, started, text, until

from agentlens import config as config_mod, wall_layout
from agentlens.coordinator import Goal, Task
from agentlens.tui_driven import SPINNER
from agentlens.tui import Feed, SessionPane, SpacesTree, ZoomScreen
from agentlens.wall_layout import plan, step

KEYS = list("abcdefg")
SCRIPTS = {
    "fix the parser": [text("The schema is read again for every line."), ("pause", 60)],
    "add the box": [text("Added the box. It stays signed in for 30 days."), done()],
    "write the guide": [text("The guide is one page now."), done()],
    "move the docs": [text("Moved the docs. Nothing links to the old place."), done()],
}


# Where they go ----------------------------------------------------------------------------------------


def test_every_session_alike_in_a_grid_that_fits_how_many_there_are():
    assert plan("full", KEYS, {"a"}, "b") == wall_layout.Plan(3, ("1fr",) * 3, tuple(KEYS))
    assert plan("quieter", KEYS[:4], {"a"}, "b").columns == 2
    assert plan("full", KEYS, set(), None, columns=5).rows == ("1fr", "1fr")
    assert plan("full", [], set(), None).rows == ("1fr",)


def test_read_ones_go_on_a_line_and_the_rest_get_the_room():
    at = plan("lines", KEYS, {"b", "d", "f"}, "a")
    assert at.order == tuple("acegbdf") and at.lines == {"b", "d", "f"}
    assert at.columns == 2 and at.rows == ("1fr", "1fr", "1", "1", "1")


def test_one_you_read_stays_in_the_grid_until_you_leave_it_and_its_line_opens_where_it_is():
    at = plan("lines", KEYS[:4], {"a"}, "a")
    assert at.lines == frozenset() and at.order == tuple("abcd")  # you're on it
    left = plan("lines", KEYS[:4], {"a"}, "b", at.lines)
    assert left.order == tuple("bcda") and left.rows == ("1fr", "1fr", "1")
    back = plan("lines", KEYS[:4], {"a"}, "a", left.lines)
    assert [left.span(k) for k in left.order] == [1, 1, 2, 2]  # no gap before the line
    assert back.order == left.order and back.rows == ("1fr",) * 3
    at_work = plan("lines", KEYS[:4], set(), "a", back.lines)  # you've written to it
    assert at_work.order == tuple("abcd") and not at_work.lines


def test_the_lines_go_by_when_each_stopped_the_latest_on_top():
    stopped = {k: datetime(2026, 12, day, tzinfo=timezone.utc) for k, day in zip("abde", (30, 3, 9, 5))}
    at = plan("lines", KEYS, {"b", "d", "e", "f"}, "a", since=stopped)
    assert at.order == tuple("acgdebf")  # the grid keeps its order, and f, without a time, is last
    there = plan("lines", KEYS, {"b", "d", "e", "f"}, "e", at.lines, since=stopped)
    assert there.order == at.order  # going to a line moves none


def test_all_read_are_all_lines_and_one_alone_never_is():
    at = plan("lines", KEYS[:3], set("abc"), None)
    assert at.rows == ("1", "1", "1") and at.columns == 1
    assert plan("lines", ["a"], {"a"}, None).rows == ("1fr",)


def test_the_one_youre_on_is_large_and_the_rest_keep_their_order_beside_it():
    at = plan("large", KEYS[:4], {"b"}, "c", height=40)
    assert at.order == tuple("cabd") and at.large == "c" and at.rows == ("1fr", "3", "1fr")
    assert plan("large", KEYS[:4], set(), None).large == "a"


def test_with_too_many_for_the_room_those_beside_it_take_a_line():
    read = set(KEYS[1:6])
    assert plan("large", KEYS, read, "a", height=16).rows == ("1",) * 5 + ("1fr",)
    assert plan("large", KEYS, set(), "a", height=16).rows == ("1",) * 6 + ("1fr",)
    assert plan("large", KEYS, read, "a", height=40).rows == ("3",) * 5 + ("1fr",)


def test_the_large_one_has_the_whole_height_when_all_beside_it_are_read():
    at = plan("large", KEYS[:3], set("bc"), "a", height=40)
    assert at.rows == ("3", "3", "1fr") and at.order == tuple("abc")
    assert plan("large", KEYS, set(KEYS), "a", height=6).rows == ("1",) * 6  # the lines fill it already


# Where the arrows go ----------------------------------------------------------------------------------


def test_the_arrows_go_through_the_grid_and_on_down_the_lines():
    at = plan("lines", KEYS, {"b", "d", "f"}, "a")  # a c / e g / b / d / f
    assert [step(at, "a", *d) for d in ((1, 0), (0, 1), (-1, 0), (0, -1))] == ["c", "e", None, "a"]
    assert [step(at, k, 0, 1) for k in "gbdf"] == ["b", "d", "f", "f"]
    assert [step(at, k, 0, -1) for k in "fdb"] == ["d", "b", "e"]
    assert step(at, "b", 1, 0) == "b" and step(at, "b", -1, 0) is None


def test_beside_a_large_one_the_arrows_go_by_whats_on_screen():
    at = plan("large", KEYS[:4], set(), "b", large="c")  # c | a / b / d
    assert at.large == "c" and at.order == tuple("cabd")  # moving along the column changes nothing
    ways = (1, 0), (0, 1), (-1, 0), (0, -1)
    assert [step(at, "c", *d) for d in ways] == ["a", "c", None, "c"]
    assert [step(at, "a", *d) for d in ways] == ["a", "b", "c", "a"]
    assert [step(at, "d", *d) for d in ways] == ["d", "d", "c", "b"]
    assert plan("large", KEYS[:4], set(), "b", large="gone").large == "b"


def test_a_line_has_the_name_the_project_and_the_state_in_columns_and_fits():
    for width in (160, 120, 70, 40, 24):
        plain = wall_layout.one_line(Text(), "Remember-me box", "shop", Text("finished 38m"), width)
        lead = wall_layout.one_line(Text("◆"), "Everything Falls, area 1 (Rules and the rest of a long name)",
                                    "A project with a long name too", Text("coordinator · read 3h"), width)
        assert plain.cell_len == width and plain.plain.rstrip().endswith("  finished 38m"), width
        assert lead.plain.startswith("◆ ") and lead.plain.rstrip().endswith("  coordinator · read 3h"), width
        assert ("shop" in plain.plain) == (width >= 70), width
        if width >= 70:
            assert lead.cell_len == width and plain.plain.index("finished") == lead.plain.index("coordinator"), width


# On the wall ------------------------------------------------------------------------------------------


def wall(projects, tmp_path, monkeypatch, layout, prompts=tuple(SCRIPTS), size=(130, 44)):
    """Runs steps(app, pilot, sessions) on a wall with a session for each prompt."""
    app, folder, _ = app_with_session(projects, tmp_path, SCRIPTS)
    app.config.path = tmp_path / "config.yaml"
    app.config.wall = layout

    def run(steps):
        async def go():
            async with app.run_test(size=size) as pilot:
                sessions = [await started(app, pilot, folder, prompt=p) for p in prompts]
                for d in sessions[1:] if prompts[0] == "fix the parser" else sessions:
                    await until(pilot, lambda d=d: d.state == "waiting on you")
                await pilot.pause(0.2)
                await steps(app, pilot, sessions)
        asyncio.run(go())
    return run


def pane(app, d) -> SessionPane:
    return next(p for p in app.query(SessionPane) if p.session_id == d.key)


def read(app, d):
    app.mark_read(app.sessions[d.key])


def plain(border) -> str:
    return Text.from_markup(border or "").plain


def shown(app) -> str:
    return "\n".join("".join(s.text for s in strip) for strip in app.screen._compositor.render_strips())


def test_the_wall_is_as_it_was_until_you_pick_another(projects, tmp_path, monkeypatch):
    assert config_mod.parse({}).wall == "full" and config_mod.parse({"wall": "spiral"}).wall == "full"
    assert "wall" in config_mod.PORTABLE and set(wall_layout.NAMES) == set(config_mod.WALLS)

    async def steps(app, pilot, sessions):
        first = pane(app, sessions[0])
        assert not first.has_class("quiet") and "· here · Opus 5.5" in str(first.border_title)
        assert all(p.query_one(".composer-input").display for p in app.query(SessionPane))
        assert "0 waiting on agents" in str(app.query_one("#summary").content)

    wall(projects, tmp_path, monkeypatch, "full")(steps)


def test_a_quieter_wall_says_each_thing_once_and_has_one_box(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: pane(app, sessions[0]).has_class("open"))
        await pilot.pause(0.1)
        first, second = pane(app, sessions[0]), pane(app, sessions[1])
        assert plain(first.border_title) == f"{app.sessions[sessions[0].key].title} · repo"
        assert "working" not in plain(first.border_subtitle)  # the line above its box says it
        assert "your turn" in str(second.border_subtitle)
        assert not second.query_one(".headline").display  # "turn finished" goes without saying
        boxes = [p.session_id for p in app.query(SessionPane) if p.query_one(".composer-input").display]
        assert boxes == [sessions[0].key]
        assert str(app.query_one("#summary").content) == "3 need you  ·  1 working"
        app._focus_key(sessions[1].key)
        await until(pilot, lambda: second.query_one(".composer-input").display)
        second.query_one(".composer-input").value = "and the tests"
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: first.has_class("open"))
        assert second.query_one(".composer-input").display  # what you began there still shows

    wall(projects, tmp_path, monkeypatch, "quieter")(steps)


def test_a_session_you_opened_goes_to_a_line_and_opens_there(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[1].key)
        await pilot.pause(0.1)
        await pilot.press("enter")  # opened, so it's read
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))
        for _ in range(3):  # out of its box, then out of the zoom
            if isinstance(app.screen, ZoomScreen):
                await pilot.press("escape")
                await pilot.pause(0.1)
        await until(pilot, lambda: app.focused is pane(app, sessions[1]))
        it = pane(app, sessions[1])
        assert not it.has_class("fold")  # you're on it
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: it.region.height == 1)
        await until(pilot, lambda: "Moved the docs. Nothing links to the old place." in shown(app))  # wrapped again, for its room
        assert "Added the box." not in shown(app) and it.has_class("fold")  # what it said waits until it's opened
        line = it.query_one(".headline").content.plain
        assert line.split()[:4] == ["add", "the", "box", "repo"] and " read " in line  # no longer your turn
        await pilot.press("down", "down")
        await until(pilot, lambda: app.focused is it and it.size.height > 5)
        assert it.query_one(".composer-input").display and "add the box" in shown(app)
        assert it.region.width == max(p.region.width for p in app.query(SessionPane))
        await pilot.press("up")
        await until(pilot, lambda: it.region.height == 1)
        assert app.focused is not it
        await sessions[1].send("fix the parser")  # at work again: back in the grid, in its place
        await until(pilot, lambda: not it.has_class("fold") and it.size.height > 5)
        assert [p.session_id for p in app._visible_panes()] == [d.key for d in sessions]

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_the_one_that_stopped_last_is_the_top_line(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        for d, hours in zip(sessions[1:], (5, 1, 3)):
            d.since -= timedelta(hours=hours)
            d.on_change(d)
            await until(pilot, lambda d=d: app.sessions[d.key].since == d.since)
            read(app, d)
        app._focus_key(sessions[0].key)
        lines = [pane(app, sessions[i]) for i in (2, 3, 1)]  # an hour ago, three, five
        await until(pilot, lambda: all(p.region.height == 1 for p in lines))
        await until(pilot, lambda: [p.region.y for p in lines] == sorted(p.region.y for p in lines))

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_a_goals_lead_on_a_line_has_no_border_and_says_its_state(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        goal = Goal("g1", str(tmp_path), "Ship the box", "default", title="Ship it", tasks=[Task(1, "Docs", "", [])])
        roles = {sessions[1].key: (goal, None), sessions[2].key: (goal, goal.tasks[0])}
        monkeypatch.setattr(app, "goal_role", roles.get)
        monkeypatch.setattr(app, "goal_label", lambda key: "in a goal" if key in roles else "")
        for d in sessions[1:]:
            read(app, d)
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: all(pane(app, d).region.height == 1 for d in sessions[1:]))
        for p in app.query(SessionPane):
            p.paint()
        await pilot.pause(0.2)
        rows = shown(app).splitlines()
        [lead] = [x for x in rows if "Ship it" in x]
        [task] = [x for x in rows if "write the guide" in x]
        assert "◆ Ship it " in lead and "coordinator · read" in lead and lead.count("Ship it") == 1
        assert "◆ write the guide " in task and "task · read" in task and not set("═╔╗") & set(lead + task)
        assert pane(app, sessions[1]).has_class("lead") and pane(app, sessions[1]).size.height == 1

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_the_arrows_leave_the_large_one_and_enter_picks_it(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[0].key)
        read(app, sessions[2])
        await until(pilot, lambda: pane(app, sessions[2]).size.height == 1)
        first, second = pane(app, sessions[0]), pane(app, sessions[1])
        await until(pilot, lambda: first.region.width > 1.8 * second.region.width)
        assert first.region.height == app.query_one("#grid").size.height
        assert "The guide is one page now." in shown(app)
        read(app, sessions[1])
        read(app, sessions[3])
        await until(pilot, lambda: all(pane(app, d).region.height == 3 for d in sessions[1:]))  # none needs the room
        assert first.region.height == app.query_one("#grid").size.height
        keys = app._wall_keys(app._visible_panes())
        others = [k for k in keys if k != sessions[0].key]
        places = {p.session_id: p.region for p in app.query(SessionPane)}
        await pilot.press("right", "down")
        await until(pilot, lambda: app.focused.session_id == others[1])
        await pilot.pause(0.2)
        assert {p.session_id: p.region for p in app.query(SessionPane)} == places  # nothing moves as you go
        assert first.query_one(".composer-input").display
        await pilot.press("left")
        assert app.focused is first
        await pilot.press("left")
        assert isinstance(app.focused, SpacesTree)
        await pilot.press("right", "right")
        assert app.focused.session_id == others[0]
        it = app.focused
        await pilot.press("enter")  # the large one, and only then zoomed in
        await until(pilot, lambda: it.region.width > 1.8 * first.region.width)
        assert app.focused is it and not isinstance(app.screen, ZoomScreen)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))
        assert app.screen.session_id == it.session_id
        for _ in range(3):
            if isinstance(app.screen, ZoomScreen):
                await pilot.press("escape")
                await pilot.pause(0.1)
        assert app.focused is it
        await pilot.press("plus")
        assert app.config.columns is None and any("one column beside" in n.message for n in app._notifications)
        await pilot.press("right")
        beside = app.focused
        app.action_compose()  # writing to one makes it the large one, with its box
        await until(pilot, lambda: app._large == beside.session_id and beside.query_one(".composer-input").has_focus)

    wall(projects, tmp_path, monkeypatch, "large")(steps)


def test_one_alone_opens_at_the_first_enter(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[0].key)
        await pilot.pause(0.1)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))

    wall(projects, tmp_path, monkeypatch, "large", prompts=("add the box",))(steps)


def test_a_line_beside_the_large_one_shows_youre_on_it_and_stays_a_line(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[0].key)
        for d in sessions[1:]:
            read(app, d)
        await until(pilot, lambda: all(pane(app, d).region.height == 1 for d in sessions[1:]))
        others = [p for p in app._visible_panes() if p.session_id != sessions[0].key]
        await pilot.press("right")
        await until(pilot, lambda: app.focused is others[0])
        await pilot.pause(0.2)
        assert [p.region.height for p in others] == [1, 1, 1]
        assert others[0].styles.background != others[1].styles.background
        assert others[0].styles.background.a > 0.25

    wall(projects, tmp_path, monkeypatch, "large", size=(130, 10))(steps)


def test_a_click_moves_nothing_until_theres_been_time_for_a_second(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: app._wall_plan.large == sessions[0].key)
        await pilot.pause(0.1)
        third = pane(app, sessions[2])
        before = third.region
        await pilot.click(third, times=1)
        assert app.focused is third and app._wall_plan.large == sessions[0].key and third.region == before
        await until(pilot, lambda: app._wall_plan.large == sessions[2].key)
        second = pane(app, sessions[1])
        await pilot.click(second, times=2)
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))
        assert app.screen.session_id == sessions[1].key

    wall(projects, tmp_path, monkeypatch, "large")(steps)


def test_picking_one_in_the_settings_shows_at_once_and_is_saved(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        order = [p.session_id for p in app._visible_panes()]
        for d in sessions[1:]:
            read(app, d)
        app._focus_key(sessions[0].key)
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        screen = app.screen
        screen.open_topic("look")
        for layout in ("large", "lines", "quieter", "full"):
            screen.query_one("#set-wall").value = layout
            await until(pilot, lambda: app._wall_shown == layout)
            await pilot.pause(0.1)
            assert yaml.safe_load(app.config.path.read_text(encoding="utf-8"))["wall"] == layout
            assert screen.query_one("#set-columns-row").display == (layout != "large")
            folded = [p for p in app.screen_stack[0].query(SessionPane) if p.has_class("fold")]
            assert len(folded) == (3 if layout == "lines" else 0), layout
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert [p.session_id for p in app._visible_panes()] == order
        for p in app.query(SessionPane):
            assert not p.has_class("quiet") and p.query_one(".headline").content.plain.count("\n") == 1
            assert p.query_one(".headline").display and p.styles.row_span == p.styles.column_span == 1

    wall(projects, tmp_path, monkeypatch, "full")(steps)


def test_an_arrow_key_styles_each_pane_once_and_lays_out_only_what_moved(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        for d in sessions[1:]:
            read(app, d)
        app._focus_key(sessions[0].key)
        await until(pilot, lambda: sum(p.region.height == 1 for p in app.query(SessionPane)) == 3)
        await pilot.press("down")
        await until(pilot, lambda: app.focused.size.height > 5)
        await pilot.pause(0.2)
        styled, left = [], app.focused
        apply = app.stylesheet.apply
        monkeypatch.setattr(app.stylesheet, "apply", lambda node, **kw: (styled.append(node), apply(node, **kw))[1])
        resting = next(p for p in app.query(SessionPane) if p is not left and p.has_class("fold")
                       and p.session_id != app._wall_plan.order[app._wall_plan.order.index(left.session_id) + 1])
        before = resting.query_one(".headline")._layout_updates
        await pilot.press("down")
        await until(pilot, lambda: app.focused is not left and app.focused.size.height > 5 and left.region.height == 1)
        feeds = [node for node in styled if isinstance(node, Feed)]
        assert len(feeds) == 2  # the one you left and the one you went to, once each
        assert not [node for node in styled if node.has_class("feed-body")]  # no rule is about what's in them
        assert resting.query_one(".headline")._layout_updates == before  # the others stay as they are

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def frames_of(app, monkeypatch) -> list:
    """Each frame painted from now on: the session you're on, whether the wall was laid out for it, and the screen."""
    frames, paint = [], Compositor.render_update

    def painting(compositor, *args, **kwargs):
        update = paint(compositor, *args, **kwargs)
        if update is not None and compositor is app.screen._compositor and isinstance(app.focused, SessionPane):
            at = {p: compositor.full_map[p].region.height for p in app._wall_panes() if p in compositor.full_map}
            open_ = [p for p in at if p.has_class("open")]
            lines = [p for p in at if p.session_id in app._wall_plan.lines and p is not app.focused]
            whole = open_ == [app.focused] and at[app.focused] > 3 and all(at[p] == 1 for p in lines)
            frames.append((app.focused.session_id, whole, looks(app)))
        return update

    monkeypatch.setattr(Compositor, "render_update", painting)
    return frames


def looks(app) -> list:
    """What's on the wall, each character with its colours, but for how long ago things were and the spinner."""
    grid = app.query_one("#grid").region
    rows = []
    for strip in app.screen._compositor.render_strips()[grid.y:grid.bottom]:
        cells = [(character, segment.style and (segment.style.color, segment.style.bgcolor, segment.style.bold, segment.style.dim))
                 for segment in strip for character in segment.text]
        text = "".join(character for character, _ in cells)
        passing = {i for m in re.finditer(r"\b\d+[smh]\b( \d+[sm]\b)?|[" + "".join(SPINNER) + "]", text) for i in range(*m.span())}
        rows.append([cell for i, cell in enumerate(cells) if i not in passing and cell[0] not in "─━═ "])
    return rows


async def all_read_but_the_first(app, pilot, sessions):
    for d in sessions[1:]:
        read(app, d)
    app._focus_key(sessions[0].key)
    await until(pilot, lambda: sum(p.region.height == 1 for p in app.query(SessionPane)) == len(sessions) - 1)
    await pilot.pause(0.1)


def test_every_frame_of_a_held_arrow_is_the_wall_as_it_is_at_rest_on_that_session(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        await all_read_but_the_first(app, pilot, sessions)
        frames = frames_of(app, monkeypatch)
        for _ in range(3):  # lines that weren't open yet, so their conversations come at a width they hadn't been at
            app.post_message(events.Key("down", None))
            await asyncio.sleep(0.03)
        await pilot.pause(0.3)
        order = app._wall_plan.order
        assert app.focused.session_id == order[-1]
        held, frames[:] = list(frames), []
        assert held and all(whole for _, whole, _ in held), [(order.index(key), whole) for key, whole, _ in held]
        rest = {app.focused.session_id: looks(app)}
        for _ in range(2):
            await pilot.press("up")
            await pilot.pause(0.3)
            rest[app.focused.session_id] = looks(app)
        for key, _, screen in held:
            assert key not in rest or screen == rest[key], order.index(key)

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_keys_that_wait_share_a_frame_and_each_still_moves_you(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        await all_read_but_the_first(app, pilot, sessions)
        frames = frames_of(app, monkeypatch)
        order = app._wall_plan.order
        for _ in range(3):  # all read while agentlens was busy
            app.post_message(events.Key("down", None))
        await until(pilot, lambda: app.focused.session_id == order[-1])
        await pilot.pause(0.2)
        assert {key for key, _, _ in frames} == {order[-1]} and all(whole for _, whole, _ in frames)
        assert app._following is None and not app._stepped
        for key in ("up", "down", "up", "up", "right"):  # back to one you've just left, before it was told
            app.post_message(events.Key(key, None))
        await until(pilot, lambda: app.focused.session_id == order[1])
        await pilot.pause(0.2)
        assert [p.session_id for p in app._wall_panes() if p.has_focus] == [order[1]]
        assert frames[-1][:2] == (order[1], True)

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_a_key_that_goes_elsewhere_doesnt_keep_the_wall_waiting(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        await all_read_but_the_first(app, pilot, sessions)
        frames = frames_of(app, monkeypatch)
        lost = events.Key("x", "x")
        app._keys_coming.add(lost)  # read, and never back
        app.post_message(events.Key("down", None))
        await until(pilot, lambda: frames and frames[-1][1])
        assert app.focused.session_id == app._wall_plan.order[1] and app._following is None

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_an_arrow_while_textual_paints_nothing_shows_whole_once_it_does(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        await all_read_but_the_first(app, pilot, sessions)
        frames = frames_of(app, monkeypatch)
        with app.batch_update():  # as while the footer gets other keys
            app.post_message(events.Key("down", None))
            await until(pilot, lambda: app.focused.session_id == app._wall_plan.order[1])
            app.screen._refresh_layout()
            await asyncio.sleep(0.1)
            assert not frames
        await until(pilot, lambda: frames)
        await pilot.pause(0.2)
        assert all(whole for _, whole, _ in frames) and app._following is None

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_i_right_after_an_arrow_finds_the_box(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        await all_read_but_the_first(app, pilot, sessions)
        last = app._wall_plan.order[-1]
        for key in ("down", "down", "down", "i"):
            app.post_message(events.Key(key, None))
        await until(pilot, lambda: app.focused.has_class("composer-input"))
        assert app._focused_session().session_id == last
        await until(pilot, lambda: pane(app, next(d for d in sessions if d.key == last)).size.height > 5)

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


@pytest.mark.parametrize("layout", ["full", "quieter", "lines", "large"])
def test_a_held_arrow_ends_up_where_as_many_presses_do(projects, tmp_path, monkeypatch, layout):
    keys = ["down", "down", "right", "down", "up", "down", "up", "left", "right", "down"]

    async def steps(app, pilot, sessions):
        for d in sessions[2:]:
            read(app, d)
        app.config.sidebar = False  # off the left edge is the spaces list, whose keys are others
        ends = []
        for gap in (0.15, 0.0):
            app._focus_key(sessions[0].key)
            app.enlarge(sessions[0].key)
            await pilot.pause(0.3)
            for key in keys:
                app.post_message(events.Key(key, None))
                if gap:
                    await pilot.pause(gap)
            await pilot.pause(0.3)
            ends.append((app.focused.session_id, app._wall_plan.order, app._wall_plan.rows, looks(app)))
        assert ends[0][:3] == ends[1][:3]
        assert ends[0][3] == ends[1][3]

    wall(projects, tmp_path, monkeypatch, layout)(steps)


def test_a_pane_that_opens_or_folds_is_styled_as_if_all_in_it_were(projects, tmp_path, monkeypatch):
    def styles(pane):
        parts = [part for part in pane.walk_children(with_self=True)]
        return [(part, dict(part.styles.base._rules)) for part in parts]

    async def steps(app, pilot, sessions):
        pane = app._wall_panes()[1]
        for has_focus in (False, True):
            if has_focus:
                app.screen.set_focus(pane)
                await pilot.pause(0.1)
            for fold, brief, opened in ((1, 0, 0), (0, 0, 1), (0, 1, 0), (0, 0, 0), (1, 0, 1), (0, 1, 1), (0, 0, 1)):
                pane.lay_out_as({"quiet": True, "fold": bool(fold), "brief": bool(brief), "open": bool(opened)})
                quick = styles(pane)
                app.update_styles(pane, animate=False)
                assert quick == styles(pane), (has_focus, fold, brief, opened)

    wall(projects, tmp_path, monkeypatch, "quieter")(steps)


def test_opening_a_session_shows_its_conversation_in_the_first_frame_and_its_box_has_the_keys(projects, tmp_path, monkeypatch):
    async def steps(app, pilot, sessions):
        d = sessions[1]
        frames, paint = [], ZoomScreen._compositor_refresh

        def painted(screen):
            paint(screen)
            if screen._filled and not screen._filling:
                frames.append((shown(app), app.focused))
        monkeypatch.setattr(ZoomScreen, "_compositor_refresh", painted)
        app._focus_key(d.key)
        await pilot.press("enter")
        await until(pilot, lambda: frames)
        assert "Added the box. It stays signed in for 30 days." in frames[0][0]
        assert frames[0][1].has_class("composer-input") and frames[0][1].screen is app.screen

    wall(projects, tmp_path, monkeypatch, "lines")(steps)


def test_a_long_conversation_shows_its_end_first_and_then_all_of_it(projects, tmp_path, monkeypatch):
    monkeypatch.setattr("agentlens.tui.ZOOM_FIRST", 3)
    monkeypatch.setitem(SCRIPTS, "write the guide", [
        *(m for i in range(30) for m in (text(f"Part {i}.\n\n" + "\n\n".join(f"Line {i}-{n}" for n in range(12))),)), done()])

    async def steps(app, pilot, sessions):
        d = sessions[2]
        first, whole = [], ZoomScreen._show_whole

        def show_whole(screen):
            first.append((screen.query_one("#zoom-main .feed-body").text, shown(app)))
            whole(screen)
        monkeypatch.setattr(ZoomScreen, "_show_whole", show_whole)
        app._focus_key(d.key)
        await pilot.press("enter")
        await until(pilot, lambda: first and "Part 0." in app.screen.query_one("#zoom-main .feed-body").text)
        await pilot.pause(0.1)
        main = app.screen.query_one("#zoom-main")
        assert "Line 29-11" in first[0][1] and "Line 29-11" in shown(app)  # still at its end
        assert main.scroll_y == main.max_scroll_y > 0

    wall(projects, tmp_path, monkeypatch, "lines")(steps)
