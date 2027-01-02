"""A goal's tasks in another program than its lead's: who picks it, whose usage holds it up, what the lead gets to read, and
the stop before a push. First the board alone, then agentlens itself over stand-ins for Claude Code and Codex, and the real
Codex on a scripted model (real_codex.py). No sign-in, no plan, nothing of ~/.codex. Every task is made up."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from codex_records import FakeServer
from real_codex import LOOSE, PUSH, RealCodex, call, needs_codex, run
from conftest import settings_filled
from test_codex_panes import StandIn
from test_codex_tasks import Tries, _Nothing, _passing_flags, messages
from test_coordinator import Panes, said, tasks
from textual.widgets import Select, Static

from agentlens import config as config_mod
from agentlens import coordinator, providers, workers
from agentlens.adapters import codex as codex_mod
from agentlens.adapters.codex import Codex
from agentlens.coordinator import COORDINATOR, DONE, NOTE, PLANNED, RUNNING, TELL
from agentlens.driver import PAUSED, PERMISSION, WAITING
from agentlens.engines.codex import AppServerClient
from agentlens.usage import Window

LATER = timedelta(seconds=1)


class Two(Panes):
    """The board's panes, with Codex beside Claude Code."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.windows: dict[str, float] = {}
        self.offers = {"claude": ["default", "opus"], "codex": ["gpt-6.3-astra", "gpt-6-luna"]}
        self.cant = ""
        self.where: dict[int, str] = {}

    def open_task(self, goal, task, first, model):
        self.where[task.id] = task.program
        return super().open_task(goal, task, first, model)

    def board(self, tmp_path, *titles, programs=("codex",)):
        c, goal = self.coordinator(tmp_path)
        c.programs, c.cannot = lambda: list(programs), lambda program: self.cant
        c.usage, c.models = lambda program: self.windows.get(program), lambda program: self.offers[program]
        c.add_tasks(goal, tasks(*titles))
        return c, goal

    def started(self, c, goal, number, program=None):
        """The task's session, with its tools as the app gives them."""
        assert "Started" in said(c.start_task(goal, number, None, program)), said(c.start_task(goal, number, None, program))
        c.link(f"k{number}", goal, goal.task(number))
        return c.tell_tool(f"k{number}")


def tell(tool, message):
    return said(asyncio.run(tool.handler({"message": message})))


# Who picks it, and whose usage ------------------------------------------------------------------------------------


def test_a_task_is_claude_codes_unless_the_lead_says_another_you_allow(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser", "Docs", "CLI")
    assert said(c.start_task(goal, 1)).startswith("Started task 1, Parser. ")
    assert said(c.start_task(goal, 2, None, "Codex")).startswith("Started task 2, Docs, in Codex. ")
    assert panes.where == {1: "claude", 2: "codex"}
    refused = c.start_task(goal, 3, None, "gemini")
    assert refused["is_error"] and "only in Claude Code and Codex" in said(refused) and "ask_you" in said(refused)
    for n in (1, 2):
        c.link(f"k{n}", goal, goal.task(n))
    assert "2. Docs [running, in Codex]" in c.board(goal) and "1. Parser [running]" in c.board(goal)
    c.programs = lambda: []  # not allowed any more
    assert "only in Claude Code." in said(c.start_task(goal, 3, None, "codex")) and 3 not in panes.where


def test_each_programs_own_window_holds_up_its_tasks_and_none_moves_by_itself(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser", "Docs", "CLI")
    panes.windows = {"claude": 0.95, "codex": 0.2}
    assert "95% of their five-hour window" in said(c.start_task(goal, 1))
    refused = c.start_task(goal, 1, None, "codex")  # the lead doesn't get round that by moving it
    assert refused["is_error"] and "only the user can move it" in said(refused)
    assert "in Codex" in said(c.start_task(goal, 2, None, "codex"))
    panes.windows = {"claude": 0.2, "codex": 0.8}
    assert "80% of their Codex five-hour window" in said(c.start_task(goal, 3, None, "codex"))
    assert "80% of their Codex" in said(c.start_task(goal, 3))  # left out, it's still Codex's
    assert "only the user can move it" in said(c.start_task(goal, 3, None, "claude")) and set(panes.where) == {2}
    # It's kept over a restart, and your word to the lead moves it.
    assert coordinator.load(tmp_path / "goals.json")[goal.id].task(3).program == "codex"
    panes.yours["lead"] = datetime.now(timezone.utc) + LATER
    assert "Started task 3, CLI. " in said(c.start_task(goal, 3, None, "claude"))
    panes.windows = {}  # not known: as with Claude Code, it isn't held up
    assert "Started task 1, Parser, in Codex" in said(c.start_task(goal, 1, None, "codex"))


def test_a_program_that_cant_take_it_leaves_it_for_you(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser")
    panes.cant = "Codex isn't installed."
    refused = c.start_task(goal, 1, None, "codex")
    assert refused["is_error"] and said(refused).startswith("Codex isn't installed. Tell the user")
    assert goal.task(1).status == PLANNED and goal.started == 0
    assert "only the user" in said(c.start_task(goal, 1, None, "claude"))


def test_its_model_is_one_of_its_own_programs(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser", "Docs", "CLI")
    refused = said(c.start_task(goal, 1, "opus", "codex"))
    assert refused.startswith("Codex offers no model called opus. It offers gpt-6.3-astra and gpt-6-luna")
    assert "Claude Code offers no model called gpt-6-luna" in said(c.start_task(goal, 1, "gpt-6-luna"))
    assert "in Codex, on gpt-6-luna" in said(c.start_task(goal, 1, "GPT-6-Luna", "codex"))
    assert "in Codex. " in said(c.start_task(goal, 2, None, "codex"))
    panes.offers["codex"] = []  # it hasn't said yet: the name goes as it's given
    assert "on gpt-7" in said(c.start_task(goal, 3, "gpt-7", "codex"))
    assert panes.on == {1: "gpt-6-luna", 2: None, 3: "gpt-7"}


def test_without_it_the_lead_and_the_file_are_as_before(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser", programs=())
    start = next(t for t in c.lead_tools(goal).tools if t.name == "start_task")
    assert set(start.input_schema["properties"]) == {"task", "model"}
    assert start.input_schema["properties"]["model"]["description"].endswith("Left out: Claude Code's default")
    assert coordinator.lead_instructions(False, []) == [] and "five-hour usage. The" in c.board(goal)
    panes.started(c, goal, 1)
    (row,) = json.loads((tmp_path / "goals.json").read_text(encoding="utf-8"))
    assert not {"runtime", "settled"} & set(row["tasks"][0])  # an agentlens from before reads it
    c.programs = lambda: ["codex"]
    start = next(t for t in c.lead_tools(goal).tools if t.name == "start_task")
    assert start.input_schema["properties"]["program"]["enum"] == ["claude", "codex"]
    (told,) = coordinator.lead_instructions(False, ["codex"])
    assert "run in Codex too" in told and "worktree" not in told


# What the lead reads ------------------------------------------------------------------------------------------------


def test_the_lead_gets_what_a_codex_session_writes_to_it_never_its_reply(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser", "Docs")
    tool = panes.started(c, goal, 1, "codex")
    assert "goes as your turn ends" in tell(tool, "Split it. Tests pass.")
    assert c.turn_ended("k1", False, "PRIVATE reply") == (True, "the coordinator is reading this")
    sent = panes.sent[-1][1]
    assert "Split it. Tests pass." in sent and "PRIVATE" not in sent
    c.message_task(goal, 1, "Go on")
    c.turn_ended("k1", False, "PRIVATE again")  # it wrote nothing: what it wrote before isn't sent again
    sent = panes.sent[-1][1]
    assert "It wrote you nothing" in sent and "runs in Codex" in sent and "PRIVATE" not in sent and "Split it" not in sent
    c.turn_ended("k1", False, "PRIVATE, cut", "Codex exited", cut_off=True)
    assert "stopped mid-turn: Codex exited" in panes.sent[-1][1] and "PRIVATE" not in panes.sent[-1][1]
    # A turn of yours is yours: what it wrote in it doesn't reach the lead, then or later.
    tell(tool, "What the user said")
    count = len(panes.sent)
    assert c.turn_ended("k1", True, "PRIVATE") is None and len(panes.sent) <= count + 1
    c.turn_ended("k1", False, "PRIVATE")
    assert not any("What the user said" in text or "PRIVATE" in text for _, text, _, _ in panes.sent)
    assert "too long" in tell(tool, "x" * (coordinator.REPLY_CHARS + 1)) and "Say what" in tell(tool, " ")
    # Claude Code's replies reach it as they always have.
    panes.started(c, goal, 2)
    c.turn_ended("k2", False, "Docs written.")
    assert "Docs written." in panes.sent[-1][1]


def test_in_a_debate_between_programs_each_reads_only_what_was_written_for_it(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "One", "Two", "Three")
    tools = {1: panes.started(c, goal, 1, "codex"), 2: panes.started(c, goal, 2)}
    assert "only in a debate" in tools[2].description and "only in a debate" not in tools[1].description
    panes.started(c, goal, 3)
    c._told.pop("k3")  # it started before you let goals use Codex
    for n in (1, 2, 3):
        c.turn_ended(f"k{n}", False, "Ready.")
    assert "Task 3 can't debate" in said(c.debate(goal, [1, 3], 1, "Which cache?"))
    panes.windows = {"codex": 0.9}
    assert "90% of their Codex five-hour window" in said(c.debate(goal, [1, 2], 1, "Which cache?"))
    panes.windows = {}
    assert "are debating it" in said(c.debate(goal, [1, 2], 1, "Which cache?"))
    assert all(TELL in text for _, text, _, _ in panes.sent[-2:])
    tell(tools[1], "Redis."), tell(tools[2], "In memory.")
    c.turn_ended("k1", False, "PRIVATE one")
    c.turn_ended("k2", False, "PRIVATE two")
    passed = {key: text for key, text, _, _ in panes.sent[-2:]}
    assert "In memory." in passed["k1"] and "Redis." in passed["k2"]
    tell(tools[1], "Agreed: in memory.")
    c.turn_ended("k1", False, "PRIVATE one")
    c.turn_ended("k2", False, "PRIVATE two")
    over = panes.sent[-1]
    assert over[0] == "lead" and "Agreed: in memory." in over[1] and "without writing anything for the others" in over[1]
    assert not any("PRIVATE" in text for _, text, _, _ in panes.sent)


def test_one_that_never_started_is_planned_again_for_the_same_program(tmp_path):
    panes = Two()
    c, goal = panes.board(tmp_path, "Parser")
    panes.started(c, goal, 1, "codex")
    c.never_started("k1", "Couldn't start Codex: another hook.")
    task = goal.task(1)
    assert (task.status, task.program, c.role("k1")) == (PLANNED, "codex", None)
    key, text, _, _ = panes.sent[-1]
    assert key == "lead" and "didn't start in Codex: Couldn't start Codex: another hook. It was told nothing" in text
    sent = len(panes.sent)
    c.never_started("k1", "again")  # told once
    assert len(panes.sent) == sent and "only the user can move it" in said(c.start_task(goal, 1, None, "claude"))
    panes.started(c, goal, 1)
    c.got_id("k1", "codex-thr")
    c.never_started("k1", "It stopped")
    assert "It may have begun on its brief" in panes.sent[-1][1] and task.session_id == ""


# agentlens itself -----------------------------------------------------------------------------------------------------

ON = {"providers": ["claude", "codex"], "drive": ["codex"], "goal_programs": ["codex"], "coordinator": True, "handoffs": False,
      "codex_path": "codex", "autopilot": "autonomous"}


class Goal(Tries):
    """A goal there, whose lead's tools are called as it would."""

    async def begin(self, *titles) -> None:
        self.lead = self.app.start_goal(str(self.repo), "Split the parser", "default", "")
        await self.until(lambda: self.lead.state == WAITING)
        await self.tool("add_tasks", tasks=tasks(*titles))

    async def tool(self, name, **given) -> str:
        (tool,) = [t for t in self.lead.toolset.tools if t.name == name]
        return said(await tool.handler(given))

    @property
    def goal(self):
        return next(iter(self.app.coordinator.goals.values()))

    def pane(self, number):
        key = self.app.coordinator.key_of(self.goal, self.goal.task(number))
        return self.app.driven.get(key)

    def heard(self) -> list[str]:
        """What the lead's Claude Code was sent."""
        return [text for fake in self.fakes for text in fake.sent]

    async def until(self, condition, seconds=10):
        for _ in range(seconds * 20):
            await asyncio.sleep(0.05)
            if condition():
                return
        raise AssertionError([(d.title, d.state, d.detail, d.events[-3:]) for d in self.app.driven.values()])


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "demo"
    (folder / ".git").mkdir(parents=True)
    return folder


class Lists(_Nothing):
    def models(self):
        return ["gpt-stand-in", "gpt-other"]


@pytest.fixture
def going(projects, repo, tmp_path, monkeypatch):
    def make(script=None, **settings):
        at = Goal(projects, repo, monkeypatch, [], {**ON, **settings})
        if script is not None:
            at.stand_in = StandIn(tmp_path, **script)
            at.codex(_passing_flags(at.stand_in))
        at.app.reader_factories["codex"] = lambda program: Lists()
        return at
    return make


def brief(title: str) -> str:
    return (f"Do {title}.\n\nThis is one task of a goal that agentlens's coordinator runs for the user, with other sessions "
            "working on the rest at the same time: keep your changes apart from theirs, the way this repository does it. "
            f"When you're done, say what you did and how you checked it.\n\n{NOTE}")


def writes(message: str) -> dict:
    return {"call": TELL, "given": {"message": message}}


def test_a_goal_with_a_task_in_codex_from_start_to_done(going):
    at = going({"turns": {brief("Parser"): [{"run": "git commit -m 'Split it'"}, writes("Split, 41 tests pass.")],
                          f"Deliver it.\n\n{NOTE}": [{"ask": PUSH}, writes("Delivered.")]}})

    async def steps():
        await at.begin("Parser", "Docs")
        await at.until(lambda: at.app._models_of("codex") == ["gpt-stand-in", "gpt-other"])
        assert "It offers gpt-stand-in and gpt-other" in await at.tool("start_task", task=1, model="opus", program="codex")
        assert "in Codex, on gpt-other" in await at.tool("start_task", task=1, model="gpt-other", program="codex")
        assert (await at.tool("start_task", task=2)).startswith("Started task 2, Docs. ")
        await at.until(lambda: any("Split, 41 tests pass." in text for text in at.heard()))
        codex, claude = at.pane(1), at.pane(2)
        assert (codex.provider, claude.provider) == ("codex", "claude")
        assert codex.always_yours is workers.delivery and claude.always_yours is None  # Claude Code's as they were
        (started,) = at.stand_in.asked("thread/start", 1)
        assert started["model"] == "gpt-other" and "only what you write with tell_goal" in started["developerInstructions"]
        assert workers.INSTRUCTIONS not in started["developerInstructions"]
        assert at.goal.task(1).session_id == "codex-thr-new" and codex.events[0].tag == COORDINATOR
        # Autonomous, and the lead tells it to deliver, but not by the field that is its go-ahead (test_goal_deliver.py).
        assert at.app.config.autopilot == "autonomous"
        await at.tool("message_task", task=1, message="Deliver it.")
        await at.until(lambda: codex.state == PERMISSION)
        assert codex.pending.always_yours == workers.DELIVERS and codex.pending.summary == PUSH
        codex.allow()
        await at.until(lambda: any("Delivered." in text for text in at.heard()))
        # Its replies, which the stand-in gives for each tool too, never went to Claude.
        mine = {e.text for e in codex.events if e.kind == "claude"}
        assert mine and not any(reply in text for reply in mine for text in at.heard())
        assert messages(at.stand_in) == [brief("Parser"), f"Deliver it.\n\n{NOTE}"]
        await at.tool("finish_task", task=1, report="merged")
        await at.until(lambda: codex.key not in at.app.driven)
        await at.tool("finish_task", task=2, report="written")
        await at.tool("goal_done", summary="All done")
        assert at.goal.done and {t.status for t in at.goal.tasks} == {DONE}
        await at.close()

    at.run(steps)


def test_one_whose_stop_isnt_in_force_isnt_started_and_the_lead_hears_why(going):
    at = going({"hook": {"enabled": False}})

    async def steps():
        await at.begin("Parser")
        await at.tool("start_task", task=1, program="codex")
        await at.until(lambda: any("didn't start in Codex" in text for text in at.heard()))
        (text,) = [text for text in at.heard() if "didn't start" in text]
        assert "couldn't make sure that a push would stop" in text and "told nothing" in text
        assert messages(at.stand_in) == [] and at.goal.task(1).status == PLANNED
        assert "only the user can move it" in await at.tool("start_task", task=1, program="claude")
        at.app.link, link = None, at.app.link
        assert "couldn't listen there" in await at.tool("start_task", task=1)
        at.app.link = link
        await at.close()

    at.run(steps)


def test_codexs_own_window_is_the_one_that_holds_it_up(going):
    at = going({})

    async def steps():
        await at.begin("Parser", "Docs")
        now = datetime.now(timezone.utc)
        at.app._rate_limit_seen([Window("five_hour", 0.85, now + timedelta(hours=1))], "codex")  # with the meter off too
        assert "85% of their Codex five-hour window" in await at.tool("start_task", task=1, program="codex")
        assert "Started task 2" in await at.tool("start_task", task=2)
        at.app._rate_limit_seen([Window("five_hour", 0.85, now - timedelta(minutes=1))], "codex")  # it has reset since
        at.app._rate_limit_seen([Window("five_hour", 0.95, now + timedelta(hours=1))])  # Claude Code's
        assert "Started task 1, Parser, in Codex" in await at.tool("start_task", task=1)
        await at.close()

    at.run(steps)


def test_after_a_restart_it_goes_on_in_codex_with_the_stop_whatever_the_setting_says_then(going):
    first = going({"turns": {brief("Parser"): [{"hang": True}]}})

    async def until_it_works():
        await first.begin("Parser")
        await first.tool("start_task", task=1, program="codex")
        await first.until(lambda: first.pane(1).in_turn and first.pane(1).remembered)
        await first.until(lambda: first.lead.remembered)

    first.run(until_it_works)
    first.stand_in.script.unlink()
    config = config_mod.load()
    config.goal_programs = []
    config_mod.save(config)
    at = going({"turns": {f"Go on.\n\n{NOTE}": [{"ask": PUSH}, writes("Done.")]}})

    async def steps():
        await at.until(lambda: len(at.app.coordinator.goals) == 1 and at.pane(1) is not None)
        codex = at.pane(1)
        assert codex.state == PAUSED and codex.provider == "codex" and at.goal.task(1).status == RUNNING
        at.app.coordinator.message_task(at.goal, 1, "Go on.")
        await at.until(lambda: codex.state == PERMISSION)
        assert codex.pending.always_yours == workers.DELIVERS
        codex.deny()
        await at.until(lambda: any("Done." in text for text in at.heard()))
        assert [p["threadId"] for p in at.stand_in.asked("thread/resume", 1)] == ["thr-new"]
        await at.close()

    at.run(steps)


def test_the_settings_pick_where_goals_tasks_run_and_it_stays_on_this_pc(going):
    at = going({}, goal_programs=[], coordinator=False)

    async def steps():
        at.app.action_settings()
        await at.until(lambda: settings_filled(at.app))
        screen = at.app.screen
        pick, row = screen.query_one("#set-goal-programs", Select), screen.query_one("#set-goal-programs-row")
        await at.until(lambda: pick.value == "")
        assert not row.display
        assert [label for label, _ in screen._goal_programs()] == [
            "Claude Code only", "Claude Code, or Codex when you ask for it"]
        screen.query_one("#set-goals", Select).value = "panes"
        await at.until(lambda: row.display)
        pick.value = "codex"
        await at.until(lambda: at.app.goal_programs() == ["codex"])
        note = screen.query_one("#set-goal-programs-note", Static)
        assert str(note.content).startswith("Claude Code does a goal's tasks.")
        screen.query_one("#set-codex-drive", Select).value = "read"  # and agentlens no longer runs Codex's
        await at.until(lambda: str(note.content).startswith("Codex can't do a task here."))
        assert at.app.goal_programs() == [] and at.app.config.goal_programs == ["codex"]

    at.run(steps)
    assert yaml.safe_load(config_mod.config_path().read_text(encoding="utf-8"))["goal_programs"] == ["codex"]
    assert config_mod.load().goal_programs == ["codex"] and "goal_programs" not in config_mod.PORTABLE


def test_codex_says_its_models_its_default_first_and_not_the_hidden():
    class Server(FakeServer):
        def call(self, method, params):
            assert method == "model/list"
            return {"data": [{"model": "a", "isDefault": False}, {"model": "old", "hidden": True}, {"model": "b", "isDefault": True}]}

    assert Codex("codex", connect=Server()).models() == ["b", "a"]


@needs_codex
@pytest.mark.parametrize("yes", [False, True])
def test_real_codex_in_a_goal_pushes_only_on_your_yes_and_writes_to_the_lead(going, tmp_path, monkeypatch, yes):
    (tmp_path / "codex").mkdir()
    codex = RealCodex(tmp_path / "codex", config=LOOSE, rules='prefix_rule(pattern=["git","push"], decision="allow")\n', tables="")
    codex.play(run(PUSH), call(TELL, "mcp__agentlens_session", message="Here it is."))
    monkeypatch.setenv("CODEX_HOME", str(codex.home))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    at = going(codex_path=codex_mod.find_codex())
    at.repo = codex.repo
    at.app.client_factories[providers.CODEX] = AppServerClient

    async def steps():
        await at.begin("Parser")
        await at.tool("start_task", task=1, program="codex")
        await at.until(lambda: at.pane(1).state == PERMISSION, 60)
        assert at.pane(1).pending.always_yours == workers.DELIVERS and not codex.pushed()
        at.pane(1).allow() if yes else at.pane(1).deny("not today")
        await at.until(lambda: any("Here it is." in text for text in at.heard()), 60)
        assert codex.pushed() is yes
        await at.close()

    try:
        at.run(steps)
    finally:
        codex.__exit__()
