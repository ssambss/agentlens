"""A provider agentlens has never heard of, given only its own code and a place in providers.PROVIDERS: everything that
goes by the list takes it from there, beside Codex, with nothing named after it anywhere else."""

import asyncio
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from codex_records import FakeServer, conversation
from test_coordinator import said as says, tasks
from test_driver import FakeClaude, done, text
from test_handoffs import brief
from test_session_tools import run
from test_tui import entry, make_projects, run_app, until
from textual.widgets import DataTable, Select, Static

from agentlens import autopilot, cli, learned, noticing, providers, workers
from agentlens import config as config_mod
from agentlens.adapters import Conversation, Reader
from agentlens.adapters.codex import Codex, CodexError
from agentlens.commands import Catalog, Choice, Command
from agentlens.coordinator import DONE, TELL
from agentlens.driver import PERMISSION, WAITING
from agentlens.engines import Engine
from agentlens.handoffs import BLOCKED, NOT_YET
from agentlens.learned import Case, Rule
from agentlens.model import TURN_ENDED, AgentRun, Event, Reading, Session
from agentlens.providers.base import (
    APPROVE, BACKGROUND, BUDGET, COMMANDS, CONTEXT, HISTORY, LIVE_STATE, MESSAGE, PEERS, PICK, START, STOP, SUBAGENTS, TERMINAL, USAGE, WALL, Provider,
)
from agentlens.tui import AgentlensApp, SessionPane
from agentlens.tui_driven import NewSessionScreen
from agentlens.usage import Window

OTHER = "other"


class OtherReader(Reader):
    made: list = []
    cwd = "D:\\work\\demo"
    context = (30, 120)  # the tokens in it, and how many it holds

    def __init__(self, program):
        self.program, self.closed, self.error = program, False, ""
        self.made.append(self)

    def _reading(self) -> Reading:
        now = datetime.now(timezone.utc)
        main = AgentRun("main", "main", "", False, now - timedelta(hours=1), now,
                        context_tokens=self.context[0], context_window=self.context[1])
        helper = AgentRun("h-1", "helper", "Time it", False, now - timedelta(minutes=9), now, finished=True)
        session = Session(providers.key(OTHER, "s-1"), "demo", "Tune the parser", "cli", "1", main,
                          cwd=self.cwd, provider=OTHER, subagents=[helper])
        return Reading(session, [Event(now, "claude", "Tuned.", "Tuned.")], TURN_ENDED, now, background="s-1" in away)

    def recent(self, since):
        if self.error:
            raise RuntimeError(self.error)
        return [self._reading()]

    def sessions(self, since=None):
        yield self._reading().session

    def conversation(self, native_id):
        assert native_id == "s-1"  # its own id, not agentlens's
        return self._reading()

    def whole(self, since, skip=lambda cwd: False):
        now = datetime.now(timezone.utc)
        yield Conversation("s-1", "D:\\work\\demo", [Event(now, "you", "Tune it", "Tune it")])

    def models(self):
        return ["o-1", "o-2"]

    def limits(self):
        return [Window("seven_day", 0.4)], ["Plan: other"]

    def close(self):
        self.closed = True


class Inbox(asyncio.Queue):
    session = None


async def ask_first(server, call) -> dict:
    """As what its program runs before a tool asks agentlens, with that session's token."""
    env = server["env"]
    reader, writer = await asyncio.open_connection("127.0.0.1", int(env["AGENTLENS_SESSION_PORT"]))
    for said in ({"type": "auth", "role": "stop", "token": env["AGENTLENS_SESSION_TOKEN"]}, call):
        writer.write((json.dumps(said) + "\n").encode())
    answer = json.loads(await reader.readline())
    writer.close()
    return answer


class OtherEngine(Engine):
    provider = OTHER
    stops = True  # it asks agentlens before each of its tools

    def __init__(self, program=None):
        self.program = program

    def make(self, session):
        return Inbox()

    async def connect(self, session, client):
        names.append(f"s-{len(names) + 1}")
        if session.always_yours is not None and not self.stops:
            raise RuntimeError("Other can't stop a push for you.")
        session.new_id = None if session.session_id else providers.key(OTHER, names[-1])
        client.session = session
        servers.append(await session.tools_server())

    async def commands(self, client):
        return Catalog([Command("tune", "Tune it")], [Choice("o-1")])

    async def messages(self, client):
        while (message := await client.get()) is not None:
            yield message

    def fold(self, session, message):
        session.turn_began()
        session.events.append(Event(datetime.now(timezone.utc), "claude", message, message))
        session.turn_ended()

    async def send(self, client, text, images):
        client.session.session_id = client.session.session_id or client.session.new_id
        if client.session.always_yours is not None:
            told.append(text)
            call = {"tool_name": "sh", "tool_input": {"command": "git push"}}
            ran.append(await ask_first(servers[-1], call))
        client.put_nowait(f"Heard: {text}")

    async def may_run(self, session, call):
        if not (what := session.always_yours(call["tool_name"], call["tool_input"])):
            return ""
        answer = await session.asks("permission", call["tool_name"], call["tool_input"], "git push", yours=what)
        return "" if answer.allow else answer.message

    async def disconnect(self, client):
        client.put_nowait(None)


@dataclass(frozen=True)
class OtherProvider(Provider):
    def reader(self, program, root):
        return OtherReader(program)

    def engine(self, **given):
        return OtherEngine(**given)

    def written_since(self, root, since):
        return [Path(__file__)]

    def costs(self, path):
        return {"r-1": (datetime.now(timezone.utc), 12.0), "old": (datetime(2026, 1, 1, tzinfo=timezone.utc), 5.0)}

    def worked_in(self, root, native_ids=(), name=""):
        return iter([OtherReader.cwd] if "s-1" in native_ids else [])

    def in_terminal(self, program, native_id):
        return ["other", "open", native_id]

    def to_background(self, program, native_id, cwd, instruction, mode="", model=""):
        away[native_id] = (instruction, mode, model)

    def stop_background(self, native_id):
        return away.pop(native_id)[1:]

    def attach(self, program, native_id):
        return ["other", "attach", native_id], {"OTHER": "1"}

    def ask(self, question, program=None):
        asked.append((question, program))
        return answers[-1]


asked: list = []
away: dict = {}  # its sessions in the background: the instruction, the mode and the model of each
names: list = []  # of its sessions, which it gives them itself
told: list = []  # what a session that does a task was sent
ran: list = []  # what agentlens said of each push there
answers: list = []
servers: list = []  # the MCP server each of its sessions was given for agentlens's tools


@pytest.fixture(autouse=True)
def other(monkeypatch):
    away.clear(), names.clear(), told.clear(), ran.clear(), asked.clear(), answers.clear(), servers.clear(), OtherReader.made.clear()
    monkeypatch.setitem(providers.PROVIDERS, OTHER, OtherProvider(
        OTHER, "Other", "Otto", frozenset({WALL, HISTORY, USAGE, BUDGET, CONTEXT, SUBAGENTS, TERMINAL}),
        runs=frozenset({LIVE_STATE, START, PICK, MESSAGE, COMMANDS, PEERS, APPROVE, STOP, BACKGROUND}),
        modes={"o-own": "As Other is set up", "o-look": "Look only"},
        about="Other's come from Other."))


def app_with(projects, picked, server=None, **settings):
    entries = [entry("busy", "busy", 0)]
    app = AgentlensApp(provider=lambda: entries, root=projects, interval=60, config=config_mod.Config(
        providers=picked, **{"usage_minutes": 0, **settings}))
    app.reader_factories[providers.CODEX] = lambda program: Codex("codex", connect=server)
    return app


def panes(app) -> set[str]:
    return {p.session_id for p in app.screen_stack[0].query(SessionPane)}


def test_its_sessions_are_on_the_wall_and_in_history_and_one_failing_leaves_the_others(projects):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "t-1", datetime.now(timezone.utc) - timedelta(hours=1))
    app = app_with(projects, ["claude", "codex", OTHER], server, history_days=0)

    async def steps(app, pilot):
        await until(pilot, lambda: panes(app) == {"busy", "codex-t-1", "other-s-1"})
        said = app.query_one("#summary", Static)
        assert "1 open  ·  1 from Codex  ·  1 from Other" in str(said.content)
        server.error = CodexError("Codex stopped.")
        app.action_refresh()
        await until(pilot, lambda: "1 from Codex  ·  can't read Codex  ·  1 from Other" in str(said.content))
        server.error, app.sources["codex"].retry = None, 0.0
        OtherReader.made[0].error = "Other stopped."
        app.action_refresh()
        await until(pilot, lambda: "1 from Codex  ·  1 from Other  ·  can't read Other" in str(said.content))
        assert panes(app) == {"busy", "codex-t-1", "other-s-1"}  # as last read
        app.action_history()
        await until(pilot, lambda: not str(app.screen.query_one("#history-status").content).startswith("Reading"))
        table = app.screen.query_one("#history", DataTable)
        keys = {table.coordinate_to_cell_key((i, 0)).row_key.value for i in range(table.row_count)}
        assert keys >= {"busy", "codex-t-1", "other-s-1"}

    run_app(app, steps)
    assert OtherReader.made[0].closed and server.closed == 1


def test_two_plans_are_asked_at_once_and_each_keeps_its_own(projects):
    server = FakeServer()
    app = app_with(projects, ["codex", OTHER], server, usage_minutes=5)

    async def steps(app, pilot):
        await until(pilot, lambda: app.usages[OTHER].checked is not None and not app.usage_asking)
        app.refresh_usage("codex")
        app.refresh_usage(OTHER)
        assert app.usage_asking == {"codex", OTHER}
        await until(pilot, lambda: not app.usage_asking)
        assert app.usages[OTHER].windows["seven_day"].used == 0.4 and app.usages[OTHER].notes == ["Plan: other"]
        assert "account/rateLimits/read" in [method for method, _ in server.asked]

    run_app(app, steps)


def test_the_settings_offer_it_and_keep_its_program(projects):
    assert list(providers.choices().values()) == [
        "Claude Code", "Claude Code and Codex", "Claude Code and Other", "Claude Code, Codex and Other",
        "Codex only", "Other only", "Codex and Other"]
    make_projects(projects)
    app = app_with(projects, ["claude"])

    async def steps(app, pilot):
        app.action_settings()
        await until(pilot, lambda: bool(app.screen.query("#set-other-path")))
        assert not app.screen.query_one("#set-other-own").display
        app.screen.query_one("#set-providers", Select).value = ("claude", OTHER)
        await until(pilot, lambda: panes(app) == {"busy", "other-s-1"})
        assert app.screen.query_one("#set-other-own").display and not app.screen.query_one("#set-codex-own").display
        app.screen.query_one("#set-other-drive", Select).value = "run"
        await until(pilot, lambda: app.config.drive == [OTHER])
        path = app.screen.query_one("#set-other-path")
        path.focus()
        path.value = "C:\\tools\\other.exe"
        await pilot.press("enter")
        await until(pilot, lambda: OtherReader.made[-1].program == "C:\\tools\\other.exe")

    run_app(app, steps, size=(160, 60))
    saved = yaml.safe_load(config_mod.config_path().read_text(encoding="utf-8"))
    assert saved["program_paths"] == {OTHER: "C:\\tools\\other.exe"} and saved["codex_path"] is None
    back = config_mod.load()
    assert back.program(OTHER) == "C:\\tools\\other.exe" and back.drives(OTHER) and not back.drives("codex")
    assert back.with_program(OTHER, None) == ("program_paths", {})


def test_a_session_of_its_runs_here(projects, tmp_path, monkeypatch):
    monkeypatch.setattr(OtherReader, "cwd", str(tmp_path))
    app = app_with(projects, ["claude", OTHER], drive=[OTHER])

    async def steps(app, pilot):
        new = app.open_driven(str(tmp_path), prompt="hello", provider=OTHER)
        await until(pilot, lambda: new.state == WAITING and new.events[-1].text == "Heard: hello")
        assert new.engine.name == "Other" and new.engine.speaker == "Otto"
        # One on the wall takes a message too, and runs here from then on.
        await until(pilot, lambda: "other-s-1" in app.sessions)
        app.composer_submit("other-s-1", "go on")
        await until(pilot, lambda: "other-s-1" in app.driven and app.driven["other-s-1"].events[-1].text == "Heard: go on")
        await app._end_driven(app.driven["other-s-1"])
        kept = app.open_driven(str(tmp_path), resume="other-s-1", start=False, provider=OTHER)
        await until(pilot, lambda: any(e.text == "Tuned." for e in kept.events))

    run_app(app, steps)


def test_each_session_of_its_has_agentlenss_tools_by_a_token_of_its_own(projects, tmp_path):
    app = app_with(projects, ["claude", OTHER], drive=[OTHER])

    async def steps(app, pilot):
        first, second = (app.open_driven(str(tmp_path), prompt="hello", provider=OTHER) for _ in range(2))
        await until(pilot, lambda: first.state == WAITING and second.state == WAITING)
        first.title = "Tune the parser"
        first.park(first.events)
        call = {"id": 1, "method": "tools/call", "params": {"name": "paused_sessions"}}
        said = {}
        for driven in (first, second):
            (server,) = [s for s in servers if driven.tools_token in s["env"].values()]
            (answer,), _ = await run(server, call)
            said[driven.key] = answer["result"]["content"][0]["text"]
        assert said[first.key] == "None of the user's Other sessions is paused in agentlens now."
        assert "Tune the parser" in said[second.key]
        (read,), _ = await run(server, {"id": 1, "method": "tools/call", "params": {
            "name": "read_paused_session", "arguments": {"session": "Tune the parser"}}})
        assert "Otto:\nHeard: hello" in read["result"]["content"][0]["text"]

    run_app(app, steps)


def test_you_pick_its_mode_and_model_and_it_has_its_commands_context_and_subagents(projects, tmp_path):
    app = app_with(projects, ["claude", OTHER], drive=[OTHER])
    app._new_session_folder = lambda: str(tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "other-s-1" in app.sessions)
        live = app.sessions["other-s-1"]
        assert live.context_fill == 0.25 and [a.description for a in live.past_subagents] == ["Time it"]
        app.action_settings()
        await until(pilot, lambda: bool(app.screen.query("#set-other-mode")))
        assert app.screen.query_one("#set-other-mode-row").display
        await pilot.press("escape")
        app.action_new_session()
        await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
        mode, model = app.screen.query_one("#new-mode", Select), app.screen.query_one("#new-model", Select)
        app.screen.query_one("#new-runs", Select).value = OTHER
        await until(pilot, lambda: mode.value == "o-own" and [v for _, v in model._options] == ["default", "o-1", "o-2"])
        mode.value, model.value = "o-look", "o-2"
        app.screen.query_one("#new-prompt").text = "hello"
        await pilot.press("enter")
        await until(pilot, lambda: any(d.state == WAITING for d in app.driven.values()))
        (driven,) = app.driven.values()
        assert (driven.permission_mode, driven.model) == ("o-look", "o-2") and app.config.mode_for(OTHER) == "o-look"
        assert [c.name for c in app.command_catalog(driven.key).commands if not c.local] == ["tune"]

    run_app(app, steps)


def test_a_window_it_doesnt_give_the_size_of_is_never_taken_for_claudes(projects, monkeypatch):
    monkeypatch.setattr(OtherReader, "context", (42_000, 0))
    app = app_with(projects, ["claude", OTHER])

    async def steps(app, pilot):
        await until(pilot, lambda: "other-s-1" in app.sessions)
        live = app.sessions["other-s-1"]
        assert (live.context_tokens, live.context_window, live.context_fill) == (42_000, 0, None)
        pane = next(p for p in app.query(SessionPane) if p.session_id == "other-s-1")
        await until(pilot, lambda: pane._shown["subtitle"].plain.endswith(" · 42K context"))
        pane.focus()
        await pilot.press("enter")
        await until(pilot, lambda: bool(app.screen.query("#zoom-context")))
        await until(pilot, lambda: app.screen.query_one("#zoom-context", Static).content.plain.endswith("Context 42K"))

    run_app(app, steps)


def test_it_goes_to_the_background_and_back_and_opens_in_its_own_program(projects, tmp_path, monkeypatch):
    monkeypatch.setattr(OtherReader, "cwd", str(tmp_path))
    app = app_with(projects, ["claude", OTHER], drive=[OTHER])
    opened = []

    async def steps(app, pilot):
        monkeypatch.setattr(app, "_in_terminal", lambda *given: opened.append(given))
        await until(pilot, lambda: "other-s-1" in app.sessions)
        app._focus_key("other-s-1")
        await pilot.pause(0.1)
        app.action_handoff_focused()
        driven = app.open_driven(str(tmp_path), resume="other-s-1", provider=OTHER, mode="o-look", model="o-2")
        await until(pilot, lambda: driven.state == WAITING)
        assert await app._detach(driven, "tune on") and away == {"s-1": ("tune on", "o-look", "o-2")}
        await until(pilot, lambda: "other-s-1" in app.sessions and app.sessions["other-s-1"].kind == "background")
        app._focus_key("other-s-1")
        await pilot.pause(0.1)
        app.action_attach()
        assert opened == [(["other", "open", "s-1"], str(tmp_path)),
                          (["other", "attach", "s-1"], str(tmp_path), {"OTHER": "1"})]
        app.action_bring_here()
        await until(pilot, lambda: bool(app.driven))
        (back,) = app.driven.values()
        assert away == {} and (back.permission_mode, back.model, back.provider) == ("o-look", "o-2", OTHER)

    run_app(app, steps)


def handing(projects, tmp_path, **settings):
    (tmp_path / ".git").mkdir()
    return app_with(projects, ["claude", OTHER], drive=[OTHER], handoffs=True, handoff_projects=[str(tmp_path)],
                    handoff_worker=OTHER, **settings)


@pytest.mark.parametrize("yes", [True, False])
def test_it_does_a_task_with_the_same_stop_and_record(projects, tmp_path, yes):
    app = handing(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: app.link is not None)
        app.handoffs.submit(brief(tmp_path))
        assert app.handoffs.dispatch("split-parser").session_id.startswith(NOT_YET)
        await until(pilot, lambda: any(d.state == PERMISSION for d in app.driven.values()))
        (driven,) = app.driven.values()
        assert driven.pending.always_yours == workers.DELIVERS and len(told) == 1
        assert app.handoffs.get("split-parser").session_id == "other-s-1"  # the name it gave it
        driven.allow(always=True) if yes else driven.deny("not now")
        await until(pilot, lambda: driven.state == WAITING)
        assert ran == [{"may_run": yes, "why": "" if yes else "not now"}]
        task = app.handoffs.get("split-parser")
        assert task.turns == 1 and app.handoffs.usage(task) is None  # nothing here reads what it used: unknown
        answer = await ask_first({"env": {**servers[-1]["env"], "AGENTLENS_SESSION_TOKEN": "x"}}, {})
        assert answer["may_run"] is False

    run_app(app, steps)


def test_one_that_cant_stop_a_push_isnt_given_a_task(projects, tmp_path, monkeypatch):
    monkeypatch.setattr(OtherEngine, "stops", False)
    app = handing(projects, tmp_path)

    async def steps(app, pilot):
        app.handoffs.submit(brief(tmp_path))
        app.handoffs.dispatch("split-parser")
        await until(pilot, lambda: app.handoffs.get("split-parser").state == BLOCKED)
        assert "can't stop a push" in app.handoffs.get("split-parser").why and told == []
        provider = providers.PROVIDERS[OTHER]  # nor if it says so itself
        monkeypatch.setitem(providers.PROVIDERS, OTHER, replace(provider, runs=provider.runs - {STOP}))
        assert app._cannot_do_tasks(OTHER).startswith("Other can't do a task here.")

    run_app(app, steps)


def test_it_does_a_goals_task_with_the_same_stop_its_own_window_and_only_what_it_writes_to_the_lead(projects, tmp_path):
    app = app_with(projects, ["claude", OTHER], drive=[OTHER], goal_programs=[OTHER], coordinator=True,
                   autopilot="autonomous")
    fakes = []
    app.client_factory = lambda options: fakes.append(FakeClaude(options, {"Split the parser": [text("Planned."), done()]})) or fakes[-1]

    async def steps(app, pilot):
        await until(pilot, lambda: app.link is not None)
        lead = app.start_goal(str(tmp_path), "Split the parser", "default", "")
        await until(pilot, lambda: lead.state == WAITING)

        async def tool(name, **given):
            return says(await next(t for t in lead.toolset.tools if t.name == name).handler(given))

        await tool("add_tasks", tasks=tasks("Parser"))
        app._rate_limit_seen([Window("five_hour", 0.9)], OTHER)
        assert "90% of their Other five-hour window" in await tool("start_task", task=1, program="Other")
        app._rate_limit_seen([Window("five_hour", 0.1)], OTHER)
        assert "in Other, on o-1" in await tool("start_task", task=1, model="o-1")  # Other's still, with no word of yours
        await until(pilot, lambda: any(d.state == PERMISSION for d in app.driven.values()))
        (driven,) = [d for d in app.driven.values() if d.provider == OTHER]
        assert driven.pending.always_yours == workers.DELIVERS and driven.model == "o-1"
        await run(servers[-1], {"id": 1, "method": "tools/call", "params": {
            "name": TELL, "arguments": {"message": "Split it, for the lead."}}})
        driven.allow()
        await until(pilot, lambda: any("Split it, for the lead." in sent for sent in fakes[0].sent))
        assert ran == [{"may_run": True, "why": ""}] and driven.events[-1].text.startswith("Heard: ")
        assert not any("Heard: " in sent for sent in fakes[0].sent)
        await tool("finish_task", task=1, report="split")
        (goal,) = app.coordinator.goals.values()
        assert (goal.task(1).status, goal.task(1).program) == (DONE, OTHER)

    run_app(app, steps)


def test_what_a_session_of_its_said_is_read_by_its_own_program_alone(monkeypatch, capsys):
    def ran(*a, **k):
        raise AssertionError("another program was asked")

    monkeypatch.setattr("agentlens.asking.subprocess.run", ran)
    answers.append({"action": "continue", "message": "go on", "reason": "Otto asked"})
    events = [Event(datetime.now(timezone.utc), "you", "Tune it", "Tune it")]
    assert autopilot.decide("autonomous", "", events, "Go on?", "my-other", provider=OTHER).send == "go on"
    assert asked[-1][1] == "my-other" and "Claude" not in asked[-1][0].text and "Otto's reply" in asked[-1][0].text
    # A rule from its session holds everywhere, but for one that names what you work on there.
    case = Case("Otto asked", "yes", "mine", "Parser", "NightRiver", OTHER)
    answers.append({"rule": "tuning is mine", "scope": "everywhere", "replaces": []})
    assert learned.learn(case).rule == Rule("tuning is mine")
    answers.append({"rule": "art in Night River is mine", "scope": "everywhere", "replaces": []})
    assert learned.learn(case).rule == Rule("art in Night River is mine", "NightRiver")
    monkeypatch.setattr(noticing, "ENOUGH", 1)
    answers.append({"found": []})
    assert noticing.main([OTHER, "--root", str(Path("nowhere"))]) == 0 and capsys.readouterr().out.strip() == "0"
    assert "Tune it" in asked[-1][0].text and asked[-1][0].thorough and OtherReader.made[-1].closed


def test_what_its_sessions_cost_is_in_the_one_budget_and_the_commands_for_scripting_have_them(projects, isolated_home, capsys):
    make_projects(projects)
    app = app_with(projects, [OTHER], usage_minutes=5, budget_dollars=100.0)

    async def steps(app, pilot):
        await until(pilot, lambda: "budget" in app.usages[OTHER].windows)
        assert app.usages[OTHER].windows["budget"].detail == "$12/$100"
        assert list(app._worked_in(["other-s-1"])) == [OtherReader.cwd]
        assert app.replies_of(OTHER, "other-s-1")[0][1] == "Tuned."  # its journey

    run_app(app, steps)
    config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", providers=[OTHER]))
    for command in (["sessions"], ["session", "s-1"], ["watch", "--once"]):
        assert cli.main([*command, "--root", str(projects)]) == 0
        assert "Other" in capsys.readouterr().out and OtherReader.made[-1].closed


def test_at_names_its_other_sessions_and_its_model_is_told_how_to_message_them(projects, tmp_path):
    app = app_with(projects, ["claude", OTHER], drive=[OTHER])

    async def steps(app, pilot):
        await until(pilot, lambda: app.link is not None)
        names.append("s-1")  # the one on the wall already
        one, two = (app.open_driven(str(tmp_path), prompt=text, provider=OTHER) for text in ("Docs", "Parser"))
        await until(pilot, lambda: one.state == WAITING and two.state == WAITING)
        assert [m.title for m in app.mentionable(one.key)] == ["Parser"]
        # Those outside agentlens too, if its program takes messages for them.
        outside = [s.title for s in app.sources[OTHER].sessions]
        app.sources[OTHER].reader.passes_on = True
        assert outside and {m.title for m in app.mentionable(one.key)} == {"Parser", *outside}
        app.sources[OTHER].reader.passes_on = False
        app.composer_submit(one.key, "ask @Parser")
        await until(pilot, lambda: any("with message_session.)" in e.text for e in one.events))
        assert "another of my Other sessions" in one.events[-1].text
        provider = providers.PROVIDERS[OTHER]  # one whose sessions can't be given that has no @
        providers.PROVIDERS[OTHER] = replace(provider, runs=provider.runs - {PEERS})
        assert app.mentionable(one.key) == []

    run_app(app, steps)


def test_a_provider_with_none_of_it_says_so():
    bare = Provider("bare", "Bare", "Bare")
    for wanted in (lambda: bare.reader(None, Path()), lambda: bare.ask(None), lambda: bare.in_terminal(None, "s"),
                   lambda: bare.to_background(None, "s", "", ""), lambda: bare.stop_background("s"),
                   lambda: bare.attach(None, "s")):
        with pytest.raises(RuntimeError, match="Bare"):
            wanted()
    with pytest.raises(ValueError, match="Bare"):
        bare.engine()
    assert bare.place("D:\\work") == "" and bare.missing(WALL)
    assert bare.written_since(Path(), datetime.now()) is None and list(bare.worked_in(Path(), ("s",), "work")) == []
