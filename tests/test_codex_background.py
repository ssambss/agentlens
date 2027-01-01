"""Codex sessions beyond agentlens: left working in the background, opened in full Codex in this terminal, and on your other
machines. Against stand-ins (codex_left.py for a Codex left running), and the background on the real Codex too."""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from codex_records import FakeServer, conversation
from real_codex import CODEX, RealCodex, needs_codex, run
from test_codex_panes import StandIn, driving_app, replied, settle
from test_link import Collected, FakeMachine, read_message, viewer, wait_for
from test_link import session as plain_session
from test_providers import noted, now, pane
from test_tui import make_projects, run_app, until
from textual.widgets import Select

from agentlens import config as config_mod, link, providers
from agentlens.adapters import codex as codex_mod, codex_background as left, codex_programs
from agentlens.adapters.codex import Codex, CodexError
from agentlens.commands import Catalog, Choice, Command
from agentlens.driver import PERMISSION, WAITING, DrivenSession
from agentlens.engines.codex import CodexEngine
from agentlens.live import IDLE, WORKING
from agentlens.providers.codex import READ_ONLY
from agentlens.tui import CARRY_ON
from agentlens.tui_driven import ChoiceScreen, Composer, DetachScreen, NewSessionScreen

CODEX_LEFT = str(Path(__file__).parent / "codex_left.py")


@pytest.fixture
def leaves(monkeypatch, tmp_path):
    """Codexes left running are stand-ins: what each was told, and none outlives the test."""
    started, log = [], tmp_path / "left.jsonl"

    def apart(command, cwd):
        started.append(subprocess.Popen([sys.executable, CODEX_LEFT, str(log), *command[1:]], stdin=subprocess.DEVNULL))
        return started[-1]

    def told(method=""):
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return [r.get("params") or {} for r in rows if r["method"] == method] if method else [r["method"] for r in rows]

    monkeypatch.setattr(left, "_apart", apart)
    told.started = started
    yield told
    for process in started:
        process.returncode = None
        process.kill()
        process.wait(10)


# A Codex left running ------------------------------------------------------------------------------------------


def test_one_left_running_goes_on_with_what_its_told_and_says_how_it_stands(leaves):
    left.start("codex", "t-1", str(Path.cwd()), {"sandbox": "read-only"}, "wait for me", "codex-read-only", "gpt-a")
    assert leaves("thread/resume") == [{"threadId": "t-1", "cwd": str(Path.cwd()), "excludeTurns": True,
                                        "sandbox": "read-only", "model": "gpt-a"}]
    assert leaves("turn/start")[0]["input"][0]["text"] == "wait for me"
    assert left.statuses() == {"t-1": {"type": "active", "activeFlags": ["waitingOnApproval"]}}
    command, env = left.attached("codex", "t-1")
    kept = left.find("t-1")
    assert command == ["codex", "resume", "t-1", "--remote", f"ws://127.0.0.1:{kept.port}", "--remote-auth-token-env",
                       left.TOKEN_VARIABLE] and env == {left.TOKEN_VARIABLE: kept.token}
    assert kept.token not in " ".join(command) and left.pids() == {leaves.started[0].pid}
    for size in (10, 200, 70_000):  # each way a message's length is written
        with left.Line(kept) as line:
            assert line.call("echo", {"said": "ä" * size}) == {"said": "ä" * size}
    left.stop("t-1")  # its turn is stopped first, so that it's saved as that
    assert leaves("turn/interrupt") == [{"threadId": "t-1", "turnId": "turn-1"}]
    leaves.started[0].returncode = None
    leaves.started[0].wait(10)
    assert left.find("t-1") is None and left.statuses() == {}
    with pytest.raises(CodexError, match="any more"):
        left.stop("t-1")


def test_only_the_one_agentlens_left_is_ever_stopped(leaves, monkeypatch):
    killed = []
    monkeypatch.setattr(left, "_kill", killed.append)
    left.start("codex", "t-1", str(Path.cwd()), {}, "go")
    kept = left.find("t-1")
    left._keep("t-1", left.Left("t-1", kept.port, "another's token", 4242))  # something else has the port now
    left.stop("t-1")
    assert killed == [] and left.find("t-1") is None


def test_one_that_didnt_take_it_is_left_running_nowhere(leaves, tmp_path):
    (tmp_path / "refuse").mkdir()
    with pytest.raises(CodexError, match="active writer"):
        left.start("codex", "t-1", str(tmp_path / "refuse"), {}, "go")
    leaves.started[0].wait(10)
    assert left.find("t-1") is None


def test_a_codex_that_cant_listen_says_so(monkeypatch):
    monkeypatch.setattr(left, "_apart", lambda command, cwd: subprocess.Popen([sys.executable, "-c", ""]))
    with pytest.raises(CodexError, match="can't run a session in the background"):
        left.start("codex", "t-1", str(Path.cwd()), {}, "go")


def test_one_long_done_with_is_stopped_and_one_that_has_gone_is_forgotten(leaves):
    left.start("codex", "t-1", str(Path.cwd()), {}, "go")
    kept = left.find("t-1")
    with left.Line(kept) as line:
        line.call("test/done", {"at": time.time() - left.LEFT_FOR.total_seconds() - 60})
    assert left.statuses() == {} and left.find("t-1") is None
    left._keep("t-2", left.Left("t-2", kept.port, "x", 1))
    wait_for(lambda: left.statuses() == {})
    assert left.find("t-2") is None
    left.path().write_text('[{"thread": "t-3"}, 4, {"odd": 1}]', encoding="utf-8")
    assert left.statuses() == {}


def test_it_isnt_taken_for_another_codex_at_a_session(monkeypatch):
    """Else a session cut off while one was running would wait for it to close."""
    left._keep("t-1", left.Left("t-1", 1, "x", 7))
    programs = [codex_programs.Program(os.getpid(), 1, "python.exe", now()),
                codex_programs.Program(7, 1, "codex.exe", now() - timedelta(hours=1)),
                codex_programs.Program(8, 1, "codex.exe", now() - timedelta(hours=2))]
    assert codex_programs.others_started(lambda: programs) == [programs[2].started]


# In the app ----------------------------------------------------------------------------------------------------


def started_here(projects, tmp_path, monkeypatch):
    """An app with a Codex session here, which its reader has saved too."""
    make_projects(projects)
    monkeypatch.setattr(codex_mod, "find_codex", lambda: "codex")
    server = FakeServer()
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    app, _ = driving_app(projects, tmp_path, stand_in, server)

    async def start(pilot):
        driven = app.open_driven(str(tmp_path), prompt="hello", provider=providers.CODEX, mode=READ_ONLY)
        await until(pilot, lambda: replied(driven, "You said: hello"), steps=300)
        conversation(server, "thr-new", now(), cwd=str(tmp_path))
        app._focus_key(driven.key)
        await pilot.pause(0.1)
        return driven

    return app, stand_in, server, start


def test_d_leaves_it_working_a_opens_it_and_o_brings_it_back(projects, tmp_path, monkeypatch, leaves):
    app, stand_in, server, start = started_here(projects, tmp_path, monkeypatch)
    key = "codex-thr-new"

    async def steps(app, pilot):
        notes = noted(app)
        await start(pilot)
        await pilot.press("d")
        await until(pilot, lambda: isinstance(app.screen, DetachScreen))
        assert app.screen.program == "Codex" and app.screen.trust is True  # nothing of Claude Code's trust
        await pilot.press(*"wait for me", "enter")
        await until(pilot, lambda: any("Detached" in title for title, _ in notes), steps=300)
        assert leaves("thread/resume")[0]["sandbox"] == "read-only" and not app.driven
        app.action_refresh()
        await until(pilot, lambda: key in app.sessions and app.sessions[key].kind == "background", steps=300)
        assert app.sessions[key].state == PERMISSION  # as the Codex it's in says: what's saved doesn't
        await until(pilot, lambda: "bg" in str(pane(app, key).border_title))
        assert app.typeable(key) is None and not pane(app, key).query(Composer)
        pane(app, key).focus()
        await pilot.pause(0.1)
        opened = []
        monkeypatch.setattr(app, "_in_terminal", lambda *given: opened.append(given))
        assert app.check_action("attach", ()) and app.check_action("bring_here", ())
        app.action_attach()
        app.action_handoff_focused()  # c, as for Claude Code's
        assert [o[0][1:4] for o in opened] == [["resume", "thr-new", "--remote"]] * 2
        app.action_bring_here()
        await until(pilot, lambda: isinstance(app.screen, ChoiceScreen))  # it's at something: you're asked
        await pilot.press("o")
        await until(pilot, lambda: bool(app.driven), steps=300)
        (driven,) = app.driven.values()
        await until(pilot, lambda: replied(driven, f"You said: {CARRY_ON}"), steps=400)
        assert left.find("thr-new") is None and leaves("turn/interrupt")
        assert driven.permission_mode == READ_ONLY and stand_in.asked("thread/resume")[0]["sandbox"] == "read-only"
        await app._end_driven(driven)

    run_app(app, steps)


def test_w_stops_one_in_the_background_and_takes_it_off_the_wall(projects, tmp_path, monkeypatch, leaves):
    app, _, server, start = started_here(projects, tmp_path, monkeypatch)
    key = "codex-thr-new"

    async def steps(app, pilot):
        driven = await start(pilot)
        assert await app._detach(driven, "keep going")
        await until(pilot, lambda: key in app.sessions and app.sessions[key].state == WORKING, steps=300)
        assert app.sessions[key].detail == "working in the background"
        pane(app, key).focus()
        await pilot.pause(0.1)
        app.action_end_session()
        await until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
        assert "opens it in Codex" in app.screen.body
        await pilot.press("w")
        await until(pilot, lambda: left.find("thr-new") is None and key not in app.sessions, steps=300)

    run_app(app, steps)


def test_one_that_cant_be_handed_over_stays_here(projects, tmp_path, monkeypatch):
    app, _, _, start = started_here(projects, tmp_path, monkeypatch)
    monkeypatch.setattr(left, "_apart", lambda command, cwd: (_ for _ in ()).throw(OSError(2, "not there")))

    async def steps(app, pilot):
        notes = noted(app)
        driven = await start(pilot)
        assert await app._detach(driven, "keep going") is False
        assert "Couldn't start Codex" in notes[-1][1]
        (back,) = app.driven.values()
        assert back is not driven and back.provider == providers.CODEX and back.resume == "codex-thr-new"
        # What agentlens holds, it can't hold from there: a task's pushes, and a goal's lead to reading.
        for held in ({"always_yours": lambda name, given: ""}, {"reads_only": True}):
            for name, value in held.items():
                setattr(back, name, value)
            back.session_id = back.resume
            app._focus_key(back.key)
            await pilot.pause(0.1)
            app.action_detach()
            assert notes[-1][0] == "It stays here" and len(app.screen_stack) == 1
            setattr(back, name, None if name == "always_yours" else False)
        await app._end_driven(back)

    run_app(app, steps)


def test_c_opens_it_in_full_codex_and_it_comes_back_here(projects, tmp_path, monkeypatch):
    app, _, server, start = started_here(projects, tmp_path, monkeypatch)
    ran = []
    monkeypatch.setattr("agentlens.providers.codex._knows", lambda program, flag: flag == "--no-daemon")
    conversation(server, "t-2", now() - timedelta(hours=1), cwd=str(tmp_path))

    async def steps(app, pilot):
        driven = await start(pilot)
        monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
        monkeypatch.setattr("agentlens.tui.subprocess.run", lambda command, **kw: ran.append((command, kw.get("cwd"))))
        app.action_handoff_focused()
        await until(pilot, lambda: bool(ran) and bool(app.driven))
        assert ran == [(["codex", "resume", "thr-new", "--no-daemon"], str(tmp_path))] and not driven.connected
        (back,) = app.driven.values()
        assert back.resume == "codex-thr-new" and back.permission_mode == READ_ONLY
        await until(pilot, lambda: "codex-t-2" in app.sessions)  # one agentlens only reads
        await pilot.pause(0.1)  # the one that came back has had the focus given to it
        pane(app, "codex-t-2").focus()
        await until(pilot, lambda: app._focused_session().session_id == "codex-t-2")
        app.action_handoff_focused()
        assert ran[-1][0] == ["codex", "resume", "t-2", "--no-daemon"]
        await app._end_driven(back)

    run_app(app, steps)


# Your other machines ---------------------------------------------------------------------------------------------


def codexs(key="codex-t-1", **more):
    return plain_session(key, provider=providers.CODEX, **more)


def test_codexs_sessions_go_only_to_one_that_says_it_shows_them(tmp_path):
    async def go():
        fake = FakeMachine()
        fake.server.path = tmp_path / "link.json"
        fake.server.host.offers = lambda: {"runs": ["claude", "codex"], "models": {"codex": ["gpt-a"]}}
        fake.sessions = {"s-1": plain_session("s-1"), "codex-t-1": codexs()}
        await fake.server.start()
        connection = await fake.connect(None)
        assert (await read_message(connection.reader, "hello"))["protocol"] >= link.SHOWS_OTHERS
        assert set((await read_message(connection.reader, "wall"))["set"]) == {"s-1"}  # an agentlens from before
        connection.writer.write(link.line({"type": "shows", "providers": ["codex", "nobody's", 4]}))
        wall = await read_message(connection.reader, "wall")
        assert set(wall["set"]) == {"codex-t-1"} and wall["set"]["codex-t-1"]["provider"] == "codex"
        assert (await read_message(connection.reader, "offers"))["runs"] == ["claude", "codex"]
        connection.writer.write(link.line({"type": "shows", "providers": []}))
        assert (await read_message(connection.reader, "wall"))["gone"] == ["codex-t-1"]
        assert fake.told == []
        connection.writer.close()
        await fake.server.close()
    asyncio.run(go())


def test_another_machines_codex_sessions_show_here_take_what_you_type_and_start_there(projects, isolated_home, tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.server.host.offers = lambda: {"runs": ["claude", "codex"], "models": {"codex": ["gpt-a"]}}
    there = DrivenSession(str(tmp_path), engine=CodexEngine(program="codex"), cli_path="claude")
    there.catalog = Catalog([Command("review", "Review it", "[what]", builtin=True)], [Choice("gpt-a")])
    fake.sessions = {"codex-t-1": codexs()}
    fake.driven = {"codex-t-1": link.encode_driven(there)}
    app = viewer(projects, isolated_home, fake, providers=["claude", "codex"])
    app.reader_factories["codex"] = lambda program: Codex("codex", connect=FakeServer())
    key = "r-mursu-codex-t-1"

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: key in app.sessions and bool(pane(app, key).query(Composer)))
            assert app.sessions[key].provider == providers.CODEX
            await until(pilot, lambda: "Codex" in str(pane(app, key).border_title))
            assert [c.name for c in app.command_catalog(key).commands if not c.local] == ["review"]
            app.composer_submit(key, "go on")
            await until(pilot, lambda: bool(fake.told))
            assert fake.told.pop() == {"type": "send", "key": "codex-t-1", "text": "go on", "images": []}
            await until(pilot, lambda: app.machines["mursu"].runs == ["claude", "codex"])
            app._set_space("machine:mursu")
            app.action_new_session()
            await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
            app.screen.query_one("#new-runs", Select).value = "codex"
            mode, model = app.screen.query_one("#new-mode", Select), app.screen.query_one("#new-model", Select)
            await until(pilot, lambda: mode.value == "codex-own" and [v for _, v in model._options] == ["default", "gpt-a"])
            assert "agentlens on mursu runs your own Codex there" in str(app.screen._about())
            mode.value = READ_ONLY
            app.screen.query_one("#new-folder").value = "/home/me/src/demo"
            await pilot.pause()
            app.screen._start()
            await until(pilot, lambda: bool(fake.told))
            assert fake.told == [{"type": "open", "cwd": "/home/me/src/demo", "prompt": "", "images": [],
                                  "mode": READ_ONLY, "model": None, "provider": "codex"}]
            # Codex's off here: they leave this wall, and nothing of them comes across any more.
            app.config.providers = ["claude"]
            app._providers_changed()
            await until(pilot, lambda: key not in app.sessions)
        await fake.server.close()
    asyncio.run(go())


def test_this_machines_codex_sessions_are_typed_into_continued_and_started_from_another(projects, tmp_path):
    make_projects(projects)
    server = FakeServer()
    server.models = [{"model": "gpt-a", "isDefault": True}]
    conversation(server, "t-1", now() - timedelta(hours=1), cwd=str(tmp_path))
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    app, _ = driving_app(projects, tmp_path, stand_in, server)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-t-1" in app.sessions)
        own, run = app._link_wall()
        assert run["codex-t-1"]["paused"] and not run["codex-t-1"]["connected"]  # your first message continues it
        app._link_offers()
        await until(pilot, lambda: app._link_offers() == {"runs": ["claude", "codex"], "models": {"codex": ["gpt-a"]}})
        assert app._link_command({"type": "send", "key": "codex-t-1", "text": "go on"}) == []
        driven = app.driven["codex-t-1"]
        await until(pilot, lambda: replied(driven, "You said: go on"), steps=300)
        assert app._link_command({"type": "open", "cwd": str(tmp_path), "prompt": "hello", "mode": READ_ONLY,
                                  "provider": "codex"}) == []
        new = next(d for d in app.driven.values() if d is not driven)
        await until(pilot, lambda: replied(new, "You said: hello"), steps=300)
        assert new.provider == providers.CODEX and new.permission_mode == READ_ONLY
        app.config.drive = []
        (notice,) = app._link_command({"type": "open", "cwd": str(tmp_path), "provider": "codex"})
        assert notice["text"].startswith("Codex's sessions are off")
        (notice,) = app._link_command({"type": "open", "cwd": str(tmp_path), "provider": "nobody"})
        assert notice["type"] == "notice"
        for d in list(app.driven.values()):
            await app._end_driven(d)

    run_app(app, steps)


def test_with_no_agentlens_running_link_reads_codexs_too_where_both_have_them_on(tmp_path, monkeypatch, isolated_home):
    monkeypatch.setattr("agentlens.live.open_sessions", lambda: [])
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(hours=1))
    monkeypatch.setattr(type(providers.get(providers.CODEX)), "reader",
                        lambda self, program, root: Codex("codex", connect=server))
    config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", providers=["claude", "codex"]))
    read, write = os.pipe()
    out = Collected()
    runner = threading.Thread(target=link.run, kwargs={"stdin": os.fdopen(read, "rb"), "stdout": out,
                                                         "root": tmp_path, "path": tmp_path / "none.json"})
    runner.start()
    with os.fdopen(write, "wb") as stdin:
        wait_for(lambda: out.of("hello"))
        time.sleep(0.3)
        assert not out.of("wall") and not server.commands  # not asked for: Codex isn't even started
        stdin.write(link.line({"type": "shows", "providers": ["codex"]}))
        stdin.flush()
        wait_for(lambda: out.of("wall"))
        session = out.of("wall")[0]["set"]["codex-t-1"]
        assert session["provider"] == "codex" and session["state"] == IDLE and not out.of("notice")
    runner.join(10)
    assert not runner.is_alive() and server.closed == 1


# The real Codex ------------------------------------------------------------------------------------------------


@needs_codex
def test_the_real_codex_works_on_by_itself_waits_for_approval_and_comes_back(tmp_path, monkeypatch):
    codex = RealCodex(tmp_path, config='approval_policy="on-request"\nsandbox_mode="read-only"\n')
    monkeypatch.setenv("CODEX_HOME", str(codex.home))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    asks = run("echo hi > x.txt", sandbox_permissions="require_escalated", justification="write it")
    codex.play(asks, asks, when="ASKS")
    here = providers.get(providers.CODEX)

    def made(**more):
        return DrivenSession(str(codex.repo), engine=CodexEngine(program=CODEX), cli_path="claude", **more)

    async def go():
        first = made()
        await first.start("hello")
        await settle(lambda: replied(first, "done"), 3000)
        key = first.session_id
        await first.close()
        thread = providers.native_id(providers.CODEX, key)
        await asyncio.to_thread(here.to_background, CODEX, thread, str(codex.repo), "ASKS")
        try:
            reader = Codex(CODEX)
            try:
                def stands():
                    (reading,) = reader.recent(now() - timedelta(days=1))
                    return reading.background, reading.turn
                deadline = time.monotonic() + 30
                while (found := await asyncio.to_thread(stands)) != (True, "approval") and time.monotonic() < deadline:
                    await asyncio.sleep(0.2)
                assert found == (True, "approval")
            finally:
                await asyncio.to_thread(reader.close)
            waits = made(resume=key)  # only one writes to it at a time: Codex itself says so
            await waits.wake()
            await waits.start()
            assert waits.error and "another Codex" in waits.error
            await waits.close()
        finally:
            await asyncio.to_thread(here.stop_background, thread)
        back = made(resume=key)
        await back.start("and now")
        await settle(lambda: back.state in (PERMISSION, WAITING), 3000)
        assert back.connected and not back.error
        if back.pending:
            back.deny()
            await settle(lambda: back.state == WAITING, 3000)
        await back.close()

    try:
        asyncio.run(go())
        assert "--no-daemon" in here.in_terminal(CODEX, "t-1")
    finally:
        codex.model.server.shutdown()
        codex.model.server.server_close()
        codex._errors.close()
