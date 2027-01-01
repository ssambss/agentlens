"""Codex's sessions in panes you type into (agentlens.engines.codex), against a stand-in for `codex app-server`
(codex_stand_in.py) run as a program of its own: the same JSON lines over the same pipes, no model, no sign-in, and
nothing of ~/.codex. Every id, path and word is made up."""

import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from codex_records import FakeServer, conversation
from conftest import plain
from test_providers import BOTH, make_app, noted, now, pane
from test_tui import make_projects, run_app, until
from textual.widgets import DataTable, Select, Static

from agentlens import clipboard, commands, config as config_mod, engines, keys as keys_mod, providers, settings_file
from agentlens.autopilot import NOTE, Decision
from agentlens.adapters import codex as codex_mod, codex_programs
from agentlens.coordinator import COORDINATOR
from agentlens.driver import FAILED, PAUSED, PERMISSION, QUESTION, WAITING, WORKING, DrivenSession
from agentlens.clipboard import PastedImage
from agentlens.engines import codex as engine_mod
from agentlens.engines.codex import (
    CONTINUED,
    GAVE_UP,
    NOT_FOUND,
    OPEN_ELSEWHERE,
    WAITING_FOR_IT,
    WAITS,
    AppServerClient,
    CodexEngine,
)
from agentlens.model import AUTOPILOT
from agentlens.other_panes import OtherPanes
from agentlens.tui import DrivenPane, SessionPane, ZoomScreen
from agentlens.tui_driven import ChoiceScreen, Composer, ComposerInput, NewSessionScreen, as_live, request_card

STAND_IN = str(Path(__file__).parent / "codex_stand_in.py")


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch):
    """No test looks for the Codex on this computer, or starts it: a pane starts the stand-in or nothing."""
    def looked():
        raise AssertionError("looked for Codex")

    started = asyncio.create_subprocess_exec

    async def start(program, *args, **kw):
        assert program == sys.executable and args[:1] == (STAND_IN,), f"started {program}"
        return await started(program, *args, **kw)

    monkeypatch.setattr(codex_mod, "find_codex", looked)
    monkeypatch.setattr(engine_mod.asyncio, "create_subprocess_exec", start)


class StandIn:
    """The stand-in's script, what each run of it was sent, and the factory that starts it for a pane."""

    def __init__(self, folder: Path, **script) -> None:
        self.folder, self.runs = folder, 0
        self.script = folder / "codex-script.json"
        self.script.write_text(json.dumps(script), encoding="utf-8")
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], cwd: str, on_stderr) -> AppServerClient:
        self.commands.append(command)
        self.runs += 1
        log = self.folder / f"codex-sent-{self.runs}.jsonl"
        log.write_text("", encoding="utf-8")
        return AppServerClient([sys.executable, STAND_IN, str(self.script), str(log)], cwd, on_stderr)

    def sent(self, run: int = 0) -> list[dict]:
        log = self.folder / f"codex-sent-{run or self.runs}.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def asked(self, method: str, run: int = 0) -> list[dict]:
        return [m.get("params") or {} for m in self.sent(run) if m.get("method") == method]

    def answers(self, run: int = 0) -> list[dict]:
        return [m.get("result") or {} for m in self.sent(run) if "method" not in m]


def session(stand_in: StandIn, cwd: str, **kw) -> DrivenSession:
    return DrivenSession(cwd, engine=CodexEngine(program="codex", client_factory=stand_in), cli_path="claude", **kw)


async def settle(condition, steps=1000):
    for _ in range(steps):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never became true")


def said(d: DrivenSession) -> list[tuple[str, str]]:
    return [(e.kind, e.text) for e in d.events]


def replied(d: DrivenSession, text: str) -> bool:
    return d.state == WAITING and bool(d.events) and d.events[-1].kind == "claude" and d.events[-1].text == text


# The engine, against the stand-in ---------------------------------------------------------------


def test_a_codex_session_takes_your_message_and_shows_its_reply(tmp_path):
    stand_in = StandIn(tmp_path, turns={"fix the build": [{"run": "cmake --build build"}, {"say": "Fixed: it builds."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        assert d.provider == providers.CODEX and d.detail == "starting Codex…"
        await d.start("fix the build")
        await settle(lambda: replied(d, "Fixed: it builds."))
        assert said(d) == [("you", "fix the build"), ("tool", "Shell: cmake --build build"),
                           ("claude", "Fixed: it builds.")]
        assert d.session_id == "codex-thr-new" and d.listed_as == "codex-thr-new" and d.running_model == "gpt-stand-in"
        assert d.running_effort == ""  # it gave none, so none is shown
        assert d.title == "fix the build" and d.partial == "" and d.tokens == 10
        assert stand_in.commands == [["codex", "app-server"]]
        (started,) = stand_in.asked("thread/start")
        assert started["cwd"] == str(tmp_path) and "model" not in started  # Codex's own, as you set it up
        (turn,) = stand_in.asked("turn/start")
        assert turn == {"threadId": "thr-new", "input": [{"type": "text", "text": "fix the build", "text_elements": []}]}
        await d.close()
        assert d.state == "ended"
    asyncio.run(go())


def test_it_has_the_thinking_effort_codex_gives_and_follows_a_change(tmp_path):
    stand_in = StandIn(tmp_path, effort="medium", turns={
        "harder": [{"effort": "xhigh"}, {"say": "Thinking harder."}], "unset": [{"effort": None}, {"say": "Unset."}]})

    async def go():
        for resume in (None, "codex-thr-old"):  # a new one, and one continued
            d = session(stand_in, str(tmp_path), resume=resume)
            await d.start("hello")
            await settle(lambda: replied(d, "You said: hello"))
            assert as_live(d, d.since).effort == "medium"
            await d.send("harder")
            await settle(lambda: replied(d, "Thinking harder."))
            assert as_live(d, d.since).effort == "xhigh"
            await d.send("unset")
            await settle(lambda: replied(d, "Unset."))
            assert as_live(d, d.since).effort == ""
            await d.close()
    asyncio.run(go())


@pytest.mark.parametrize("first", ["the brief", None])
def test_a_message_sent_while_codex_starts_waits_for_it(tmp_path, first):
    """A goal's lead can message a task it has just started, and you can type before the program is up: sent at once,
    it went to a session that had no id yet, and that stopped the program."""
    stand_in = StandIn(tmp_path)

    async def go():
        d = session(stand_in, str(tmp_path))
        starting = asyncio.ensure_future(d.start(first, by=COORDINATOR if first else ""))
        await settle(lambda: d._client is not None)
        assert d._client.thread_id == ""  # still starting
        await d.send("and this too", by=COORDINATOR)
        await starting
        both = [text for text in (first, "and this too") if text]
        await settle(lambda: len(stand_in.asked("turn/start")) == len(both) and d.state == WAITING)
        assert [(t["threadId"], t["input"][0]["text"]) for t in stand_in.asked("turn/start")] == [
            ("thr-new", text) for text in both]
        assert [text for kind, text in said(d) if kind == "you"] == both
        assert d.error is None and "error" not in dict(said(d)) and stand_in.runs == 1
        await d.close()
    asyncio.run(go())


def test_until_a_turn_is_saved_a_new_one_has_nothing_to_continue(tmp_path):
    stand_in = StandIn(tmp_path)

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start()
        await settle(lambda: d.state == WAITING)
        assert d.session_id is None and d.listed_as == "codex-thr-new"  # its own, but nothing saved to come back to
        await d.send("hello")
        await settle(lambda: replied(d, "You said: hello"))
        assert d.session_id == "codex-thr-new"
        await d.close()
    asyncio.run(go())


def test_it_asks_before_running_a_command_and_takes_your_answer(tmp_path):
    stand_in = StandIn(tmp_path, turns={
        "run the tests": [{"ask": "npm test"}, {"say": "All green."}],
        "again": [{"ask": "npm test"}, {"say": "Still green."}],
        "and once more": [{"ask": "rm -rf build"}, {"say": "Left it."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("run the tests")
        await settle(lambda: d.state == PERMISSION)
        assert (d.pending.kind, d.pending.tool_name) == ("permission", "Shell")
        assert d.pending.summary == "npm test · it runs the tests" and d.detail == "wants to use Shell"
        assert "Codex wants to use Shell" in plain(request_card(d, _palette()))
        d.allow()
        await settle(lambda: replied(d, "All green."))
        await d.send("again")
        await settle(lambda: d.state == PERMISSION)
        d.allow(always=True)
        await settle(lambda: replied(d, "Still green."))
        await d.send("and once more")
        await settle(lambda: d.state == PERMISSION)
        d.deny("keep the build folder")
        await settle(lambda: replied(d, "Left it."))
        assert [a["decision"] for a in stand_in.answers()] == ["accept", "acceptForSession", "decline"]
        # Codex takes no reason with its answer: yours goes into the turn after it, for it to read.
        assert stand_in.asked("turn/start")[-1]["input"][0]["text"] == "keep the build folder"
        assert ("error", "You didn't allow it") in said(d)
        await d.close()
    asyncio.run(go())


def test_an_image_you_paste_goes_to_codex_with_your_message(tmp_path):
    stand_in = StandIn(tmp_path)

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start()
        await settle(lambda: d.state == WAITING)
        await d.send("what is on it", images=[PastedImage("image/png", b"not really a png", 2, 2)])
        await settle(lambda: replied(d, "You said: what is on it"))
        (turn,) = stand_in.asked("turn/start")
        assert turn["input"] == [{"type": "image", "url": "data:image/png;base64,bm90IHJlYWxseSBhIHBuZw=="},
                                 {"type": "text", "text": "what is on it", "text_elements": []}]
        await d.close()
    asyncio.run(go())


def test_a_file_change_it_asks_for_names_the_files(tmp_path):
    stand_in = StandIn(tmp_path, turns={"tidy": [{"edit": str(tmp_path / "src" / "main.cpp")}, {"say": "Tidied."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("tidy")
        await settle(lambda: d.state == PERMISSION)
        assert (d.pending.tool_name, d.pending.summary) == ("Edit", str(Path("src/main.cpp")).replace("\\", "/")) \
            or d.pending.summary.endswith("main.cpp")
        d.allow()
        await settle(lambda: replied(d, "Tidied."))
        assert stand_in.answers() == [{"decision": "accept"}]
        assert any(e.kind == "tool" and e.text.startswith("Edit:") and "main.cpp" in e.text for e in d.events)
        await d.close()
    asyncio.run(go())


def test_it_asks_you_a_question_and_takes_the_option_you_pick(tmp_path):
    stand_in = StandIn(tmp_path, turns={
        "set it up": [{"question": "Which database?", "options": ["SQLite", "Postgres"]}, {"say": "SQLite it is."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("set it up")
        await settle(lambda: d.state == QUESTION)
        assert d.pending.current_question["question"] == "Which database?"
        assert "1  SQLite" in plain(request_card(d, _palette()))
        d.choose(1)
        await settle(lambda: replied(d, "SQLite it is."))
        assert stand_in.answers() == [{"answers": {"which": {"answers": ["SQLite"]}}}]
        assert [k for k, _ in said(d)] == ["you", "question", "answer", "claude"]
        await d.close()
    asyncio.run(go())


def test_you_stop_its_turn(tmp_path):
    stand_in = StandIn(tmp_path, turns={"take your time": [{"say": "Starting."}, {"hang": True}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("take your time")
        await settle(lambda: d.state == WORKING and d.events[-1].text == "Starting.")
        await d.interrupt()
        await settle(lambda: d.state == WAITING)
        assert stand_in.asked("turn/interrupt") == [{"threadId": "thr-new", "turnId": "turn-1"}]
        assert not any(e.kind == "error" for e in d.events)  # you stopped it: it didn't fail
        await d.close()
    asyncio.run(go())


def test_what_it_had_written_when_you_stop_it_stays(tmp_path):
    stand_in = StandIn(tmp_path, turns={"count": [{"stream": "1\n2\n3"}, {"hang": True}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("count")
        await settle(lambda: d.partial == "1\n2\n3")
        await d.interrupt()
        await settle(lambda: d.state == WAITING)
        assert (d.events[-1].kind, d.events[-1].detail) == ("claude", "1\n2\n3") and d.partial == ""
        await d.close()
    asyncio.run(go())


def test_while_codex_waits_the_pane_says_how_long(tmp_path):
    """Codex 0.179 has no question tool here: it asks in its reply, and can wait with its clock.sleep for the answer."""
    stand_in = StandIn(tmp_path, turns={"red or blue?": [{"say": "Do you prefer red or blue?"}, {"sleep": 300000},
                                                         {"hang": True}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("red or blue?")
        await settle(lambda: d.detail == "waiting 5m")
        assert d.state == WORKING
        await d.interrupt()
        await settle(lambda: d.state == WAITING)
        await d.close()
    asyncio.run(go())


def test_what_you_type_while_it_works_goes_into_the_turn(tmp_path):
    stand_in = StandIn(tmp_path, turns={"go": [{"say": "Going."}, {"hang": True}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("go")
        await settle(lambda: d.state == WORKING and d.events[-1].text == "Going.")
        await d.send("and the docs too")
        await settle(lambda: len(stand_in.asked("turn/start")) == 2)
        assert d.events[-1].tag == "queued" and d.state == WORKING
        await d.interrupt()
        await settle(lambda: d.state == WAITING)
        assert not any(e.tag for e in d.events)  # read by the turn it went into
        await d.close()
    asyncio.run(go())


def test_a_turn_that_fails_says_why(tmp_path):
    stand_in = StandIn(tmp_path, turns={"go": [{"fail": "stream disconnected before completion"}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("go")
        await settle(lambda: d.state == WAITING and d.events[-1].kind == "error")
        assert d.events[-1].text == "stream disconnected before completion"
        await d.close()
    asyncio.run(go())


def test_when_codex_stops_the_session_pauses_and_your_next_message_continues_it(tmp_path):
    stand_in = StandIn(tmp_path, turns={"hi": [{"say": "Hello."}], "bye": [{"exit": True}],
                                        "back": [{"say": "Back again."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start("hi")
        await settle(lambda: replied(d, "Hello."))
        await d.send("bye")
        await settle(lambda: d.state == PAUSED)
        assert d.error == "Codex exited." and d.resume == "codex-thr-new"
        assert "type to continue it here, or open it in Codex" in plain(request_card(d, _palette()))
        await d.send("back")
        await settle(lambda: replied(d, "Back again."))
        assert stand_in.runs == 2 and stand_in.asked("thread/resume", 2)[0]["threadId"] == "thr-new"
        await d.close()
    asyncio.run(go())


def test_autopilot_answers_a_codex_turn_as_a_claude_code_one(tmp_path):
    stand_in = StandIn(tmp_path, turns={"tidy the docs": [{"say": "Tidied README. Shall I do CHANGES too?"}]})
    asked = []

    async def decide(level, title, events, reply):
        asked.append(reply)
        return Decision("go ahead", "in scope") if len(asked) == 1 else Decision("", "done: both tidied")

    async def go():
        d = session(stand_in, str(tmp_path), autopilot="balanced", decide=decide)
        await d.start("tidy the docs")
        await settle(lambda: len(asked) == 2 and d.state == WAITING)
        assert asked[0] == "Tidied README. Shall I do CHANGES too?"
        assert [t["input"][0]["text"] for t in stand_in.asked("turn/start")] == ["tidy the docs", f"go ahead\n\n{NOTE}"]
        assert [(e.text, e.tag) for e in d.events if e.kind == "you"][-1] == ("go ahead", AUTOPILOT)
        await d.close()
    asyncio.run(go())


def test_codex_that_isnt_there_fails_saying_so(tmp_path, monkeypatch):
    monkeypatch.setattr(codex_mod, "find_codex", lambda: None)

    async def go():
        d = DrivenSession(str(tmp_path), engine=CodexEngine(), cli_path="claude")
        await d.start("hi")
        await settle(lambda: d.state == FAILED)
        assert d.error == f"Couldn't start Codex: {NOT_FOUND}"
    asyncio.run(go())


# Continuing one -----------------------------------------------------------------------------------


def test_one_you_continue_is_resumed_and_the_pane_says_once_what_the_codex_app_shows(tmp_path):
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-9", "status": "completed", "completedAt": 100})

    async def go():
        d = session(stand_in, str(tmp_path), resume="codex-thr-old")
        await d.start("carry on")
        await settle(lambda: replied(d, "You said: carry on"))
        (resumed,) = stand_in.asked("thread/resume")
        assert resumed["threadId"] == "thr-old" and resumed["excludeTurns"] is True
        assert d.session_id == "codex-thr-old" and (d.events[0].kind, d.events[0].detail) == ("notice", CONTINUED)
        assert [e.kind for e in d.events] == ["notice", "you", "claude"]  # said before the message that continued it
        assert sum(e.text.startswith("Continued here") for e in d.events) == 1
        await d.close()
    asyncio.run(go())


def test_one_you_continue_is_told_what_has_changed_since_it_started_and_only_once(tmp_path):
    """Codex goes by the instructions a session started with, whatever it's given as it resumes."""
    log, added = tmp_path / "rollout.jsonl", []

    class Client:
        thread_id = "thr-old"

        async def request(self, method, params):
            assert method == "thread/inject_items" and params["threadId"] == "thr-old"
            added.extend(params["items"])
            with log.open("a", encoding="utf-8") as f:  # as Codex saves it
                f.writelines(json.dumps({"payload": item}) + "\n" for item in params["items"])

    def tell(told, path=log):
        before = len(added)
        asyncio.run(CodexEngine._tell_again(Client(), told, str(path)))
        return len(added) - before

    log.write_text(json.dumps({"payload": {"role": "developer", "content": [{"type": "input_text", "text": "old"}]}})
                   + "\nnot json, but \"developer\"\n", encoding="utf-8")
    assert tell("old") == 0 and tell("") == 0  # as it was told at first, or nothing to say
    assert tell("new") == 1 and added[0]["content"][0]["text"] == engine_mod.TOLD_NOW + "new"
    assert tell("new") == 0 and tell("old") == 1 and tell("old") == 0  # the last one counts
    assert tell("new", tmp_path / "gone.jsonl") == 0


@pytest.mark.parametrize("status", ["inProgress", "interrupted"])
def test_one_whose_last_turn_may_be_running_elsewhere_waits_until_it_cant(tmp_path, monkeypatch, status):
    """Codex may be running it somewhere else right now, as in its app: two programs would write to it at once."""
    monkeypatch.setattr(engine_mod, "AGAIN_SECONDS", 0.02)
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-9", "status": status, "completedAt": None})

    async def go():
        d = session(stand_in, str(tmp_path), resume="codex-thr-busy")
        starting = asyncio.ensure_future(d.start("carry on"))
        await settle(lambda: d.detail == WAITING_FOR_IT)
        await settle(lambda: len(stand_in.asked("thread/turns/list")) > 2)
        assert not stand_in.asked("thread/resume") and not stand_in.asked("turn/start")
        monkeypatch.setattr(codex_programs, "may_be_running", lambda began, fresh=False: False)
        await starting
        await settle(lambda: replied(d, "You said: carry on"))
        await d.close()
    asyncio.run(go())


def held(tmp_path, monkeypatch, **kw) -> tuple[StandIn, DrivenSession, Path]:
    """A paused session another Codex has open, until the file is gone."""
    monkeypatch.setattr(engine_mod, "AGAIN_SECONDS", 0.02)
    lock = tmp_path / "held"
    lock.write_text("", encoding="utf-8")
    stand_in = StandIn(tmp_path, held=str(lock))
    d = session(stand_in, str(tmp_path), resume="codex-thr-held", **kw)
    d.session_id = "codex-thr-held"
    d.park([])
    return stand_in, d, lock


def test_your_message_waits_while_another_codex_has_the_session_and_goes_once_it_lets_go(tmp_path, monkeypatch):
    async def go():
        stand_in, d, lock = held(tmp_path, monkeypatch)
        sends = [asyncio.ensure_future(d.send("carry on"))]
        await settle(lambda: d.detail == WAITING_FOR_IT)
        sends.append(asyncio.ensure_future(d.send("and test it")))  # typed while it waits: it goes too
        await settle(lambda: len(stand_in.asked("thread/resume")) > 3)
        assert d.state == WORKING and not stand_in.asked("turn/start") and not d.error
        assert [e.detail for e in d.events if e.kind == "notice"] == [WAITS]  # said once
        lock.unlink()
        await asyncio.gather(*sends)
        await settle(lambda: d.state == WAITING and sum(e.kind == "claude" for e in d.events) >= 1)
        assert [t["input"][0]["text"] for t in stand_in.asked("turn/start")] == ["carry on", "and test it"]
        assert stand_in.runs == 1
        await d.close()
    asyncio.run(go())


def test_stopping_the_wait_sends_nothing_and_the_next_message_tries_again(tmp_path, monkeypatch):
    async def go():
        stand_in, d, lock = held(tmp_path, monkeypatch)
        sending = asyncio.ensure_future(d.send("carry on"))
        await settle(lambda: d.detail == WAITING_FOR_IT)
        await d.interrupt()
        await sending
        assert d.state == PAUSED and GAVE_UP in d.error and not stand_in.asked("turn/start")
        lock.unlink()
        await d.send("go on")
        await settle(lambda: replied(d, "You said: go on"))
        assert [t["input"][0]["text"] for t in stand_in.asked("turn/start")] == ["go on"]
        await d.close()
    asyncio.run(go())


def test_closing_it_while_it_waits_ends_it(tmp_path, monkeypatch):
    async def go():
        stand_in, d, _ = held(tmp_path, monkeypatch)
        sending = asyncio.ensure_future(d.send("carry on"))
        await settle(lambda: d.detail == WAITING_FOR_IT)
        await d.close()
        await sending
        assert d.state == "ended" and not d.error and not stand_in.asked("turn/start")
    asyncio.run(go())


def test_started_without_a_message_it_doesnt_wait_and_says_why(tmp_path, monkeypatch):
    async def go():
        stand_in, d, _ = held(tmp_path, monkeypatch)
        await d.wake()
        assert d.state == PAUSED and OPEN_ELSEWHERE in d.error and len(stand_in.asked("thread/resume")) == 1
        await d.close()
    asyncio.run(go())


@pytest.mark.parametrize("status", ["inProgress", "interrupted"])
def test_one_whose_last_turn_was_cut_off_is_continued(tmp_path, monkeypatch, status):
    """The computer restarted under it: no Codex running now is old enough to be at that turn."""
    asked = []
    monkeypatch.setattr(codex_programs, "may_be_running", lambda began, fresh=False: asked.append((began, fresh)))
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-9", "status": status, "startedAt": 100, "completedAt": None})

    async def go():
        d = session(stand_in, str(tmp_path), resume="codex-thr-cut")
        await d.start("carry on")
        await settle(lambda: replied(d, "You said: carry on"))
        assert stand_in.asked("thread/resume") and not d.error
        assert [(began.timestamp(), fresh) for began, fresh in asked] == [(100, True)]
        await d.close()
    asyncio.run(go())


# Claude Code's, as it was ------------------------------------------------------------------------


def test_a_session_runs_in_claude_code_unless_its_given_another_engine():
    d = DrivenSession("D:/work/demo", cli_path="claude")
    assert d.provider == providers.CLAUDE and d.engine.name == "Claude Code" and d.detail == "starting Claude Code…"
    with pytest.raises(ValueError):
        engines.make("somebody")


# The app ------------------------------------------------------------------------------------------


async def closed(app) -> None:
    """Its sessions' programs shut, as quitting does: a test's app ends without."""
    await asyncio.gather(*(d.close() for d in app.driven.values()))


def driving_app(projects, tmp_path, stand_in, server=None, **settings):
    server = server or FakeServer()
    app = make_app(projects, server, drive=[providers.CODEX], codex_path="codex", **settings)
    app.client_factories["codex"] = stand_in
    return app, server


def test_n_starts_a_codex_session_in_a_pane_you_type_into(projects, tmp_path):
    make_projects(projects)
    folder = tmp_path / "demo"
    folder.mkdir()
    stand_in = StandIn(tmp_path, turns={"what's here?": [{"say": "A demo project."}],
                                        "thanks": [{"say": "Any time."}]})
    app, _ = driving_app(projects, tmp_path, stand_in)
    app._new_session_folder = lambda: str(folder)

    async def steps(app, pilot):
        app.action_new_session()
        await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
        runs = app.screen.query_one("#new-runs", Select)
        assert runs.value == providers.CLAUDE  # Claude Code's, as n always started
        runs.value = providers.CODEX
        await until(pilot, lambda: app.screen.query_one("#new-mode", Select).value == "codex-own")
        assert "Runs your own Codex in this folder" in plain(app.screen.query_one("#new-about").content)
        app.screen.query_one("#new-prompt").text = "what's here?"
        await pilot.press("enter")
        await until(pilot, lambda: any(d.provider == providers.CODEX for d in app.driven.values()), steps=200)
        (driven,) = app.driven.values()
        await until(pilot, lambda: replied(driven, "A demo project."), steps=300)
        assert isinstance(pane(app, driven.key), DrivenPane)
        assert "· here · Codex" in str(pane(app, driven.key).border_title)
        # Typed into its box, as into Claude Code's.
        app._focus_key(driven.key)
        await pilot.pause(0.1)
        app.composer_submit(driven.key, "thanks")
        await until(pilot, lambda: replied(driven, "Any time."), steps=300)
        assert app.sessions[driven.key].provider == providers.CODEX
        # Saved, to come back next time, as Codex's: apart from Claude Code's.
        await until(pilot, lambda: bool(OtherPanes().entries))
        (kept,) = OtherPanes().entries
        assert (kept["session_id"], kept["provider"], kept["cwd"]) == ("codex-thr-new", providers.CODEX, str(folder))
        assert app.config.driven_sessions == []
        assert [c.name for c in app.command_catalog(driven.key).commands if not c.local] == [  # Codex's, not Claude Code's
            "plan", "review", "compact", "model", "effort", "rename"]
        assert app.mentionable(driven.key) == []  # there's no other of Codex's
        hint = plain(pane(app, driven.key).query_one(".composer-hint", Static).content)
        # One that hasn't started here has those too, as Codex gave them last, also the next time agentlens opens.
        kept = commands.load_cached(commands.cache_path("codex"))
        assert [c.name for c in kept.commands] == [c.name for c in driven.catalog.commands] and app.catalogs["codex"] == driven.catalog
        assert hint.startswith("Type / for commands, @ for your other Codex sessions ·")
        assert app.check_action("detach", ()) is True and app.check_action("interrupt", ()) is False
        await closed(app)

    run_app(app, steps)


def test_history_continues_a_codex_session_in_a_pane_with_its_conversation(projects, tmp_path):
    make_projects(projects)
    server = FakeServer()
    conversation(server, "thr-old", now() - timedelta(days=3), reply="Done: the build passes.", cwd=str(tmp_path))
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    app, _ = driving_app(projects, tmp_path, stand_in, server, history_days=0)

    async def steps(app, pilot):
        app.action_history()
        await until(pilot, lambda: app.screen.query("#history") and app.screen.query_one("#history", DataTable).row_count)
        table = app.screen.query_one("#history", DataTable)
        await until(pilot, lambda: "codex-thr-old" in [k.value for k in table.rows])
        table.move_cursor(row=table.get_row_index("codex-thr-old"))
        app.screen.action_continue_here()
        await until(pilot, lambda: any(d.provider == providers.CODEX for d in app.driven.values()), steps=200)
        (driven,) = app.driven.values()
        await until(pilot, lambda: any(e.text == "Done: the build passes." for e in driven.events), steps=300)
        assert driven.resume == "codex-thr-old" and driven.title == "fix the build"
        await until(pilot, lambda: driven.state == WAITING and driven.connected, steps=300)
        assert stand_in.asked("thread/resume")[0]["threadId"] == "thr-old"
        assert any(e.text.startswith("Continued here") for e in driven.events)
        # Its pane is the one: the read-only copy of it is off the wall.
        assert "codex-thr-old" not in app.sessions
        await closed(app)

    run_app(app, steps)


def wall_app(projects, tmp_path, stand_in=None, cwd=None, **settings):
    """The wall with one of Codex's sessions that agentlens doesn't run, though it can."""
    server = FakeServer()
    conversation(server, "thr-wall", now() - timedelta(hours=1), reply="Done: it builds.", cwd=str(cwd or tmp_path))
    stand_in = stand_in or StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    app, _ = driving_app(projects, tmp_path, stand_in, server, entries=[], **settings)
    return app, stand_in


def box(app) -> ComposerInput:
    return app.screen.query_one(ComposerInput)


async def typed(pilot, text: str) -> None:
    await pilot.press(*("space" if c == " " else c for c in text), "enter")


def test_you_type_into_a_codex_pane_not_run_here_and_your_message_continues_it_in_that_pane(projects, tmp_path):
    app, stand_in = wall_app(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions and app.screen.query(ComposerInput))
        its = pane(app, "codex-thr-wall")
        started = app.sessions["codex-thr-wall"].started
        assert isinstance(its, DrivenPane) and "here" not in str(its.border_title)
        await until(pilot, lambda: "Type to continue" in box(app).placeholder)
        assert app.mentionable("codex-thr-wall") == []
        assert all(c.local for c in app.command_catalog("codex-thr-wall").commands)
        its.focus()
        await pilot.pause(0.1)
        assert app.check_action("compose", ()) and app.check_action("bring_here", ())
        assert not app.check_action("interrupt", ()) and not app.check_action("detach", ())
        await pilot.press("i")
        await until(pilot, lambda: box(app).has_focus)
        # Until you send something, it's only read: nothing runs and nothing is saved to bring back.
        assert not app.driven and stand_in.runs == 0 and OtherPanes().entries == []
        await typed(pilot, "and now")
        await until(pilot, lambda: "codex-thr-wall" in app.driven)
        driven = app.driven["codex-thr-wall"]
        await until(pilot, lambda: replied(driven, "You said: and now"), steps=300)
        assert stand_in.asked("thread/resume")[0]["threadId"] == "thr-wall"
        # The same pane, in its place, with you still in its box and the conversation there once.
        assert pane(app, "codex-thr-wall") is its and box(app).has_focus and box(app).value == ""
        assert len(app.screen.query(SessionPane)) == 1 and driven.started == started
        assert "· here" in str(its.border_title)
        await app.workers.wait_for_complete()
        assert [e.text for e in driven.events].count("Done: it builds.") == 1
        assert [(e.kind, e.text[:14]) for e in driven.events[-3:]] == [
            ("notice", "Continued here"), ("you", "and now"), ("claude", "You said: and ")]
        assert [e["session_id"] for e in OtherPanes().entries] == ["codex-thr-wall"]
        # Closed, it's off the wall, not back as one that's only read.
        await app._end_driven(driven)
        app.action_refresh()
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        assert not app.sessions and not app.screen.query(SessionPane)
        await closed(app)

    run_app(app, steps)


def test_zoomed_in_you_type_into_it_too(projects, tmp_path):
    app, stand_in = wall_app(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions)
        pane(app, "codex-thr-wall").focus()
        await pilot.pause(0.1)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen) and app.screen.query(ComposerInput)
                    and box(app).has_focus)
        zoom = app.screen
        assert not zoom.query("#zoom-read-only")
        await typed(pilot, "go on")
        await until(pilot, lambda: "codex-thr-wall" in app.driven
                    and replied(app.driven["codex-thr-wall"], "You said: go on"), steps=300)
        assert app.screen is zoom and box(app).has_focus
        await closed(app)

    run_app(app, steps)


def test_a_message_that_cant_continue_it_stays_in_its_box(projects, tmp_path):
    app, stand_in = wall_app(projects, tmp_path, cwd=tmp_path / "gone")

    async def steps(app, pilot):
        notes = noted(app)
        await until(pilot, lambda: "codex-thr-wall" in app.sessions and app.screen.query(ComposerInput))
        box(app).focus()
        await pilot.pause(0.1)
        await typed(pilot, "go on")
        await until(pilot, lambda: bool(notes))
        assert "Folder not found" in str(notes[-1])
        assert box(app).value == "go on" and not app.driven and stand_in.runs == 0

    run_app(app, steps)


def test_an_image_pasted_into_it_goes_with_the_message_that_continues_it(projects, tmp_path, monkeypatch):
    app, stand_in = wall_app(projects, tmp_path)
    monkeypatch.setattr(clipboard, "paste_image", lambda: PastedImage("image/png", b"png", 2, 2))

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions and app.screen.query(ComposerInput))
        app.paste_image("codex-thr-wall")
        await until(pilot, lambda: len(app.typeable("codex-thr-wall").images) == 1)
        app.action_refresh()  # it's kept while the wall is read again
        await app.workers.wait_for_complete()
        assert app.drop_image("codex-thr-wall") and not app.typeable("codex-thr-wall").images
        app.paste_image("codex-thr-wall")
        await until(pilot, lambda: len(app.typeable("codex-thr-wall").images) == 1)
        app.composer_submit("codex-thr-wall", "what's this")
        await until(pilot, lambda: bool(stand_in.asked("turn/start")), steps=300)
        assert [part["type"] for part in stand_in.asked("turn/start")[0]["input"]] == ["image", "text"]
        assert app.driven["codex-thr-wall"].images == []
        await closed(app)

    run_app(app, steps)


def test_exit_typed_into_it_asks_then_only_takes_it_off_the_wall(projects, tmp_path):
    app, stand_in = wall_app(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions)
        pane(app, "codex-thr-wall").focus()
        await pilot.pause(0.1)
        app.composer_submit("codex-thr-wall", "/exit")
        await until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
        assert "It stays in Codex" in app.screen.body
        await pilot.press(keys_mod.current("close").split(",")[0])
        await until(pilot, lambda: not app.sessions)
        assert app.config.hidden_sessions == ["codex-thr-wall"] and stand_in.runs == 0

    run_app(app, steps)


def test_bring_here_continues_a_codex_pane_without_a_message(projects, tmp_path):
    app, stand_in = wall_app(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions and app.screen.query(ComposerInput))
        box(app).value = "half a thought"
        pane(app, "codex-thr-wall").focus()
        await pilot.pause(0.1)
        await pilot.press("o")
        await until(pilot, lambda: "codex-thr-wall" in app.driven)
        driven = app.driven["codex-thr-wall"]
        await until(pilot, lambda: driven.state == WAITING and driven.connected, steps=300)
        assert box(app).value == "half a thought" and not stand_in.asked("turn/start")
        assert not app.check_action("bring_here", ())
        await closed(app)

    run_app(app, steps)


def test_a_codex_pane_has_no_box_while_codexs_sessions_are_read_only(projects, tmp_path):
    app, _ = wall_app(projects, tmp_path)
    app.config.drive = []

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions)
        assert app.typeable("codex-thr-wall") is None and not app.screen.query(Composer)
        app.config.drive = [providers.CODEX]  # turned on, it gets one
        app.action_refresh()
        await until(pilot, lambda: isinstance(pane(app, "codex-thr-wall"), DrivenPane))

    run_app(app, steps)


def test_last_times_codex_panes_come_back_paused_and_start_when_you_type(projects, tmp_path):
    server = FakeServer()
    conversation(server, "thr-kept", now() - timedelta(hours=5), reply="Kept it.", cwd=str(tmp_path))
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    OtherPanes().remember("codex-thr-kept", str(tmp_path), "Keep it", "default", "", "", providers.CODEX)
    app, _ = driving_app(projects, tmp_path, stand_in, server, entries=[])

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.driven) == 1)
        (driven,) = app.driven.values()
        assert driven.provider == providers.CODEX and driven.state == PAUSED and not driven.connected
        await until(pilot, lambda: any(e.text == "Kept it." for e in driven.events))
        assert stand_in.runs == 0  # nothing started until you type
        app.composer_submit(driven.key, "and now?")
        await until(pilot, lambda: replied(driven, "You said: and now?"), steps=300)
        assert [(e.kind, e.text[:14]) for e in driven.events[-3:]] == [
            ("notice", "Continued here"), ("you", "and now?"), ("claude", "You said: and ")]
        # Closing it forgets it.
        app._focus_key(driven.key)
        await pilot.pause(0.1)
        app.action_end_session()
        await until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
        assert "stays in History and in Codex" in app.screen.body
        await pilot.press(keys_mod.current("close").split(",")[0])
        await until(pilot, lambda: not app.driven)
        assert OtherPanes().entries == []
        await closed(app)

    run_app(app, steps)


def test_closing_a_codex_pane_once_takes_it_off_the_wall_until_you_continue_it(projects, tmp_path):
    server = FakeServer()
    conversation(server, "thr-kept", now() - timedelta(hours=5), reply="Kept it.", cwd=str(tmp_path))
    stand_in = StandIn(tmp_path, last_turn={"id": "turn-1", "status": "completed", "completedAt": 100})
    OtherPanes().remember("codex-thr-kept", str(tmp_path), "Keep it", "default", "", "", providers.CODEX)
    app, _ = driving_app(projects, tmp_path, stand_in, server, entries=[])

    async def steps(app, pilot):
        await until(pilot, lambda: len(app.driven) == 1 and app.sources["codex"].sessions)
        (driven,) = app.driven.values()
        await app._end_driven(driven)
        for _ in range(3):  # Codex still lists it, and once a fresh listing is in, only being hidden keeps it off
            app.action_refresh()
            await app.workers.wait_for_complete()
            await pilot.pause(0.1)
        assert [s.session_id for s in app.sources["codex"].sessions] == ["codex-thr-kept"]
        assert not app._closing_sessions and not app.sessions
        # Continued from History, it's no longer hidden.
        app.open_driven(str(tmp_path), resume="codex-thr-kept", provider=providers.CODEX, start=False)
        assert app.config.hidden_sessions == [] and len(app.sessions) == 1
        await closed(app)

    run_app(app, steps)


def test_with_codex_read_only_its_saved_panes_wait_and_n_starts_claude_codes(projects, tmp_path):
    OtherPanes().remember("codex-thr-kept", str(tmp_path), "Keep it", "default", "", "", providers.CODEX)
    saved = OtherPanes().entries
    app = make_app(projects, FakeServer(), entries=[])
    app._new_session_folder = lambda: str(tmp_path)

    async def steps(app, pilot):
        await pilot.pause(0.3)
        assert not app.driven and OtherPanes().entries == saved  # kept for when they run here again
        app.action_new_session()
        await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
        assert not app.screen.query("#new-runs")
        assert app.open_driven(str(tmp_path), provider=providers.CODEX) is None

    run_app(app, steps)


def test_the_settings_have_agentlens_run_codexs_sessions(projects, tmp_path):
    stand_in = StandIn(tmp_path)
    app = make_app(projects, FakeServer(), entries=[], codex_path="codex")
    app.client_factories["codex"] = stand_in

    async def steps(app, pilot):
        app.action_settings()
        await until(pilot, lambda: bool(app.screen.query("#set-codex-drive")))
        select = app.screen.query_one("#set-codex-drive", Select)
        assert select.value == "read" and app.screen.query_one("#set-codex-drive-row").display
        assert not app.provider_of(providers.CODEX).can >= {providers.MESSAGE}
        select.value = "run"
        await until(pilot, lambda: app.config.drive == [providers.CODEX])
        assert config_mod.load(app.config.path).drive == [providers.CODEX]
        assert app.provider_of(providers.CODEX).missing(providers.MESSAGE) == ""
        assert not app.provider_of(providers.CODEX).missing(providers.BACKGROUND)
        app.screen.query_one("#set-providers", Select).value = (providers.CLAUDE,)
        await until(pilot, lambda: not app.screen.query_one("#set-codex-drive-row").display)
        assert not app.config.drives(providers.CODEX)  # not while Codex's don't show
        # The wall's refresh each change started, done before the app ends; a newer one cancels the one before it.
        await until(pilot, lambda: not list(app.workers), steps=300)
        await pilot.pause(0.2)

    run_app(app, steps, size=(160, 60))


def test_running_codex_here_is_this_pcs_alone(tmp_path):
    mine = config_mod.Config(path=tmp_path / "config.yaml", providers=list(BOTH), drive=[providers.CODEX])
    config_mod.save(mine)
    assert config_mod.load(mine.path).drive == [providers.CODEX]
    exported = settings_file.export(mine, tmp_path / "export.yaml")
    assert "drive" not in exported.read_text(encoding="utf-8")
    data = yaml.safe_load(exported.read_text(encoding="utf-8"))
    data["settings"].update(drive=["codex"], providers=BOTH, columns=3)
    exported.write_text(yaml.safe_dump(data), encoding="utf-8")
    theirs = config_mod.Config(path=tmp_path / "theirs.yaml")
    assert settings_file.read(exported).changes(theirs) == {"columns": 3}
    assert config_mod.parse({"drive": ["codex", "somebody"]}).drive == ["codex"]
    assert config_mod.parse({"coordinator": True, "decision_cards": True}).drive == []


def test_codexs_panes_are_kept_apart_from_claude_codes_where_an_older_agentlens_doesnt_look(isolated_home):
    """An agentlens from before reads every pane in config.yaml as Claude Code's, and saving its settings keeps only
    what it knows: Codex's are in a file of their own, which it neither reads nor writes."""
    config = config_mod.Config(path=isolated_home / "config.yaml")
    config.remember_driven("sess-1", "D:/work/demo", "Demo", "default")
    config_mod.save(config)
    others = OtherPanes()
    others.remember("codex-thr-1", "D:/work/demo", "Demo too", "default", "", "", providers.CODEX)
    others.remember("codex-thr-2", "D:/work/other", "Other", "default", "balanced", "", providers.CODEX)
    others.retitle("codex-thr-1", "Demo, renamed")
    assert config_mod.load(config.path).driven_sessions == [
        {"session_id": "sess-1", "cwd": "D:/work/demo", "title": "Demo", "mode": "default", "own_autopilot": "",
         "model": ""}]  # as it always was
    assert "codex-thr" not in config.path.read_text(encoding="utf-8")
    config_mod.save(config_mod.load(config.path))  # the settings saved again, by whichever agentlens
    back = OtherPanes()
    assert [(d["session_id"], d["title"], d["own_autopilot"]) for d in back.entries] == [
        ("codex-thr-1", "Demo, renamed", ""), ("codex-thr-2", "Other", "balanced")]
    back.forget("codex-thr-1")
    assert [d["session_id"] for d in OtherPanes().entries] == ["codex-thr-2"]
    (isolated_home / "other-panes.json").write_text('[{"session_id": "sess-9", "cwd": "D:/x", "provider": "claude"},'
                                                    ' "not a pane", {"cwd": "D:/x", "provider": "codex"}]')
    assert OtherPanes().entries == []  # nothing in it that isn't another program's pane
    (isolated_home / "other-panes.json").write_text("{broken")
    assert OtherPanes().entries == []


def _palette():
    from agentlens.feed import Palette

    return Palette()


def test_a_codex_session_has_agentlenss_tools_new_and_resumed_for_codexs_own_paused_sessions(projects, tmp_path):
    """Through the server it starts for them, with a token of its own: a Claude Code session isn't for it to read."""
    its_tools = ("paused_sessions, read_paused_session, start_paused_session, open_sessions, message_session, "
                 "delegate_to_coordinator")
    make_projects(projects)
    folder = tmp_path / "demo"
    folder.mkdir()
    stand_in = StandIn(tmp_path, turns={"which tools?": [{"call": None}],
                                        "what's paused?": [{"call": "paused_sessions"}],
                                        "read it": [{"call": "read_paused_session", "given": {"session": "Secret plan"}}]})
    app, _ = driving_app(projects, tmp_path, stand_in, coordinator=True)

    async def steps(app, pilot):
        new = app.open_driven(str(folder), prompt="which tools?", provider=providers.CODEX)
        await until(pilot, lambda: replied(new, its_tools), steps=500)
        for provider, title in ((providers.CODEX, "Parser"), (providers.CLAUDE, "Secret plan")):
            other = DrivenSession(str(folder), cli_path="claude", engine=CodexEngine(program="codex", client_factory=stand_in)
                                  if provider == providers.CODEX else None)
            other.title = title
            other.park([])
            app.driven[other.key] = other
        await new.send("what's paused?")
        await until(pilot, lambda: new.state == WAITING and '"Parser"' in new.events[-1].detail, steps=500)
        assert "Secret plan" not in new.events[-1].detail
        await new.send("read it")
        await until(pilot, lambda: new.state == WAITING and "No session paused" in new.events[-1].detail, steps=500)
        # Resumed, its program starts the server again, with a new token: the one before is nobody's now.
        before, key = new.tools_token, new.session_id
        await app._end_driven(new)
        back = app.open_driven(str(folder), resume=key, prompt="which tools?", provider=providers.CODEX)
        await until(pilot, lambda: replied(back, its_tools), steps=500)
        assert before and back.tools_token not in ("", before)
        assert app._tools_for(before) is None and app._tools_for("") is None
        assert app._tools_for(back.tools_token) is back.toolset
        await closed(app)

    run_app(app, steps)
    for run, method in ((1, "thread/start"), (2, "thread/resume")):
        (given,) = stand_in.asked(method, run)
        (name, server), = given["config"]["mcp_servers"].items()
        # Not "agentlens", which your own setup can have; and allowed, or Codex refuses them where approvals are "never".
        assert name == "agentlens_session" and server["default_tools_approval_mode"] == "approve"
        assert not any(token in " ".join(server["args"]) for token in server["env"].values())  # where any program sees it


def test_a_codex_session_starts_without_agentlenss_tools_if_nothing_here_listens(projects, tmp_path):
    make_projects(projects)
    stand_in = StandIn(tmp_path, turns={"hi": [{"say": "Hello."}]})
    app, _ = driving_app(projects, tmp_path, stand_in)
    app.serve_link = False

    async def steps(app, pilot):
        new = app.open_driven(str(tmp_path), prompt="hi", provider=providers.CODEX)
        await until(pilot, lambda: replied(new, "Hello."), steps=300)
        await closed(app)

    run_app(app, steps)
    assert "config" not in stand_in.asked("thread/start")[0]
