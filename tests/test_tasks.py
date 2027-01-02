"""Another program on this computer handing agentlens a task and asking after it: `agentlens task`, and the app's end.
Its tools are in test_tasks_mcp. The worker is simulated (simulated_worker), and no Codex, Claude Code or model is
started. Every task, issue and path here is made up."""

import asyncio
import json
import re
import socket
import threading

import pytest
import yaml
from claude_agent_sdk import ResultMessage, SystemMessage
from simulated_worker import QUESTION, StandIn
from conftest import settings_filled
from test_driver import FakeClaude, until
from textual.widgets import Checkbox, Input, Static

from agentlens import cli, link, settings_file, tasks
from agentlens import config as config_mod
from agentlens import handoffs as handoffs_mod
from agentlens.driver import WAITING
from agentlens.handoffs import BLOCKED, CANCELLED, REVIEW, RUNNING


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "demo"
    (folder / ".git").mkdir(parents=True)  # all that's looked for: a task is done in a repository
    return folder


@pytest.fixture
def on(isolated_home, project):
    """Taking tasks is on in your settings, for the one project."""
    return config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", handoffs=True,
                                             handoff_projects=[str(project)]))


@pytest.fixture
def lens(on, isolated_home, project):
    """An agentlens that's open, with a simulated worker that takes a step when it's told."""
    with StandIn(isolated_home, [str(project)]) as stand_in:
        yield stand_in


def brief(folder, task_id="split-parser", **changes):
    made = {"version": 1, "task_id": task_id, "linear": "ABC-12", "repository": str(folder),
            "objective": "Split the parser from the CLI.", "criteria": ["The tests pass"], "constraints": [],
            "role": "coordinator", **changes}
    return {name: value for name, value in made.items() if value is not None}


def task(capsys, *args) -> tuple[int, dict]:
    """`agentlens task ... --json`, as a script runs it: its exit code and what it printed."""
    code = cli.main(["task", *map(str, args), "--json"])
    return code, json.loads(capsys.readouterr().out)


def submit(capsys, tmp_path, given, *args) -> tuple[int, dict]:
    file = tmp_path / "brief.json"
    file.write_text(json.dumps(given), encoding="utf-8")
    return task(capsys, "submit", file, *args)


# From a terminal, without Codex ----------------------------------------------------------------------


def test_a_task_from_brief_to_result_by_its_id_from_a_terminal(lens, project, tmp_path, capsys):
    code, said = submit(capsys, tmp_path, brief(project))
    assert code == 0 and said["new"] and (said["task"]["state"], said["task"]["worker"]) == (RUNNING, "claude")
    lens.step()  # the worker asks
    _, said = task(capsys, "status", "split-parser")
    assert said["task"]["state"] == BLOCKED and not said["task"]["has_result"]
    assert [(q["number"], q["text"], q["replied"]) for q in said["task"]["questions"]] == [(1, QUESTION, "")]
    code, said = task(capsys, "result", "split-parser")
    assert code == 1 and said["error"] == {
        "code": tasks.NO_RESULT,
        "message": f"split-parser is blocked, and has no result. Reply to question 1 first: {QUESTION}"}
    code, said = task(capsys, "reply", "split-parser", 1, "Yes, keep it.")
    assert code == 0 and said["task"]["state"] == RUNNING
    assert lens.worker.heard == [(lens.worker.panes["pane-1"],
                                  f"You asked: {QUESTION}\n\nThe answer: Yes, keep it.")]
    lens.step()  # and reports
    code, said = task(capsys, "result", "split-parser")
    assert code == 0 and said["task"]["state"] == REVIEW and said["result"]["summary"].endswith("Yes, keep it.")
    assert said["result"]["pull_request"] == "https://github.com/example/demo/pull/7"
    assert said["result"]["checks"] == [{"name": "pytest", "outcome": "41 passed"}]
    code, said = task(capsys, "cancel", "split-parser", "--why", "Not  needed")
    assert code == 0 and (said["task"]["state"], said["task"]["why"], said["was"]) == (CANCELLED, "Not needed", REVIEW)
    assert lens.worker.stopped == ["pane-1"] and len(lens.worker.panes) == 1  # one session, whatever was asked


def test_the_same_again_is_the_task_thats_there_and_changes_nothing(lens, project, tmp_path, capsys, isolated_home):
    assert submit(capsys, tmp_path, brief(project))[1]["new"]
    assert not submit(capsys, tmp_path, brief(project))[1]["new"]
    lens.step()
    code, said = submit(capsys, tmp_path, brief(project), "--caller", "another")  # whoever sends it, however it stands
    assert code == 0 and not said["new"]
    assert (said["task"]["state"], said["task"]["caller"]) == (BLOCKED, "command-line")
    task(capsys, "reply", "split-parser", 1, "Yes.")
    before = (isolated_home / "handoffs.json").read_bytes()
    assert task(capsys, "reply", "split-parser", 1, "Yes.")[0] == 0 and len(lens.worker.heard) == 1
    code, said = task(capsys, "reply", "split-parser", 1, "No.")
    assert code == 1 and said["error"] == {"code": tasks.REFUSED,
                                           "message": "Question 1 of split-parser has been answered: Yes."}
    code, said = submit(capsys, tmp_path, brief(project, objective="Something else."))
    assert code == 1 and said["error"]["code"] == tasks.REFUSED and "another objective" in said["error"]["message"]
    assert (isolated_home / "handoffs.json").read_bytes() == before
    task(capsys, "cancel", "split-parser", "--why", "Enough")
    code, said = task(capsys, "cancel", "split-parser", "--why", "Again")
    assert code == 0 and (said["was"], said["task"]["why"]) == (CANCELLED, "Enough")
    (project / ".git").rmdir()
    project.rmdir()  # even with its folder gone, it's the task that's there
    assert submit(capsys, tmp_path, brief(project))[1]["task"]["state"] == CANCELLED
    assert len(lens.worker.panes) == 1


def test_a_result_that_came_after_its_cancelled_says_so(lens, project, tmp_path, capsys):
    submit(capsys, tmp_path, brief(project))
    session = lens.worker.panes["pane-1"]
    task(capsys, "cancel", "split-parser")
    assert task(capsys, "result", "split-parser")[1]["error"]["code"] == tasks.NO_RESULT
    lens.worker.handoffs.finish("split-parser", session, {"summary": "Split anyway."})
    _, said = task(capsys, "result", "split-parser")
    assert said["task"]["state"] == CANCELLED and said["result"]["after_cancelled"]
    assert tasks.describe(said).startswith(
        "split-parser is cancelled, and this came after that. Its result:\nSplit anyway.")


def test_what_a_person_reads(lens, project, tmp_path, capsys):
    (tmp_path / "brief.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(brief(project)).encode())  # PowerShell's
    assert cli.main(["task", "submit", str(tmp_path / "brief.json")]) == 0
    said = capsys.readouterr().out
    assert said.startswith("agentlens has taken split-parser.\nsplit-parser is running.\n")
    lens.step()
    cli.main(["task", "status", "split-parser"])
    said = capsys.readouterr().out
    assert f"Question 1, waiting for a reply: {QUESTION}" in said
    assert f"Handed over by command-line, as coordinator, for ABC-12 in {project}. Done by: claude (the user's default)." in said
    assert cli.main(["task", "status", "other"]) == 1
    out, err = capsys.readouterr()
    assert (out, err) == ("", "No task called other has been handed over. Those that have: split-parser.\n")


@pytest.mark.parametrize("changes, code, says", [
    ({"criteria": None, "model": "opus"}, tasks.BAD_BRIEF, "a brief has no model; it has no criteria"),
    ({"version": 2}, tasks.BAD_BRIEF, "takes briefs of version 1"),
    ({"repository": "demo"}, tasks.BAD_BRIEF, "repository is the whole path of a folder"),
    ({"repository": "{project}/gone"}, tasks.BAD_BRIEF, "There's no folder"),
    ({"repository": "{project}/../other"}, tasks.NOT_A_PROJECT, "isn't in a project agentlens takes tasks for"),
    ({"repository": "{project}-2"}, tasks.NOT_A_PROJECT, "The user can add it in agentlens's settings"),
])
def test_a_brief_it_cant_take_says_what_to_do_and_leaves_nothing(lens, project, tmp_path, capsys, isolated_home,
                                                                changes, code, says):
    for folder in (tmp_path / "other", tmp_path / "demo-2"):
        folder.mkdir()
    given = {k: v.replace("{project}", project.as_posix()) if isinstance(v, str) else v for k, v in changes.items()}
    exit_code, said = submit(capsys, tmp_path, brief(project, **given))
    assert exit_code == 1 and said["error"]["code"] == code and says in said["error"]["message"]
    assert not (isolated_home / "handoffs.json").exists()


def test_a_file_that_isnt_a_brief(lens, tmp_path, capsys):
    assert "Couldn't read" in task(capsys, "submit", tmp_path / "none.json")[1]["error"]["message"]
    (tmp_path / "text.json").write_text("Split the parser", encoding="utf-8")
    assert "text.json isn't JSON" in task(capsys, "submit", tmp_path / "text.json")[1]["error"]["message"]
    assert not lens.asked


def test_a_task_in_a_project_thats_off_the_list_cant_be_asked_after_until_its_back(lens, project, tmp_path, capsys):
    (project / "parts").mkdir()
    assert submit(capsys, tmp_path, brief(project / "parts"))[0] == 0  # what's in a project is in it
    lens.projects.clear()
    for args in (("status", "split-parser"), ("result", "split-parser"), ("reply", "split-parser", 1, "Yes."),
                 ("cancel", "split-parser")):
        assert task(capsys, *args)[1]["error"]["code"] == tasks.NOT_A_PROJECT
    _, said = task(capsys, "status", "other")
    assert said["error"]["code"] == tasks.UNKNOWN and "split-parser" not in said["error"]["message"]
    lens.projects.append(str(project))
    assert task(capsys, "status", "split-parser")[1]["task"]["state"] == RUNNING


def test_only_whole_paths_are_projects(project):
    made = handoffs_mod.Brief.parse(brief(project))
    assert tasks._listed(made, [str(project.parent)]) and tasks._listed(made, ["gone", str(project)])
    for projects in ([], [""], ["."], ["demo"], [str(project / "parts")]):
        assert not tasks._listed(made, projects), projects


# Who asks, what they are to it, and who does it -----------------------------------------------------------


def test_who_asks_is_kept_apart_from_their_role_and_from_who_does_it(on, isolated_home, project, tmp_path, capsys):
    with StandIn(isolated_home, [str(project)], can=("claude", "codex")) as lens:  # should agentlens come to run both
        for task_id, caller, role, runtime, worker in (
                ("own", "codex", "coordinator", "codex", "codex"), ("other", "codex", "reviewer", "claude", "claude"),
                ("either", "codex", "coordinator", None, "claude"), ("claudes", "claude", "codex", "claude", "claude")):
            submit(capsys, tmp_path, brief(project, task_id, role=role, runtime=runtime), "--caller", caller)
            said = task(capsys, "status", task_id)[1]["task"]
            assert (said["caller"], said["role"], said["asked_for"], said["worker"]) == (
                caller, role, runtime or "", worker)
            task(capsys, "cancel", task_id)
            lens.worker.panes.clear()
    kept = handoffs_mod.load()[0]["own"]
    assert kept.caller == "codex" and not hasattr(kept.brief, "caller")


def test_a_record_from_before_callers_were_kept_still_loads(lens, project, isolated_home, tmp_path, capsys):
    submit(capsys, tmp_path, brief(project))
    file = isolated_home / "handoffs.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    assert data["handoffs"][0].pop("caller") == "command-line"
    del data["handoffs"][0]["picked"], data["handoffs"][0]["chosen_by"]
    file.write_text(json.dumps(data), encoding="utf-8")
    _, said = task(capsys, "status", "split-parser")
    assert said["task"]["caller"] == "" and "a program that gave no name" in tasks.describe(said)


# The connection -----------------------------------------------------------------------------------------


def connect(server: link.LinkServer, **auth):
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    sock.sendall(link.line({"type": "auth", "token": server.token, **auth}))
    return sock, sock.makefile("rb")


def test_a_program_with_tasks_gets_its_answers_and_never_the_wall(lens):
    sock, said = connect(lens.server, role=link.TASKS)
    with sock, said:
        assert json.loads(said.readline())["role"] == link.TASKS
        for message in ({"type": "send", "key": "pane-1", "text": "hello"}, {"op": "wall"}, {"op": "status"}):
            sock.sendall(b"not json\n" + link.line(message))
            assert json.loads(said.readline())["ok"] is False
        sock.settimeout(4 * link.TICK)  # the wall would have come by now
        with pytest.raises(TimeoutError):
            said.readline()
    assert lens.wall_asked == 0 and lens.server.clients == 0


def test_a_role_it_doesnt_know_or_a_wrong_token_gets_nothing(lens):
    for auth in ({"role": "somebody"}, {"role": link.TASKS, "token": "guess"}, {"token": "guess"}):
        sock, said = connect(lens.server, **auth)
        with sock, said:
            assert said.readline() == b""
    assert lens.wall_asked == 0 and not lens.asked


def test_another_machines_link_cant_hand_tasks_over(lens, project):
    sock, said = connect(lens.server)  # as `agentlens link` signs in, for the machine at its other end
    with sock, said:
        assert "role" not in json.loads(said.readline())
        sock.sendall(link.line({"type": "task", "op": "submit", "brief": brief(project)}))
        sock.settimeout(4 * link.TICK)
        with pytest.raises(TimeoutError):
            said.readline()
    assert not lens.asked


def test_an_older_agentlens_that_sends_its_wall_to_anyone_is_told_apart(on, isolated_home, capsys):
    server = socket.create_server(("127.0.0.1", 0))
    link.write_info(isolated_home / "link.json", {"port": server.getsockname()[1], "token": "t"})

    def older():
        sock, _ = server.accept()
        with sock:
            sock.makefile("rb").readline()
            sock.sendall(link.line({"type": "hello", "protocol": 1, "machine": "m", "driving": True}))

    threading.Thread(target=older, daemon=True).start()
    code, said = task(capsys, "status", "split-parser")
    server.close()
    assert code == 1 and said["error"] == {"code": tasks.UNAVAILABLE, "message": tasks.OLDER}


def test_with_agentlens_closed_or_gone_it_says_to_open_it(on, isolated_home, capsys):
    assert task(capsys, "status", "split-parser")[1]["error"] == {"code": tasks.UNAVAILABLE, "message": tasks.NOT_OPEN}
    with socket.create_server(("127.0.0.1", 0)) as gone:
        port = gone.getsockname()[1]
    link.write_info(isolated_home / "link.json", {"port": port, "token": "t"})  # it was stopped, and left this behind
    assert task(capsys, "status", "split-parser")[1]["error"]["code"] == tasks.UNAVAILABLE


def test_what_goes_wrong_in_agentlens_is_answered_and_kept_in_its_crash_log(lens, capsys, isolated_home, monkeypatch):
    (isolated_home / "handoffs.json").write_text('{"version": 9, "handoffs": []}', encoding="utf-8")
    said = task(capsys, "status", "split-parser")[1]["error"]
    assert said["code"] == tasks.REFUSED and "from another version of agentlens" in said["message"]

    def broken(*_):
        raise RuntimeError("a bug")

    monkeypatch.setattr(lens.worker.handoffs, "get", broken)
    said = task(capsys, "status", "split-parser")[1]["error"]
    assert said["code"] == tasks.REFUSED and "agentlens hit an error (RuntimeError)" in said["message"]
    assert "a bug" in (isolated_home / "crash.log").read_text(encoding="utf-8")


# Off, and what can turn it on --------------------------------------------------------------------------------


def test_off_nothing_is_asked_whatever_a_project_says(isolated_home, project, tmp_path, capsys, monkeypatch):
    assert config_mod.Config().handoffs is False and config_mod.Config().handoff_projects == []
    (project / ".agentlens").mkdir()
    for file in (project / ".agentlens" / "config.yaml", project / "config.yaml"):
        file.write_text(yaml.safe_dump({"handoffs": True, "handoff_projects": [str(project)]}), encoding="utf-8")
    monkeypatch.chdir(project)
    with StandIn(isolated_home, [str(project)]) as lens:
        code, said = submit(capsys, tmp_path, brief(project))
        assert code == 1 and said["error"] == {"code": tasks.OFF, "message": tasks.TURN_ON}
        assert not lens.asked
        # A program that asks anyway, or that a project gives another home: agentlens's own settings count.
        lens.on = False
        other = tmp_path / "home-a-project-set"
        config_mod.save(config_mod.Config(path=other / "config.yaml", handoffs=True, handoff_projects=[str(project)]))
        link.write_info(other / "link.json", json.loads((isolated_home / "link.json").read_text(encoding="utf-8")))
        monkeypatch.setenv("AGENTLENS_HOME", str(other))
        assert submit(capsys, tmp_path, brief(project))[1]["error"] == {"code": tasks.OFF, "message": tasks.TURN_ON}
        assert len(lens.asked) == 1
    assert not list(isolated_home.glob("*handoffs*"))


def test_the_help_has_it_only_once_its_on(isolated_home, capsys):
    def listed() -> bool:
        with pytest.raises(SystemExit):
            cli.main(["--help"])
        return re.search(r"^    task ", capsys.readouterr().out, re.M) is not None

    assert not listed()
    config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", handoffs=True))
    assert listed() and tasks.turned_on()
    (isolated_home / "config.yaml").write_text("handoffs: [true", encoding="utf-8")
    assert not tasks.turned_on()  # one it can't read turns nothing on


def test_none_of_its_settings_is_in_an_export_and_an_import_sets_none(tmp_path, project):
    mine = config_mod.Config(handoffs=True, handoff_projects=[str(project)], handoff_worker="codex",
                             handoff_workers={str(project): "codex"}, handoff_turns=10)
    exported = settings_file.export(mine, tmp_path / "export.yaml")
    said = exported.read_text(encoding="utf-8")
    assert "handoff" not in said
    exported.write_text(said.replace("settings:", "settings:\n  handoffs: true\n  handoff_projects: ['C:/']\n"
                                     "  handoff_worker: codex\n  handoff_workers: {'C:/': codex}\n  handoff_turns: 1",
                                     1), encoding="utf-8")
    assert not [name for name in settings_file.read(exported).changes(config_mod.Config()) if "handoff" in name]


def test_the_projects_as_the_settings_file_may_have_them():
    def read(value):
        return config_mod.parse({"handoff_projects": value}).handoff_projects

    assert read(["D:/work/demo", " D:/work/demo ", "", 3, None, "D:/b c"]) == ["D:/work/demo", "D:/b c"]
    assert read('"D:/work/demo"; D:/other;') == ["D:/work/demo", "D:/other"]
    assert read(None) == read(True) == read({"D:/work": 1}) == []


# In the app ------------------------------------------------------------------------------------------------


class Claude(FakeClaude):
    """Says it's done to whatever it's sent."""

    async def connect(self):
        self.session_id = self.options.session_id or self.options.resume or "sess-42"
        await self.queue.put(SystemMessage("init", {"session_id": self.session_id}))

    async def query(self, prompt):
        self.sent.append(prompt)
        await self.queue.put(ResultMessage("success", 10, 10, False, 1, self.session_id, total_cost_usd=0.01))


def drive(projects, steps, **settings):
    """agentlens itself, open with its end of the connection, over a stand-in for Claude Code. What it started, and
    what it told you."""
    from agentlens.tui import AgentlensApp

    config_mod.save(config_mod.Config(path=config_mod.config_path(), usage_minutes=0, cli_path="claude", **settings))
    started, notes = [], []

    def factory(options):
        started.append(Claude(options, {}))
        return started[-1]

    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    app.client_factory = factory

    async def go():
        async with app.run_test(size=(160, 60)) as pilot:
            app.notify = lambda message, **kw: notes.append((kw.pop("title", ""), str(message), kw))
            await until(pilot, lambda: app.link is not None)
            await steps(app, pilot, started)

    asyncio.run(go())
    return started, notes


async def ask(op, caller="codex", **given) -> dict:
    """As another program does it, while agentlens goes on."""
    try:
        return await asyncio.to_thread(tasks.ask, op, caller, **given)
    except tasks.TaskError as e:
        return {"error": e.code}


def test_handing_one_over_starts_its_session_once_and_no_lead_nor_any_for_asking_after_it(projects, project):
    async def steps(app, pilot, started):
        said = await ask("submit", brief=brief(project))
        assert said["new"] and (said["task"]["state"], said["task"]["waiting_on"]) == (RUNNING, "")
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)
        for _ in range(3):
            await ask("status", task_id="split-parser")
        assert not (await ask("submit", brief=brief(project)))["new"]
        await pilot.pause(0.2)
        assert list(app.driven.values()) == [worker] and not app.coordinator.lead_keys
        (goal,) = app.coordinator.goals.values()  # it's on the coordinator's board, in a goal with no lead
        assert goal.lead_session_id == "" and [t.status for t in goal.tasks] == ["running"]
        assert (await ask("cancel", task_id="split-parser", why="Enough"))["was"] == RUNNING
        await ask("cancel", task_id="split-parser")
        assert list(app.driven.values()) == [worker]  # yours now

    started, notes = drive(projects, steps, handoffs=True, handoff_projects=[str(project)], coordinator=True,
                           autopilot="autonomous")
    assert [len(s.sent) for s in started] == [1]  # nor did autopilot answer it
    assert [note[:2] for note in notes] == [
        ("A task was handed over", "codex handed over split-parser, for ABC-12. Claude Code is on it, your default."),
        ("A task was cancelled", "codex cancelled split-parser, which was running.")]
    assert all(kw["markup"] is False for *_, kw in notes)  # another program's words


def test_a_session_at_work_asks_and_the_program_that_handed_it_over_answers(projects, project):
    async def steps(app, pilot, started):
        await ask("submit", brief=brief(project))
        (worker,) = app.driven.values()
        session = worker.session_id or worker.new_id
        await until(pilot, lambda: worker.state == WAITING)
        app.handoffs.ask("split-parser", session, QUESTION)
        said = await ask("status", task_id="split-parser")
        assert said["task"]["state"] == BLOCKED and said["task"]["worker"] == "claude"
        assert session not in json.dumps(said)
        await ask("reply", task_id="split-parser", number=1, text="Yes.")
        await until(pilot, lambda: len(started[0].sent) == 2)
        assert started[0].sent[1].startswith(f"You asked: {QUESTION}\n\nThe answer: Yes.")
        app.handoffs.finish("split-parser", session, {"summary": "Split."})
        assert (await ask("result", task_id="split-parser"))["result"]["summary"] == "Split."
        assert len(app.driven) == len(started) == 1

    drive(projects, steps, handoffs=True, handoff_projects=[str(project)])


def test_off_the_app_turns_every_request_down_and_makes_nothing(projects, project, isolated_home, monkeypatch):
    async def steps(app, pilot, started):
        given = {"brief": brief(project), "task_id": "split-parser", "number": 1, "text": "Yes."}
        monkeypatch.setattr(tasks, "turned_on", lambda: True)  # a program that asks whatever the settings say
        for op in tasks.OPS:
            assert await ask(op, **given) == {"error": tasks.OFF}
        assert not list(isolated_home.glob("*handoffs*")) and not app.coordinator.goals
        app.change_setting("handoff_projects", [str(project)])
        app.change_setting("handoffs", True)
        assert (await ask("submit", **given))["new"]
        app.change_setting("handoffs", False)
        assert await ask("status", **given) == {"error": tasks.OFF}

    started, notes = drive(projects, steps, coordinator=True)
    assert len(started) == 1 and [title for title, *_ in notes] == ["A task was handed over"]  # only while it was on


def test_the_settings_turn_it_on_for_the_projects_you_pick(projects, project):
    async def steps(app, pilot, started):
        app.action_settings()
        await until(pilot, lambda: settings_filled(app))
        screen = app.screen
        screen.open_topic("programs")
        box, own = screen.query_one("#set-handoffs", Checkbox), screen.query_one("#set-handoff-own")
        note = screen.query_one("#set-handoff-note", Static)
        assert not box.value and not own.display
        box.value = True
        await until(pilot, lambda: app.config.handoffs and own.display and app.handoffs is not None)
        assert str(note.content).startswith("No projects yet, so every task is turned down")
        assert await ask("submit", brief=brief(project)) == {"error": tasks.NOT_A_PROJECT}
        typed = screen.query_one("#set-handoff-projects", Input)
        typed.focus()
        typed.value = f"{project}; {project}; {project / 'gone'}"
        await pilot.pause(0.1)
        assert app.config.handoff_projects == []  # not at every letter
        await pilot.press("enter")
        await until(pilot, lambda: app.config.handoff_projects == [str(project), str(project / "gone")])
        assert str(note.content).startswith(f"There's no folder {project / 'gone'} on this PC.")
        assert (await ask("submit", brief=brief(project)))["new"]
        screen._add_handoff_project()
        await until(pilot, lambda: bool(app.screen.query("#folder-tree")))
        app.screen.dismiss(str(project.parent))
        await until(pilot, lambda: app.config.handoff_projects[-1] == str(project.parent))
        saved = config_mod.load(app.config.path)
        assert saved.handoffs and saved.handoff_projects == [str(project), str(project / "gone"), str(project.parent)]
        box.value = False
        await until(pilot, lambda: not app.config.handoffs and not own.display and app.handoffs is None)
        assert await ask("status", task_id="split-parser") == {"error": tasks.OFF}

    drive(projects, steps)
