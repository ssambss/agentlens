"""A stand-in agentlens whose tasks go to a simulated worker, to try `agentlens task` and its tools against: no Claude
Code, no model, no window, and nothing of yours. The tests use it, and by hand:

    python tests/simulated_worker.py [a folder for its files]

It prints where it keeps them and what to type in another terminal, and runs until Ctrl+C.

The record, the connection and its answers are agentlens's own (agentlens.handoffs, agentlens.link, agentlens.tasks).
What stands in is the session: `Worker` asks one question, and once that's answered, reports. A task starts as it's
handed over, as in agentlens."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import threading
import time
from pathlib import Path

from agentlens import config as config_mod, link, tasks
from agentlens.coordinator import Coordinator
from agentlens.handoffs import RUNNING, Handoffs

QUESTION = "Keep the old name as an alias?"


class Worker:
    """Does the tasks, a step each time it's called: asks, and reports once it has its answer. `can`: the programs that
    can do one, the first of them the user's default."""

    def __init__(self, folder: Path, projects: list[str], can: tuple[str, ...] = ("claude",)) -> None:
        self.projects = projects
        self.panes: dict[str, str] = {}  # the open sessions: key -> id
        self.heard: list[tuple[str, str]] = []  # what each was sent
        self.stopped: list[str] = []
        board = Coordinator(
            open_task=lambda *a: None, send=lambda *a: False, alive=lambda key: key in self.panes,
            yours_since=lambda *a: False, level=lambda: "off", usage=lambda program: None,
            close=lambda key, why: self.panes.pop(key, None), file=folder / "goals.json")
        self.board = board
        self.handoffs = Handoffs(
            board, launch=self._launch, send=self._send, stop=self.stopped.append,
            cannot=lambda runtime: "" if runtime in can else f"agentlens can't have {runtime} do a task, only "
                                                             f"{', '.join(can)}.",
            default=lambda: can[0], file=folder / "handoffs.json",
            checkout=lambda brief: tasks.wrong_checkout(brief, self.projects))

    def _launch(self, goal, task, session_id: str, more: str, runtime: str, by: str) -> str:
        key = f"pane-{len(self.panes) + 1}"
        self.panes[key] = session_id
        self.board.link(key, goal, task)
        return key

    def _send(self, key: str, text: str, by: str) -> bool:
        self.heard.append((self.panes[key], text))
        return True

    def step(self) -> None:
        for handoff in self.handoffs.all():
            task_id = handoff.brief.task_id
            if handoff.state == RUNNING and not handoff.questions:
                self.handoffs.ask(task_id, handoff.session_id, QUESTION)
            elif handoff.state == RUNNING:
                self.handoffs.finish(task_id, handoff.session_id, {
                    "summary": f"The parser is split. On the old name you said: {handoff.questions[0].reply}",
                    "diff": "src/parser.py | 41 +++++", "changed_files": ["src/parser.py"],
                    "checks": [{"name": "pytest", "outcome": "41 passed"}],
                    "pull_request": "https://github.com/example/demo/pull/7", "open_questions": []})


class StandIn:
    """The stand-in agentlens: its end of the connection, on a thread of its own. `works`: seconds between its
    worker's steps; 0, it takes one only when it's told (`step`)."""

    def __init__(self, home: Path, projects: list[str], works: float = 0.0, can: tuple[str, ...] = ("claude",)) -> None:
        self.projects, self.works = projects, works
        self.worker = Worker(home, projects, can)
        self.asked: list[dict] = []  # each request, as it came
        self.on = True
        self.wall_asked = 0
        self.server = link.LinkServer(link.Host(wall=self._wall, usage=lambda: None, command=lambda message: [],
                                                tasks=self._answer), path=home / "link.json", machine="stand-in")
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)

    def _wall(self):
        self.wall_asked += 1
        return {}, {}

    def _answer(self, message: dict) -> dict:
        self.asked.append(message)
        return tasks.answer(message, self.worker.handoffs if self.on else None, self.projects)

    def step(self) -> None:
        """Its worker's next step, where agentlens does everything with its tasks: on one thread."""
        async def one():
            self.worker.step()
        asyncio.run_coroutine_threadsafe(one(), self._loop).result(10)

    async def _work(self) -> None:
        while True:
            await asyncio.sleep(self.works)
            self.worker.step()

    def __enter__(self) -> StandIn:
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self.server.start(), self._loop).result(10)
        if self.works:
            asyncio.run_coroutine_threadsafe(self._work(), self._loop)
        return self

    def __exit__(self, *_) -> None:
        asyncio.run_coroutine_threadsafe(self.server.close(), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)


BRIEF = """{{
  "version": 1,
  "task_id": "split-parser",
  "linear": "ABC-12",
  "repository": "{project}",
  "objective": "Split the parser from the CLI.",
  "criteria": ["The tests pass", "The CLI works as before"],
  "constraints": ["Leave the docs"],
  "role": "coordinator"
}}
"""


def main() -> int:
    home = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="agentlens-try-"))
    project = home / "demo"
    (project / ".git").mkdir(parents=True, exist_ok=True)  # all that's looked for: tasks are done in a repository
    (home / "brief.json").write_text(BRIEF.format(project=project.as_posix()), encoding="utf-8")
    config_mod.save(config_mod.Config(path=home / "config.yaml", handoffs=True, handoff_projects=[str(project)]))
    run = f'"{Path(sys.executable).as_posix()}" -m agentlens.cli'
    setting = f'$env:AGENTLENS_HOME = "{home}"' if sys.platform == "win32" else f'export AGENTLENS_HOME="{home}"'
    call = "& " if sys.platform == "win32" else ""
    source = Path(__file__).resolve().parent.parent / "src"
    path = f'$env:PYTHONPATH = "{source}"' if sys.platform == "win32" else f'export PYTHONPATH="{source}"'
    with StandIn(home, [str(project)], works=3.0):
        print(f"""A stand-in agentlens is open, with a simulated worker. Its files are in {home}

In another terminal:

  {setting}
  {path}
  {call}{run} task submit --check "{(home / 'brief.json').as_posix()}"
  {call}{run} task submit "{(home / 'brief.json').as_posix()}"
  {call}{run} task status split-parser
  {call}{run} task reply split-parser 1 "Yes, keep it."
  {call}{run} task result split-parser
  {call}{run} task cancel split-parser

For Codex, in ~/.codex/config.toml, only while you try this (each Codex turn uses your plan):

  [mcp_servers.agentlens-try]
  command = "{Path(sys.executable).as_posix()}"
  args = ["-m", "agentlens.cli", "task", "mcp", "--caller", "codex"]
  env = {{ AGENTLENS_HOME = "{home.as_posix()}", PYTHONPATH = "{source.as_posix()}" }}

Ctrl+C ends it.""", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
