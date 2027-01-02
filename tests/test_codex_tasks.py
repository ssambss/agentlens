"""Tasks handed over that Codex does: started on the brief, held to the stop before a push, resumed, never done twice. First
against the stand-in for its app-server (codex_stand_in.py), then with the real Codex on a stand-in model, in a repository
whose remote is a folder beside it (real_codex.py). No sign-in, no plan, nothing of ~/.codex. Every task is made up."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from real_codex import LOOSE, PUSH, RealCodex, call, needs_codex, run
from conftest import settings_filled
from test_codex_panes import StandIn
from test_handoffs import RESULT, brief
from test_workers_app import Try
from textual.widgets import Select, Static

from agentlens import decisions, providers, workers
from agentlens.adapters import codex as codex_mod, codex_used
from agentlens.driver import PERMISSION
from agentlens.engines import codex as engine_mod, codex_stop
from agentlens.engines.codex import AppServerClient
from agentlens.handoffs import BLOCKED, CARRY_ON, DONE, FAILED, NOT_YET, REVIEW, RUNNING

ON_CODEX = {"providers": ["claude", "codex"], "drive": ["codex"], "handoff_worker": "codex", "codex_path": "codex",
            "autopilot": "off"}
REPORTS = {"call": workers.REPORT, "given": RESULT}


class Tries(Try):
    def codex(self, factory) -> None:
        self.app.client_factories["codex"] = factory
        self.app.reader_factories["codex"] = lambda program: _Nothing()

    async def until(self, condition, seconds=20):
        """Codex's programs take their own time, so this one goes by the clock."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await asyncio.sleep(0.05)
            if condition():
                return
        raise AssertionError(f"it never came true: {self.task if self.app.handoffs else ''} {self.worker and self.worker.events}")

    async def hand_over(self, **changes) -> dict:
        return (await self.ask("submit", "claude", brief=brief(self.repo, **changes)))["task"]

    def asks_for_push(self) -> bool:
        return self.worker is not None and self.worker.state == PERMISSION

    async def close(self) -> None:
        for driven in list(self.app.driven.values()):
            await self.app._end_driven(driven)


class _Nothing:
    """Codex's saved sessions, for the wall: none."""

    passes_on = False

    def recent(self, since):
        return []

    def limits(self):
        return [], []

    def conversation(self, thread_id):
        raise RuntimeError("none here")

    def close(self):
        pass


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "demo"
    (folder / ".git").mkdir(parents=True)
    return folder


@pytest.fixture
def trying(projects, repo, tmp_path, monkeypatch):
    """agentlens with Codex doing tasks. With `turns`, over the stand-in, which does those."""
    def make(script=None, **settings):
        at = Tries(projects, repo, monkeypatch, [], {**ON_CODEX, **settings})
        if script is not None:
            at.stand_in = StandIn(tmp_path, **script)
            at.codex(_passing_flags(at.stand_in))
        return at
    return make


def _passing_flags(stand_in):
    """The stand-in is started as Codex is: with the flags agentlens adds to the command it was made with."""
    class Client(AppServerClient):
        async def start(self):
            self.command = [*self.own, *self.command[2:]]
            await super().start()

    def make(command, cwd, on_stderr):
        made = stand_in(command, cwd, on_stderr)
        client = Client(command, cwd, on_stderr)
        client.own = made.command
        return client
    return make


def turns(message: str, *steps) -> dict:
    return {"turns": {message: list(steps)}}


def told(repo, by: str = "") -> str:
    """The brief as Codex gets it, with agentlens's note."""
    from agentlens.coordinator import HANDOFF_NOTE
    from agentlens.handoffs import Brief

    return f"{by or Brief.parse(brief(repo)).message()}\n\n{HANDOFF_NOTE}"


def messages(stand_in) -> list[str]:
    return [turn["input"][-1]["text"] for n in range(1, stand_in.runs + 1) for turn in stand_in.asked("turn/start", n)]


def test_codex_does_a_task_whole_and_the_same_brief_again_is_the_same_one(trying, repo):
    at = trying(turns(told(repo), {"run": "git commit -m 'Split it'"}, REPORTS))

    async def steps():
        said = await at.hand_over()
        assert (said["worker"], said["state"]) == ("codex", RUNNING)
        await at.until(lambda: at.task.state == REVIEW and at.waits())
        assert at.task.session_id == "codex-thr-new" and at.task.turns == 1 and at.task.last_turn == "turn-1"
        assert at.task.result.summary == RESULT["summary"]
        again = await at.hand_over()
        assert again["state"] == REVIEW and len(at.app.driven) == 1
        (started,) = at.stand_in.asked("thread/start", 1)
        assert workers.INSTRUCTIONS in started["developerInstructions"]
        assert messages(at.stand_in) == [told(repo)] and at.stand_in.runs == 2  # another says the hook's hash
        at.answer(1)
        assert at.task.state == DONE

    at.run(steps)


@pytest.mark.parametrize("number, ran", [(1, True), (2, True), (3, False)])
def test_a_push_waits_for_you_in_the_pane_and_in_decisions_and_codexs_own_asking_after_is_answered(trying, repo, number, ran):
    at = trying(turns(told(repo), {"ask": PUSH}, REPORTS), decision_cards=True)

    async def steps():
        await at.hand_over()
        await at.until(at.asks_for_push)
        pending = at.worker.pending
        assert (pending.tool_name, pending.summary, pending.always_yours) == ("Shell", PUSH, workers.DELIVERS)
        (card,) = [c for c in at.app.open_cards() if c.question == f"Allow Shell: {PUSH}?"]
        assert card.options == decisions.EACH_TIME_OPTIONS
        status = (await at.ask("status"))["task"]
        assert f"to allow {workers.DELIVERS}" in json.dumps(status) and PUSH not in json.dumps(status)
        at.app.answer_card(card, number=number)
        await at.until(lambda: at.task.state == REVIEW)
        # Once allowed here, Codex's own approval of that call is given, and for that one call alone.
        assert [a for a in at.stand_in.answers(1) if "decision" in a] == ([{"decision": "accept"}] if ran else [])
        assert (("error", engine_mod.DENIED) in [(e.kind, e.text) for e in at.worker.events]) is not ran

    at.run(steps)


OTHERS = {"eventName": "preToolUse", "enabled": True, "trustStatus": "trusted", "source": "user", "sourcePath": "my.toml"}


@pytest.mark.parametrize("script, why", [
    ({"hook": {"trustStatus": "modified"}}, "wouldn't run it (modified, on)"),
    ({"hook": {"enabled": False}}, "wouldn't run it (trusted, off)"),
    ({"hook": {"command": "another"}}, "doesn't list agentlens's hook"),
    ({"hooks": [OTHERS]}, "another hook that runs before its tools (my.toml)"),
    ({"features": {"unified_exec_tty": True}}, "its terminals off"),
    ({"features": {"hooks": False}}, "its terminals off")])
def test_a_task_doesnt_start_unless_the_stop_is_in_force(trying, script, why):
    at = trying(script)

    async def steps():
        await at.hand_over()
        await at.until(lambda: at.task.state == BLOCKED)
        assert why in at.task.why and "nothing was started in Codex" in at.task.why
        assert at.task.session_id == at.task.runtime == "" and messages(at.stand_in) == []
        assert not any(at.stand_in.asked("thread/start", n) for n in range(1, at.stand_in.runs + 1))
        labels = [o.label for o in at.cards()[0].options]  # never to another by itself: that's yours
        assert labels[:1] == ["Try again"] and labels[-1] == "Cancel the task"

    at.run(steps)


def test_hooks_of_yours_that_dont_run_before_a_tool_or_dont_run_at_all_are_no_matter(trying, repo):
    at = trying({**turns(told(repo), REPORTS), "hooks": [
        {**OTHERS, "eventName": "stop"}, {**OTHERS, "enabled": False}, {**OTHERS, "trustStatus": "untrusted"}]})

    async def steps():
        await at.hand_over()
        await at.until(lambda: at.task.state == REVIEW)

    at.run(steps)


def test_without_the_link_it_cant_ask_so_it_doesnt_start(trying):
    at = trying({})

    async def steps():
        at.app.link, link = None, at.app.link
        assert "couldn't listen there" in at.app._cannot_do_tasks("codex")
        at.app.link = link
        assert at.app._cannot_do_tasks("codex") == ""

    at.run(steps)


def test_after_a_restart_it_goes_on_in_the_same_session_with_the_stop(trying, repo, tmp_path):
    first = trying(turns(told(repo), {"hang": True}))

    async def until_it_works():
        await first.hand_over()
        await first.until(lambda: first.task.session_id == "codex-thr-new" and first.worker.in_turn
                          and first.worker.remembered)

    first.run(until_it_works)
    first.stand_in.script.unlink()
    at = trying(turns(told(repo, CARRY_ON), {"ask": PUSH}, REPORTS))

    async def steps():
        await at.until(lambda: at.worker is not None and bool(at.cards()))
        assert at.stand_in.runs == 0  # back paused: nothing starts by itself
        assert at.cards()[0].question == "Have split-parser carry on?"
        at.answer(1)
        await at.until(at.asks_for_push)
        at.worker.deny()
        await at.until(lambda: at.task.state == REVIEW)
        assert at.task.session_id == "codex-thr-new" and messages(at.stand_in) == [told(repo, CARRY_ON)]
        assert [p["threadId"] for p in at.stand_in.asked("thread/resume", 1)] == ["thr-new"]

    at.run(steps)


def test_one_that_stopped_before_codex_named_it_starts_on_its_brief_and_only_the_first_gets_it(trying, repo):
    at = trying({"thread": "own", **turns(told(repo), REPORTS)})

    async def steps():
        at.app.handoffs.submit(brief(repo))
        launch, at.app.handoffs.launch = at.app.handoffs.launch, lambda *a: "gone"
        at.app.handoffs.dispatch("split-parser")  # agentlens stops right after it's kept
        before = at.task.session_id
        assert before.startswith(NOT_YET) and at.app.handoffs.usage(at.task) == []
        at.app.handoffs.launch = launch
        goal, task = at.app.handoffs._task(at.task)
        for _ in range(2):  # twice at once, as two agentlenses could
            at.app._open_handoff(goal, task, before, CARRY_ON, "caller", runtime="codex")
        await at.until(lambda: at.task.state == REVIEW)
        await at.until(lambda: sum(d.state == "failed" for d in at.app.driven.values()) == 1)
        assert messages(at.stand_in) == [told(repo)]
        assert at.task.session_id == at.worker.session_id and at.task.state == REVIEW

    at.run(steps)


def test_one_cancelled_while_it_started_is_never_told_the_brief(trying, repo):
    at = trying({})

    async def steps():
        await at.hand_over()
        at.app.handoffs.cancel("split-parser")
        await at.until(lambda: any(d.state == "failed" for d in at.app.driven.values()))
        assert messages(at.stand_in) == [] and at.task.state == "cancelled"

    at.run(steps)


def test_one_codex_has_nothing_saved_of_is_yours_to_start_afresh(trying, repo):
    at = trying({"gone": True, **turns(told(repo), REPORTS)})

    async def steps():
        at.app.handoffs.submit(brief(repo))
        launch, at.app.handoffs.launch = at.app.handoffs.launch, lambda *a: "gone"
        at.app.handoffs.dispatch("split-parser")
        at.app.handoffs.began("split-parser", at.task.session_id, "codex-thr-old")  # named, and then it all stopped
        at.app.handoffs.launch = launch
        at.app.handoffs.retry("split-parser")
        await at.until(lambda: at.task.state == FAILED)
        assert "nothing saved" in at.task.why and messages(at.stand_in) == []
        at.answer(1)
        await at.until(lambda: at.task.state == REVIEW)
        assert messages(at.stand_in) == [told(repo)] and at.task.earlier_sessions == ["codex-thr-old"]

    at.run(steps)


def test_the_settings_say_codex_can_once_agentlens_runs_its_sessions(trying):
    at = trying({})

    async def steps():
        at.app.action_settings()
        await at.until(lambda: settings_filled(at.app))
        screen = at.app.screen
        note = screen.query_one("#set-handoff-note", Static)
        await at.until(lambda: str(note.content).startswith("Another program on this PC"))
        assert ("Codex", "codex") in screen._programs("codex")
        screen.query_one("#set-codex-drive", Select).value = "read"
        await at.until(lambda: not at.app.config.drives("codex"))
        assert str(note.content).startswith("Codex can't do a task here.") and "Or have agentlens run them" in str(note.content)
        assert ("Codex (can't do tasks here)", "codex") in screen._programs("codex")
        screen.query_one("#set-codex-drive", Select).value = "run"
        await at.until(lambda: str(note.content).startswith("Another program on this PC"))

    at.run(steps)


def test_a_patch_that_writes_of_a_push_isnt_one_and_what_cant_be_checked_is_yours():
    from agentlens.driver import DrivenSession

    async def go():
        engine = engine_mod.CodexEngine(program="codex")
        d = DrivenSession(".", engine=engine, cli_path="claude")
        d.always_yours = workers.delivery
        for name, given in (("apply_patch", {"command": "+git push"}), ("Bash", {"command": "git status"}), ("x", None)):
            assert await engine.may_run(d, {"tool_name": name, "tool_input": given}) == ""
        d.always_yours = lambda *a: 1 / 0
        for turn in ("t1", "t2"):
            asking = asyncio.ensure_future(engine.may_run(d, {"tool_name": "Bash", "tool_input": {"command": "ls"}, "turn_id": turn}))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert "couldn't check" in d.pending.always_yours
            if turn == "t1":
                d.deny("not now")
                assert await asking == "not now"
        d.handle(engine_mod.Said(AppServerClient([], "."), "turn/completed", {"turn": {"id": "t2", "status": "interrupted"}}))
        with pytest.raises(asyncio.CancelledError):
            await asking
        assert d.pending is None
    asyncio.run(go())


def test_what_it_used_is_codexs_own_count_its_subagents_with_it(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))

    def write(day: str, thread: str, session: str, *records: dict, more: str = "") -> Path:
        file = tmp_path / "sessions" / "2027" / "01" / day / f"rollout-2027-01-{day}T00-00-00-{thread}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "session_meta", "payload": {"id": thread, "session_id": session}},
                *({"type": "token_usage_record", "payload": r} for r in records)]
        file.write_text("".join(json.dumps(r) + "\n" for r in rows) + more, encoding="utf-8")
        return file

    def reply(n: str, **usage) -> dict:
        return {"response_id": n, "model": "m", "usage": {"input_tokens": 100, "cached_input_tokens": 60,
                                                          "cache_write_input_tokens": 10, "output_tokens": 5, **usage}}

    own, sub = write("02", "a", "a", reply("r1"), reply("r1")), write("03", "b", "a", reply("r2"))
    write("03", "c", "c", reply("r3"))
    write("01", "d", "a", reply("r4"))  # before it began: not its
    assert codex_used.transcripts("a") == [own, sub] and codex_used.transcripts("b") == [sub]
    assert codex_used.transcripts("gone") == codex_used.transcripts("*") == []
    from agentlens.metrics import Reported, Used

    reported = Reported(providers.get("codex").replies)
    assert reported.of([own, sub]) == [Used("m", 2, 60, 10, 120, 20)]
    partly = write("04", "e", "e", reply("r5", cached_input_tokens=None))
    assert reported.of([partly]) == [Used("m", 1, None, 5, None, 10)]
    older = write("05", "f", "f", more='{"type":"response_item","payload":{"role":"assistant"}}\n')
    assert reported.of([older]) == [Used("Codex", 1, None, None, None, None)]


# The real Codex ------------------------------------------------------------------------------------------------

REPORT_IT = call(workers.REPORT, "mcp__agentlens_session", **RESULT)
REVIEWED = 'approval_policy="on-request"\napprovals_reviewer="auto_review"\nsandbox_mode="danger-full-access"\n'
ASKS = 'approval_policy="on-request"\nsandbox_mode="danger-full-access"\n'
PROMPTS = 'prefix_rule(pattern=["git","push"], decision="prompt")\n'


@pytest.fixture
def real(trying, tmp_path, monkeypatch):
    """agentlens with the real Codex doing its tasks, and that Codex's home, repository and remote."""
    made = []

    def make(*steps, config=LOOSE, rules='prefix_rule(pattern=["git","push"], decision="allow")\n', tables="", again=None):
        root = tmp_path / "codex"
        if again is None:
            root.mkdir()
            codex = RealCodex(root, config=config, rules=rules, tables=tables)
            codex.play(*steps)
            made.append(codex)
        else:
            codex = again
        nowhere = "http://127.0.0.1:9"
        monkeypatch.setenv("CODEX_HOME", str(codex.home))
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, nowhere)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        at = trying(handoff_projects=[str(codex.repo)], codex_path=codex_mod.find_codex())
        at.repo = codex.repo
        at.codex(AppServerClient)
        return at, codex

    yield make
    for codex in made:
        codex.__exit__()


@needs_codex
@pytest.mark.parametrize("config, rules", [(LOOSE, None), (REVIEWED, PROMPTS), (ASKS, PROMPTS)],
                         ids=["an allow rule and approval never", "auto_review", "it asks for itself too"])
@pytest.mark.parametrize("yes", [False, True])
def test_real_codex_pushes_only_on_your_yes(real, config, rules, yes):
    at, codex = real(run(PUSH), REPORT_IT, config=config, **({"rules": rules} if rules else {}))

    async def steps():
        await at.hand_over()
        await at.until(at.asks_for_push)
        await at.pilot.pause(0.5)
        assert at.worker.pending.always_yours == workers.DELIVERS and not codex.pushed()
        at.worker.allow() if yes else at.worker.deny("ei tänään")
        if yes and config == REVIEWED:
            await at.until(lambda: at.waits() or at.asks_for_push())  # then it's Codex's reviewer's, which has no model here
        else:
            await at.until(lambda: at.task.state == REVIEW)
            assert codex.pushed() is yes
            if not yes:
                assert any("ei tänään" in out for out in codex.outputs())
            (used,) = at.app.handoffs.usage(at.task)
            assert used.replies >= 2 and used.output
        await at.close()

    at.run(steps)


@needs_codex
@pytest.mark.parametrize("program, seconds", [("raise SystemExit(3)", 60), ("import time; time.sleep(30)", 2)],
                         ids=["it crashes", "it runs out of time"])
def test_real_codex_doesnt_push_when_the_stop_itself_fails(real, monkeypatch, program, seconds):
    monkeypatch.setattr(codex_stop, "PROGRAM", program)
    monkeypatch.setattr(codex_stop, "WAIT_SECONDS", seconds)
    at, codex = real(run(PUSH))

    async def steps():
        await at.hand_over()
        await at.until(at.waits)
        assert "PreToolUse" in codex.outputs()[0] and not codex.pushed()
        await at.close()

    at.run(steps)


@needs_codex
def test_real_codex_has_the_stop_again_on_a_session_resumed(real):
    steps_of_model = [run("echo hi")]
    at, codex = real()
    codex.model.scripts = [("", steps_of_model)]

    async def first():
        await at.hand_over()
        await at.until(at.waits)
        await at.until(lambda: at.worker.remembered)
        await at.worker.close()  # as quitting does: Codex lets one program at a time write to a session

    at.run(first)
    session = at.task.session_id
    steps_of_model += [run(PUSH), REPORT_IT]
    back, _ = real(again=codex)

    async def then():
        await back.until(lambda: back.worker is not None)
        await back.worker.send("go on")
        await back.until(back.asks_for_push)
        assert not codex.pushed() and back.task.session_id == session
        back.worker.deny()
        await back.until(lambda: back.task.state == REVIEW)
        assert not codex.pushed()
        await back.close()

    back.run(then)


@needs_codex
def test_real_codex_stopped_while_it_waits_for_you_pushes_nothing(real):
    at, codex = real(run(PUSH))

    async def steps():
        await at.hand_over()
        await at.until(at.asks_for_push)
        await at.worker.interrupt()
        await at.until(at.waits)
        await at.pilot.pause(1)
        assert at.worker.pending is None and not codex.pushed()
        await at.close()

    at.run(steps)


@needs_codex
def test_real_codex_with_another_hook_before_its_tools_isnt_given_the_task(real, monkeypatch, tmp_path):
    table = '[[hooks.PreToolUse]]\n[[hooks.PreToolUse.hooks]]\ntype="command"\ncommand="echo mine"\n'
    at, codex = real(run(PUSH), tables=table)
    codex.start()  # you trust it, as you would in Codex
    mine = next(h for h in codex.hooks() if h["source"] == "user")
    codex.stop()
    config = codex.home / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + f"\n[hooks.state.{json.dumps(mine['key'])}]\n"
                      f"trusted_hash={json.dumps(mine['currentHash'])}\n", encoding="utf-8")
    before = config.read_bytes()

    async def steps():
        await at.hand_over()
        await at.until(lambda: at.task.state == BLOCKED)
        assert "another hook that runs before its tools" in at.task.why and codex.model.requests == []
        assert config.read_bytes() == before

    at.run(steps)


@needs_codex
def test_real_codex_that_doesnt_know_what_blocks_on_failure_doesnt_start(real, monkeypatch):
    flags = codex_stop.flags
    monkeypatch.setattr(codex_stop, "flags", lambda: [f.replace("onFailure", "onFailureOnce") for f in flags()])
    at, codex = real(run(PUSH))

    async def steps():
        await at.hand_over()
        await at.until(lambda: at.task.state == BLOCKED)
        assert codex.model.requests == []

    at.run(steps)
