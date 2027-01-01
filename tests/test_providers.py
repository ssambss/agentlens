"""Whose sessions agentlens shows (agentlens.providers): Claude Code alone, Codex alone, or both, in the app."""

import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from codex_records import CWD, FakeServer, conversation
from conftest import common, edit_result, human, plain, text, tool_result, tool_use, write_jsonl
from test_tui import entry, make_projects, run_app, until
from textual.widgets import DataTable, Select, Static

from agentlens import cli, driver, live, providers, settings_file
from agentlens import config as config_mod
from agentlens.adapters import codex as codex_mod
from agentlens.adapters.codex import Codex, CodexError
from agentlens.tui import AgentlensApp, HistoryScreen, SessionPane, ZoomScreen
from agentlens.tui_driven import Composer

BOTH = [providers.CLAUDE, providers.CODEX]
ENTRIES = [entry("busy", "busy", 0), entry("waiting", "idle", 1)]


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch):
    """No test looks for the Codex on this computer, or starts it."""
    def looked():
        raise AssertionError("looked for Codex")

    monkeypatch.setattr(codex_mod, "find_codex", looked)


def now() -> datetime:
    return datetime.now(timezone.utc)


def make_app(projects, server=None, picked=BOTH, entries=ENTRIES, **settings):
    app = AgentlensApp(provider=entries if callable(entries) else lambda: entries, root=projects, interval=60,
                       config=config_mod.Config(providers=list(picked), usage_minutes=0, **settings))
    if server is not None:
        app.reader_factories["codex"] = lambda program: Codex(program or "codex", connect=server)
    return app


def noted(app) -> list[tuple[str, str]]:
    notes: list[tuple[str, str]] = []
    app.notify = lambda message, **kw: notes.append((str(kw.get("title") or ""), str(message)))
    return notes


def history_read(app) -> bool:
    return not str(app.screen.query_one("#history-status").content).startswith("Reading")


def pane(app, session_id) -> SessionPane:
    return next(p for p in app.query(SessionPane) if p.session_id == session_id)


# The providers and what agentlens can do with each ----------------------------------------------


def test_every_provider_says_what_it_can_and_why_for_the_rest():
    for provider in providers.PROVIDERS.values():
        assert provider.can <= set(providers.CAPABILITIES)
        assert set(provider.why_not) == set(providers.CAPABILITIES) - provider.can
        assert all(provider.missing(c) == "" for c in provider.can)
        assert all(provider.missing(c).endswith(".") for c in provider.why_not)
    assert not providers.get(providers.CLAUDE).read_only and providers.get(providers.CODEX).read_only
    other = providers.get("somebody")  # a newer agentlens's: shown, and nothing else
    assert other.name == "Somebody" and other.read_only and other.missing(providers.MESSAGE)


def test_the_guide_has_the_same_table():
    guide = (Path(__file__).parent.parent / "docs" / "guide.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| ([^|]+) \| (Yes|No) \| (Yes|No) \| (Yes|No) \|\s*$", guide, re.M)
    columns = [providers.get(providers.CLAUDE), providers.get(providers.CODEX),
               providers.get(providers.CODEX, runs=True)]  # Codex's, with agentlens running them too
    assert rows == [(label, *("Yes" if c in column.can else "No" for column in columns))
                    for c, label in providers.CAPABILITIES.items()]


def test_the_wall_and_the_driver_call_a_permission_prompt_the_same():
    assert live.PERMISSION == driver.PERMISSION


def test_the_same_work_reads_the_same_from_either(projects):
    """One short session in each program's own records: the wall gets the same of both."""
    start = now() - timedelta(minutes=10)
    server = FakeServer()
    conversation(server, "same", start + timedelta(minutes=5))
    (found,) = Codex("codex", connect=server).recent(start)
    codex = live.from_reading(found, now=now(), watching=start)

    write_jsonl(projects / "demo" / "same.jsonl", common([
        human(0, "fix the build"), tool_use(1, "Bash", "t1", command="cmake --build build"), tool_result(1.5, "t1"),
        tool_use(2, "Edit", "t2", file_path=f"{CWD}\\src\\main.cpp", old_string="a", new_string="b"),
        edit_result(2.5, "t2", f"{CWD}\\src\\main.cpp", new_start=3), text(5, "**Done.** The build passes.")],
        "same", cwd=CWD))
    claude = live.derive(entry("same", "idle", 0, CWD), *live.TranscriptTails(projects).get("same"), now=now())

    assert [e.kind for e in codex.feed] == [e.kind for e in claude.feed] == ["you", "tool", "tool", "claude"]
    assert codex.state == claude.state == live.WAITING
    assert (codex.project, codex.cwd) == (claude.project, claude.cwd)
    assert [(c.path, c.line) for c in codex.changes] == [(c.path, c.line) for c in claude.changes]
    assert (codex.provider, claude.provider) == (providers.CODEX, providers.CLAUDE)
    assert codex.session_id != claude.session_id  # though each program calls it "same"


# The setting -------------------------------------------------------------------------------------


@pytest.mark.parametrize("saved, shown", [
    (None, ["claude"]), ([], ["claude"]), (["codex"], ["codex"]), ("codex", ["codex"]),
    (["Codex", "claude"], ["claude", "codex"]), (["somebody"], ["claude"]), ({"codex": True}, ["claude"]), (7, ["claude"]),
])
def test_claude_code_alone_unless_the_file_lists_others(saved, shown):
    assert config_mod.parse({} if saved is None else {"providers": saved}).providers == shown


def test_it_is_this_pcs_alone_an_export_leaves_it_out_and_an_import_cant_turn_it_on(tmp_path):
    mine = config_mod.Config(path=tmp_path / "config.yaml", providers=list(BOTH), codex_path="C:\\tools\\codex.exe")
    config_mod.save(mine)
    back = config_mod.load(mine.path)
    assert (back.providers, back.codex_path) == (BOTH, "C:\\tools\\codex.exe")
    exported = settings_file.export(mine, tmp_path / "export.yaml")
    assert "codex" not in exported.read_text(encoding="utf-8").lower()
    # Nor from a file somebody put it in by hand.
    data = yaml.safe_load(exported.read_text(encoding="utf-8"))
    data["settings"].update(providers=BOTH, codex_path="C:\\tools\\codex.exe", columns=3)
    exported.write_text(yaml.safe_dump(data), encoding="utf-8")
    app = AgentlensApp(provider=lambda: [], root=tmp_path, config=config_mod.Config(path=tmp_path / "theirs.yaml"))
    assert settings_file.read(exported).changes(app.config) == {"columns": 3}


def test_other_experiments_being_on_dont_turn_it_on():
    on = config_mod.parse({"coordinator": True, "autopilot": "autonomous", "decision_cards": True,
                           "goals_not_sessions": True, "findings_and_advice": True})
    assert on.providers == [providers.CLAUDE]


# Off ---------------------------------------------------------------------------------------------


def test_off_codex_isnt_loaded_let_alone_looked_for():
    code = "import sys, agentlens.cli, agentlens.tui; sys.exit('agentlens.adapters.codex' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 0


def test_a_settings_file_and_history_from_before_open_the_wall_they_always_did(projects, isolated_home):
    make_projects(projects)
    path = isolated_home / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    before = {"theme": "nord", "columns": 2, "coordinator": True, "autopilot": "balanced", "usage_minutes": 0,
              "keys": {"jump": "J"}, "hidden_sessions": ["gone"], "history_days": 0,
              "spaces": [{"name": "builds", "folders": ["D:\\work\\demo"]}]}
    path.write_text(yaml.safe_dump(before), encoding="utf-8")
    app = AgentlensApp(provider=lambda: ENTRIES, root=projects, interval=60)

    async def steps(app, pilot):
        assert not app.sources  # nothing of it was made, so nothing was started
        assert [p.session_id for p in app.query(SessionPane)] == ["busy", "waiting"]
        assert all("Claude Code" not in str(p.border_title) and "read only" not in str(p.border_title)
                   for p in app.query(SessionPane))
        assert (app.theme, app.config.columns, app.config.autopilot) == ("nord", 2, "balanced")
        assert "Codex" not in str(app.query_one("#summary", Static).content)
        app.action_zoom()
        await until(pilot, lambda: "demo" in plain(app.screen.query_one("#zoom-where", Static).content))
        assert not app.screen.query("#zoom-read-only") and "Claude Code" not in plain(
            app.screen.query_one("#zoom-where", Static).content)
        await pilot.press("escape")
        app.action_history()
        await until(pilot, lambda: history_read(app))
        assert app.screen.query_one("#history", DataTable).row_count == 3
        app._save_config()

    run_app(app, steps)
    after = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name, value in before.items():
        if name != "spaces":
            assert after[name] == value, name


# Both --------------------------------------------------------------------------------------------


def test_both_on_one_wall_each_saying_whose_it_is(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "waiting", now() - timedelta(hours=2))  # the same id as one of Claude Code's
    app = make_app(projects, server)

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 3)
        assert set(app.sessions) == {"busy", "waiting", "codex-waiting"}
        assert "· Claude Code" in str(pane(app, "waiting").border_title)
        assert "· Codex · read only" in str(pane(app, "codex-waiting").border_title)
        assert app.sessions["codex-waiting"].state == live.IDLE  # it ended before you opened agentlens
        assert "2 open  ·  1 from Codex" in str(app.query_one("#summary", Static).content)

    run_app(app, steps)
    assert server.closed == 1  # and it doesn't stay behind


def test_codexs_chats_outside_a_project_share_a_space_and_yours_come_first(projects):
    """The Codex app gives each chat that isn't in a project a folder of its own, named after the first letters
    typed: they go in one space, not one each. A session in a folder of yours keeps its name, and your spaces
    take theirs first."""
    days = "C:\\Users\\someone\\Documents\\Codex"
    server = FakeServer()
    conversation(server, "chat", now() - timedelta(hours=3), cwd=f"{days}\\2026-10-20\\fix-the-bu")
    conversation(server, "kept", now() - timedelta(hours=2), cwd=f"{days}\\2026-10-21\\notes-fo")
    conversation(server, "mine", now() - timedelta(hours=1))  # in D:\work\demo, a folder of yours
    app = make_app(projects, server, entries=[],
                   spaces=[config_mod.Space("Scratch", paths=[f"{days}\\2026-10-21"])])

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 3)
        assert app.space_of == {"codex-chat": "Codex chats", "codex-mine": "demo", "codex-kept": "Scratch"}
        assert str(pane(app, "codex-chat").border_title).startswith("Codex chats · Codex · read only")
        assert str(pane(app, "codex-mine").border_title).startswith("demo · Codex")
        app.action_history()
        await until(pilot, lambda: history_read(app))
        table = app.screen.query_one("#history", DataTable)
        assert sorted(str(table.get_row(key)[1]) for key in ("codex-chat", "codex-kept", "codex-mine")) == [
            "Codex chats", "Codex chats", "demo"]

    run_app(app, steps)


def test_a_read_only_session_says_what_it_cant_and_why(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=2))
    app = make_app(projects, server)

    async def steps(app, pilot):
        notes = noted(app)
        await until(pilot, lambda: len(app.query(SessionPane)) == 3)
        pane(app, "codex-t-1").focus()
        await pilot.pause(0.1)
        assert app.check_action("compose", ()) is None  # there, dimmed
        for action in ("interrupt", "choose", "detach", "attach", "bring_here"):
            assert not app.check_action(action, (1,) if action == "choose" else ()), action
        app.action_attach()
        app.action_autopilot()
        assert [message for _, message in notes] == [providers.get(providers.CODEX).missing(c) for c in (
            providers.BACKGROUND, providers.MESSAGE)]
        app.action_copy_reply()
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen) and bool(app.screen.query("#zoom-read-only")))
        assert "Read only. agentlens only reads Codex's sessions. Type to it or stop it in Codex." in plain(
            app.screen.query_one("#zoom-read-only", Static).content)
        assert not app.screen.query(Composer)
        title = plain(app.screen.query_one("#zoom-where", Static).content)
        assert "Codex" in title and "t-1" in title and "codex-t-1" not in title  # the id Codex knows it by

    run_app(app, steps)


def test_a_turn_that_ends_while_you_watch_calls_you_until_youve_read_it(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now(), open_turn=True)
    app = make_app(projects, server, entries=[])

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 1)
        assert app.sessions["codex-t-1"].state == live.WORKING
        conversation(server, "t-2", now() - timedelta(hours=3))
        app.action_refresh()
        await until(pilot, lambda: len(app.query(SessionPane)) == 2)
        pane(app, "codex-t-2").focus()
        await pilot.pause(0.1)
        conversation(server, "t-1", now() + timedelta(seconds=2))
        app.action_refresh()
        await until(pilot, lambda: app.sessions["codex-t-1"].state == live.WAITING)
        assert "codex-t-1" in app._needing
        app._focus_key("codex-t-1")
        await pilot.pause(0.1)
        await pilot.press("enter")  # you read it
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen) and "codex-t-1" not in app._needing)
        assert app.screen.session_id == "codex-t-1"

    run_app(app, steps)


def test_closing_a_codex_pane_hides_it_and_says_where_it_stays(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=2))
    app = make_app(projects, server, entries=[])

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 1)
        notes = noted(app)
        app._hide_session(app.sessions["codex-t-1"])
        await until(pilot, lambda: not app.query(SessionPane))
        assert any("It's still in Codex." in message for _, message in notes)
        app.action_refresh()
        await pilot.pause(0.3)
        assert not app.query(SessionPane) and app.config.hidden_sessions == ["codex-t-1"]
        app.action_show_hidden()
        await until(pilot, lambda: len(app.query(SessionPane)) == 1)

    run_app(app, steps)


def test_codex_failing_leaves_claude_codes_sessions_and_tells_you_once(projects):
    make_projects(projects)
    server = FakeServer()
    server.error = CodexError("Codex stopped: thread panicked.")
    notes = []
    app = make_app(projects, server)
    app.notify = lambda message, **kw: notes.append(str(message))

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 2 and app.sources["codex"].error != "")
        for _ in range(3):
            app.sources["codex"].retry = 0.0
            app.action_refresh()
            await app.workers.wait_for_complete()
            await pilot.pause(0.1)
        assert notes.count("Codex stopped: thread panicked.") == 1
        assert "can't read Codex" in str(app.query_one("#summary", Static).content)
        assert {p.session_id for p in app.query(SessionPane)} == {"busy", "waiting"}
        server.error = None  # you've put it right
        conversation(server, "t-1", now() - timedelta(hours=1))
        app.sources["codex"].retry = 0.0
        app.action_refresh()
        await until(pilot, lambda: len(app.query(SessionPane)) == 3)
        assert "can't read Codex" not in str(app.query_one("#summary", Static).content)

    run_app(app, steps)


def test_claude_code_failing_leaves_codexs_sessions(projects):
    def broken():
        raise RuntimeError("claude isn't there")

    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=1))
    app = make_app(projects, server, entries=broken)

    async def steps(app, pilot):
        await until(pilot, lambda: [p.session_id for p in app.query(SessionPane)] == ["codex-t-1"])

    run_app(app, steps)


def test_what_a_link_shows_has_codexs_to_read(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=1))
    app = make_app(projects, server)

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.query(SessionPane)) == 3)
        own, run = app._link_wall()
        assert set(own) == {"busy", "waiting", "codex-t-1"} and run == {}  # LinkServer sends each viewer its own share

    run_app(app, steps)


# Codex alone -------------------------------------------------------------------------------------


def test_codex_alone_needs_nothing_of_claude_code(projects, monkeypatch):
    def asked():
        raise AssertionError("asked Claude Code")

    monkeypatch.setattr(live, "EarlyListing", asked)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=1))
    driven = [{"session_id": "last-time", "cwd": CWD, "title": "From last time"}]
    app = AgentlensApp(provider=asked, root=projects, interval=60, config=config_mod.Config(
        providers=[providers.CODEX], usage_minutes=5, driven_sessions=list(driven), history_days=0))
    app.reader_factories["codex"] = lambda program: Codex("codex", connect=server)
    monkeypatch.setattr(AgentlensApp, "_check_claude", lambda self: asked())  # its /usage; Codex's own is asked

    async def steps(app, pilot):
        notes = noted(app)
        await until(pilot, lambda: [p.session_id for p in app.query(SessionPane)] == ["codex-t-1"])
        assert "· Codex · read only" in str(pane(app, "codex-t-1").border_title)
        assert not app.usage_on()
        app.action_new_session()
        await pilot.pause(0.1)
        assert notes and notes[0][0] == "Only Codex's sessions show" and len(app.screen_stack) == 1
        app.action_history()
        await until(pilot, lambda: history_read(app))
        assert app.screen.query_one("#history", DataTable).row_count == 1
        assert not app.driven and app.config.driven_sessions == driven  # they wait for Claude Code to be back on
        app._save_config()

    run_app(app, steps)
    assert config_mod.load().driven_sessions[0]["session_id"] == "last-time"


def test_the_early_listing_is_claude_codes_so_not_for_codex_alone(isolated_home, monkeypatch):
    started = []
    monkeypatch.setattr(live, "EarlyListing", lambda: started.append(1) or "listing")
    assert cli._early_listing() == "listing" and started == [1]  # no settings file yet
    config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", providers=[providers.CODEX]))
    assert cli._early_listing() is live.open_sessions and started == [1]
    (isolated_home / "config.yaml").write_text("providers: [codex", encoding="utf-8")  # the app says what's wrong
    cli._early_listing()


def test_with_nothing_to_show_the_wall_says_whose_it_looked_for(projects):
    server = FakeServer()
    app = make_app(projects, server, picked=[providers.CODEX])

    async def steps(app, pilot):
        await until(pilot, lambda: app.sources["codex"].current)
        await until(pilot, lambda: "No session was active in Codex in the past day" in plain(
            app.query_one("#empty", Static).content))

    run_app(app, steps)


def test_a_codex_that_cant_be_read_says_why_on_an_empty_wall(projects):
    server = FakeServer()
    server.error = CodexError("Codex stopped: thread panicked.")
    app = make_app(projects, server, picked=[providers.CODEX])

    async def steps(app, pilot):
        await until(pilot, lambda: "Codex's couldn't be read: Codex stopped: thread panicked." in plain(
            app.query_one("#empty", Static).content))

    run_app(app, steps)


# Turning it on and off, and History --------------------------------------------------------------


def test_the_settings_turn_codex_on_and_off(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=1))
    app = make_app(projects, server, picked=[providers.CLAUDE])

    async def steps(app, pilot):
        assert "codex" not in app.sources
        app.action_settings()
        await until(pilot, lambda: bool(app.screen.query("#set-providers")))
        select = app.screen.query_one("#set-providers", Select)
        assert select.value == (providers.CLAUDE,) and not app.screen.query_one("#set-codex-own").display
        select.value = (providers.CLAUDE, providers.CODEX)
        await until(pilot, lambda: app.config.providers == BOTH and app.screen.query_one("#set-codex-own").display)
        wall = app.screen_stack[0]
        await until(pilot, lambda: len(wall.query(SessionPane)) == 3)
        assert config_mod.load(app.config.path).providers == BOTH
        path = app.screen.query_one("#set-codex-path")
        path.focus()
        commands = len(server.commands)
        path.value = "C:\\tools\\codex.exe"
        await pilot.pause(0.1)
        assert app.config.codex_path is None  # not at every letter
        await pilot.press("enter")
        await until(pilot, lambda: len(server.commands) > commands)
        assert server.commands[-1] == ["C:\\tools\\codex.exe", "app-server"] and server.closed == 1
        select.value = (providers.CLAUDE,)
        await until(pilot, lambda: server.closed == 2 and len(wall.query(SessionPane)) == 2)
        assert "codex" not in app.sources
        select.value = (providers.CODEX,)
        await until(pilot, lambda: [p.session_id for p in wall.query(SessionPane)] == ["codex-t-1"])

    run_app(app, steps, size=(160, 60))


def test_history_has_both_and_opens_codexs_in_codex_but_not_here(projects, monkeypatch):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(days=5), name="Fix [the] build")
    app = make_app(projects, server, history_days=0)

    async def steps(app, pilot):
        notes = noted(app)
        app.action_history()
        await until(pilot, lambda: history_read(app))
        assert str(app.screen.query_one("#history-status").content) == "4 sessions in all your history."
        assert isinstance(app.screen, HistoryScreen)
        table = app.screen.query_one("#history", DataTable)
        titles = {key.value: str(table.get_row(key)[2]) for key in table.rows}
        assert titles["codex-t-1"] == "Fix [the] build · Codex" and not titles["waiting"].endswith("Claude Code")
        table.move_cursor(row=table.get_row_index("codex-t-1"))
        app.screen.action_continue_here()
        opened = []
        monkeypatch.setattr(app, "_in_terminal", lambda *given: opened.append(given))
        monkeypatch.setattr(type(providers.get(providers.CODEX)), "in_terminal", lambda self, program, key: ["codex", key])
        app.screen.action_continue_in_claude()
        assert opened == [(["codex", "t-1"], CWD)]
        assert [message for _, message in notes] == [providers.get(providers.CODEX).missing(providers.START)]
        app.screen.action_open()
        await until(pilot, lambda: type(app.screen).__name__ == "SessionDetailScreen")
        await until(pilot, lambda: "Codex · t-1 · vscode · v0.178.0" in plain(app.screen.query_one("#body").content))
        assert "Fix [the] build" in plain(app.screen.query_one("#body").content)

    run_app(app, steps)
