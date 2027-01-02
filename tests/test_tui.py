import dataclasses
import json
import asyncio
import io
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from conftest import T0, at, common, edit_result, human, plain, settings_filled, text, tool_result, tool_use, write_jsonl
from rich.console import Console
from textual.color import Color
from textual.css.query import NoMatches
from textual.widgets import Button, Checkbox, Input, Select, Static

from agentlens import advise, tui
from agentlens import analysis as analysis_mod
from agentlens import config as config_mod
from agentlens import editor as editor_mod
from agentlens import feed as feed_mod
from agentlens import keys as keys_mod
from agentlens import preferences, settings_file
from agentlens.adapters.claude_transcripts import DETAIL_CHARS, extract_events, load_tail
from agentlens.driver import STARTING
from agentlens.feed import Palette, _clip_lines, activity_log, collapse_repeats, conversation, tools_summary
from agentlens.live import BACKGROUND, QUESTION, WAITING, WORKING, LiveSession
from agentlens.model import Event
from agentlens.live import model_name
from agentlens.tui_colors import ColorPickScreen, ColorsScreen
from agentlens.tui_driven import FolderPickerScreen
from agentlens.tui_settings import SettingsScreen, tilde
from textual.widgets import OptionList
from agentlens.tui import (
    ALL,
    AdviseScreen,
    AgentlensApp,
    Feed,
    HistoryScreen,
    KeyFooter,
    MoveToSpaceScreen,
    ProfileScreen,
    ReportScreen,
    SessionPane,
    Sidebar,
    SpacesTree,
    WallScreen,
    ZoomScreen,
)


def entry(session_id, status, started_min, cwd="D:\\work\\demo"):
    return {"sessionId": session_id, "status": status, "name": session_id, "kind": "interactive",
            "cwd": cwd, "startedAt": int(T0.timestamp() * 1000) + started_min * 60_000}


def make_projects(projects):
    write_jsonl(projects / "demo" / "waiting.jsonl", common([human(0, "fix the build"), text(1, "**Done.**")], "waiting"))
    write_jsonl(projects / "demo" / "busy.jsonl", common([
        human(0), tool_use(1, "Bash", "t1", command='cd "D:\\work\\demo" && cmake --build build')], "busy"))
    write_jsonl(projects / "other" / "other.jsonl",
                common([human(0), text(1)], "other", cwd="D:\\work\\other"))


def run_app(app, steps, size=(160, 40)):
    async def go():
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause(0.2)
            await steps(app, pilot)
    asyncio.run(go())


async def until(pilot, condition, steps=100):
    """Wait for what a step leads to, rather than a fixed time: the whole suite at once is slower."""
    for _ in range(steps):
        try:
            if condition():
                return
        except NoMatches:
            pass  # not mounted yet
        await pilot.pause(0.03)
    raise AssertionError("condition never became true")


def test_grid_navigation_zoom_and_filter(projects):
    make_projects(projects)
    entries = [entry("busy", "busy", 0), entry("waiting", "idle", 1), entry("other", "idle", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    async def steps(app, pilot):
        panes = list(app.query(SessionPane))
        assert [p.session_id for p in panes] == ["busy", "waiting", "other"]  # stable start order
        assert panes[0].has_class("st-working") and panes[1].has_class("st-waiting")
        assert app.focused is panes[0]
        await pilot.press("right")
        assert app.focused is panes[1]
        await pilot.press("down")  # 2 columns for 3 panes: down from index 1 clamps to the last pane
        assert app.focused is panes[2]
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ZoomScreen) and app.screen.session_id == "other"
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, ZoomScreen)
        await pilot.press("f")
        await pilot.pause(0.1)
        assert [p.session_id for p in app.query(SessionPane) if p.display] == ["waiting"]  # you've read other
        await pilot.press("f", "minus")
        assert app.query_one("#grid").styles.grid_size_columns == 1

    run_app(app, steps)


def test_F_shows_only_the_sessions_that_are_working(projects):
    make_projects(projects)
    entries = [entry("busy", "busy", 0), entry("waiting", "idle", 1), entry("other", "idle", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    def shown():
        return [p.session_id for p in app.query(SessionPane) if p.display]

    async def steps(app, pilot):
        await pilot.press("F")
        await pilot.pause(0.1)
        assert shown() == ["busy"]
        assert "showing only sessions that are working (F)" in app.query_one("#where").content.plain
        app.sessions["other"].state = BACKGROUND  # its own turn is over, but its subagents aren't
        app._apply_visibility()
        assert shown() == ["busy", "other"]
        app.sessions["other"].state = WAITING
        await pilot.press("f")  # one filter or the other: nothing both needs you and is working
        await pilot.pause(0.1)
        assert shown() == ["waiting", "other"] and not app.only_working
        await pilot.press("F")
        await pilot.pause(0.1)
        assert shown() == ["busy"] and not app.only_needs_you
        await pilot.press("j")  # to a session that needs you, which F hides: it shows everything again
        await pilot.pause(0.2)
        assert isinstance(app.screen, ZoomScreen) and not app.only_working
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert shown() == ["busy", "waiting", "other"]
        await pilot.press("F")
        await finish_turn(app, pilot, entries, 0)  # nothing is working now
        assert shown() == []
        assert "F shows everything again" in app.query_one("#empty").content.plain

    run_app(app, steps)


def test_the_wall_says_it_is_looking_until_the_first_listing_is_in(projects, monkeypatch):
    # Starting `claude` can take seconds on a work PC. The usage check waits for the listing,
    # so the two don't slow each other down.
    import threading

    make_projects(projects)
    release, events = threading.Event(), []
    monkeypatch.setattr("agentlens.usage.run_probe", lambda claude, timeout=60: events.append("usage") or "")

    def provider():
        release.wait(5)
        events.append("listed")
        return [entry("waiting", "idle", 0)]

    app = AgentlensApp(provider=provider, root=projects, interval=60)

    async def go():
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(1.5)  # past when the usage check used to start
            shown = [str(w.content) for w in app.query_one("#grid").query(Static)]
            assert shown == ["Looking for your open Claude Code sessions…"] and events == []
            release.set()
            for _ in range(50):
                await pilot.pause(0.05)
                if len(events) == 2 and app.query(SessionPane):
                    break
            assert events == ["listed", "usage"]
            assert [p.session_id for p in app.query(SessionPane)] == ["waiting"] and not app.query("#looking")

    asyncio.run(go())


def test_refreshes_run_one_at_a_time(projects):
    # Where listing and reading take longer than the interval, they piled up and slowed each other.
    import threading

    release, listings = threading.Event(), []

    def provider():
        listings.append(threading.current_thread().name)
        release.wait(5)
        return [entry("waiting", "idle", 0)]

    make_projects(projects)
    app = AgentlensApp(provider=provider, root=projects, interval=60)

    async def go():
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.1)
            app.action_refresh()  # due while the first is still listing
            app.action_refresh()
            await pilot.pause(0.2)
            assert len(listings) == 1
            release.set()
            for _ in range(50):
                await pilot.pause(0.05)
                if len(listings) == 2 and not app._listing:
                    break
            assert len(listings) == 2  # the two that came due, as one, right after
            assert list(app.sessions) == ["waiting"]

    asyncio.run(go())


def test_a_failed_first_listing_stops_the_wall_looking(projects, monkeypatch):
    def provider():
        raise RuntimeError("`claude` CLI not found on PATH")

    app = AgentlensApp(provider=provider, root=projects, interval=60)
    errors = []
    monkeypatch.setattr(app, "notify", lambda message, **kw: errors.append((kw.get("title"), message)))

    async def steps(app, pilot):
        assert errors == [("Can't list sessions", "`claude` CLI not found on PATH")] and not app.query("#looking")

    run_app(app, steps)


def test_startup_timings_say_when_each_step_finished(projects, monkeypatch):
    # AGENTLENS_TIMINGS=1, for finding out why sessions are slow to show on one machine.
    from agentlens import live, timings

    make_projects(projects)
    monkeypatch.setattr(timings, "ENABLED", True)
    monkeypatch.setattr(timings, "_marks", [])
    monkeypatch.setattr(live, "open_sessions", lambda: [entry("waiting", "idle", 0)])
    app = AgentlensApp(provider=live.EarlyListing(), root=projects, interval=60)

    async def steps(app, pilot):
        noted = [what.split(", after ")[0] for _, what in sorted(timings._marks)]
        assert sorted(noted) == sorted([
            "`claude agents --json` answered", "wall drawn", "transcripts' ends read, 1 session",
            "restored 0 sessions agentlens ran last time", "sessions on the wall",
            "transcripts read in full, 1 session", "all of them filled in", "usage check answered"])
        assert noted.index("wall drawn") < noted.index("sessions on the wall")
        assert noted.index("transcripts' ends read, 1 session") < noted.index("transcripts read in full, 1 session")
        assert noted.index("sessions on the wall") < noted.index("all of them filled in")
        lines = timings.report().splitlines()
        assert lines[0] == "agentlens startup, in seconds since its code began loading:" and len(lines) == 9

    run_app(app, steps)


def test_the_alert_for_a_session_that_needs_you_names_it_by_its_title(projects):
    make_projects(projects)
    write_jsonl(projects / "demo" / "titled.jsonl", common([
        human(0, "please make the build faster"), text(1), {"type": "ai-title", "aiTitle": "Demo build speedup"},
    ], "titled", cwd="D:\\work\\demo\\.claude\\worktrees\\speed"))
    entries = [entry("busy", "busy", 0), entry("titled", "busy", 1)]
    app = AgentlensApp(provider=lambda: list(entries), root=projects, interval=60)

    async def steps(app, pilot):
        entries[1] = entry("titled", "idle", 1)  # its turn ended while you're on the other pane
        app.action_refresh()
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        # The alert's second line is its Open button.
        alerts = [(n.title, n.message.split("\n")[0]) for n in app._notifications]
        assert alerts == [("Build speedup is waiting on you", "speed · demo")]

    run_app(app, steps)


def test_moving_between_panes_repaints_only_what_changes(projects, monkeypatch):
    make_projects(projects)
    background = dict(entry("other", "idle", 2, "D:\\work\\other"), kind="background")
    app = AgentlensApp(provider=lambda: [entry("busy", "busy", 0), entry("waiting", "idle", 1), background],
                       root=projects, interval=60)
    rebuilt, whole_screen = [], []
    real_recompose, real_refresh = KeyFooter.recompose, WallScreen.refresh

    async def recompose(self):
        rebuilt.append(self)
        return await real_recompose(self)

    def refresh(self, *regions, **kw):
        if not regions and kw.get("repaint", True):
            whole_screen.append(self)
        return real_refresh(self, *regions, **kw)

    monkeypatch.setattr(KeyFooter, "recompose", recompose)
    monkeypatch.setattr(WallScreen, "refresh", refresh)

    async def steps(app, pilot):
        panes = list(app.query(SessionPane))
        rebuilt.clear()
        whole_screen.clear()
        await pilot.press("right")  # to another interactive session: the same keys apply
        await pilot.pause(0.1)
        assert app.focused is panes[1] and rebuilt == [] and whole_screen == []
        await pilot.press("right")  # to a background session, which can be brought here
        await pilot.pause(0.1)
        footer = app.screen.query_one(KeyFooter)
        assert app.focused is panes[2] and rebuilt == [footer]
        assert "Bring here" in [getattr(key, "description", None) for key in footer.walk_children()]

    run_app(app, steps)


def test_the_footer_offers_spaces_settings_and_the_command_search(projects):
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        shown = {getattr(key, "key", None): getattr(key, "description", None)
                 for key in app.screen.query_one(KeyFooter).walk_children()}
        assert shown["g"] == "Move to space"
        assert shown["comma"] == "Settings"
        assert shown["ctrl+p"] == "Commands"

    run_app(app, steps)


def test_a_pane_follows_its_conversation_unless_you_scroll_up(projects):
    records = common([human(0, "go")] + [text(1 + i / 10, f"step {i}") for i in range(30)], "long")
    path = write_jsonl(projects / "demo" / "long.jsonl", records)
    app = AgentlensApp(provider=lambda: [entry("long", "busy", 0)], root=projects, interval=60)

    async def more(app, pilot, label):
        records.extend(common([text(10 + len(records) / 10, f"{label} {i}") for i in range(3)], "long"))
        write_jsonl(path, records)
        app.action_refresh()
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)

    async def steps(app, pilot):
        feed = app.query_one(Feed)
        for _ in range(40):  # its text is laid out once the feed knows its width
            if feed.max_scroll_y:
                break
            await pilot.pause(0.05)
        assert 0 < feed.max_scroll_y == feed.scroll_y  # opens on the newest
        await more(app, pilot, "next")
        assert feed.scroll_y == feed.max_scroll_y
        feed.scroll_home(animate=False)
        await pilot.pause(0.1)
        await more(app, pilot, "while reading")
        assert feed.scroll_y == 0  # reading back: left where you are
        feed.scroll_end(animate=False)
        await pilot.pause(0.1)
        await more(app, pilot, "after")
        assert feed.scroll_y == feed.max_scroll_y

    run_app(app, steps)


def test_colours_come_from_the_settings_file(projects, tmp_path):
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    cfg.colors.update(selected="#ff00ff", you="orange", working="not-a-colour")
    config_mod.save(cfg)
    cfg = config_mod.load(cfg.path)
    assert cfg.colors["selected"] == "#ff00ff" and cfg.colors["claude"] == "$primary"  # unset ones keep the theme
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    async def steps(app, pilot):
        pane = app.query_one(SessionPane)
        assert pane.has_focus_within and pane.styles.border_top[1].hex6 == "#FF00FF"  # the pane you're on
        assert app.palette.you == "#FFA500"
        assert app._bad_colors == ["working: not-a-colour"]  # warned about, and the default is used

    run_app(app, steps)


def test_settings_screen_changes_the_look_as_you_pick(projects, tmp_path, isolated_home):
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    async def steps(app, pilot):
        await pilot.press("question_mark")
        await pilot.pause(0.1)
        listed = "\n".join(plain(option.prompt) for option in app.screen.query_one("#keys-list").options)
        assert "Look and settings" in listed and "settings: theme, colours, columns, keys, your editor" in listed
        saved = cfg.path.read_text(encoding="utf-8")
        await pilot.press("escape", "comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        screen = app.screen
        assert isinstance(screen, SettingsScreen)
        assert screen.query_one("#set-colors", Select).value == "theme"
        # Looking changes nothing.
        assert cfg.path.read_text(encoding="utf-8") == saved and not (isolated_home / "profile.yaml").exists()

        screen.query_one("#set-colors", Select).value = "vivid"
        screen.query_one("#set-theme", Select).value = "nord"
        screen.query_one("#set-columns", Select).value = 3
        screen.query_one("#set-sidebar", Checkbox).value = False
        screen.query_one("#set-usage", Select).value = 0.0
        screen.query_one("#set-history", Select).value = 30
        screen.query_one("#set-keep", Select).value = 0
        await pilot.pause(0.2)
        assert app.theme == "nord" and app.palette.claude == "#40C4FF"
        assert app.query_one("#grid").styles.grid_size_columns == 3
        assert app.query_one(Sidebar).has_class("hidden")
        saved = config_mod.load(cfg.path)
        assert saved.colors == config_mod.COLOR_PRESETS["vivid"][1] and saved.theme == "nord"
        assert (saved.columns, saved.sidebar, saved.usage_minutes, saved.history_days, saved.history_keep_days) == \
            (3, False, 0.0, 30, 0)

        # Findings and advice are early versions: their switch is hidden until ctrl+d shows it. Goals
        # and style are for them, so they show once those are on.
        assert not any(widget.display for widget in screen.query(".findings-switch, .aims"))
        await pilot.press("ctrl+d")
        await pilot.pause(0.1)
        assert all(widget.display for widget in screen.query(".findings-switch"))
        assert screen.query_one("#set-findings", Checkbox).has_focus
        await pilot.press("space")
        await pilot.pause(0.2)
        assert all(widget.display for widget in screen.query(".aims"))
        assert config_mod.load(cfg.path).findings_and_advice
        screen.query_one("#goal-cost", Checkbox).value = True
        screen.query_one("#style-steering", Select).value = "close"
        await pilot.pause(0.2)
        prefs = preferences.load()
        assert prefs.goals == ["cost"] and prefs.style == {"steering": "close"}

        await pilot.press("escape")
        await pilot.pause(0.1)
        pane = app.query_one(SessionPane)
        assert pane.has_focus_within and pane.styles.border_top[1].hex6 == "#FFFFFF"  # vivid's selected

    run_app(app, steps)


def test_findings_and_advice_are_off_until_the_settings_turn_them_on(projects, tmp_path, monkeypatch):
    make_projects(projects)
    monkeypatch.setattr(tui, "PRELOAD_SECONDS", 0)
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    async def steps(app, pilot):
        await pilot.pause(0.3)
        await app.workers.wait_for_complete()
        assert app.analysis is None  # no history read ahead for screens that are off
        for key in ("R", "A", "P", "L"):
            await pilot.press(key)
            await pilot.pause(0.05)
            assert app.screen is app.screen_stack[0]
        titles = [command.title for command in app.get_system_commands(app.screen)]
        assert "History" in titles and not {"Report", "Advise", "Profile", "Rules"} & set(titles)
        await pilot.press("question_mark")
        await pilot.pause(0.1)
        listed = "\n".join(plain(option.prompt) for option in app.screen.query_one("#keys-list").options)
        assert "history: every past session" in listed and "report: where your time went" not in listed
        assert "advice on how you work" not in listed and "in Rules: mute" not in listed

        await pilot.press("escape", "comma", "ctrl+d", "space")  # the hidden switch, shown and ticked
        await pilot.pause(0.2)
        assert app.screen.query_one("#set-findings", Checkbox).value
        await app.workers.wait_for_complete()
        assert app.analysis is not None  # read now, so the screens open at once
        await pilot.press("escape", "R")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ReportScreen)

    run_app(app, steps)


def test_what_you_change_in_the_settings_file_by_hand_is_taken_and_not_saved_over(projects, isolated_home):
    path = isolated_home / "config.yaml"
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60, config=config_mod.Config(path=path))

    def by_hand(**changes):
        cfg = config_mod.load(path)
        for name, value in changes.items():
            setattr(cfg, name, value)
        config_mod.save(cfg)

    async def steps(app, pilot):
        app.change_setting("show_times", False)
        by_hand(history_days=3)
        app.change_setting("show_tools", False)  # before it looked: yours stays, and so does its own
        saved = config_mod.load(path)
        assert (saved.history_days, saved.show_tools, saved.show_times) == (3, False, False)
        assert app.config.history_days == 3
        by_hand(history_keep_days=60)
        app._watch_settings()
        await pilot.pause()
        assert app.config.history_keep_days == 60
        assert any("history_keep_days" in n.message for n in app._notifications)
        # A mistake in it, as half-way through an edit: not saved over, said once, taken once it's put right.
        good = path.read_text(encoding="utf-8")
        path.write_text(good + "columns: [\n", encoding="utf-8")
        app.change_setting("sidebar", False)
        app._watch_settings()
        await pilot.pause()
        assert path.read_text(encoding="utf-8").endswith("columns: [\n")
        assert sum("Can't read the settings file" in n.title for n in app._notifications) == 1
        path.write_text(good.replace("history_days: 3", "history_days: 5"), encoding="utf-8")
        app._watch_settings()
        await pilot.pause()
        saved = config_mod.load(path)
        assert (saved.history_days, saved.sidebar) == (5, False)  # yours, and what it changed meanwhile
        assert app.config.history_days == 5

    run_app(app, steps)


def test_settings_screen_picks_your_editor(projects, tmp_path, isolated_home, monkeypatch):
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)
    monkeypatch.setattr(editor_mod.shutil, "which", {"code": "C:/bin/code.cmd", "hx": "/bin/hx"}.get)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)

    async def steps(app, pilot):
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        screen = app.screen
        pick = screen.query_one("#set-editor-pick", Select)
        own = screen.query_one("#set-editor-own")

        def note():
            return str(screen.query_one("#set-editor-note", Static).render())

        assert pick.value == "" and not own.display
        assert "VS Code, the first editor installed" in note()
        pick.value = "hx"
        await pilot.pause(0.1)
        assert config_mod.load(cfg.path).editor == "hx" and "Runs hx <file>:<line>. It takes over" in note()
        pick.value = "subl"
        await pilot.pause(0.1)
        assert "Sublime Text isn't on your PATH" in note()

        # Your own: it starts from the one you had that's installed, to change the words after it.
        pick.value = "code"
        await pilot.pause(0.1)
        pick.value = "own"
        await pilot.pause(0.1)
        typed = screen.query_one("#set-editor", Input)
        assert own.display and typed.value == "code --goto {file}:{line}"
        assert config_mod.load(cfg.path).editor == "code --goto {file}:{line}"
        typed.value = "hx --vsplit {file}:{line}"
        screen.query_one("#set-editor-terminal", Checkbox).value = True
        await pilot.pause(0.1)
        saved = config_mod.load(cfg.path)
        assert (saved.editor, saved.editor_terminal) == ("hx --vsplit {file}:{line}", True)
        assert "Runs hx --vsplit <file>:<line>" in note()

        pick.value = ""
        await pilot.pause(0.1)
        assert config_mod.load(cfg.path).editor is None and not own.display
        await pilot.press("escape")
        app.config.editor = "hx --vsplit {file}:{line}"
        await pilot.press("comma")  # opens on what's in the file
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        assert app.screen.query_one("#set-editor-pick", Select).value == "own"
        assert app.screen.query_one("#set-editor", Input).value == "hx --vsplit {file}:{line}"

    run_app(app, steps)


def luminance(color: str) -> float:
    c = Color.parse(color)
    r, g, b = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in (c.r / 255, c.g / 255, c.b / 255)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_looks_read_on_their_own_background_and_textual_darks():
    for key, look in config_mod.LOOKS.items():
        c = look.colors
        assert set(c) == set(config_mod.DEFAULT_COLORS), key
        for background in (look.background, "#121212"):
            assert all(contrast(c[k], background) >= 3 for k in ("selected", "question", "working", "background",
                                                                  "failed", "coordinator")), (key, background)
            assert all(contrast(c[k], background) >= 4.5 for k in ("claude", "tool", "notice", "error")), (key, background)
        assert contrast(c["you"], c["card"]) >= 4.5, key
        # The state shows in the strength: brightest when it needs you, dim when idle.
        strengths = [luminance(c[k]) for k in ("question", "working", "background", "other")]
        assert strengths == sorted(strengths, reverse=True), key


def test_a_look_as_the_theme_colours_the_whole_app(projects, tmp_path):
    cfg = config_mod.Config(path=tmp_path / "config.yaml", theme="oxblood")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    async def steps(app, pilot):
        oxblood = config_mod.LOOKS["oxblood"]
        assert app.theme == "oxblood"  # restored on launch
        assert app.get_css_variables()["background"].upper() == oxblood.background
        # With the theme's colours, the look's (give or take Textual's rounding).
        a, b = Color.parse(app.palette.claude), Color.parse(oxblood.colors["claude"])
        assert max(abs(a.r - b.r), abs(a.g - b.g), abs(a.b - b.b)) <= 2
        # The settings screen opens the files, so the command palette doesn't list them.
        titles = [command.title for command in app.get_system_commands(app.screen)]
        assert "Settings" in titles and not any(title.startswith("Edit ") for title in titles)
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        assert app.screen.query_one("#set-theme", Select).value == "oxblood"

    run_app(app, steps)


def test_settings_keep_your_own_colours_to_go_back_to(projects, tmp_path):
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    cfg.colors["selected"] = "#ff00ff"
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    async def steps(app, pilot):
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        colors = app.screen.query_one("#set-colors", Select)
        assert colors.value == "own"
        colors.value = "calm"
        await pilot.pause(0.1)
        assert app.config.colors["selected"] == "$foreground"
        colors.value = "own"
        await pilot.pause(0.1)
        assert config_mod.load(cfg.path).colors["selected"] == "#ff00ff"

    run_app(app, steps)


def test_any_one_colour_can_be_picked_whatever_the_preset_says(projects, tmp_path):
    vivid = config_mod.COLOR_PRESETS["vivid"][1]
    cfg = config_mod.Config(path=tmp_path / "config.yaml", colors=dict(vivid))
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)

    def pick(screen, value):
        screen.query_one("#pick-list", OptionList).highlighted = screen._values.index(value)

    async def steps(app, pilot):
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        settings = app.screen
        assert settings.query_one("#set-colors", Select).value == "vivid"
        settings.query_one("#set-colors-list", Button).press()
        await pilot.pause(0.2)
        assert isinstance(app.screen, ColorsScreen)
        listing = app.screen.query_one("#colors-list", OptionList)
        assert listing.highlighted_option.id == "selected"  # the session you're on, which every preset has near white
        await pilot.press("enter")
        await pilot.pause(0.2)
        picker = app.screen
        assert isinstance(picker, ColorPickScreen)
        assert picker._values[picker.query_one("#pick-list", OptionList).highlighted] == "#FFFFFF"  # vivid's, now
        pick(picker, "#E040FB")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ColorsScreen)
        assert app.get_css_variables()["al-selected"].upper() == "#E040FB"  # on the wall at once
        assert config_mod.load(cfg.path).colors == {**vivid, "selected": "#E040FB"}  # the others stay vivid's

        # One that isn't in the list, typed. Something that isn't a colour says so, and changes nothing.
        listing.highlighted = next(i for i, option in enumerate(listing.options) if option.id == "coordinator")
        await pilot.press("enter")
        await pilot.pause(0.2)
        picker = app.screen
        picker.query_one("#pick-own", Input).focus()
        await pilot.press(*"blurple", "enter")
        await pilot.pause(0.1)
        assert app.screen is picker and "isn't a colour" in picker.query_one("#pick-preview", Static).content.plain
        picker.query_one("#pick-own", Input).value = ""
        await pilot.press(*"orange", "enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ColorsScreen) and app.config.colors["coordinator"] == "orange"

        # The theme's own, which follows it.
        listing.highlighted = next(i for i, option in enumerate(listing.options) if option.id == "notice")
        await pilot.press("enter")
        await pilot.pause(0.2)
        pick(app.screen, "$accent")
        await pilot.press("enter", "escape")
        await pilot.pause(0.2)
        assert app.screen is settings and app.config.colors["notice"] == "$accent"
        # Back in the settings, they're your own now, and a preset is still there to go back to.
        colors = settings.query_one("#set-colors", Select)
        assert colors.value == "own"
        colors.value = "vivid"
        await pilot.pause(0.1)
        assert app.config.colors == vivid
        colors.value = "own"
        await pilot.pause(0.1)
        assert app.config.colors == {**vivid, "selected": "#E040FB", "coordinator": "orange", "notice": "$accent"}

    run_app(app, steps)


def test_colours_saved_before_one_was_added_stay_their_preset():
    vivid = config_mod.COLOR_PRESETS["vivid"][1]
    before = {name: value for name, value in vivid.items() if name != "coordinator"}
    assert config_mod.parse({"colors": before}).colors == vivid
    assert config_mod.parse({"colors": {"selected": "#ff00ff"}}).colors == {**config_mod.DEFAULT_COLORS,
                                                                            "selected": "#ff00ff"}


def test_settings_screen_exports_and_imports_settings(projects, tmp_path, isolated_home):
    cfg = config_mod.Config(path=tmp_path / "config.yaml", theme="nord", editor="zed")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)
    exported = tmp_path / "usb" / "agentlens-settings.yaml"

    async def steps(app, pilot):
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        screen = app.screen

        def note():
            return str(screen.query_one("#set-transfer-note", Static).render())

        assert screen.query_one("#set-transfer", Input).value == str(Path("~") / "agentlens-settings.yaml")
        screen.query_one("#set-transfer", Input).value = str(exported)
        screen.query_one("#set-export", Button).press()
        await pilot.pause(0.1)
        assert settings_file.read(exported).settings["theme"] == "nord" and "Saved in" in note()
        assert config_mod.load(cfg.path).theme == "nord"  # typing where to doesn't change a setting

        # As another PC has them, its editor too: they show straight away.
        data = yaml.safe_load(exported.read_text(encoding="utf-8"))
        data["settings"].update(theme="dracula", colors=config_mod.LOOKS["ember"].colors,
                                keys=keys_mod.KEY_PRESETS["vim"][1], editor="vim")
        exported.write_text(yaml.safe_dump(data), encoding="utf-8")
        screen.query_one("#set-import", Button).press()
        await until(pilot, lambda: "Took the" in note())  # the screen is built again with them
        assert app.theme == "dracula" and app.palette.claude == "#F0A285" and app.config.keys["jump"] == "space"
        saved = config_mod.load(cfg.path)
        assert (saved.theme, saved.keys, saved.editor) == ("dracula", keys_mod.KEY_PRESETS["vim"][1], "vim")
        assert "Took the theme, colours, editor and keys in" in " ".join(note().split())
        # The screen shows them, once it's built again: under the whole suite's load, a moment after the note.
        await until(pilot, lambda: settings_filled(app) and screen.query_one("#set-theme", Select).value == "dracula")
        assert screen.query_one("#set-keys", Select).value == "vim"
        assert screen.query_one("#set-editor-pick", Select).value == "vim"
        assert screen.query_one("#set-transfer", Input).value == str(exported)

        data["settings"]["theme"] = "a-theme-this-agentlens-hasnt"  # left as it is, as at launch
        exported.write_text(yaml.safe_dump(data), encoding="utf-8")
        screen.query_one("#set-import", Button).press()
        await pilot.pause(0.2)
        assert app.theme == "dracula" and "already those in" in note()
        exported.write_text("theme: nord\n", encoding="utf-8")
        screen.query_one("#set-import", Button).press()
        await pilot.pause(0.2)
        assert app.theme == "dracula" and "isn't a settings file agentlens exported" in " ".join(note().split())

    run_app(app, steps)


def test_settings_screen_browses_to_where_the_export_goes(projects, tmp_path, isolated_home):
    cfg = config_mod.Config(path=tmp_path / "config.yaml")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60, config=cfg)
    usb = tmp_path / "usb"
    usb.mkdir()

    async def steps(app, pilot):
        await pilot.press("comma")
        await until(pilot, lambda: settings_filled(app))
        await pilot.pause(0.2)
        screen = app.screen
        box = screen.query_one("#set-transfer", Input)

        def note():
            return " ".join(str(screen.query_one("#set-transfer-note", Static).render()).split())

        box.value = str(tmp_path / "mine.yaml")
        screen.query_one("#set-browse", Button).press()
        # Its drive list mounted: closed before then, the list's own mount fails.
        await until(pilot, lambda: isinstance(app.screen, FolderPickerScreen)
                    and app.screen.query_one("#folder-drive SelectCurrent #label").is_mounted)
        picker = app.screen
        assert picker.start == tmp_path  # where the file is now
        picker.dismiss(str(usb))
        await pilot.pause(0.1)
        assert app.screen is screen and box.value == tilde(usb / "mine.yaml")  # the name you gave it stays
        screen.query_one("#set-export", Button).press()
        await pilot.pause(0.1)
        assert settings_file.read(usb / "mine.yaml").settings["theme"] == cfg.theme and "Saved in" in note()

        # A file that isn't settings is replaced only once you've been told and press Export again.
        notes = usb / "notes.txt"
        notes.write_text("my notes", encoding="utf-8")
        box.value = str(notes)
        screen.query_one("#set-export", Button).press()
        await pilot.pause(0.1)
        assert notes.read_text(encoding="utf-8") == "my notes" and "Export again to replace it" in note()
        screen.query_one("#set-export", Button).press()
        await pilot.pause(0.1)
        assert settings_file.read(notes).settings["theme"] == cfg.theme

    run_app(app, steps)


def test_panes_and_zoom_show_how_full_each_context_window_is(projects):
    def called(minutes, read):
        record = text(minutes)
        record["message"]["usage"].update(input_tokens=2, cache_creation_input_tokens=0, cache_read_input_tokens=read)
        return record

    write_jsonl(projects / "demo" / "roomy.jsonl", common([human(0), called(1, 419_998)], "roomy"))
    write_jsonl(projects / "demo" / "full.jsonl", common([human(0), called(1, 919_998)], "full"))
    write_jsonl(projects / "demo" / "new.jsonl", common([human(0)], "new"))
    entries = [entry("roomy", "idle", 0), entry("full", "idle", 1), entry("new", "busy", 2)]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    def subtitle(session_id):
        return app.query_one(f"#s-{session_id}", SessionPane)._shown["subtitle"]  # the border's, as painted

    async def steps(app, pilot):
        assert subtitle("roomy").plain.endswith(" · 42% context") and not subtitle("roomy").spans
        assert subtitle("full").plain.endswith(" · 92% context") and "context" not in subtitle("new").plain
        # Nearly full, it's in the colour the usage meter turns when a limit is near.
        assert [span.style for span in subtitle("full").spans] == [app.meter_colors[2]]
        await pilot.press("enter")
        await pilot.pause(0.2)
        # Zoomed in, beside the plan's meters, with how many tokens of how many, after the model it runs on.
        context = app.screen.query_one("#zoom-context", Static)
        assert context.content.plain == "Model Opus 5.5   Context ███▍░░░░ 42% 420K of 1M"
        assert context.region.right == app.screen.query_one("#zoom-usage").region.x

    run_app(app, steps)


def test_zoom_says_which_model_answered_even_when_another_was_asked_for(projects):
    asked = text(1)
    asked["requestedModel"] = "claude-haiku-5-5"  # an id Claude Code doesn't know runs its default instead
    write_jsonl(projects / "demo" / "waiting.jsonl", common([human(0), asked], "waiting"))
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.screen.query_one("#zoom-context", Static).content.plain == "Model Opus 5.5"

    run_app(app, steps)


def test_zoom_says_the_thinking_effort_beside_the_model_and_follows_a_change(projects):
    path = projects / "demo" / "waiting.jsonl"
    records = [human(0), {**text(1), "effort": "xhigh", "perTurnEffort": "xhigh"}]
    write_jsonl(path, common(records, "waiting"))
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("enter")
        await pilot.pause(0.2)
        shown = app.screen.query_one("#zoom-context", Static)
        assert shown.content.plain == "Model Opus 5.5 · xhigh"
        write_jsonl(path, common([*records, {**text(2), "effort": "medium"}], "waiting"))
        app.action_refresh()
        await until(pilot, lambda: shown.content.plain == "Model Opus 5.5 · medium")

    run_app(app, steps)


def test_zoom_says_the_model_set_with_model_before_any_reply_says_so(projects):
    switched = {"type": "system", "subtype": "local_command", "timestamp": at(2), "commandRun": {"command": "model",
                "args": "sonnet"}, "content": "<local-command-stdout>Set model to `Sonnet 5.5` for this session only"
                "</local-command-stdout>"}
    write_jsonl(projects / "demo" / "waiting.jsonl", common([human(0), text(1), switched], "waiting"))
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.screen.query_one("#zoom-context", Static).content.plain == "Model Sonnet 5.5"

    run_app(app, steps)


def test_model_names_read_the_way_people_say_them():
    ids = ["claude-opus-5-5", "claude-sonnet-4-5-20250929", "claude-opus-4-20250514", "claude-3-7-sonnet-20250219",
           "claude-sonnet-4-5[1m]", "us.anthropic.claude-opus-4-5-20251101-v1:0", "claude-fable-5-1", "gpt-5"]
    assert [model_name(m) for m in ids] == ["Opus 5.5", "Sonnet 4.5", "Opus 4", "Sonnet 3.7", "Sonnet 4.5 1M",
                                            "Opus 4.5", "Fable 5.1", "gpt-5"]


def test_the_title_bar_says_which_agentlens_this_is(projects, monkeypatch):
    from textual.widgets import Header

    from agentlens import version

    monkeypatch.setattr(version, "number", lambda: "0.1.76")
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await until(pilot, lambda: app.sub_title)
        assert app.screen.query_one(Header).format_title().plain == "agentlens — 0.1.76"
        await pilot.press("enter")  # zoomed in on a session, too
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))
        assert app.screen.query_one(Header).format_title().plain == "agentlens — 0.1.76"
        await pilot.press("escape")
        await pilot.pause(0.2)
        await pilot.press("H")  # the other screens' title bars name the screen, without it
        await pilot.pause(0.2)
        assert app.screen.query_one(Header).format_title().plain == "History"

    run_app(app, steps)


def test_the_version_counts_the_commits(tmp_path):
    import subprocess

    import agentlens
    from agentlens import version

    # Run from a checkout: how many commits it has, so one that's fallen behind has a lower number.
    count = subprocess.run(["git", "rev-list", "--count", "HEAD"], capture_output=True, text=True,
                           cwd=Path(version.__file__).parents[2]).stdout.strip()
    version.number.cache_clear()
    assert version.number() == agentlens.__version__ == version.from_count(int(count))
    # Away from one, without git, it's what the build wrote, if anything.
    assert version.from_git(tmp_path) is None
    version.number.cache_clear()


def test_zoom_maps_subagents_without_their_details(projects):
    # Two agents launched together and finished; a later one that never handed back.
    write_jsonl(projects / "demo" / "waiting.jsonl", common([
        human(0), tool_use(1, "Agent", "a", msg_id="m1"), tool_use(1, "Agent", "b", msg_id="m1"),
        tool_result(1.1, "a"), tool_result(1.1, "b"), text(2), human(28), tool_use(29, "Agent", "c"),
        tool_result(29.1, "c"), text(29.2)], "waiting"))
    subs = projects / "demo" / "waiting" / "subagents"
    for name, call, desc, start in (("a", "a", "Summarize tests", 1.2), ("b", "b", "Map the source", 1.2)):
        write_jsonl(subs / f"agent-{name}.jsonl", common([
            tool_use(start, "Read", "r", file_path="D:/work/demo/a.py"), tool_result(start + 1, "r"),
            tool_use(start + 2, "SubagentHandback", "h", message="report"), tool_result(start + 2.1, "h")], "waiting"))
        (subs / f"agent-{name}.meta.json").write_text(json.dumps(
            {"description": desc, "toolUseId": call, "agentType": "Explore", "requestShape": "background"}),
            encoding="utf-8")
    write_jsonl(subs / "agent-c.jsonl", common([tool_use(29.5, "Bash", "x", command="make test")], "waiting"))
    (subs / "agent-c.meta.json").write_text(json.dumps(
        {"description": "Run the tests", "toolUseId": "c", "requestShape": "background"}), encoding="utf-8")
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("enter")
        await pilot.pause(0.2)
        out = app.screen.query_one("#zoom-subs-body").text
        assert "2 finished · 1 quiet · 2 waves" in out
        # Newest wave first; each agent once, with its type, and nothing of what it did.
        assert out.index("○ Run the tests") < out.index("2 in parallel") < out.index("✓ Summarize tests")
        assert "✓ Map the source · Explore" in out
        assert "a.py" not in out and "make test" not in out and "report" not in out

    run_app(app, steps)


def test_zoom_lists_changed_files_and_opens_them_in_your_editor(projects, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    a, b = str(repo / "a.py"), str(repo / "docs" / "b.md")
    write_jsonl(projects / "demo" / "waiting.jsonl", common([
        human(0, "first"), tool_use(1, "Edit", "e1", file_path=a), edit_result(2, "e1", a, new_start=5), text(3),
        human(4, "second"), tool_use(5, "Write", "e2", file_path=b), edit_result(6, "e2", b, created=True), text(7),
    ], "waiting", cwd=str(repo)))
    (repo / "docs").mkdir()
    (repo / "docs" / "b.md").write_text("# b", encoding="utf-8")  # a.py has been deleted since
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0, cwd=str(repo))], root=projects, interval=60)
    launched = []
    app.launch_editor = launched.append
    monkeypatch.setattr(editor_mod.shutil, "which", {"code": "code"}.get)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)

    async def steps(app, pilot):
        await pilot.press("E")  # from the wall: the session's repository
        assert launched == [["code", str(repo)]]
        await pilot.press("enter")
        await pilot.pause(0.2)
        files = app.screen.query_one("#zoom-files")
        assert [str(o.prompt) for o in files.options] == [
            "Since your last message", f"docs/b.md:1  {clock(6)}", "Earlier", f"a.py:5  {clock(2)}  not on disk"]
        await pilot.press("right", "enter")  # over to the list, where the newest file is already picked
        assert launched[-1] == ["code", "--goto", str(repo / "docs" / "b.md") + ":1"]
        await pilot.press("down", "enter")  # past the label to a.py, deleted since
        assert len(launched) == 2  # VS Code would start a new file by that name
        assert any("a.py isn't on disk" in n.message for n in app._notifications)

    run_app(app, steps)


def test_zoom_side_column_works_from_the_keyboard(projects, tmp_path):
    a, b = str(tmp_path / "a.py"), str(tmp_path / "b.py")
    write_jsonl(projects / "demo" / "waiting.jsonl", common([
        human(0), tool_use(1, "Edit", "e1", file_path=a), edit_result(2, "e1", a, new_start=3),
        tool_use(3, "Edit", "e2", file_path=b), edit_result(4, "e2", b, new_start=7), text(5)], "waiting"))
    write_jsonl(projects / "demo" / "busy.jsonl", common([human(0), text(1)], "busy"))  # changed nothing
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0), entry("busy", "idle", 1)], root=projects,
                       interval=60)

    def focused_id():
        return app.focused.id if app.focused else None

    def footer_keys():
        return {binding.description for _, binding, _, _ in app.screen.active_bindings.values() if binding.show}

    async def steps(app, pilot):
        app.query_one("#s-waiting").focus()
        await pilot.press("enter")
        await pilot.pause(0.2)
        head = app.screen.query_one("#zoom-files-head")
        assert focused_id() == "zoom-main" and "Files, subagents" in footer_keys()
        assert "→ to choose one" in str(head.content)
        await pilot.press("right")
        await pilot.pause()
        files = app.screen.query_one("#zoom-files")

        def picked():
            return files.highlighted_option.id if files.highlighted_option else None

        assert focused_id() == "zoom-files" and picked() == b  # the newest
        assert "Enter opens it in your editor" in str(head.content)
        assert {"Open in editor", "Conversation"} <= footer_keys()
        await pilot.press("up")
        assert focused_id() == "zoom-files" and picked() == b  # the column doesn't wrap
        await pilot.press("down", "down")  # past the last file, on down to the subagents
        assert focused_id() == "zoom-map"
        await pilot.press("up")  # and back up, to the file just above
        assert focused_id() == "zoom-files" and picked() == a
        await pilot.press("left")
        assert focused_id() == "zoom-main"
        await pilot.press("tab", "tab")  # Tab goes the same way round
        assert focused_id() == "zoom-map"
        await pilot.press("left", "escape")
        assert not isinstance(app.screen, ZoomScreen)

        # With no files changed, → goes straight to the subagents.
        app.query_one("#s-busy").focus()
        await pilot.press("enter", "right")
        await pilot.pause()
        assert focused_id() == "zoom-map"

    run_app(app, steps)


def clock(minutes):
    return f"{(T0 + timedelta(minutes=minutes)).astimezone():%H:%M}"


def test_a_session_that_just_connected_is_ready_not_waiting_on_you(projects):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(app, pilot):
        app.bell = lambda: None
        session = LiveSession("new-1", "d-1", "demo", "Fix the build", "agentlens", STARTING, None, "")
        for state in (STARTING, WAITING, WORKING, WAITING):  # brought here, then a turn you asked for
            session.state = state
            app._notify_if_needed(session)
        await pilot.pause()
        assert [n.title for n in app._notifications] == ["Fix the build is waiting on you"]

    run_app(app, steps)


def test_a_session_a_program_runs_doesnt_wait_on_you(projects):
    """Another Claude's test script runs a session through the Agent SDK: the wall doesn't ring for it,
    or count it as needing you, and says a program runs it and sent its messages."""
    import io

    from rich.console import Console

    from agentlens.feed import conversation

    make_projects(projects)
    write_jsonl(projects / "demo" / "scripted.jsonl", common(
        [{**human(0, "add sub() with a test"), "entrypoint": "sdk-py"}, {**text(1, "Added."), "entrypoint": "sdk-py"}],
        "scripted"))
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0), entry("scripted", "idle", 1)], root=projects,
                       interval=60)

    async def steps(app, pilot):
        app.bell = lambda: None
        scripted, waiting = app.sessions["scripted"], app.sessions["waiting"]
        assert scripted.by_program and not app.needs_you(scripted) and app.needs_you(waiting)
        assert app.query_one("#s-scripted", SessionPane).border_title.endswith("· run by a program · Opus 5.5")
        assert str(app.query_one("#summary").content.plain).startswith("1 need you")
        shown = io.StringIO()
        Console(file=shown, width=100).print(conversation(scripted.feed, app.palette))
        assert "A program" in shown.getvalue() and "You" not in shown.getvalue()
        # Even a question it asks is its program's.
        app._notifications.clear()
        for state in (WORKING, QUESTION):
            scripted.state = state
            app._notify_if_needed(scripted)
        await pilot.pause()
        assert not app._notifications

    run_app(app, steps)


def test_spaces_group_by_repo_and_can_be_assigned(projects, isolated_home):
    make_projects(projects)
    entries = [entry("busy", "busy", 0), entry("waiting", "idle", 1), entry("other", "idle", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    async def steps(app, pilot):
        assert app.space_names() == [ALL, "demo", "other"]
        await pilot.press("right_square_bracket")  # next space: demo
        await pilot.pause(0.1)
        assert app.current_space == "demo"
        assert [p.session_id for p in app.query(SessionPane) if p.display] == ["busy", "waiting"]
        # Move the focused session into a new hand-made space.
        await pilot.press("g")
        await pilot.pause(0.1)
        assert isinstance(app.screen, MoveToSpaceScreen)
        await pilot.click("#move-new")
        await pilot.press(*"TV work", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert "TV work" in app.space_names()
        saved = config_mod.load(isolated_home / "config.yaml")
        assert saved.spaces[0].name == "TV work" and saved.spaces[0].sessions == ["busy"]
        assert saved.last_space == "demo"

    run_app(app, steps)


def test_a_long_space_name_still_shows_on_a_crowded_top_line(projects):
    long = "AndroidProjectsAndMore"
    write_jsonl(projects / "android" / "phone.jsonl",
                common([human(0), text(1)], "phone", cwd=f"D:\\work\\{long}"))
    app = AgentlensApp(provider=lambda: [entry("phone", "idle", 0, f"D:\\work\\{long}")], root=projects,
                       interval=60)

    async def steps(app, pilot):
        await pilot.press("right_square_bracket")
        await pilot.press("f")  # and a filter's notice besides
        await pilot.pause(0.1)
        where, summary = app.query_one("#where"), app.query_one("#summary")
        label = f"space: {long}   showing only sessions that need you (f)"
        assert where.content.plain == label
        # The name used to wrap onto a second line of a one-line box, leaving "space:" with nothing after it.
        assert where.region.width == len(label) + 2 and where.region.y == summary.region.y
        assert summary.region.right <= where.region.x  # the counts give way, cut short with an ellipsis

    run_app(app, steps, size=(140, 30))


def test_a_name_too_long_for_the_spaces_list_is_cut_short_and_its_counts_still_show(projects):
    long = "AndroidProjectsAndMoreOfThemStill"
    write_jsonl(projects / "android" / "phone.jsonl",
                common([human(0), text(1)], "phone", cwd=f"D:\\work\\{long}"))
    app = AgentlensApp(provider=lambda: [entry("phone", "idle", 0, f"D:\\work\\{long}")], root=projects,
                       interval=60)

    async def steps(app, pilot):
        tree = app.query_one(SpacesTree)
        line = tree.root.children[1].label.plain
        assert re.fullmatch(r"  AndroidProjects\w*…  1  ● 1", line), line
        # It used to scroll sideways, with a scrollbar under the list, to show the rest.
        assert tree.virtual_size.width <= tree.size.width and not tree.show_horizontal_scrollbar
        await pilot.press("right_square_bracket")  # the space you're in, in bold with ▶, is cut to fit too
        await pilot.pause(0.1)
        assert tree.root.children[1].label.plain.startswith("▶ AndroidProjects")
        assert tree.virtual_size.width <= tree.size.width

    run_app(app, steps)


@pytest.mark.parametrize("moment", range(8))
def test_a_screen_closed_as_it_opens_doesnt_take_the_app_down(projects, moment):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(app, pilot):
        app.push_screen(tui.DecisionsScreen())
        for _ in range(moment):
            await asyncio.sleep(0)
        app.pop_screen()
        await pilot.pause(0.05)  # the title bar's title was written here, to one that's gone

    run_app(app, steps)


def test_a_listing_that_comes_in_as_agentlens_closes_is_let_go(projects):
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("busy", "busy", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await app.query_one("#grid").remove()  # as closing does, with the app still taking what threads hand it
        app.action_refresh()
        await app.workers.wait_for_complete()

    run_app(app, steps)


def test_spaces_list_works_from_the_keyboard(projects):
    make_projects(projects)
    entries = [entry("busy", "busy", 0), entry("waiting", "idle", 1), entry("other", "idle", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    async def steps(app, pilot):
        tree = app.query_one(SpacesTree)
        busy, other = app.query_one("#s-busy"), app.query_one("#s-other")
        await pilot.press("right", "left")  # left inside the grid still moves between panes
        assert app.focused is busy
        await pilot.press("left")  # off the grid's left edge, into the spaces list
        assert app.focused is tree and tree.cursor_line == 0  # on "All sessions"
        await pilot.press("down")  # switches straight away; no enter needed
        assert app.current_space == "demo" and tree.cursor_line == 1
        assert [p.session_id for p in app.query(SessionPane) if p.display] == ["busy", "waiting"]
        await pilot.press("down", "down")  # stops at the last space instead of wrapping round
        assert app.current_space == "other" and tree.cursor_line == 2
        await pilot.press("enter")  # back to the sessions; busy is hidden now, so the first one showing
        assert app.focused is other
        await pilot.press("left", "up", "right")
        assert app.current_space == "demo" and app.focused is busy
        await pilot.press("right_square_bracket")  # [ and ] move the list's cursor too
        assert tree.cursor_line == 2
        await pilot.press("left", "s")  # hiding the list while in it goes back to the sessions
        assert app.focused is other
        await pilot.press("left")  # and with it hidden, left stays in the grid
        assert app.focused is other

    run_app(app, steps)


async def finish_turn(app, pilot, entries, index):
    entries[index]["status"] = "idle"
    app.action_refresh()
    await app.workers.wait_for_complete()
    await pilot.pause(0.2)


async def next_turn(app, pilot, transcript, entries, index):
    """Another prompt and reply in a session, then its turn ends."""
    entries[index]["status"] = "busy"
    app.action_refresh()
    await app.workers.wait_for_complete()
    minute = len(transcript.read_text(encoding="utf-8").splitlines()) + 10
    with transcript.open("a", encoding="utf-8") as f:
        for record in common([human(minute, "and now this"), text(minute + 1, "Done too.")], transcript.stem):
            f.write(json.dumps(record) + "\n")
    await finish_turn(app, pilot, entries, index)


def test_first_look_shows_the_panes_then_fills_them_in_without_false_alerts(projects, monkeypatch):
    # The first look reads too little of "asking" to find a whole record, so it seems to be just
    # starting; the full read finds the question it was already asking. That's no news to alert.
    monkeypatch.setattr("agentlens.tui.QUICK_TAIL_BYTES", 10)
    make_projects(projects)
    write_jsonl(projects / "demo" / "asking.jsonl",
                common([human(0), tool_use(1, "AskUserQuestion", "q1")], "asking"))
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 0), entry("asking", "busy", 1)],
                       root=projects, interval=60)
    applied = []
    apply = app._apply

    def recording(monitored, now, driven_tails=None, generation=None, first_look=False, **more):
        applied.append((first_look, {s.session_id: s.state for s in monitored}["asking"]))
        apply(monitored, now, driven_tails, generation, first_look, **more)

    app._apply = recording

    async def steps(app, pilot):
        assert applied[:2] == [(True, WORKING), (False, QUESTION)]
        assert app.sessions["asking"].state == QUESTION and app.focused.session_id == "waiting"
        assert not app._alerts

    run_app(app, steps)


def test_clicking_an_alert_opens_its_session(projects):
    make_projects(projects)
    entries = [entry("waiting", "idle", 0), entry("busy", "busy", 1)]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    async def go():
        async with app.run_test(size=(160, 40), notifications=True) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause(0.2)
            assert app.focused.session_id == "waiting"
            await finish_turn(app, pilot, entries, 1)  # while you're on another pane
            assert list(app._alerts) == ["busy"]
            toast = app.screen.query_one("Toast")
            await pilot.click(toast, offset=(4, toast.region.height - 2))  # its Open button, on the last line
            await pilot.pause(0.2)
            assert isinstance(app.screen, ZoomScreen) and app.screen.session_id == "busy"
            assert not app._alerts and not app.screen.query("Toast")  # followed, and dismissed
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert app.focused.session_id == "busy"  # back on its pane

    asyncio.run(go())


def test_j_takes_down_the_alert_it_follows(projects):
    make_projects(projects)
    entries = [entry("waiting", "idle", 0), entry("busy", "busy", 1), entry("other", "busy", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    def toasts():
        return [toast._notification for toast in app.screen.query("Toast")]

    async def go():
        async with app.run_test(size=(160, 40), notifications=True) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause(0.2)
            await finish_turn(app, pilot, entries, 1)
            await finish_turn(app, pilot, entries, 2)
            assert toasts() == [app._alerts["busy"], app._alerts["other"]]
            await pilot.press("j")  # the newest alert
            await pilot.pause(0.2)
            assert app.screen.session_id == "other"
            assert toasts() == [app._alerts["busy"]]  # gone at once, not left up for its 15 seconds
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert toasts() == [app._alerts["busy"]]  # off the wall too
            entries[1]["status"] = "busy"  # answered somewhere else
            app.action_refresh()
            await app.workers.wait_for_complete()
            await pilot.pause(0.2)
            assert not app._alerts and not toasts()

    asyncio.run(go())


def test_j_goes_to_the_newest_alert_then_each_session_that_needs_you(projects):
    make_projects(projects)
    entries = [entry("waiting", "busy", 0), entry("busy", "busy", 1), entry("other", "busy", 2, "D:\\work\\other")]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("right_square_bracket")  # the demo space
        await pilot.pause(0.1)
        assert app.current_space == "demo" and not app.check_action("jump", ())  # nothing needs you
        await finish_turn(app, pilot, entries, 1)
        await finish_turn(app, pilot, entries, 2)
        await pilot.press("j")  # the newest alert, though it's in another space
        await pilot.pause(0.2)
        assert app.screen.session_id == "other" and app.current_space == "other"
        await pilot.press("j")  # the older alert
        await pilot.pause(0.2)
        assert app.screen.session_id == "busy" and app.current_space == "demo"
        entries[2]["status"] = "busy"  # other gets going again
        await finish_turn(app, pilot, entries, 0)  # you're in busy, so waiting alerts
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert app.query_one("#summary").content.plain.startswith("1 need you")  # you've read busy
        await pilot.click("#summary", offset=(1, 0))  # the count works like j
        await pilot.pause(0.2)
        assert app.screen.session_id == "waiting"
        assert not app.check_action("jump", ())  # every one you've read
        await pilot.press("escape")
        await pilot.pause(0.1)
        entries[0]["status"] = entries[1]["status"] = "busy"
        await next_turn(app, pilot, projects / "demo" / "busy.jsonl", entries, 1)  # busy needs you again
        await pilot.press("j", "escape")
        await pilot.pause(0.2)
        assert app.focused.session_id == "busy"
        await next_turn(app, pilot, projects / "demo" / "waiting.jsonl", entries, 0)
        app._focus_key("waiting")  # on its pane: its alert is followed, but you haven't read it
        await pilot.pause(0.1)
        assert app._needing == {"waiting"} and not app.check_action("jump", ())  # you're on the only one

    run_app(app, steps)


def test_a_session_you_have_read_stops_needing_you_until_its_next_turn(projects):
    make_projects(projects)
    entries = [entry("waiting", "idle", 0), entry("busy", "busy", 1), entry("other", "idle", 2, "D:\\work\\other")]

    def summary(app):
        return app.query_one("#summary").content.plain

    def dot(app, space):
        return "●" in app._space_nodes[space].label.plain

    async def steps(app, pilot):
        panes = {p.session_id: p for p in app.query(SessionPane)}
        assert app.focused is panes["waiting"] and summary(app).startswith("2 need you")  # on its pane isn't reading it
        await pilot.press("j")  # the next one after the pane you're on
        await pilot.pause(0.2)
        assert app.screen.session_id == "other"
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert summary(app).startswith("1 need you") and not dot(app, "other") and dot(app, "demo")
        assert panes["other"].has_class("st-other") and panes["waiting"].has_class("st-waiting")
        await pilot.press("j", "escape")
        await pilot.pause(0.2)
        assert summary(app).startswith("0 need you") and not app.check_action("jump", ())
        app._focus_key("busy")
        await pilot.press("enter")
        await pilot.pause(0.2)
        await finish_turn(app, pilot, entries, 1)  # its turn ends while you have it open
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert summary(app).startswith("0 need you") and panes["busy"].has_class("st-other")

    run_app(AgentlensApp(provider=lambda: entries, root=projects, interval=60), steps)

    async def after_restart(app, pilot):
        assert summary(app).startswith("0 need you")  # still read
        await next_turn(app, pilot, projects / "other" / "other.jsonl", entries, 2)
        assert summary(app).startswith("1 need you") and dot(app, "other") and list(app._alerts) == ["other"]
        assert app.query_one("#s-other", SessionPane).has_class("st-waiting")

    run_app(AgentlensApp(provider=lambda: entries, root=projects, interval=60), after_restart)


def test_report_and_history_screens_read_full_history(projects):
    make_projects(projects)  # sessions from a while ago: History looks at all of it here
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60,
                       config=config_mod.Config(history_days=0, findings_and_advice=True))

    async def steps(app, pilot):
        assert len(app.query("#empty")) == 1
        await pilot.press("R")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.3)
        assert isinstance(app.screen, ReportScreen)
        console = Console(record=True, width=120, file=io.StringIO())
        console.print(app.screen.query_one("#body").content)
        assert "Where main-thread time went" in console.export_text()
        await pilot.press("escape", "H")
        await pilot.pause(0.3)
        assert isinstance(app.screen, HistoryScreen)
        assert app.screen.query_one("#history").row_count == 3

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_history_reads_the_past_week_and_m_reaches_further_back(projects, monkeypatch):
    # Reading every transcript whole took long, so History reads only the sessions active in
    # the window from the settings, and keeps them: neither going further back nor the report
    # reads one again.
    import os
    from datetime import timezone

    from agentlens.adapters import claude_transcripts

    now = datetime.now(timezone.utc)
    for sid, days in (("yesterday", 1), ("last-month", 20), ("long-ago", 200)):
        start = now - timedelta(days=days)
        records = common([human(0, f"work from {sid}"), text(1)], sid)
        for i, r in enumerate(records):
            r["timestamp"] = (start + timedelta(minutes=i)).isoformat().replace("+00:00", "Z")
        path = write_jsonl(projects / "demo" / f"{sid}.jsonl", records)
        os.utime(path, (start.timestamp() + 60, start.timestamp() + 60))
    read, load = [], claude_transcripts.load_session
    monkeypatch.setattr(claude_transcripts, "load_session", lambda path, *a, **k: read.append(path.stem) or
                        load(path, *a, **k))
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def listed(pilot):
        for _ in range(100):
            await pilot.pause(0.05)
            if not str(app.screen.query_one("#history-status").content).startswith("Reading"):
                break
        table = app.screen.query_one("#history")
        return [table.coordinate_to_cell_key((i, 0)).row_key.value for i in range(table.row_count)]

    async def steps(app, pilot):
        await pilot.press("H")
        assert isinstance(app.screen, HistoryScreen)
        assert await listed(pilot) == ["yesterday"] and read == ["yesterday"]  # the others weren't opened
        assert str(app.screen.query_one("#history-status").content).startswith("1 session active in the past week.")
        await pilot.press("m")  # the past month
        assert await listed(pilot) == ["yesterday", "last-month"] and read == ["yesterday", "last-month"]
        await pilot.press("m", "m")  # 3 months, then everything
        assert await listed(pilot) == ["yesterday", "last-month", "long-ago"]
        assert read == ["yesterday", "last-month", "long-ago"]
        assert str(app.screen.query_one("#history-status").content) == "3 sessions in all your history."
        assert not app.screen.check_action("older", ())
        assert app.analysis is None  # History doesn't wait for the report's analysis
        await pilot.press("escape", "R")
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert len(app.analysis.sessions) == 3 and len(read) == 3  # all of them from what History read

    run_app(app, steps)


def test_history_keeps_a_session_claude_code_deleted_but_cant_continue_it(projects):
    make_projects(projects)
    cfg = config_mod.Config(history_days=0)
    first = AgentlensApp(provider=lambda: [], root=projects, interval=60, config=cfg)

    async def read_once(app, pilot):
        await pilot.press("H")
        await pilot.pause(0.5)

    run_app(first, read_once)  # what agentlens kept of them
    (projects / "demo" / "waiting.jsonl").unlink()  # Claude Code's cleanup, 30 days on
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60, config=cfg)
    notes = []

    async def steps(app, pilot):
        app.notify = lambda message, **kw: notes.append(kw.get("title"))
        await pilot.press("H")
        for _ in range(100):
            await pilot.pause(0.05)
            if str(app.screen.query_one("#history-status").content) == "3 sessions in all your history.":
                break
        table = app.screen.query_one("#history")
        row = table.get_row_index("waiting")
        assert str(table.get_row_at(row)[2]).endswith("· deleted by Claude Code")
        table.move_cursor(row=row)
        await pilot.press("o")
        assert notes == ["Can't continue it"] and isinstance(app.screen, HistoryScreen)
        await pilot.press("enter")  # its details are still there
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "SessionDetailScreen" and app.screen.session_id == "waiting"
        assert app.screen.data.session("waiting").human_prompts

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_fresh_advice_follows_up_on_the_last_and_both_are_kept(projects, monkeypatch):
    make_projects(projects)
    advise.save("1. Plan first.", at=datetime(2026, 10, 19, 9, 0))
    prompts = []
    monkeypatch.setattr(advise, "run", lambda prompt, model=None, **kw: prompts.append(prompt) or "1. Fork instead.")
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("A")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.3)
        assert isinstance(app.screen, AdviseScreen)
        assert "Last advice, from 2026-10-19 09:00" in str(app.screen.query_one("#advice-meta").content)
        await pilot.press("g")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.3)
        assert "> 1. Plan first." in prompts[0]
        assert advise.latest().text == "1. Fork instead."
        assert len(list(advise.history_dir().glob("*.md"))) == 2

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_while_claude_writes_advice_the_screen_lists_what_it_is_on(projects, monkeypatch):
    make_projects(projects)
    gate = threading.Event()

    def run(prompt, model=None, on_step=lambda step: None, **kw):
        on_step("searching the web for claude code hooks")
        on_step("reading code.claude.com/docs/en/hooks")
        gate.wait(5)  # until the test has looked
        return "1. Fork instead."

    monkeypatch.setattr(advise, "run", run)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.press("A")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        await pilot.press("g")
        await pilot.pause(0.3)
        shown = str(app.screen.query_one("#loading-text").render())
        assert "searching the web for claude code hooks" in shown and "reading code.claude.com/docs/en/hooks" in shown
        assert "minute" not in str(app.screen.query_one("#advice-meta").render())  # no times, anywhere
        app.screen._ready(app.analysis)  # history read again meanwhile: Claude's steps stay
        await pilot.pause(0.2)
        assert app.screen.query_one("#loading-text").display
        assert "reading code.claude.com/docs/en/hooks" in str(app.screen.query_one("#loading-text").render())
        await pilot.press("g")  # while it's at it: no second Claude
        assert app.jobs.get("advice").step == "reading code.claude.com/docs/en/hooks"
        gate.set()
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert app.jobs.get("advice") is None and advise.latest().text == "1. Fork instead."
        assert len(list(advise.history_dir().glob("*.md"))) == 1

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_history_is_read_once_the_wall_is_filled_in_so_report_screens_open_at_once(projects, monkeypatch):
    make_projects(projects)
    monkeypatch.setattr(tui, "PRELOAD_SECONDS", 0)
    builds = []
    build = analysis_mod.build
    monkeypatch.setattr(analysis_mod, "build", lambda *a, **k: builds.append(1) or build(*a, **k))
    app = AgentlensApp(provider=lambda: [entry("busy", "busy", 0)], root=projects, interval=60)

    async def steps(app, pilot):
        await pilot.pause(0.3)
        await app.workers.wait_for_complete()
        assert app.analysis is not None and len(app.analysis.sessions) == 3 and builds == [1]
        await pilot.press("P")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ProfileScreen)
        assert not app.screen.query_one("#loading-text").display  # nothing to wait for
        await app.workers.wait_for_complete()
        assert builds == [1]  # and it wasn't read again for it

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_a_screen_on_history_read_a_while_ago_shows_it_at_once_and_again_if_it_changed(projects, monkeypatch):
    make_projects(projects)
    populated = []
    populate = ProfileScreen.populate
    monkeypatch.setattr(ProfileScreen, "populate",
                        lambda self, data: populated.append(len(data.sessions)) or populate(self, data))
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def reopen(pilot):
        await pilot.press("escape")
        await pilot.press("P")
        await pilot.pause(0.1)

    def read_long_ago():
        app.analysis = dataclasses.replace(app.analysis, loaded_at=app.analysis.loaded_at - timedelta(minutes=5))

    async def steps(app, pilot):
        await pilot.press("P")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        assert populated == [3]
        await reopen(pilot)  # just read: shown, not read again
        assert populated == [3, 3] and app.jobs.get("history") is None
        # A while later, with a session more: shown at once as it was, then as it is.
        read_long_ago()
        write_jsonl(projects / "demo" / "new.jsonl", common([human(0), text(1)], "new"))
        await reopen(pilot)
        assert populated[:3] == [3, 3, 3] and not app.screen.query_one("#loading-text").display
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        assert populated == [3, 3, 3, 4]
        # Read again with nothing new: the screen stays as it is.
        read_long_ago()
        await reopen(pilot)
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        assert populated == [3, 3, 3, 4, 4]
        assert datetime.now(timezone.utc) - app.analysis.loaded_at < timedelta(minutes=1)

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_reading_history_shows_how_far_it_got_and_why_it_is_slower_after_an_update(projects, monkeypatch):
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    monkeypatch.setattr(app, "_build_analysis", lambda: None)  # keep the history read pending

    async def steps(app, pilot):
        await pilot.press("P")
        await pilot.pause(0.1)
        app._history_progress(312, 1072, read_again=300)
        await pilot.pause(0.3)
        shown = str(app.screen.query_one("#loading-text").render())
        assert "312 of 1072 transcripts" in shown and "reads them all again, this once" in shown
        await pilot.press("escape")
        # Back on the wall, the line at the top says it's still at it.
        app.jobs.get("history").started -= 1
        await pilot.pause(0.3)
        line = app.query_one("#activity")
        assert line.display and "reading your history" in str(line.render()) and "312 of 1072" in str(line.render())
        app._analysis_ready(analysis_mod.build(projects))
        await pilot.pause(0.3)
        assert not line.display

    run_app(app, steps)


@pytest.mark.usefixtures("findings_and_advice")
def test_closing_a_screen_before_history_loads_does_not_crash(projects, monkeypatch):
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    monkeypatch.setattr(app, "_build_analysis", lambda: None)  # keep the history read pending

    async def steps(app, pilot):
        await pilot.press("P")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ProfileScreen)
        await pilot.press("escape")
        await pilot.pause(0.1)
        app._analysis_ready(analysis_mod.build(projects))
        await pilot.pause(0.1)
        assert app.is_running and not isinstance(app.screen, ProfileScreen)

    run_app(app, steps)


def test_events_are_readable(projects):
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        human(0, "please fix\nthe build"),
        tool_use(1, "Read", "r1", file_path="D:\\work\\demo\\src\\main.cpp"),
        tool_use(2, "Bash", "b1", command='cd "D:\\work\\demo" && cmake --build build'),
        {"type": "user", "timestamp": at(3), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "is_error": True, "content": "error: missing ;"}]}},
        {"type": "user", "timestamp": at(4), "origin": {"kind": "task-notification"},
         "message": {"role": "user", "content": "<task-notification><summary>Agent \"x\" finished</summary>"}},
        text(5, "Fixed it.\nDetails follow."),
    ], "s"))
    session, events = load_tail(path, tail_bytes=10_000)
    feed = [(e.kind, e.text) for e in events["main"]]
    assert feed == [
        ("you", "please fix"),
        ("tool", "Read: src/main.cpp"),
        ("tool", "Bash: cmake --build build"),
        ("error", "error: missing ;"),
        ("notice", 'Agent "x" finished'),
        ("claude", "Fixed it."),
    ]
    assert events["main"][-1].detail == "Fixed it.\nDetails follow."


def test_what_you_and_claude_said_reads_in_full_however_long(projects):
    # As it does while the session runs: a pane brought back from its transcript doesn't stop mid-sentence.
    # Tool output, which can be huge, is still cut.
    long_reply = "Decisions for you.\n\n" + "word " * 1000 + "the last words."
    long_message = "here's the log:\n" + "line\n" * 1000 + "what broke?"
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        human(0, long_message),
        {"type": "user", "timestamp": at(1), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "is_error": True, "content": "error\n" * 2000}]}},
        text(2, long_reply),
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    said, error, reply = events["main"]
    assert len(long_reply) > DETAIL_CHARS and reply.detail == long_reply
    assert len(long_message) > DETAIL_CHARS and said.detail == long_message
    assert len(error.detail) == DETAIL_CHARS
    assert "the last words." in plain(conversation(events["main"], Palette(), clip=False))


def test_images_pasted_with_a_message_show_as_marks(projects):
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0K"}}
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        {"type": "user", "timestamp": at(0), "origin": {"kind": "human"}, "imagePasteIds": [1, 2],
         "message": {"role": "user", "content": [image, image, {"type": "text", "text": "why is this cut off?"}]}},
        {"type": "user", "timestamp": at(1), "origin": {"kind": "human"},
         "message": {"role": "user", "content": [image]}},
    ], "s"))
    _, events = load_tail(path, tail_bytes=10_000)
    assert [e.text for e in events["main"]] == ["[Image #1] [Image #2] why is this cut off?", "[Image #1]"]


def test_conversation_reads_like_a_chat():
    events = [
        Event(T0, "you", "fix it", "fix it"),
        Event(T0, "tool", "Read: src/a.py"), Event(T0, "tool", "Edit: src/a.py"), Event(T0, "tool", "Edit: src/a.py"),
        Event(T0, "tool", "Bash: make"), Event(T0, "tool", "Bash: make test"), Event(T0, "error", "boom"),
        Event(T0, "claude", "Done", "## Done\n\n**Fixed** the `bug`."),
    ]
    summary = tools_summary(events[1:7], Palette()).plain
    assert summary == "▸ Read a.py · Edit a.py ×2 · Bash ×2   ✗ 1 error"
    console = Console(record=True, width=80, file=io.StringIO())
    console.print(conversation(events, Palette()))
    out = console.export_text()
    assert "You" in out and "Claude" in out and "Fixed the bug." in out
    assert "**" not in out and "##" not in out  # markdown rendered, not shown raw
    assert "make test" not in out  # folded into the summary in pane view
    console = Console(record=True, width=80, file=io.StringIO())
    console.print(conversation(events, Palette(), full=True))
    assert "make test" in console.export_text()  # zoom lists every call


def render_text(renderable, width):
    console = Console(record=True, width=width, file=io.StringIO(), force_terminal=True, color_system="truecolor")
    console.print(renderable)
    return console.export_text(styles=True)


def test_conversation_blocks_render_once_and_like_new():
    feed_mod._blocks.clear()
    reply = "## Done\n\n" + "Fixed the **bug** in the parser, then " * 6 + "\n\n```python\nx = 1\n```"
    events = [Event(T0, "you", "fix it", "fix it"), Event(T0, "claude", "Done", reply)]
    first = conversation(events, Palette())
    later = conversation([*events, Event(T0, "tool", "Bash: make")], Palette())
    # The blocks that didn't change are the same objects, so their rendering is reused.
    assert later.renderables[0] is first.renderables[0] and later.renderables[2] is first.renderables[2]
    narrow, wide = render_text(later, 40), render_text(later, 100)
    assert render_text(later, 40) == narrow  # each width keeps its own rendering
    assert len(wide.splitlines()) < len(narrow.splitlines())
    feed_mod._blocks.clear()
    fresh = conversation([*events, Event(T0, "tool", "Bash: make")], Palette())
    assert render_text(fresh, 40) == narrow and render_text(fresh, 100) == wide


def test_clipping_keeps_code_fences_closed():
    clipped = _clip_lines("```python\n" + "\n".join(f"x = {i}" for i in range(30)) + "\n```", 5)
    assert clipped.count("```") == 2 and "Enter to read the rest" in clipped


def test_activity_log_collapses_repeats():
    events = [Event(T0, "tool", "Edit: a.py"), Event(T0, "tool", "Edit: a.py"), Event(T0, "claude", "ok"),
              Event(T0, "tool", "Edit: a.py")]
    assert [n for _, n in collapse_repeats(events)] == [2, 1, 1]
    assert "×2" in activity_log(events, Palette()).plain


def answered(minutes, tool_id, content, outcome=None, is_error=False):
    """The record Claude Code writes once you've answered its questions (or declined to)."""
    record = tool_result(minutes, tool_id, permission_source="user")
    record["message"]["content"][0].update(content=content, **({"is_error": True} if is_error else {}))
    if outcome is not None:
        record["toolUseResult"] = outcome
    return record


QUESTIONS = [
    {"question": "Which way was it?", "header": "Lag", "multiSelect": False,
     "options": [{"label": "Sound ahead of picture", "description": "You hear it first"},
                 {"label": "Picture ahead of sound", "description": "You see it first"}]},
    {"question": "Where does the sound go?", "header": "Output", "multiSelect": False,
     "options": [{"label": "Speakers"}, {"label": "Bluetooth"}]},
]


def test_what_claude_asked_and_what_you_answered_read_as_the_conversation(projects):
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        human(0, "the sound is out of step"),
        tool_use(1, "AskUserQuestion", "q1", questions=QUESTIONS),
        answered(3, "q1", 'Your questions have been answered: "Which way was it?"="Sound ahead of picture", '
                          '"Where does the sound go?"="my USB headset". You can now continue.',
                 {"questions": QUESTIONS, "answers": {"Which way was it?": "Sound ahead of picture",
                                                      "Where does the sound go?": "my USB headset"},
                  "annotations": {"Where does the sound go?": {"notes": "the one with the long cable"}}}),
        text(4, "Then it's the headset's latency."),
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    asked, answer = events["main"][1:3]
    assert (asked.kind, asked.text) == ("question", "Which way was it? (+1 more)")
    assert (answer.kind, answer.text) == ("answer", "Sound ahead of picture · my USB headset")
    assert answer.detail == ("Lag: Sound ahead of picture\nOutput: my USB headset\n"
                             "Note: the one with the long cable")  # each under its question's header
    out = plain(conversation(events["main"], Palette()))
    assert "AskUserQuestion" not in out and "Claude asked" in out and "You answered" in out
    for shown in ("Which way was it?", "Picture ahead of sound", "Bluetooth", "Output: my USB headset"):
        assert shown in out
    assert "You see it first" not in out  # the options, not their descriptions
    assert "asked: Which way was it? (+1 more)" in activity_log(events["main"], Palette()).plain
    assert "answered: Sound ahead of picture · my USB headset" in activity_log(events["main"], Palette()).plain


def test_answers_come_from_the_results_text_when_it_is_all_there_is(projects):
    # Asked before the part of the transcript that's read, or by a Claude Code that wrote no answers beside it.
    one = [QUESTIONS[0]]
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        tool_use(1, "AskUserQuestion", "q1", questions=one),
        answered(2, "q1", 'The user answered: "Which way was it?"="Sound ahead of picture". Read the answers.'),
        answered(3, "q0", "Your questions have been answered.",  # its call is before the tail
                 {"questions": one, "answers": {"Which way was it?": "Picture ahead of sound"}}),
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    assert [(e.kind, e.detail) for e in events["main"][1:]] == [("answer", "Sound ahead of picture"),
                                                                ("answer", "Picture ahead of sound")]


def test_a_question_you_declined_says_so_not_that_a_tool_failed(projects):
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        tool_use(1, "AskUserQuestion", "q1", questions=[QUESTIONS[0]]),
        answered(2, "q1", "The user doesn't want to proceed with this tool use. The tool use was rejected. To tell "
                          "you how to proceed, the user said:\nThe user wants to clarify these questions.\n    "
                          "Start by asking them what they would like to clarify.", is_error=True),
        tool_use(3, "AskUserQuestion", "q2", questions=[QUESTIONS[1]]),
        answered(4, "q2", "The user doesn't want to proceed with this tool use.", is_error=True),
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    assert [(e.kind, e.tag, e.text) for e in events["main"]] == [
        ("question", "", "Which way was it?"), ("answer", "declined", "The user wants to clarify these questions."),
        ("question", "", "Where does the sound go?"), ("answer", "declined", "")]
    out = plain(conversation(events["main"], Palette()))
    assert out.count("You didn't answer") == 2 and "✗" not in out
    assert "didn't answer: The user wants to clarify" in activity_log(events["main"], Palette()).plain


LONG_PLAN = "# Fix the parser\n\n" + "\n".join(f"{n}. Step {n}: " + "change things " * 8 for n in range(1, 61))


def test_claudes_plan_reads_in_full_in_the_conversation(projects):
    # It's what you approve, so all of it: longer than a reply is kept, and not as a tool call.
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        human(0, "the parser drops comments"),
        tool_use(1, "ExitPlanMode", "p1", plan=LONG_PLAN, planFilePath="C:/Users/me/.claude/plans/p.md"),
        tool_use(2, "ExitPlanMode", "p2"),  # a Claude Code that didn't say what the plan was
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    plan, bare = events["main"][1:]
    assert len(LONG_PLAN) > DETAIL_CHARS and (plan.kind, plan.text, plan.detail) == ("plan", "Fix the parser",
                                                                                      LONG_PLAN.strip())
    assert (bare.kind, bare.text) == ("tool", "ExitPlanMode")
    out = plain(conversation(events["main"], Palette(), clip=False))
    assert "Claude's plan" in out and "Step 60" in out and "ExitPlanMode: " not in out
    clipped = plain(conversation(events["main"], Palette()))
    assert "Step 3:" in clipped and "Step 60" not in clipped and "Enter to read the rest" in clipped  # a pane
    assert "plan: Fix the parser" in activity_log(events["main"], Palette()).plain


def test_what_you_made_of_a_plan_reads_as_your_answer(projects):
    # In Claude Code: sent back with what to change, sent back with nothing said, or approved.
    rejected = ("The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file "
                "edit, the new_string was NOT written to the file). ")
    path = write_jsonl(projects / "demo" / "s.jsonl", common([
        tool_use(1, "ExitPlanMode", "p1", plan="# Plan A"),
        answered(2, "p1", rejected + "To tell you how to proceed, the user said:\nalso cover the CLI", is_error=True),
        tool_use(3, "ExitPlanMode", "p2", plan="# Plan B"),
        answered(4, "p2", rejected + "STOP what you are doing and wait for the user to tell you how to proceed.",
                 is_error=True),
        tool_use(5, "ExitPlanMode", "p3", plan="# Plan C"),
        answered(6, "p3", "User has approved your plan. You can now start coding."),
    ], "s"))
    _, events = load_tail(path, tail_bytes=100_000)
    assert [(e.kind, e.tag, e.detail) for e in events["main"]] == [
        ("plan", "", "# Plan A"), ("answer", "sent back", "also cover the CLI"),
        ("plan", "", "# Plan B"), ("answer", "sent back", ""),
        ("plan", "", "# Plan C"), ("answer", "approved", "")]
    out = plain(conversation(events["main"], Palette()))
    assert out.count("You said to keep planning") == 2 and "You approved the plan" in out
    assert "also cover the CLI" in out and "✗" not in out and "doesn't want to proceed" not in out
    log = activity_log(events["main"], Palette()).plain
    assert "keep planning: also cover the CLI" in log and "approved the plan" in log


def test_subagent_feeds_are_extracted():
    from datetime import datetime

    records = [dict(r, _ts=datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")), _timed=True)
               for r in [tool_use(1, "WebFetch", "w", url="https://example.com"), tool_result(2, "w"),
                         tool_use(3, "SubagentHandback", "h", message="**Found it.**\n" + "line\n" * 20),
                         tool_result(4, "h")]]
    events = extract_events(records, is_main=False)
    assert [(e.kind, e.text) for e in events] == [("tool", "WebFetch: https://example.com"),
                                                  ("claude", "**Found it.**")]  # the report is a reply
    console = Console(record=True, width=60, file=io.StringIO())
    console.print(conversation(events, Palette(), clip=False))
    out = console.export_text()
    assert "Found it." in out and "**" not in out and out.count("line") == 20 and "Enter" not in out


def test_config_spaces_and_repo_roots(tmp_path):
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    (repo / "sub").mkdir()
    worktree = repo / ".claude" / "worktrees" / "feature-x"
    cfg = config_mod.Config(spaces=[config_mod.Space("TV", titles=["tv"]), config_mod.Space("Docs", paths=[str(tmp_path / "docs")])])
    assert config_mod.repo_name(str(repo / "sub")) == "proj"
    assert config_mod.repo_name(str(worktree)) == "proj"
    assert cfg.space_for("a", str(repo), "Samsung TV firmware") == "TV"
    assert cfg.space_for("b", str(tmp_path / "docs" / "x"), "notes") == "Docs"
    assert cfg.space_for("c", str(repo), "build fix") == "proj"
    cfg.assign("c", "Docs")
    assert cfg.space_for("c", str(repo), "build fix") == "Docs"
    cfg.assign("a", "Docs")  # moved by hand: that beats TV's words, though TV comes first
    assert cfg.space_for("a", str(repo), "Samsung TV firmware") == "Docs"
    cfg.assign("a", "TV")
    assert [s.sessions for s in cfg.spaces] == [["a"], ["c"]]
    cfg.path = tmp_path / "config.yaml"
    config_mod.save(cfg)
    again = config_mod.load(cfg.path)
    assert [s.name for s in again.spaces] == ["TV", "Docs"] and again.spaces[1].sessions == ["c"]
    # Sessions run here were once saved under their pane's key, which is new every launch.
    cfg.assign("d-c5f6c3ff88", "Docs")
    config_mod.save(cfg)
    assert config_mod.load(cfg.path).spaces[1].sessions == ["c"]
