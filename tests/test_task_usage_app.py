"""What a task handed over uses, and its limit on turns without you, in agentlens itself: counted from its session's own
turn ends, its card in Decisions, the usage screen and the settings. The stand-in for Claude Code gives each turn's end
an id, as Claude Code does. No Claude Code, Codex or model is started. Every task, issue and path here is made up."""

import pytest
import test_workers_app
from claude_agent_sdk import ResultMessage
from conftest import human, write_jsonl
from test_task_usage import ALL, reply
from test_workers_app import ASK, DONE_IT, Try, Worker
from textual.widgets import Select, Static

from agentlens import config as config_mod
from agentlens.handoffs import BLOCKED, REVIEW, RUNNING, USER


class Numbered(Worker):
    """The stand-in, with an id on each turn's end, as Claude Code gives one."""

    def __init__(self, options, scripts):
        super().__init__(options, scripts)
        put, self.ends = self.queue.put, 0

        async def numbered(message):
            if isinstance(message, ResultMessage):
                self.ends += 1
                message.uuid = f"{self.session_id}-end-{self.ends}"
            await put(message)

        self.queue.put = numbered


@pytest.fixture
def trying(projects, repo, monkeypatch):
    monkeypatch.setattr(test_workers_app, "Worker", Numbered)
    return lambda *turns, **settings: Try(projects, repo, monkeypatch, turns, settings)


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "demo"
    (folder / ".git").mkdir(parents=True)
    return folder


def body(app) -> str:
    """What the usage screen says, once it's there."""
    found = app.screen.query("#body")
    return str(found.first(Static).content) if found else ""


def test_its_turns_count_from_its_sessions_own_ends_and_past_the_limit_it_waits_for_you(trying, projects):
    at = trying([ASK], [DONE_IT], handoff_turns=1)

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        session = at.task.session_id
        assert (at.task.turns, at.task.last_turn) == (1, f"{session}-end-1")
        said = (await at.ask("reply", number=1, text="Keep it."))["task"]
        assert (said["state"], said["waiting_on"], said["usage"]["turns_without_user"]) == (BLOCKED, USER, 1)
        assert said["why"].startswith("It has had 1 turn since the user last had it go on")
        await at.pilot.pause(0.2)
        assert len(at.fakes[0].sent) == 1  # the answer is kept
        (card,) = at.cards()
        assert card.question == "Let split-parser go on?" and card.options[0].label == "Let it go on"
        write_jsonl(projects / "demo" / f"{session}.jsonl", [human(0), reply(1, "a", **ALL)])
        at.answer(1)
        await at.until(lambda: len(at.fakes[0].sent) == 2)
        assert at.fakes[0].sent[1].startswith("You asked: Keep the old name?\n\nThe answer: Keep it.")
        await at.until(lambda: at.task.state == REVIEW and at.task.turns == 2)  # its report, then its turn's end
        assert at.task.go_ahead == 1
        (card,) = at.cards()
        assert card.sections[-1] == ("Used, as reported", [
            "2 turns, as agentlens counted them",
            "claude-opus-5-5: 1 reply, 10 in, 300 read from the cache, 40 written to it, 20 out"])

    at.run(steps)


def test_with_no_limit_its_as_before(trying):
    at = trying([ASK], [DONE_IT])

    async def steps():
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        said = (await at.ask("reply", number=1, text="Keep it."))["task"]
        assert (said["state"], said["waiting_on"], said["paused"]) == (RUNNING, "", "")
        await at.until(lambda: at.task.state == REVIEW and at.task.turns == 2)
        assert at.task.go_ahead == 0 and len(at.fakes) == 1

    at.run(steps)


def test_the_usage_screen_has_what_each_task_used_apart_from_the_plan_and_only_with_tasks_on(trying, projects):
    at = trying([ASK])

    async def steps():
        app = at.app
        app.action_usage()
        await at.until(lambda: "Plan usage" in body(app))
        assert "Tasks handed over" not in body(app)  # none yet
        app.pop_screen()
        await at.ask("submit")
        await at.until(lambda: at.task.state == BLOCKED and at.waits())
        app.action_usage()
        await at.until(lambda: "Tasks handed over" in body(app))
        said = body(app)
        assert "split-parser  blocked · Claude Code · 1 turn\n  what its replies used isn't known" in said
        assert said.index("Plan usage") < said.index("Tasks handed over")
        assert "Not a share of your plan's limits above" in said
        write_jsonl(projects / "demo" / f"{at.task.session_id}.jsonl", [
            human(0), reply(1, "a", **ALL), reply(2, "b", model="claude-haiku-4-5", input=5, output=6, cache_read=0,
                                                  cache_write=0)])
        app.screen.paint()
        assert ("split-parser  blocked · Claude Code · 1 turn\n"
                "  claude-haiku-4-5: 1 reply, 5 in, 0 read from the cache, 0 written to it, 6 out\n"
                "  claude-opus-5-5: 1 reply, 10 in, 300 read from the cache, 40 written to it, 20 out") in body(app)
        app.change_setting("handoffs", False)
        app.screen.paint()
        assert "Tasks handed over" not in body(app) and "Plan usage" in body(app)

    at.run(steps)


def test_the_limit_is_picked_in_the_settings_while_tasks_are_on_and_is_this_pcs_alone(trying):
    at = trying()

    async def steps():
        app = at.app
        app.action_settings()
        await at.until(lambda: bool(app.screen.query("#set-handoff-turns")))
        screen = app.screen
        limit, note = screen.query_one("#set-handoff-turns", Select), screen.query_one("#set-handoff-note", Static)
        await at.pilot.pause(0.1)
        assert limit.value == 0 and screen.query_one("#set-handoff-limit").display
        assert "What each task used, as its program reported it, is under Usage (U)" in str(note.content)
        assert "turns without you" not in str(note.content)
        limit.value = 10
        await at.until(lambda: app.config.handoff_turns == 10)
        assert config_mod.load(app.config.path).handoff_turns == 10
        assert "Once a task has had 10 turns without you" in str(note.content)
        assert app.handoffs.limit() == 10
        app.change_setting("handoffs", False)
        screen._show_handoffs()
        assert not screen.query_one("#set-handoff-limit").display

    at.run(steps)
