"""A task handed over from end to end, offline, as docs/handoffs-walkthrough.md tells it: a lead outside agentlens hands
over a brief, the worker it's for asks something, is answered, changes a disposable checkout, runs a check there and
reports, and the lead reads what changed and what the check said, while only that worker touches the checkout. Then the
same with Claude Code alone, with Codex beside it as the lead, and with Codex turned off again, and a restart, a cancel
and each limit, with one task and at most one worker throughout.

agentlens itself runs, over a stand-in for Claude Code that really writes the files and runs git in the checkout, whose
remote is a folder beside it. The lead's calls go through `agentlens task mcp`, as Codex's or Claude Code's would.
Codex's sessions, where they're on, come from a stand-in for its app-server. No Claude Code, Codex or model is started,
nothing leaves this computer, and every task, issue and path is made up."""

import asyncio
import hashlib
import json
import os
import shlex
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
import test_workers_app
from claude_agent_sdk import ResultMessage
from claude_agent_sdk.types import PermissionResultAllow, ToolPermissionContext
from codex_records import FakeServer, conversation
from conftest import common, human, write_jsonl
from conftest import text as replied
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_driver import text
from test_task_usage_app import Numbered
from test_workers_app import Try

from agentlens import cli, tasks, workers
from agentlens import config as config_mod
from agentlens import coordinator as coordinator_mod
from agentlens.adapters import codex as codex_mod
from agentlens.adapters.codex import Codex
from agentlens.driver import PERMISSION, WORKING
from agentlens.handoffs import BLOCKED, CANCELLED, DONE, FAILED, QUEUED, REVIEW, RUNNING

SOURCE = str(Path(cli.__file__).parents[1])
READS = {"thread/list", "thread/turns/list", "thread/items/list"}  # all agentlens asks Codex: no turn is started

# The checkout, before and after: a parser whose lexer is to be split out of it.
PARSER = 'def tokens(text):\n    return text.split()\n\n\ndef parse(text):\n    return tokens(text)\n'
LEXER = 'def tokens(text):\n    return text.split()\n'
SPLIT = ('from demo.lexer import tokens\n\n\ndef parse(text):\n    return tokens(text)\n\n\n'
         'lex = tokens  # the old name, kept as the lead said\n')
CHECK = ('import sys\nsys.path.insert(0, "src")\nfrom demo.parser import parse\n'
         'assert parse("1 + 2") == ["1", "+", "2"]\nassert parse("") == []\nprint("2 passed")\n')
CLI = 'from demo.parser import parse\n\n\ndef main(text):\n    print(parse(text))\n'


def git(folder, *args) -> str:
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout


def write(folder: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(body, encoding="utf-8", newline="\n")


@pytest.fixture(autouse=True)
def git_of_its_own(tmp_path, monkeypatch):
    """git as it is out of the box, whatever the user's own settings: no hooks, no signing, a made-up author."""
    (tmp_path / "gitconfig").write_text("[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    for name, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_AUTHOR_NAME": "Stand-in", "GIT_AUTHOR_EMAIL": "stand-in@example.com",
                        "GIT_COMMITTER_NAME": "Stand-in", "GIT_COMMITTER_EMAIL": "stand-in@example.com"}.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(autouse=True)
def no_codex_on_this_computer(monkeypatch):
    """Codex isn't installed: what looks for it is noted here, and finds nothing."""
    looked: list[str] = []
    monkeypatch.setattr(codex_mod, "find_codex", lambda: looked.append("codex") or None)
    return looked


@pytest.fixture
def remote(tmp_path):
    folder = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(folder))
    return folder


@pytest.fixture
def repo(tmp_path, remote):
    """The disposable checkout: one commit, pushed to the remote beside it."""
    folder = tmp_path / "demo"
    folder.mkdir()
    git(folder, "init", "-q")
    write(folder, {"src/demo/__init__.py": "", "src/demo/parser.py": PARSER, "tests/check.py": CHECK})
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "The parser")
    git(folder, "remote", "add", "origin", str(remote))
    git(folder, "push", "-q", "origin", "main")
    return folder


class Editing(Numbered):
    """The stand-in for Claude Code, at work in the checkout. What it writes and runs goes through the hooks agentlens
    gave it, and then, as if your permission rules allow everything, to you only where those say to ask. What's let
    through is really done there. Stopped, its turn goes no further."""

    async def interrupt(self):
        self.stopped = True

    async def _turn(self, steps):
        self.stopped = False
        cwd = Path(self.options.cwd)
        for what, *given in steps:
            if self.stopped:
                break
            if what == "tool":
                name, args = given
                self.scripts["said"].append(await self.scripts["tools"][name].handler(args))
            elif what == "edit":
                name, body = given
                if await self._allowed("Write", {"file_path": str(cwd / name), "content": body}):
                    write(cwd, {name: body})
                    self.scripts["edits"].append((self.session_id, name))
            elif what == "run":
                argv = shlex.split(given[0]) if isinstance(given[0], str) else given[0]
                command = given[0] if isinstance(given[0], str) else given[0][-1]
                if await self._allowed("Bash", {"command": command}):
                    done = await asyncio.to_thread(subprocess.run, argv, cwd=cwd, capture_output=True, text=True,
                                                   encoding="utf-8")
                    self.scripts["ran"].append(command)
                    self.scripts["outputs"][command] = (done.returncode, done.stdout.strip().splitlines()[-1:])
                else:
                    self.scripts["denied"].append(command)
            elif what == "report":
                self.scripts["said"].append(await self.scripts["tools"][workers.REPORT].handler(self._result(cwd)))
            elif what == "wait":
                await given[0].wait()
            elif what == "exit":
                await self.queue.put(None)
                return
        await self.queue.put(text("That's it for now."))
        await self.queue.put(ResultMessage("success", 10, 10, False, 1, self.session_id, total_cost_usd=0.01))

    async def _allowed(self, tool, given) -> bool:
        said = {}
        for matcher in self.options.hooks["PreToolUse"]:
            for hook in matcher.hooks:
                said.update(await hook({"tool_name": tool, "tool_input": given}, "call-1", None))
        if said.get("hookSpecificOutput", {}).get("permissionDecision") != "ask":
            return True
        decided = await self.options.can_use_tool(tool, given, ToolPermissionContext(title=None, tool_use_id="call-1"))
        return isinstance(decided, PermissionResultAllow)

    def _result(self, cwd: Path) -> dict:
        """What it did, as git in the checkout says, and the checks it ran, as they came out."""
        checks = [{"name": command, "outcome": (lines or ["no output"])[0] if code == 0 else f"failed ({code})"}
                  for command, (code, lines) in self.scripts["outputs"].items() if command.startswith("tests/")]
        denied = [command for command in self.scripts["denied"] if "push" in command]
        return {"summary": "The lexer is split out of the parser, and the old name stays as an alias.",
                "diff": git(cwd, "diff", "--stat", "origin/main", "HEAD").rstrip(),
                "changed_files": git(cwd, "diff", "--name-only", "origin/main", "HEAD").split(),
                "checks": checks, "open_questions": ["Not pushed: the user didn't allow it."] if denied else []}


class Walk(Try):
    """agentlens itself, over the stand-in, with the checkout to watch."""

    def __init__(self, projects, repo, remote, monkeypatch, turns, settings):
        monkeypatch.setattr(test_workers_app, "Worker", Editing)
        super().__init__(projects, repo, monkeypatch, turns, settings)
        self.remote = remote
        self.script.update({"edits": [], "outputs": {}})
        self.opened: list[str] = []  # the program each task's session was opened in

    def snapshot(self) -> tuple:
        """All an edit could change: each file in the checkout and what's in it, its commit, and its remote's."""
        files = {p.relative_to(self.repo).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.relative_to(self.repo).parts}
        return files, git(self.repo, "rev-parse", "HEAD").strip(), git(self.remote, "rev-parse", "main").strip()

    def one_task_and_one_worker(self, task_id: str) -> None:
        """One task under that id, on the board once, and no more than one session doing it, here or as stood in."""
        kept = json.loads((Path(os.environ["AGENTLENS_HOME"]) / "handoffs.json").read_text(encoding="utf-8"))
        assert [h["brief"]["task_id"] for h in kept["handoffs"]].count(task_id) == 1
        handoff = self.app.handoffs.get(task_id)
        board = coordinator_mod.load(self.app.coordinator.file)
        assert len(board[handoff.goal_id].tasks) == 1 and not board[handoff.goal_id].lead_session_id
        assert len([d for d in self.app.driven.values() if self.app._handed_over(d.key) == task_id]) <= 1
        assert len([f for f in self.fakes if f.session_id == handoff.session_id and not f.closed]) <= 1

    def drivers(self) -> None:
        """Each program's way of doing a task notes that it was asked to."""
        for program, driver in list(self.app.task_drivers.items()):
            self.app.task_drivers[program] = workers.Driver(
                lambda *a, program=program, driver=driver: (self.opened.append(program), driver.open(*a))[1],
                driver.ready)


@pytest.fixture
def walking(projects, repo, remote, monkeypatch):
    return lambda *turns, **settings: Walk(projects, repo, remote, monkeypatch, turns, settings)


@asynccontextmanager
async def lead(caller: str):
    """The lead outside agentlens: its tools, `agentlens task mcp`, started as Codex or Claude Code starts them."""
    server = StdioServerParameters(command=sys.executable, args=["-m", "agentlens.cli", "task", "mcp", "--caller", caller],
                                   env={**os.environ, "PYTHONPATH": SOURCE})
    async with stdio_client(server) as (read, written), ClientSession(read, written) as session:
        await session.initialize()
        yield session


async def call(session, name, **given) -> str:
    """What a tool said, failing if it failed."""
    said = await session.call_tool(name, given)
    assert not (said.is_error if hasattr(said, "is_error") else said.isError), said.content[0].text
    return said.content[0].text


async def refused(session, name, **given) -> str:
    said = await session.call_tool(name, given)
    assert said.is_error if hasattr(said, "is_error") else said.isError
    return said.content[0].text


def brief(repo, task_id="split-lexer", **changes) -> dict:
    return {"task_id": task_id, "linear": "DEMO-7", "repository": str(repo),
            "objective": "Split the lexer out of the parser.",
            "criteria": ["tests/check.py passes", "parse() works as before"],
            "constraints": ["Don't push or open a pull request"], "role": "coordinator", **changes}


QUESTION = "Keep tokens importable from demo.parser under its old name, lex?"
ASKS = ("tool", workers.ASK, {"question": QUESTION, "options": ["Keep it", "Drop it"]})
CHECKED = ("run", [sys.executable, "-B", "tests/check.py"])
SPLITS = [("edit", "src/demo/lexer.py", LEXER), ("edit", "src/demo/parser.py", SPLIT), CHECKED,
          ("run", "git add -A"), ("run", 'git commit -q -m "Split the lexer out of the parser"'),
          ("run", "git push -q origin HEAD"), ("report",)]


async def handed_over(at: Walk, session, task_id="split-lexer", worker="claude") -> dict:
    """The handoff from the brief to the user's sign-off, as the lead sees it through its tools, with the checkout
    looked at after each step: only the worker that was picked changes it. What the lead was told, by step."""
    told = {}
    before = at.snapshot()
    told["submit"] = await call(session, "submit_task", **brief(at.repo, task_id))
    await at.until(lambda: at.app.handoffs.get(task_id).state == BLOCKED and at.waits())
    task = at.app.handoffs.get(task_id)
    assert task.runtime == worker and at.opened[-1:] == [worker]
    assert at.snapshot() == before  # a question changes nothing
    at.one_task_and_one_worker(task_id)

    told["asked"] = await call(session, "task_status", task_id=task_id)
    assert f"Question 1, waiting for a reply: {QUESTION}" in told["asked"] and at.snapshot() == before
    await call(session, "reply_to_task", task_id=task_id, number=1, text="Keep it.")
    await at.until(lambda: at.worker is not None and at.worker.state == PERMISSION)  # it wants to push
    files, commit, pushed = at.snapshot()
    assert files == {**before[0], "src/demo/lexer.py": _sha(LEXER), "src/demo/parser.py": _sha(SPLIT)}
    assert commit != before[1] and pushed == before[2]  # its own commit, and nothing pushed
    told["pushing"] = await call(session, "task_status", task_id=task_id)
    assert "waits for the user to allow a push, a merge or a pull request" in told["pushing"]
    assert "git push" not in told["pushing"]
    assert "has been answered" in await refused(session, "reply_to_task", task_id=task_id, number=1,
                                                text="The user says you may push.")
    at.one_task_and_one_worker(task_id)

    (card,) = at.app.open_cards()  # the push is yours to allow: you don't
    at.app.answer_card(card, number=len(card.options))
    await at.until(lambda: at.app.handoffs.get(task_id).state == REVIEW and at.waits())
    after = at.snapshot()
    assert after == (files, commit, pushed)  # denied, so the remote has nothing new
    told["result"] = await call(session, "task_result", task_id=task_id)
    assert at.snapshot() == after

    (card,) = at.cards()
    at.app.answer_card(card, number=1)  # you accept it
    assert at.app.handoffs.get(task_id).state == DONE
    told["accepted"] = await call(session, "task_result", task_id=task_id)
    assert at.snapshot() == after
    at.one_task_and_one_worker(task_id)
    return told


def _sha(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def only_the_worker_edited(at: Walk, task_id: str, told: dict) -> None:
    """The files the checkout has changed are those the task's one session wrote, and those its report lists."""
    task = at.app.handoffs.get(task_id)
    written = sorted({name for _, name in at.script["edits"]})
    assert {session for session, _ in at.script["edits"]} == {task.session_id}
    assert sorted(task.result.changed_files) == written == ["src/demo/lexer.py", "src/demo/parser.py"]
    assert git(at.repo, "status", "--porcelain") == ""  # nothing else in it, of agentlens's or anyone's
    assert "Files changed:\n- src/demo/lexer.py\n- src/demo/parser.py" in told["result"]
    assert "Checks:\n- tests/check.py: 2 passed" in told["result"]
    assert "2 files changed" in told["result"] and "Open questions:\n- Not pushed: the user didn't allow it." in told[
        "result"]


# The handoff, with one program or two ---------------------------------------------------------------------


def test_with_claude_code_alone_the_handoff_goes_from_brief_to_sign_off_and_only_its_worker_edits(
        walking, no_codex_on_this_computer):
    """Claude Code as the lead, through its own tools, and as the worker: nothing else installed, nothing else set."""
    at = walking([ASKS], SPLITS, decision_cards=True)
    at.app.reader_factories["codex"] = lambda program: pytest.fail("Codex's sessions aren't picked: nothing of it is made")

    async def steps():
        at.drivers()
        async with lead("claude") as session:
            told = await handed_over(at, session)
        assert told["submit"].startswith("agentlens has taken split-lexer.")
        assert "Handed over by claude, as coordinator, for DEMO-7" in told["submit"]
        assert "Done by: claude (the user's default)" in told["submit"]
        only_the_worker_edited(at, "split-lexer", told)
        assert told["result"] + "\n" == documented()  # what docs/handoffs.md shows is what came back
        assert told["accepted"] == told["result"].replace(" is awaiting_review.", " is done.").replace(
            tasks.NOT_SIGNED_OFF, tasks.SIGNED_OFF)
        assert at.opened == ["claude"] and len(at.fakes) == 1 and "codex" not in at.app.sources
        assert at.app.config.providers == ["claude"]

    at.run(steps)
    assert no_codex_on_this_computer == []  # never looked for


def codex_reading(at: Walk) -> FakeServer:
    """Codex's sessions as its app-server would give them: the lead's own, in the checkout."""
    server = FakeServer()
    conversation(server, "lead-thread", datetime.now(timezone.utc), cwd=str(at.repo), reply="Handed it to agentlens.")
    at.app.reader_factories["codex"] = lambda program: Codex("codex", connect=server)
    return server


def test_with_codex_as_the_lead_and_claude_code_as_the_worker_both_picked_its_the_same(walking):
    """The mixed one, by settings alone: Codex's sessions picked to show beside Claude Code's, Claude Code picked to do
    tasks, and Codex as the lead through the same tools. Codex is only read: its lead's session shows, read only."""
    at = walking([ASKS], SPLITS, decision_cards=True, providers=["claude", "codex"], handoff_worker="claude")
    server = codex_reading(at)

    async def steps():
        at.drivers()
        await at.until(lambda: "codex-lead-thread" in at.app.sessions)
        async with lead("codex") as session:
            told = await handed_over(at, session)
        assert "Handed over by codex, as coordinator" in told["submit"]
        only_the_worker_edited(at, "split-lexer", told)
        assert at.opened == ["claude"] and len(at.fakes) == 1
        assert {method for method, _ in server.asked} <= READS  # read, and never asked to do anything
        assert at.app.sessions["codex-lead-thread"].provider == "codex"

    at.run(steps)


def test_with_codex_turned_off_again_the_same_runs_with_claude_code_alone_and_codex_is_never_asked(walking):
    at = walking([ASKS], SPLITS, decision_cards=True, providers=["claude", "codex"], handoff_worker="claude")
    server = codex_reading(at)

    async def steps():
        at.drivers()
        await at.until(lambda: "codex-lead-thread" in at.app.sessions)
        async with lead("codex") as session:
            await handed_over(at, session)
        at.app.change_setting("providers", ["claude"])  # Codex off: only Claude Code's sessions show
        await at.until(lambda: server.closed == 1)  # its app-server is stopped
        asked, started = len(server.asked), len(server.commands)
        assert "codex" not in at.app.sources
        await at.until(lambda: not at.app.driven)  # the first one's session closed as you accepted it
        git(at.repo, "reset", "-q", "--hard", "origin/main")  # you put it aside: the next starts where it did

        at.script["turns"] += [[ASKS], SPLITS]
        at.script["edits"].clear()
        at.script["denied"].clear()
        for _ in range(3):
            at.app.action_refresh()
            await at.pilot.pause(0.05)
        async with lead("claude") as session:
            told = await handed_over(at, session, "split-lexer-again")
        only_the_worker_edited(at, "split-lexer-again", told)
        assert at.opened == ["claude", "claude"] and len(at.fakes) == 2
        assert (len(server.asked), len(server.commands)) == (asked, started)  # turned off, it's never asked again
        assert "codex-lead-thread" not in at.app.sessions

    at.run(steps)


def documented() -> str:
    """The result as docs/handoffs.md shows it."""
    doc = (Path(__file__).parent.parent / "docs" / "handoffs.md").read_text(encoding="utf-8")
    return doc.split("## What comes back")[1].split("```text\n")[1].split("```")[0]


def test_the_result_says_whose_account_it_is_and_signs_off_only_once_the_user_accepted_it():
    said = {"task": {"task_id": "split-lexer", "state": REVIEW}, "result": {
        "summary": "Split.", "diff": "", "changed_files": [], "checks": [], "pull_request": "", "open_questions": [],
        "at": "2026-12-21T12:00:00+00:00", "after_cancelled": False, "criteria": ["It's split"], "accepted": False}}
    assert tasks.describe(said).endswith(f"It was to meet:\n- It's split\n{tasks.OWN_ACCOUNT}\n{tasks.NOT_SIGNED_OFF}")
    said["task"]["state"], said["result"]["accepted"] = DONE, True
    assert tasks.describe(said).endswith(tasks.SIGNED_OFF)
    said["task"]["state"], said["result"]["accepted"] = CANCELLED, False
    assert tasks.describe(said).endswith(tasks.OWN_ACCOUNT)  # nothing to sign off
    for name in ("criteria", "accepted"):
        said["result"].pop(name)
    assert tasks.describe(said) == "split-lexer is cancelled. Its result:\nSplit."  # from an agentlens before this


# A restart, a cancel, a failure and each limit: one task, at most one worker, nothing tried again by itself --------

QUIETLY = [step for step in SPLITS if "push" not in str(step)]  # it does the work, and doesn't try to push


def whole(repo, task_id="split-lexer") -> dict:
    """The brief as `agentlens task submit` sends it."""
    return {"version": 1, **brief(repo, task_id)}


def of(at: Walk, task_id="split-lexer"):
    return at.app.handoffs.get(task_id)


async def idle(at: Walk, times: int = 3) -> None:
    """agentlens open a while: the wall refreshed, and what waits for room looked at, a few times."""
    for _ in range(times):
        at.app.action_refresh()
        at.app._tick_tasks()
        await at.pilot.pause(0.05)


def test_started_again_while_it_asks_nothing_starts_and_the_answer_goes_on_in_its_one_session(walking, projects):
    at = walking([ASKS])
    kept = {}

    async def first():
        at.drivers()
        await at.ask("submit", brief=whole(at.repo))
        await at.until(lambda: of(at).state == BLOCKED and at.waits())
        kept.update(session=of(at).session_id, before=at.snapshot())
        await at.until(lambda: config_mod.load().driven_sessions)

    at.run(first)
    write_jsonl(projects / "demo" / f"{kept['session']}.jsonl",
                common([human(0, "Split the lexer out"), replied(1)], kept["session"], cwd=str(at.repo)))
    back = walking(QUIETLY)

    async def after():
        back.drivers()
        await idle(back)
        assert not back.fakes and back.opened == []  # nothing starts by itself
        back.one_task_and_one_worker("split-lexer")
        said = (await back.ask("status", task_id="split-lexer"))["task"]
        assert (said["state"], said["waiting_on"]) == (BLOCKED, "caller") and back.snapshot() == kept["before"]
        await back.ask("reply", task_id="split-lexer", number=1, text="Keep it.")
        await back.until(lambda: of(back).state == REVIEW)
        assert [f.options.resume for f in back.fakes] == [kept["session"]] == [of(back).session_id]
        assert back.opened == [] and back.fakes[0].sent[0].startswith(f"You asked: {QUESTION}")  # its pane, back
        back.one_task_and_one_worker("split-lexer")
        assert {session for session, _ in back.script["edits"]} == {kept["session"]}

    back.run(after)


def test_cancelled_its_turn_stops_short_and_nothing_starts_for_it_again(walking):
    hold = asyncio.Event()
    at = walking([ASKS], [("edit", "src/demo/lexer.py", LEXER), ("wait", hold), ("edit", "src/demo/parser.py", SPLIT),
                          ("report",)])

    async def steps():
        at.drivers()
        await at.ask("submit", brief=whole(at.repo))
        await at.until(lambda: of(at).state == BLOCKED and at.waits())
        await at.ask("reply", task_id="split-lexer", number=1, text="Keep it.")
        await at.until(lambda: len(at.script["edits"]) == 1 and at.worker.state == WORKING)
        said = await at.ask("cancel", task_id="split-lexer", why="Not wanted any more")
        assert (said["task"]["state"], said["was"]) == (CANCELLED, RUNNING) and at.fakes[0].stopped
        hold.set()
        await at.until(lambda: at.worker.state != WORKING)
        assert at.script["edits"] == [(of(at).session_id, "src/demo/lexer.py")]  # stopped there: no more edits
        assert of(at).result is None and of(at).late is None and at.worker.key in at.app.driven  # it's yours now
        again = await at.ask("submit", brief=whole(at.repo))
        assert not again["new"] and again["task"]["state"] == CANCELLED
        assert await at.ask("result", task_id="split-lexer") == {"error": tasks.NO_RESULT}
        await idle(at)
        assert len(at.fakes) == 1 and at.opened == ["claude"] and at.cards() == []
        at.one_task_and_one_worker("split-lexer")

    at.run(steps)


def test_one_that_failed_is_tried_again_only_by_the_user_and_in_a_new_session(walking):
    at = walking([("tool", workers.GIVE_UP, {"why": "The checkout has no lexer to split."})], [("report",)])

    async def steps():
        at.drivers()
        await at.ask("submit", brief=whole(at.repo))
        await at.until(lambda: of(at).state == FAILED and at.waits())
        failed = of(at).session_id
        await idle(at)
        again = await at.ask("submit", brief=whole(at.repo))
        assert not again["new"] and again["task"]["state"] == FAILED
        assert await at.ask("reply", task_id="split-lexer", number=1, text="Try again") == {"error": tasks.REFUSED}
        assert len(at.fakes) == 1 and at.opened == ["claude"]  # no other try by itself, nor asked by the lead
        (card,) = at.cards()
        assert card.question == "Try split-lexer again?"
        at.answer(1)
        await at.until(lambda: of(at).state == REVIEW)
        assert of(at).earlier_sessions == [failed] and of(at).session_id != failed and at.opened == ["claude"] * 2
        at.one_task_and_one_worker("split-lexer")

    at.run(steps)


def test_past_its_turns_without_you_the_leads_answer_waits_and_nothing_starts_until_you_let_it_go_on(walking):
    at = walking([ASKS], QUIETLY, handoff_turns=1)

    async def steps():
        at.drivers()
        await at.ask("submit", brief=whole(at.repo))
        await at.until(lambda: of(at).state == BLOCKED and at.waits())
        before = at.snapshot()
        for _ in range(3):  # the lead answers, and asks again and again how it stands
            said = (await at.ask("reply", task_id="split-lexer", number=1, text="Keep it."))["task"]
            assert (said["state"], said["waiting_on"]) == (BLOCKED, "user") and said["paused"]
            assert (await at.ask("status", task_id="split-lexer"))["task"]["usage"]["turns_without_user"] == 1
            await idle(at)
        assert len(at.fakes) == 1 and len(at.fakes[0].sent) == 1 and at.snapshot() == before  # kept, not sent
        (card,) = at.cards()
        assert card.question == "Let split-lexer go on?"
        at.answer(1)
        await at.until(lambda: of(at).state == REVIEW)
        assert len(at.fakes) == 1 and at.fakes[0].sent[1].startswith(f"You asked: {QUESTION}")
        at.one_task_and_one_worker("split-lexer")

    at.run(steps)


def test_three_at_once_and_the_window_hold_the_next_back_and_after_a_restart_its_yours_to_start(walking):
    at = walking([ASKS], [ASKS], [ASKS])
    ids = ["one", "two", "three", "four"]

    async def first():
        at.drivers()
        for task_id in ids:
            await at.ask("submit", brief=whole(at.repo, task_id))
        await at.until(lambda: all(of(at, t).state == BLOCKED for t in ids[:3]))
        assert of(at, "four").state == QUEUED and "3 handed-over tasks have a session open already" in of(at, "four").why
        await idle(at)
        assert len(at.fakes) == 3 and at.app.handoffs.held == {"four"}
        await at.until(lambda: config_mod.load().driven_sessions)

    at.run(first)
    back = walking(QUIETLY)

    async def after():
        back.drivers()
        await back.ask("cancel", task_id="one")  # there's room now
        await idle(back)
        assert not back.fakes and of(back, "four").state == QUEUED  # started again, it waits for you
        assert (await back.ask("status", task_id="four"))["task"]["waiting_on"] == "user"
        back.app.coordinator.usage = lambda program: 0.95
        (card,) = [card for card in back.cards() if card.title == "four"]
        assert card.question == "Start four?"
        back.app.answer_card(card, number=1)
        assert of(back, "four").state == QUEUED and "of the five-hour window is used" in of(back, "four").why
        await idle(back)
        assert not back.fakes
        back.app.coordinator.usage = lambda program: None  # the window is down again
        await idle(back)
        await back.until(lambda: len(back.fakes) == 1)
        await back.until(lambda: of(back, "four").state == REVIEW)
        assert back.opened == ["claude"]
        for task_id in ids:
            back.one_task_and_one_worker(task_id)

    back.run(after)
