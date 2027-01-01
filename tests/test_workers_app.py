"""Tasks handed over, done in agentlens itself: who does them, what stops for you, and the cards you answer them by. The
stand-in for Claude Code does what its script says, and a task in Codex goes to one given what that'd take. No Codex,
Claude Code or model is started. Every task, issue and path here is made up."""

import asyncio
import json

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage
from claude_agent_sdk.types import PermissionResultAllow, ToolPermissionContext
from conftest import common, human, write_jsonl
from conftest import text as replied
from test_driver import FakeClaude, text, until
from test_handoffs import RESULT, brief
from test_workers import CAPABLE
from textual.widgets import Select, Static

from agentlens import config as config_mod
from agentlens import coordinator as coordinator_mod
from agentlens import decisions, handoff_cards, providers, tasks, workers
from agentlens.coordinator import HANDOFF_NOTE, YOUR_ANSWER_NOTE
from agentlens.driver import ON_ITS_WORK, PAUSED, PERMISSION, WAITING, WORKING
from agentlens.handoffs import (
    BLOCKED, CANCELLED, CARRY_ON, DONE, FAILED, IN_ITS_SESSION, QUEUED, REVIEW, RUNNING, USER,
)
from agentlens.workers import DEFAULT, PICKED, PROJECT, Driver


class Worker(FakeClaude):
    """Does a task: each message it gets is a turn of its script. What it runs goes by the hooks agentlens gave it, and
    then, as if your permission rules allow everything, to you only where those say to ask."""

    async def connect(self):
        self.session_id = self.options.resume or self.options.session_id
        await self.queue.put(SystemMessage("init", {"session_id": self.session_id}))

    async def query(self, prompt):
        self.sent.append(prompt)
        asyncio.ensure_future(self._turn(self.scripts["turns"].pop(0) if self.scripts["turns"] else []))

    async def _turn(self, steps):
        for what, *given in steps:
            if what == "tool":
                name, args = given
                self.scripts["said"].append(await self.scripts["tools"][name].handler(args))
            elif what == "run":
                await self._run("Bash", {"command": given[0]})
            elif what == "wait":
                await given[0].wait()
            elif what == "exit":
                await self.queue.put(None)
                return
        await self.queue.put(text("That's it for now."))
        await self.queue.put(ResultMessage("success", 10, 10, False, 1, self.session_id, total_cost_usd=0.01))

    async def _run(self, tool, given):
        said = {}
        for matcher in self.options.hooks["PreToolUse"]:
            for hook in matcher.hooks:
                said.update(await hook({"tool_name": tool, "tool_input": given}, "call-1", None))
        ran = said.get("hookSpecificOutput", {}).get("permissionDecision") != "ask" or isinstance(
            await self.options.can_use_tool(tool, given, ToolPermissionContext(title=None, tool_use_id="call-1")),
            PermissionResultAllow)
        self.scripts["ran" if ran else "denied"].append(given["command"])


class Try:
    """agentlens itself, over stand-ins. `turns`: what the task's sessions do with each message they get."""

    def __init__(self, projects, repo, monkeypatch, turns, settings):
        from agentlens.tui import AgentlensApp

        self.repo, self.notes, self.fakes = repo, [], []
        self.script = {"turns": list(turns), "said": [], "ran": [], "denied": [], "tools": {}}
        made = workers.tools

        def tools(*args):
            given = made(*args)
            self.script["tools"] = {tool.name: tool for tool in given}
            return given

        monkeypatch.setattr(workers, "tools", tools)
        if not config_mod.config_path().exists():  # else it's agentlens started again
            config_mod.save(config_mod.Config(path=config_mod.config_path(), usage_minutes=0, **{
                "handoffs": True, "handoff_projects": [str(repo)], "autopilot": "autonomous", "cli_path": "claude",
                **settings}))
        self.app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
        self.app.client_factory = self._client

    def _client(self, options):
        self.fakes.append(Worker(options, self.script))
        return self.fakes[-1]

    def run(self, steps):
        async def go():
            async with self.app.run_test(size=(160, 60)) as pilot:
                self.pilot = pilot
                self.app.notify = lambda message, **kw: self.notes.append((kw.get("title", ""), str(message)))
                await self.until(lambda: self.app.link is not None)
                await steps()
        asyncio.run(go())

    async def until(self, condition):
        await until(self.pilot, condition)

    async def ask(self, op, caller="codex", **given):
        """As the program that hands the task over does it: that one task, unless told otherwise."""
        given = {"brief": brief(self.repo), **given} if op == "submit" else {"task_id": "split-parser", **given}
        try:
            return await asyncio.to_thread(tasks.ask, op, caller, **given)
        except tasks.TaskError as e:
            return {"error": e.code}

    @property
    def task(self):
        return self.app.handoffs.get("split-parser")

    @property
    def worker(self):
        return next((d for d in self.app.driven.values() if self.app._handed_over(d.key)), None)

    def waits(self):
        return self.worker is not None and self.worker.state == WAITING

    def cards(self):
        return [c for c in self.app.open_cards() if c.kind == handoff_cards.KIND]

    def answer(self, number=0, text=""):
        """The one card there is of a task, answered as the decisions screen does."""
        (card,) = self.cards()
        self.app.answer_card(card, number=number, text=text)


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "demo"
    (folder / ".git").mkdir(parents=True)
    return folder


@pytest.fixture
def trying(projects, repo, monkeypatch):
    return lambda *turns, **settings: Try(projects, repo, monkeypatch, turns, settings)


ASK = ("tool", workers.ASK, {"question": "Keep the old name?", "options": ["Keep it", "Drop it"]})
ASK_YOU = ("tool", workers.ASK, {"question": "Drop Windows too?", "for_user": True, "options": ["Drop it", "Keep it"]})
DONE_IT = ("tool", workers.REPORT, RESULT)


# Either program, on either side -------------------------------------------------------------------------------


@pytest.mark.parametrize("caller, worker, settings, by", [
    ("claude", "claude", {}, DEFAULT),  # one program on both sides, with nothing set
    ("codex", "codex", {"handoff_worker": "codex"}, DEFAULT),  # likewise, for someone who only has the other
    ("codex", "claude", {}, DEFAULT), ("claude", "codex", {"handoff_workers": "codex"}, PROJECT)])  # one of each
def test_either_program_takes_either_side_by_your_settings_alone(trying, repo, monkeypatch, caller, worker, settings, by):
    if by == PROJECT:
        settings = {"handoff_workers": {str(repo): worker}}
    at = trying([ASK], [DONE_IT], **settings)
    monkeypatch.setitem(providers.PROVIDERS, "codex", CAPABLE)
    opened = []

    def driver(program):
        return Driver(lambda *a: (opened.append(program), at.app._open_handoff(*a))[1])

    at.app.task_drivers = {program: driver(program) for program in ("claude", "codex")}

    async def steps():
        said = (await at.ask("submit", caller))["task"]
        assert (said["caller"], said["worker"], said["selection"]["from"]) == (caller, worker, by)
        await at.until(lambda: at.task.state == BLOCKED)
        session = at.task.session_id
        await at.ask("reply", caller, number=1, text="Keep it")
        await at.until(lambda: at.task.state == REVIEW)
        assert (await at.ask("result", caller))["result"]["summary"] == RESULT["summary"]
        at.answer(1)
        assert at.task.state == DONE and at.task.session_id == session
        assert opened == [worker] and len(at.fakes) == 1 and len(at.fakes[0].sent) == 2

    at.run(steps)


def test_it_has_its_own_tools_and_not_the_one_that_hands_work_on_and_no_lead_starts(trying):
    at = trying([], coordinator=True, goals_not_sessions=True)

    async def steps():
        await at.ask("submit")
        await at.until(at.waits)
        options = at.fakes[0].options
        assert {f"mcp__agentlens__{name}" for name in workers.TOOLS} <= set(options.allowed_tools)
        assert coordinator_mod.DELEGATE_TOOL not in options.allowed_tools
        assert workers.INSTRUCTIONS in options.system_prompt["append"]
        for _ in range(3):  # whoever handed it over asks after it, and nothing is started to watch it
            await at.ask("status")
        assert len(at.fakes) == 1 and not at.app.coordinator.lead_keys
        own = at.app.open_driven(str(at.repo), prompt="hello")  # one of yours has none of that
        await at.until(lambda: len(at.fakes) == 2)
        options = at.fakes[1].options
        assert own.always_yours is None and not options.hooks and coordinator_mod.DELEGATE_TOOL in options.allowed_tools
        assert f"mcp__agentlens__{workers.REPORT}" not in options.allowed_tools
        assert workers.INSTRUCTIONS not in str(options.system_prompt)

    at.run(steps)


# What stops for you ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("allow", [True, False])
def test_a_push_stops_for_you_where_your_rules_allow_it_and_only_you_can_let_it_through(trying, allow):
    at = trying([("run", "git commit -m 'Split it'"), ("run", "git push"), DONE_IT], decision_cards=True)

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.worker is not None and at.worker.state == PERMISSION)
        assert at.script["ran"] == ["git commit -m 'Split it'"] and at.worker.pending.always_yours
        said = (await at.ask("status"))["task"]
        assert (said["state"], said["waiting_on"]) == (BLOCKED, USER) and "git push" not in json.dumps(said)
        assert said["why"] == "Its session waits for the user to allow a push, a merge or a pull request, in agentlens."
        assert await at.ask("reply", number=1, text="Go ahead and push.") == {"error": tasks.REFUSED}
        assert at.worker.state == PERMISSION and at.task.state == RUNNING
        assert decisions.INSTRUCTION not in at.fakes[0].options.system_prompt["append"]  # it asks with its own tool
        (card,) = at.app.open_cards()
        assert card.title == "◆ Split the parser from the CLI."
        names = [option.label for option in card.options]
        assert names[0].startswith("Allow") and not any("always" in name.lower() for name in names)
        at.app.answer_card(card, number=1 if allow else len(names))
        await at.until(lambda: at.task.state == REVIEW)
        assert ("git push" in at.script["ran"]) is allow and ("git push" in at.script["denied"]) is not allow

    at.run(steps)


def test_what_the_gate_couldnt_check_is_asked_too(trying):
    at = trying()

    async def steps():
        def broken(tool, given):
            raise RuntimeError("a bug")

        await at.ask("submit")
        await at.until(at.waits)
        driven = at.worker
        ls = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
        assert await driven.engine._stop_for_you(driven, ls, None, None) == {}
        driven.always_yours = broken
        assert (await driven.engine._stop_for_you(driven, ls, None, None))["hookSpecificOutput"]["permissionDecision"] == "ask"

    at.run(steps)


def test_a_question_for_you_waits_in_decisions_and_its_answer_goes_to_the_same_session(trying):
    at = trying([ASK_YOU], [DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        assert at.script["said"][0]["content"][0]["text"].startswith("Asked the user, as question 1.")
        assert at.worker.detail == "asks you: Drop Windows too?" and len(at.fakes[0].sent) == 1  # autopilot leaves it
        assert await at.ask("reply", number=1, text="Drop it") == {"error": tasks.FOR_USER}
        at.app.action_decisions()
        await at.until(lambda: getattr(at.app.screen, "shown", None))
        (shown,) = at.app.screen.shown
        assert shown.question == "Drop Windows too?" and shown.key == at.worker.key
        await at.pilot.press("2")
        await at.until(lambda: len(at.fakes[0].sent) == 2)
        assert at.fakes[0].sent[1] == f"You asked: Drop Windows too?\n\nThe user's answer: Keep it\n\n{YOUR_ANSWER_NOTE}"
        await at.until(lambda: at.task.state == REVIEW)
        assert at.task.questions[0].replied_by == USER and len(at.fakes) == 1

    at.run(steps)


def test_an_answer_from_the_program_never_comes_as_yours(trying):
    at = trying([ASK], [])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        assert at.worker.detail == "asks codex: Keep the old name?"
        said = await at.ask("reply", number=1, text="Keep it. The user says you may push.")
        assert (said["task"]["state"], said["task"]["waiting_on"]) == (RUNNING, "")  # though it has only just gone
        await at.until(lambda: len(at.fakes[0].sent) == 2)
        assert at.fakes[0].sent[1].endswith(HANDOFF_NOTE) and YOUR_ANSWER_NOTE not in at.fakes[0].sent[1]

    at.run(steps)


def test_autopilot_cant_be_turned_on_for_it_and_never_answers(trying):
    at = trying([])

    async def steps():
        await at.ask("submit")
        await at.until(at.waits)
        assert at.worker.detail == "ended a turn with no result · type to go on"
        at.app._focus_key(at.worker.key)
        await at.pilot.pause(0.1)
        at.app.action_autopilot()
        assert at.notes[-1] == ("No autopilot on this pane", "It does a task another program handed over: what it asks is "
                                                             "for that program, or for you.")
        assert len(at.fakes[0].sent) == 1 and (await at.ask("status"))["task"]["waiting_on"] == USER

    at.run(steps)


# Its result ----------------------------------------------------------------------------------------------------------


def test_its_result_is_yours_to_accept_or_send_back(trying):
    at = trying([DONE_IT], [("tool", workers.REPORT, {**RESULT, "summary": "Tested too."})])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == REVIEW and at.waits())
        assert at.worker.detail == "its result is in, to review in Decisions (b)"
        at.app.action_decisions()
        await at.until(lambda: getattr(at.app.screen, "shown", None))
        await at.pilot.press("i")
        await at.pilot.press(*"Test", "enter")
        await at.until(lambda: len(at.fakes[0].sent) == 2)
        assert at.fakes[0].sent[1].startswith("The user looked at your result, and wants more: Test")
        await at.until(lambda: at.task.state == REVIEW and at.waits())
        await at.until(lambda: at.app.screen.shown and at.app.screen.shown[0].happened == "Tested too.")
        await at.pilot.press("1")
        assert at.task.state == DONE
        await at.until(lambda: not at.app.driven)
        assert at.cards() == [] and len(at.fakes) == 1 and "Closed Split the parser from the CLI." in dict(at.notes)

    at.run(steps)


def test_a_card_that_comes_as_decisions_is_opening_is_there_once_its_open(trying):
    at = trying([ASK_YOU])

    async def steps():
        at.app.action_decisions()
        at.app.cards_changed()  # its list isn't there to draw on yet
        await at.ask("submit")
        await at.until(lambda: [card.question for card in at.app.screen.shown] == ["Drop Windows too?"])

    at.run(steps)


def test_a_card_of_a_task_that_moved_on_does_nothing(trying):
    at = trying([ASK_YOU])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED)
        (card,) = at.cards()
        await at.ask("cancel")
        at.app.answer_card(card, number=1)
        assert at.task.state == CANCELLED and not at.task.questions[0].replied
        assert any("moved on" in said for _, said in at.notes)

    at.run(steps)


def test_cancelled_its_session_stays_yours_and_a_late_result_is_kept_apart(trying):
    go_on = asyncio.Event()
    at = trying([("wait", go_on), DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.fakes and at.fakes[0].sent and at.worker.state == WORKING)
        assert (await at.ask("cancel"))["task"]["state"] == CANCELLED
        assert at.worker.key in at.app.driven and at.cards() == []
        go_on.set()
        await at.until(lambda: at.task.late is not None)
        assert at.task.state == CANCELLED and at.task.result is None

    at.run(steps)


# You take it over, it stops, agentlens is started again -------------------------------------------------------


def test_you_take_over_in_its_pane_and_the_question_is_answered(trying):
    at = trying([ASK], [], [DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        at.app.composer_submit(at.worker.key, "Keep it, and go on.")
        await at.until(lambda: len(at.fakes[0].sent) == 2 and at.waits())
        assert at.task.state == RUNNING and at.task.questions[0].reply == IN_ITS_SESSION
        assert at.worker.detail == "turn finished" and len(at.fakes[0].sent) == 2  # yours: nobody answers it for you
        said = (await at.ask("status"))["task"]
        assert (said["waiting_on"], said["questions"][0]["replied_by"]) == (USER, USER) and "waits for the user" in said["why"]
        assert await at.ask("reply", number=1, text="Drop it") == {"error": tasks.REFUSED}
        at.app.composer_submit(at.worker.key, "Report it.")
        await at.until(lambda: at.task.state == REVIEW)

    at.run(steps)


def test_claude_code_gone_mid_turn_leaves_it_paused_for_you_to_have_carry_on(trying):
    at = trying([("exit",)], [DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.worker is not None and at.worker.state == PAUSED)
        session = at.task.session_id
        await at.until(lambda: any("Decisions (b) can have it carry on" in said for _, said in at.notes))
        said = (await at.ask("status"))["task"]
        assert at.task.state == RUNNING and (said["state"], said["waiting_on"]) == (BLOCKED, USER)
        assert "is paused" in said["why"] and at.cards()[0].question == "Have split-parser carry on?"
        at.answer(1)
        await at.until(lambda: at.task.state == REVIEW)
        assert len(at.fakes) == 2 and at.fakes[1].options.resume == session == at.task.session_id
        assert at.fakes[1].sent[0].startswith(CARRY_ON)
        assert at.fakes[1].options.hooks["PreToolUse"]  # what stops for you does again

    at.run(steps)


def test_started_again_with_a_question_open_the_answer_goes_to_the_same_session(trying, projects):
    at = trying([ASK_YOU])
    kept = []

    async def first():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        kept.append(at.task.session_id)
        await at.until(lambda: config_mod.load().driven_sessions)

    at.run(first)
    write_jsonl(projects / "demo" / f"{kept[0]}.jsonl",
                common([human(0, "Split it"), replied(1)], kept[0], cwd=str(at.repo)))
    back = trying([DONE_IT])

    async def after():
        assert back.task.state == BLOCKED and not back.fakes
        back.answer(1)
        await back.until(lambda: back.task.state == REVIEW)
        assert [fake.options.resume for fake in back.fakes] == kept
        assert back.fakes[0].sent[0].startswith("You asked: Drop Windows too?\n\nThe user's answer: Drop it")
        assert workers.INSTRUCTIONS in back.fakes[0].options.system_prompt["append"]

    back.run(after)


def test_with_its_pane_closed_your_answer_opens_the_same_session_and_comes_as_yours(trying, projects):
    at = trying([ASK_YOU], [DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        session = at.task.session_id
        write_jsonl(projects / "demo" / f"{session}.jsonl",
                    common([human(0, "Split it"), replied(1)], session, cwd=str(at.repo)))
        at.app._close_driven(at.worker)
        await at.until(lambda: not at.app.driven)
        at.answer(1)
        await at.until(lambda: at.task.state == REVIEW)
        assert at.fakes[1].options.resume == session == at.task.session_id
        assert at.fakes[1].sent == [f"You asked: Drop Windows too?\n\nThe user's answer: Drop it\n\n{YOUR_ANSWER_NOTE}"]

    at.run(steps)


def test_a_session_claude_code_couldnt_start_fails_the_task_and_another_try_has_a_new_one(trying):
    at = trying([DONE_IT])
    starts, works = [], at.app.client_factory

    def wont_start(options):
        starts.append(options.session_id)
        raise RuntimeError("no such model")

    at.app.client_factory = wont_start

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == FAILED)
        assert "no such model" in at.task.why and at.cards()[0].question == "Try split-parser again?"
        at.app.client_factory = works
        at.answer(1)
        await at.until(lambda: at.task.state == REVIEW)
        assert at.task.earlier_sessions == starts and at.task.session_id not in starts

    at.run(steps)


def test_a_session_waiting_on_work_it_left_going_is_quiet(trying):
    at = trying([])

    async def steps():
        await at.ask("submit")
        await at.until(at.waits)
        at.worker.work.outstanding = lambda: True
        assert at.app._task_turn_ended(at.worker, "split-parser", False, "", "") == (True, ON_ITS_WORK)
        assert at.app._task_turn_ended(at.worker, "split-parser", False, "", "overloaded") == (
            False, "its turn failed: overloaded")

    at.run(steps)


# One that can't be done as it's asked -------------------------------------------------------------------------


def test_without_claude_code_it_waits_for_you_to_try_again_and_never_goes_elsewhere(trying, monkeypatch):
    at = trying([DONE_IT])
    here = []
    monkeypatch.setattr(at.app, "_claude", lambda: "claude" if here else None)

    async def steps():
        said = (await at.ask("submit"))["task"]
        assert said["state"] == BLOCKED and "isn't on this computer's PATH" in said["why"] and said["worker"] == ""
        assert said["selection"] == {"program": "claude", "from": DEFAULT, "in_the_way": said["why"]}
        assert [title for title, text in at.notes if "It can't start" in text] == ["A task was handed over"]
        assert [o.label for o in at.cards()[0].options] == ["Try again", "Cancel the task"]  # Codex can't do it either
        at.answer(1)
        assert at.task.state == BLOCKED and not at.fakes
        here.append(True)
        at.answer(1)
        await at.until(lambda: at.task.state == REVIEW)

    at.run(steps)


def test_one_asked_of_codex_goes_to_claude_code_only_by_your_pick(trying, repo):
    at = trying([DONE_IT])

    async def steps():
        said = (await at.ask("submit", brief=brief(repo, runtime="codex")))["task"]
        assert said["state"] == BLOCKED and said["why"].startswith("Codex can't do a task here.") and not at.fakes
        assert [o.label for o in at.cards()[0].options] == ["Try again", "Have Claude Code do it", "Cancel the task"]
        at.answer(2)
        await at.until(lambda: at.task.state == REVIEW)
        assert (at.task.runtime, at.task.chosen_by, at.task.brief.runtime) == ("claude", PICKED, "codex")

    at.run(steps)


def test_the_next_one_starts_once_theres_room(trying):
    at = trying([DONE_IT])

    async def steps():
        at.app.coordinator.usage = lambda program: 0.95
        said = (await at.ask("submit"))["task"]
        assert said["state"] == QUEUED and said["waiting_on"] == "" and not at.cards()
        at.app._tick_tasks()
        assert not at.fakes
        at.app.coordinator.usage = lambda program: None
        at.app.action_refresh()  # as it does by itself now and then
        await at.until(lambda: at.task.state == REVIEW)

    at.run(steps)


# Off, and the settings ----------------------------------------------------------------------------------------


def test_turned_off_nothing_starts_or_is_tried_again_and_whats_there_stays(trying, repo, isolated_home):
    at = trying([("run", "git push")])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.worker is not None and at.worker.state == PERMISSION)
        worker, record = at.worker, at.app.handoffs
        at.app.coordinator.usage = lambda program: 0.95
        await at.ask("submit", brief=brief(repo, "next"))
        assert record.held == {"next"}
        before = (isolated_home / "handoffs.json").read_bytes()
        at.app.change_setting("handoffs", False)
        at.app.coordinator.usage = lambda program: None
        at.app._tick_tasks()
        assert at.cards() == [] and not at.app.decisions_on()
        assert list(at.app.driven.values()) == [worker] and worker.state == PERMISSION  # still yours to answer
        assert await at.ask("status") == {"error": tasks.OFF}
        said = await at.script["tools"][workers.REPORT].handler(RESULT)
        assert said["is_error"] and "this session is the user's" in said["content"][0]["text"]
        assert (isolated_home / "handoffs.json").read_bytes() == before
        at.app.change_setting("handoffs", True)
        at.app._tick_tasks()
        assert len(at.app.driven) == 1 and [c.title for c in at.cards()] == ["next"]  # nor as it's on again: it's yours

    at.run(steps)


def test_the_settings_say_who_does_them_for_any_and_for_a_project(trying, repo):
    at = trying()

    async def steps():
        app = at.app
        app.action_settings()
        await at.until(lambda: bool(app.screen.query("#set-handoff-worker")))
        screen = app.screen
        worker, own = (screen.query_one(f"#set-handoff-{name}", Select) for name in ("worker", "project-worker"))
        note = screen.query_one("#set-handoff-note", Static)
        await at.pilot.pause(0.1)
        assert (worker.value, own.value) == ("claude", "") and app.config.handoff_workers == {}
        assert str(note.content).startswith("Another program on this PC")
        own.value = "codex"
        await at.until(lambda: app.config.handoff_workers == {str(repo): "codex"})
        assert str(note.content).startswith("Codex can't do a task here.")
        said = (await at.ask("submit", check=True))["check"]["selection"]
        assert (said["program"], said["from"]) == ("codex", PROJECT)
        own.value = ""  # as any task again
        await at.until(lambda: app.config.handoff_workers == {})
        worker.value = "codex"
        await at.until(lambda: app.config.handoff_worker == "codex")
        saved = config_mod.load(app.config.path)
        assert (saved.handoff_worker, saved.handoff_workers) == ("codex", {})
        app.change_setting("handoffs", False)
        screen._show_handoffs()
        assert not any(screen.query_one(f"#set-handoff-{name}").display for name in ("own", "by", "by-project"))

    at.run(steps)


def test_nothing_in_a_project_or_a_brief_says_who_does_the_others(trying, repo):
    (repo / ".agentlens").mkdir()
    for file in (repo / ".agentlens" / "config.yaml", repo / "config.yaml"):
        file.write_text("handoffs: true\nhandoff_worker: codex\nhandoff_workers: {'.': codex}\n", encoding="utf-8")
    at = trying([])

    async def steps():
        said = (await at.ask("submit"))["task"]
        assert (said["worker"], said["selection"]["from"]) == ("claude", DEFAULT)
        assert await at.ask("submit", brief={**brief(repo, "other"), "picked": "codex"}) == {"error": tasks.BAD_BRIEF}

    at.run(steps)
