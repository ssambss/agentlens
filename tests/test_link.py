"""Your other machines' sessions on this wall: the link between two agentlens, without ssh or a real Claude Code."""

import asyncio
import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from claude_agent_sdk import PermissionResultAllow
from rich.text import Text
from conftest import T0, common, human, text, write_jsonl
from test_coordinator import Prefixes, tasks
from test_driver import app_with_session, done, started
from test_driver import text as reply
from test_goal_wall import lines, shown
from test_tui import entry, until

from agentlens import budget as budget_mod
from agentlens import config as config_mod
from agentlens import coordinator, link, remote
from agentlens import tui as tui_mod
from agentlens import usage as usage_mod
from agentlens.coordinator import PLANNED, RUNNING
from agentlens.driver import PERMISSION, WAITING, WORKING
from agentlens.live import LiveSession
from agentlens.model import Event, FileChange, Span
from agentlens.tui import AgentlensApp, DrivenPane, SessionPane, SpacesTree
from agentlens.tui_driven import MessageBox, NewSessionScreen


def ev(minute: float, kind: str = "claude", body: str = "", **kw) -> Event:
    return Event(T0 + timedelta(minutes=minute), kind, body or f"line {minute}", **kw)


def session(key: str, state: str = "waiting on you", kind: str = "interactive", feed=None, **kw) -> LiveSession:
    return LiveSession(name=key, session_id=key, project="demo", title=f"{key} title", kind=kind, state=state,
                       since=T0, detail="turn finished", feed=feed if feed is not None else [ev(0, "you"), ev(1)],
                       started=T0, cwd="/home/me/src/demo", **kw)


# The wire format -------------------------------------------------------------------------------------


def test_a_conversation_goes_across_as_what_changed():
    old = [ev(i) for i in range(10)]
    cases = [
        old + [ev(10), ev(11)],  # it grew
        old[3:] + [ev(10)],  # a long one's oldest fell off the front as it grew
        old[:-1] + [ev(9, body="streamed further")],  # the reply streaming in at its end
        [ev(50), ev(51)],  # nothing in common
        [],
        old,
    ]
    for new in cases:
        delta = link.feed_delta(old, new)
        assert link.apply_delta(old, delta) == new
    drop, keep, add = link.feed_delta(old, old[3:] + [ev(10)])
    assert (drop, keep, len(add)) == (3, 7, 1)  # only the new one goes


def test_a_session_reads_the_same_on_the_other_side():
    s = session("abc", subagents=[], main_spans=[Span("model", T0, T0 + timedelta(minutes=1))],
                changes=[FileChange("src/a.py", T0, 12, 2)], context_tokens=4200, context_window=1_000_000,
                model="claude-opus-5-5", effort="xhigh", via_sdk=frozenset({T0}), worktree="wt")
    meta = json.loads(json.dumps(link.encode_session(s)))
    back = link.decode_session(meta, s.feed, "r-mursu-abc", "mursu")
    assert back.session_id == "r-mursu-abc" and back.machine == "mursu" and back.repo == "demo"
    for name in ("title", "state", "since", "detail", "main_spans", "changes", "context_tokens", "context_window",
                 "model", "effort", "via_sdk", "worktree", "cwd", "started", "feed"):
        assert getattr(back, name) == getattr(s, name), name


def test_an_older_agentlens_on_the_other_side_only_leaves_the_effort_out():
    s = session("abc", model="claude-opus-5-5", effort="xhigh")
    meta = json.loads(json.dumps(link.encode_session(s)))
    del meta["effort"]  # as one from before it was sent
    back = link.decode_session(meta, s.feed, "r-mursu-abc", "mursu")
    assert (back.model, back.effort) == ("claude-opus-5-5", "")


def test_the_wall_goes_across_once_then_only_what_changed():
    publisher = link.Publisher()
    a, b = session("a"), session("b", state="working")
    first = publisher.changes({"a": a, "b": b}, {"b": {"pending": None}})
    assert set(first["set"]) == {"a", "b"} and set(first["feed"]) == {"a", "b"} and first["driven"] == {"b": {"pending": None}}
    assert publisher.changes({"a": a, "b": b}, {"b": {"pending": None}}) is None  # the same objects: nothing
    a2 = session("a", feed=[*a.feed, ev(2)])  # its next reply
    second = publisher.changes({"a": a2, "b": b}, {"b": {"pending": None}})
    assert second["set"] == {} and second["feed"]["a"][:2] == [0, 2] and len(second["feed"]["a"][2]) == 1
    third = publisher.changes({"a": a2}, {})
    assert third["gone"] == ["b"]


# A machine's sessions on this wall -------------------------------------------------------------------


class FakeMachine:
    """What another machine's agentlens says over a link, and what it was told."""

    def __init__(self, driving: bool = True) -> None:
        self.sessions: dict[str, LiveSession] = {}
        self.driven: dict[str, dict] = {}
        self.usage: dict | None = None
        self.told: list[dict] = []
        self.server = link.LinkServer(link.Host(wall=lambda: (self.sessions, self.driven), usage=lambda: self.usage,
                                                command=self.command, driving=driving), machine="mursu")

    def command(self, message: dict) -> list[dict]:
        self.told.append(message)
        return []

    async def connect(self, machine: config_mod.Machine) -> remote.Connection:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.server.port, limit=link.LINE_LIMIT)
        writer.write(link.line({"type": "auth", "token": self.server.token}))

        async def close(now: bool) -> None:
            writer.close()

        return remote.Connection(reader, writer, close)


def viewer(projects, isolated_home, fake: FakeMachine, **config) -> AgentlensApp:
    cfg = config_mod.Config(path=isolated_home / "config.yaml", machines=[config_mod.Machine("mursu", "me@mursu")],
                            **config)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60, config=cfg)
    app.serve_link = False
    app.remote_connect = fake.connect
    return app


def permission(tool="Bash", summary="make") -> dict:
    return {"pending": {"kind": "permission", "tool_name": tool, "tool_input": {"command": summary},
                        "summary": summary, "answers": {}},
            "error": "", "turn_started": T0.isoformat(), "tokens": 120, "connected": True, "autopilot": "off",
            "own_autopilot": False, "coordinated": False, "session_id": "claude-id-1"}


def test_another_machines_sessions_show_on_the_wall_and_take_what_you_type(projects, isolated_home, tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1"),
                     "d-1": session("d-1", state=PERMISSION, kind="agentlens")}
    fake.driven = {"d-1": permission()}
    app = viewer(projects, isolated_home, fake)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: len(app.query(SessionPane)) == 2)
            panes = {p.session_id: p for p in app.query(SessionPane)}
            assert set(panes) == {"r-mursu-term-1", "r-mursu-d-1"}
            assert isinstance(panes["r-mursu-d-1"], DrivenPane) and not isinstance(panes["r-mursu-term-1"], DrivenPane)
            await until(pilot, lambda: all(p.border_title for p in panes.values()))  # titled once it has drawn
            assert "mursu" in str(panes["r-mursu-term-1"].border_title)
            assert " · here" not in str(panes["r-mursu-d-1"].border_title)  # it isn't run here
            assert app.space_of["r-mursu-term-1"] == "demo"  # by its repository, as that machine found it
            card = panes["r-mursu-d-1"].query_one(".request")
            await until(pilot, lambda: "Claude wants to use Bash" in str(card.text))

            app.answer_request("r-mursu-d-1", 1)
            app.composer_submit("r-mursu-d-1", "and then the tests")
            await until(pilot, lambda: len(fake.told) == 2)
            assert fake.told == [{"type": "answer", "key": "d-1", "number": 1},
                                 {"type": "send", "key": "d-1", "text": "and then the tests", "images": []}]
            assert app.mentionable("r-mursu-d-1") == []  # @ names this machine's sessions, not that one's

            # It answers, works on, and a terminal session there closes.
            fake.sessions = {"d-1": session("d-1", state="working", kind="agentlens",
                                            feed=[*fake.sessions["d-1"].feed, ev(3, "you", "and then the tests")])}
            fake.driven = {"d-1": {**permission(), "pending": None}}
            await until(pilot, lambda: "r-mursu-term-1" not in app.sessions
                        and app.sessions["r-mursu-d-1"].state == "working")
            assert app.typeable("r-mursu-d-1").pending is None
            assert app.sessions["r-mursu-d-1"].feed[-1].text == "and then the tests"

            # The machine goes away: its sessions come off the wall, and the top line says so.
            await fake.server.close()
            await until(pilot, lambda: app.machines["mursu"].status == remote.FAILED)
            await until(pilot, lambda: not app.query(SessionPane))
            assert "can't reach mursu" in str(app.query_one("#summary").render())
    asyncio.run(go())


def goal_led_there() -> coordinator.Goal:
    """A goal another machine's coordinator leads: one task under way, one waiting for it."""
    goal = coordinator.Goal("4f2a9c1e", "/src/demo", "", "acceptEdits", title="Split the parser")
    goal.tasks = [coordinator.Task(1, "Parser", "Do it.", status=RUNNING),
                  coordinator.Task(2, "Docs", "Do it.", after=[1], status=PLANNED)]
    return goal


def in_goal(part: dict, **extra) -> dict:
    """What a session the other machine runs for its coordinator's goal has beyond its wall: its part in the goal."""
    return {**permission(), "pending": None, "coordinated": True, "goal": part, **extra}


def test_a_goal_another_machines_coordinator_leads_shows_here_as_a_goal(projects, isolated_home, tmp_path):
    goal = goal_led_there()
    lead_part = link.encode_goal(goal, None, label="coordinator · 1 running · 0/2 done", yours=False,
                                 task_keys={1: "d-t1"})
    task_part = link.encode_goal(goal, goal.tasks[0], label="task 1 of 2 · coordinator", yours=False, task_keys={})
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"d-lead": session("d-lead", state=WORKING, kind="agentlens"),
                     "d-t1": session("d-t1", state=WORKING, kind="agentlens"), "term-1": session("term-1")}
    fake.driven = {"d-lead": in_goal(lead_part), "d-t1": in_goal(task_part)}
    app = viewer(projects, isolated_home, fake, coordinator=True, goals_not_sessions=True)
    lead, task, view = "r-mursu-d-lead", "r-mursu-d-t1", f"{tui_mod.GOAL_VIEW}r-mursu-4f2a9c1e"

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: lead in app.sessions and task in app.sessions)
            pane = app.query_one(f"#s-{lead}", DrivenPane)
            await until(pilot, lambda: Text.from_markup(str(pane.border_title)).plain.startswith(
                "◆ Split the parser · "))
            assert "coordinator · 1 running · 0/2 done" in str(pane.border_subtitle)
            assert pane.has_class("lead") and app.query_one(f"#s-{task}").has_class("coordinated")
            # Its task's pane stays off the wall while it doesn't need you, and the lead has a line for each task.
            await until(pilot, lambda: shown(app) == {lead, "r-mursu-term-1"})
            await until(pilot, lambda: lines(app, lead)[:1] == ["● 1 Parser  turn finished"])
            assert lines(app, lead)[1:] == ["○ 2 Docs    planned, after 1"]
            # The goal has its entry under Coordinators, by its name, and that shows all of it.
            assert app.goal_views() == [view] and app._view_name(view) == "Split the parser"
            app._set_space(view)
            await until(pilot, lambda: shown(app) == {lead, task})
            app._set_space(tui_mod.ALL)
            await until(pilot, lambda: shown(app) == {lead, "r-mursu-term-1"})

            # The task asks for a permission there: its pane comes onto the wall at once, and its line says so.
            fake.sessions["d-t1"] = session("d-t1", state=PERMISSION, kind="agentlens")
            fake.driven["d-t1"] = {**in_goal(task_part), "pending": permission()["pending"]}
            await until(pilot, lambda: task in shown(app))
            await until(pilot, lambda: lines(app, lead)[0].startswith("● 1 Parser  waits on you"))
            # Answered there, and still yours there (you wrote to it): it stays on the wall.
            fake.sessions["d-t1"] = session("d-t1", state=WORKING, kind="agentlens")
            fake.driven["d-t1"] = in_goal({**task_part, "yours": True})
            await until(pilot, lambda: app.sessions[task].state == WORKING)
            await pilot.pause(0.2)
            assert task in shown(app)
            # Back with the lead there: off the wall again.
            fake.driven["d-t1"] = in_goal(task_part)
            await until(pilot, lambda: task not in shown(app))
    asyncio.run(go())


def test_what_another_machine_says_of_a_goal_is_read_only_in_its_shape():
    goal = goal_led_there()
    lead = link.encode_goal(goal, None, label="coordinator", yours=False, task_keys={1: "d-t1"})
    part = remote.goal_part(json.loads(json.dumps(lead)))
    assert part is not None and part["task"] is None and [t.title for t, _ in part["tasks"]] == ["Parser",
                                                                                             "Docs"]
    assert part["tasks"][1][0].after == [1] and part["tasks"][0][1] == "d-t1"
    for broken in (None, "goal", {}, {"goal": ""}, {"goal": 5}, {"goal": "g", "task": "one"},
                   {"goal": "g", "task": {"id": "x"}}, {"goal": "g", "task": {"id": True}},
                   json.loads('{"goal": "g", "task": {"id": Infinity}}')):
        assert remote.goal_part(broken) is None
    kept = remote.goal_part({"goal": "g", "tasks": [{"id": 1, "after": "2"}, "row", {"id": None}, {"id": "3"},
                                                    {"id": 4, "after": [float("inf"), 1]}]})
    assert kept is not None and [t.id for t, _ in kept["tasks"]] == [1, 3, 4] and kept["tasks"][0][0].after == []
    assert kept["tasks"][2][0].after == [1]


def test_machines_taken_off_or_put_in_the_settings_file_from_here_come_and_go_at_once(projects, isolated_home,
                                                                                    tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1")}
    app = viewer(projects, isolated_home, fake)

    def editing(machines):
        def edit(path):  # what you'd change in your editor
            cfg = config_mod.load(path)
            cfg.machines = machines
            config_mod.save(cfg)
        return edit

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: len(app.query(SessionPane)) == 1)
            app.edit_file = editing([])
            app.action_edit_settings()
            await until(pilot, lambda: not app.query(SessionPane))
            assert app.machines == {} and "mursu" not in str(app.query_one("#summary").render())
            app.edit_file = editing([config_mod.Machine("kettu", "me@kettu")])
            app.action_edit_settings()
            await until(pilot, lambda: [p.session_id for p in app.query(SessionPane)] == ["r-kettu-term-1"])
            assert config_mod.load(isolated_home / "config.yaml").machines == [config_mod.Machine("kettu", "me@kettu")]
        await fake.server.close()
    asyncio.run(go())


def test_a_machine_put_in_the_settings_file_by_hand_while_agentlens_runs_comes_onto_the_wall(projects, isolated_home,
                                                                                            tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1")}
    app = viewer(projects, isolated_home, fake)
    app.config.machines = []

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            app.change_setting("show_times", False)  # it has saved the file as it has it
            cfg = config_mod.load(isolated_home / "config.yaml")
            cfg.machines = [config_mod.Machine("mursu", "me@mursu")]
            config_mod.save(cfg)  # as you would, in your editor
            app._watch_settings()
            await until(pilot, lambda: [p.session_id for p in app.query(SessionPane)] == ["r-mursu-term-1"])
            app.change_setting("show_tools", False)  # and saving its own doesn't take it off again
            assert config_mod.load(isolated_home / "config.yaml").machines == [config_mod.Machine("mursu", "me@mursu")]
        await fake.server.close()
    asyncio.run(go())


def test_your_machines_are_in_the_spaces_list_each_showing_its_own_sessions(projects, isolated_home, tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1"), "term-2": session("term-2", state="working")}
    write_jsonl(projects / "demo" / "here.jsonl", common([human(0, "fix the build"), text(1, "Done.")], "here"))
    app = viewer(projects, isolated_home, fake)
    app.provider = lambda: [entry("here", "idle", 0)]

    def rows():
        return [node.label.plain for node in app.query_one(SpacesTree).root.children]

    def shown():
        return sorted(p.session_id for p in app.query(SessionPane) if p.display)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: len(app.query(SessionPane)) == 3)
            await until(pilot, lambda: "  mursu  2  ● 1" in rows())
            assert rows() == ["▶ All sessions  3  ● 2", "  demo  3  ● 2", " ", "MACHINES", "  This PC  1  ● 1",
                              "  mursu  2  ● 1"]
            await pilot.press("]", "]")  # past the space, to this PC: its sessions only
            assert app.current_space == "machine:" and shown() == ["here"]
            assert "machine: This PC" in str(app.query_one("#where").render())
            await pilot.press("]")
            assert app.current_space == "machine:mursu" and shown() == ["r-mursu-term-1", "r-mursu-term-2"]
            assert app._new_session_folder() != "/home/me/src/demo"  # one started here, from This PC's, isn't there
            # It can't be reached: its entry says so, rather than that it has none.
            await fake.server.close()
            await until(pilot, lambda: "▶ mursu  can't reach" in rows())
            await until(pilot, lambda: config_mod.load(isolated_home / "config.yaml").last_space == "machine:mursu")
    asyncio.run(go())


def test_n_in_another_machines_space_starts_the_session_there(projects, isolated_home, tmp_path):
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1")}
    app = viewer(projects, isolated_home, fake)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: "r-mursu-term-1" in app.sessions)
            app._set_space("machine:mursu")
            app.action_new_session()
            await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
            await pilot.pause()
            dialog = app.screen
            assert dialog._title().plain == "New session on mursu" and not dialog.query("#new-browse")
            assert dialog._folder() == "/home/me/src/demo"  # its session's, a path of that machine's as it is
            dialog.query_one("#new-prompt", MessageBox).value = "fix the build"
            dialog._start()
            await until(pilot, lambda: fake.told)
            assert fake.told == [{"type": "open", "cwd": "/home/me/src/demo", "prompt": "fix the build", "images": [],
                                  "mode": "default", "model": None}]
            assert app.driven == {} and app.current_space == "machine:mursu"  # nothing started on this PC

            # Its agentlens starts it there: it comes onto the wall here, and is the pane you're in.
            fake.sessions = {**fake.sessions, "d-new": session("d-new", state="working", kind="agentlens")}
            fake.driven = {"d-new": {**permission(), "pending": None}}
            await until(pilot, lambda: getattr(app.focused, "session_id", None) == "r-mursu-d-new")
            assert app._opening == {}

            # One that comes on long after you asked is that machine's own: you stay where you are.
            app._opening["mursu"] = (set(fake.driven), time.monotonic() - tui_mod.OPENING_SECONDS - 1)
            fake.sessions = {**fake.sessions, "d-late": session("d-late", kind="agentlens")}
            fake.driven = {**fake.driven, "d-late": {**permission(), "pending": None}}
            await until(pilot, lambda: "r-mursu-d-late" in app.sessions)
            await pilot.pause(0.1)
            assert getattr(app.focused, "session_id", None) == "r-mursu-d-new" and app._opening == {}
        await fake.server.close()
    asyncio.run(go())


def test_n_in_another_machines_space_starts_nothing_here_when_its_agentlens_cant(projects, isolated_home, tmp_path):
    fake = FakeMachine(driving=False)  # `link` reading its sessions, with no agentlens running there
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1")}
    app = viewer(projects, isolated_home, fake, coordinator=True)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: "r-mursu-term-1" in app.sessions)
            app._set_space("machine:mursu")
            app.action_new_session()
            await pilot.pause()
            assert not isinstance(app.screen, NewSessionScreen) and app.driven == {} and fake.told == []
            assert any(n.title == "Can't start a session on mursu" and "wasn't running on mursu" in n.message
                       for n in app._notifications)
            app.action_new_goal()  # a goal's lead would run on this PC
            await pilot.pause()
            assert not isinstance(app.screen, NewSessionScreen) and app.driven == {}
            assert any(n.title == "Not on mursu" for n in app._notifications)
        await fake.server.close()
    asyncio.run(go())


def test_a_machine_says_when_a_session_cant_start_there():
    machine = remote.RemoteMachine(config_mod.Machine("mursu", "me@mursu"))
    assert "can't reach mursu" in machine.cannot_start()
    machine.handle({"type": "hello", "protocol": link.PROTOCOL, "machine": "mursu", "driving": False})
    assert "wasn't running on mursu" in machine.cannot_start()
    machine.handle({"type": "hello", "protocol": 1, "machine": "mursu", "driving": True})
    assert "too old" in machine.cannot_start()
    machine.handle({"type": "hello", "protocol": link.STARTS_SESSIONS, "machine": "mursu", "driving": True})
    assert machine.cannot_start() == ""
    assert machine.open_session("/home/me/src/demo", "go", [], "plan", None) is False  # nothing to send it on


def test_another_machines_usage_reading_and_spending_count_here(projects, isolated_home, tmp_path, monkeypatch):
    def no_claude(claude, timeout=60):
        raise RuntimeError("no Claude Code here")  # a check here would be newer, and its reading this one's

    monkeypatch.setattr("agentlens.usage.run_probe", no_claude)
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    now = datetime.now(timezone.utc)
    fake.usage = {"type": "usage", "at": now.isoformat(), "checked": now.isoformat(), "from": "mursu",
                  "notes": ["What's contributing to your limits usage?"],
                  "windows": [{"key": "five_hour", "used": 0.42, "resets_at": (now + timedelta(hours=2)).isoformat(),
                               "status": "allowed", "label": ""}]}
    app = viewer(projects, isolated_home, fake, budget_dollars=100.0, usage_minutes=5.0)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: "five_hour" in app.usage.windows and app.usage_from == "mursu")
            assert app.usage.windows["five_hour"].used == 0.42
            # The budget: this machine's share and what mursu says of its own. (`link` answers budget?, not the
            # app there, so the fake machine says it here.)
            app._local_spent = 10.0
            machine = app.machines["mursu"]
            machine.budget = {"type": "budget", "since": app.config.budget_since, "spent": 27.0,
                              "start": link._when(budget_mod.month_start(now, app.config.budget_since))}
            app._remote_budget(machine)
            budget = app.usage.windows["budget"]
            assert budget.detail == "$37/$100" and budget.label == "Budget (this PC + mursu)"
    asyncio.run(go())


def test_a_reading_from_another_machine_replaces_an_older_one_only(projects):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    now = datetime.now(timezone.utc)

    def reading(at, checked, used):
        return {"at": at.isoformat(), "checked": checked.isoformat(), "from": "mursu", "notes": [],
                "windows": [{"key": "five_hour", "used": used, "resets_at": (now + timedelta(hours=1)).isoformat()}]}

    app._adopt_usage(reading(now, now, 0.3), "mursu")
    assert app.usage.windows["five_hour"].used == 0.3 and app.usage_from == "mursu" and app._remote_checked == now
    app._adopt_usage(reading(now - timedelta(minutes=1), now - timedelta(minutes=1), 0.1), "mursu")
    assert app.usage.windows["five_hour"].used == 0.3  # older: not taken
    # A rate-limit event there since, on the same check: the window moves, the check stays mursu's.
    app._adopt_usage(reading(now + timedelta(seconds=30), now, 0.35), "mursu")
    assert app.usage.windows["five_hour"].used == 0.35 and app.usage.checked == now
    # This machine's own check, later, is its own.
    app._usage_ready([usage_mod.Window("five_hour", 0.4)], [], "", now + timedelta(minutes=1))
    assert app.usage_from == "" and app.usage.windows["five_hour"].used == 0.4


# This machine's end: its sessions and what's typed into them ---------------------------------------


async def read_message(reader, kind: str) -> dict:
    while True:
        message = json.loads(await asyncio.wait_for(reader.readline(), 5))
        if message.get("type") == kind:
            return message


def test_another_machine_sees_the_sessions_run_here_and_answers_them(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {
        "go": [("ask", "Bash", {"command": "make"}), reply("built"), done()],
        "next": [reply("on it"), done()],
    })

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="go")
            assert driven.state == PERMISSION
            await until(pilot, lambda: app.link is not None)
            reader, writer = await asyncio.open_connection("127.0.0.1", app.link.port, limit=link.LINE_LIMIT)
            writer.write(link.line({"type": "auth", "token": "wrong"}))
            assert await asyncio.wait_for(reader.readline(), 5) == b""  # not without the token
            info = json.loads((link.info_path()).read_text(encoding="utf-8"))
            reader, writer = await asyncio.open_connection("127.0.0.1", info["port"], limit=link.LINE_LIMIT)
            writer.write(link.line({"type": "auth", "token": info["token"]}))
            hello = await read_message(reader, "hello")
            assert hello["driving"] and hello["protocol"] == link.PROTOCOL
            wall = await read_message(reader, "wall")
            assert wall["driven"][driven.key]["pending"]["tool_name"] == "Bash"
            assert wall["set"][driven.key]["state"] == PERMISSION

            writer.write(link.line({"type": "answer", "key": driven.key, "number": 1}))
            await until(pilot, lambda: driven.state == WAITING)
            assert isinstance(fakes[0].decisions[0], PermissionResultAllow)
            writer.write(link.line({"type": "send", "key": driven.key, "text": "next", "images": []}))
            await until(pilot, lambda: "next" in fakes[0].sent and driven.events[-1].text == "on it")
            writer.write(link.line({"type": "send", "key": "d-gone", "text": "hello"}))
            notice = await read_message(reader, "notice")
            assert "isn't open" in notice["text"]
            writer.close()
    asyncio.run(go())


def test_a_goal_led_here_goes_across_with_its_sessions_and_a_session_in_none_as_before(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, Prefixes({
        "Split the parser": [reply("I'll plan it."), done()],
        "Do Parser.": [reply("Split it."), done()],
        "Parser (task 1) ended a turn": [reply("Good."), done()],
        "go": [reply("built"), done()],
        "keep going": [reply("Going on."), done()],
    }))
    app.config.coordinator, app.config.autopilot = True, "autonomous"

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            alone = await started(app, pilot, folder, prompt="go")
            lead = app.start_goal(str(folder), "Split the parser", "acceptEdits", "")
            await until(pilot, lambda: lead.state == WAITING)
            goal = app.coordinator.role(lead.key)[0]
            app.coordinator.add_tasks(goal, tasks("Parser", "CLI", after={"CLI": [1]}))
            app.coordinator.start_task(goal, 1)
            parser = next(d for d in app.driven.values() if d not in (lead, alone))
            await until(pilot, lambda: {lead.key, parser.key} <= set(app._link_wall()[1]))
            _, extras = app._link_wall()
            assert extras[lead.key]["goal"] == {
                "goal": goal.id, "name": goal.title, "label": app.coordinator.label(lead.key), "yours": False,
                "done": False, "tasks": [
                    {"id": 1, "title": "Parser", "status": RUNNING, "after": [], "report": "", "key": parser.key},
                    {"id": 2, "title": "CLI", "status": PLANNED, "after": [1], "report": "", "key": ""}]}
            assert extras[parser.key]["goal"] == {
                "goal": goal.id, "name": goal.title, "label": app.coordinator.label(parser.key), "yours": False,
                "task": {"id": 1, "title": "Parser", "status": RUNNING}}
            assert "goal" not in extras[alone.key]  # an agentlens from before reads it as it always has
            # You write to the task's session: it's yours, there and so on the other wall.
            await until(pilot, lambda: any(e.text == "Split it." for e in parser.events))
            await parser.send("keep going")
            await until(pilot, lambda: app._link_wall()[1][parser.key]["goal"]["yours"])
    asyncio.run(go())


def test_a_session_another_machine_asks_for_starts_here(projects, tmp_path):
    app, folder, fakes = app_with_session(projects, tmp_path, {"go": [reply("on it"), done()]})

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: app.link is not None)
            reader, writer = await asyncio.open_connection("127.0.0.1", app.link.port, limit=link.LINE_LIMIT)
            writer.write(link.line({"type": "auth", "token": app.link.token}))
            await read_message(reader, "hello")
            writer.write(link.line({"type": "open", "cwd": str(tmp_path / "nowhere"), "prompt": "go", "images": [],
                                    "mode": "plan", "model": None}))
            notice = await read_message(reader, "notice")
            assert "No such folder" in notice["text"] and app.driven == {}
            # Nor a relative path, or the home of someone with none (which Linux's Path raises on): said, not dropped.
            for typed in ("repo", "~nobody-agentlens-knows/src"):
                writer.write(link.line({"type": "open", "cwd": typed, "prompt": "go", "images": [], "mode": "plan",
                                        "model": None}))
                notice = await read_message(reader, "notice")
                assert "No such folder" in notice["text"] and typed in notice["text"] and app.driven == {}

            writer.write(link.line({"type": "open", "cwd": str(folder), "prompt": "go", "images": [],
                                    "mode": "plan", "model": None}))
            await until(pilot, lambda: len(app.driven) == 1)
            [driven] = app.driven.values()
            assert Path(driven.cwd) == folder and driven.permission_mode == "plan"
            await until(pilot, lambda: driven.events and driven.events[-1].text == "on it")
            wall = await read_message(reader, "wall")
            while driven.key not in (wall.get("driven") or {}):
                wall = await read_message(reader, "wall")  # it's on the other machine's wall, typeable there

            # A mode this machine doesn't start sessions in isn't taken: its own default is.
            writer.write(link.line({"type": "open", "cwd": str(folder), "prompt": "", "images": [],
                                    "mode": "bypassPermissions", "model": None}))
            await until(pilot, lambda: len(app.driven) == 2)
            [second] = [d for d in app.driven.values() if d is not driven]
            assert second.permission_mode == app.config.default_mode
            writer.close()
    asyncio.run(go())


def test_this_machines_wall_leaves_out_other_machines_sessions(projects, isolated_home, tmp_path):
    """Two machines that show each other's: each passes on its own, or they'd go round and round."""
    fake = FakeMachine()
    fake.server.path = tmp_path / "link.json"
    fake.sessions = {"term-1": session("term-1")}
    app = viewer(projects, isolated_home, fake)

    async def go():
        await fake.server.start()
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: "r-mursu-term-1" in app.sessions)
            own, driven = app._link_wall()
            assert own == {} and driven == {}
    asyncio.run(go())


# `agentlens link`, as ssh runs it ------------------------------------------------------------------


class Collected:
    def __init__(self) -> None:
        self.lines: list[dict] = []
        self._buffer = b""

    def write(self, data: bytes) -> None:
        self._buffer += data
        while b"\n" in self._buffer:
            raw, self._buffer = self._buffer.split(b"\n", 1)
            self.lines.append(json.loads(raw))

    def flush(self) -> None:
        pass

    def of(self, kind: str) -> list[dict]:
        return [m for m in list(self.lines) if m.get("type") == kind]


def wait_for(condition, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("condition never became true")


def test_link_passes_lines_between_ssh_and_the_agentlens_running_here(tmp_path):
    told: list[dict] = []
    sessions = {"term-1": session("term-1")}
    server = link.LinkServer(link.Host(wall=lambda: (sessions, {}), usage=lambda: None,
                                       command=lambda m: told.append(m) or []), path=tmp_path / "link.json")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(server.start(), loop).result(5)
    read, write = os.pipe()
    out = Collected()
    runner = threading.Thread(target=link.run, kwargs={"stdin": os.fdopen(read, "rb"), "stdout": out,
                                                         "root": tmp_path / "projects", "path": tmp_path / "link.json"})
    runner.start()
    with os.fdopen(write, "wb") as stdin:
        wait_for(lambda: out.of("wall"))
        assert out.of("hello")[0]["driving"] and "term-1" in out.of("wall")[0]["set"]
        stdin.write(link.line({"type": "send", "key": "d-1", "text": "hi"}))
        stdin.write(link.line({"type": "budget?", "since": ""}))  # for link itself: the app isn't asked
        stdin.flush()
        wait_for(lambda: told and out.of("budget"))
        assert told == [{"type": "send", "key": "d-1", "text": "hi"}]
        assert out.of("budget")[0]["spent"] == 0
    runner.join(10)
    assert not runner.is_alive()
    asyncio.run_coroutine_threadsafe(server.close(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)


def test_with_no_agentlens_running_link_shows_the_open_sessions_to_read(tmp_path, monkeypatch, isolated_home):
    projects = tmp_path / "projects"
    write_jsonl(projects / "demo" / "s1.jsonl", common([human(0, "fix the build"), text(1, "Done.")], "s1"))
    monkeypatch.setattr("agentlens.live.open_sessions", lambda: [
        {"sessionId": "s1", "status": "idle", "name": "s1", "kind": "interactive", "cwd": "D:\\work\\demo",
         "startedAt": int(T0.timestamp() * 1000)}])
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))  # as it was, after: link may add claude's folder
    read, write = os.pipe()
    out = Collected()
    runner = threading.Thread(target=link.run, kwargs={"stdin": os.fdopen(read, "rb"), "stdout": out,
                                                         "root": projects, "path": tmp_path / "none.json"})
    runner.start()
    with os.fdopen(write, "wb") as stdin:
        wait_for(lambda: out.of("wall"))
        assert out.of("hello")[0]["driving"] is False
        wall = out.of("wall")[0]
        assert wall["set"]["s1"]["state"] == WAITING
        assert [row[2] for row in wall["feed"]["s1"][2]] == ["fix the build", "Done."]
        stdin.write(link.line({"type": "send", "key": "s1", "text": "hi"}))
        stdin.flush()
        wait_for(lambda: out.of("notice"))
        assert "can only be read" in out.of("notice")[0]["text"]
    runner.join(10)
    assert not runner.is_alive()


def test_link_finds_claude_where_its_installer_puts_it_though_ssh_left_that_off_path(tmp_path, monkeypatch):
    folder = tmp_path / ".local" / "bin"
    folder.mkdir(parents=True)
    claude = folder / ("claude.exe" if sys.platform == "win32" else "claude")
    claude.write_text("")
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "usr" / "bin"))  # what ssh's shell had, without your profile
    monkeypatch.chdir(tmp_path)
    link.find_claude(tmp_path)
    assert Path(shutil.which("claude") or "") == claude
    link.find_claude(tmp_path)  # on it once
    assert os.environ["PATH"].count(str(folder)) == 1


# The settings -----------------------------------------------------------------------------------------


def test_machines_come_from_the_settings_file():
    cfg = config_mod.parse({"machines": [
        {"name": "mursu", "ssh": "me@mursu.example.com", "command": "cd ~/src/agentlens && uv run agentlens link"},
        {"ssh": "me@build-box.example.com"},  # named after its host
        {"name": "no way there"},  # no ssh: left out
        {"name": "mursu", "ssh": "other"},  # a name taken: left out
        "nonsense",
    ]})
    assert cfg.machines == [
        config_mod.Machine("mursu", "me@mursu.example.com", "cd ~/src/agentlens && uv run agentlens link"),
        config_mod.Machine("build-box", "me@build-box.example.com", "agentlens link"),
    ]
    assert config_mod.parse({"machines": "mursu"}).machines == []


def test_why_a_connection_ended_reads_as_what_to_do():
    assert "too old" in remote.explain(["usage: agentlens ...", "agentlens: error: argument command: invalid choice: "
                                        "'link' (choose from 'watch', 'report')"])
    assert "command in the settings" in remote.explain(["bash: line 1: agentlens: command not found"])
    assert "with a key" in remote.explain(["me@mursu: Permission denied (publickey,password)."])
    assert remote.ssh_command("ssh", config_mod.Machine("m", "me@m"))[-2:] == ["me@m", "agentlens link"]
