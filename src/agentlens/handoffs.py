"""Experimental: handoffs, a task that one session or program hands to agentlens as a brief, for another to do.

The record of each outlives both sides: who does it, what they asked and were told, and what came of it. So
either can come back to the task later, or after a restart, without the other's conversation, and asking again
never starts the work twice.

A handoff's task is a task on the coordinator's board (agentlens.coordinator), in a goal of its own that has no
lead: the board's file, its sessions' panes and how they come back at launch are the coordinator's. Here is only
what the board has no place for, under the task's own id: the brief, the finer state, the questions and replies,
and the result. It's in a file of its own, ~/.agentlens/handoffs.json, made with the first handoff, so goals.json
stays as an older agentlens reads it. That file is written first and the board follows it (Handoffs.settle), never
the other way, so there's one answer to how a task stands.

Nothing here starts work by itself: not agentlens starting, not the setting coming back on. `dispatch` does, when
it's called: as a program hands a task over (agentlens.tasks), or you start one. One that waited for room goes on in
`tick`. Who does it is agentlens.workers' to say. No conversation is kept, only what's handed over, asked, answered
and reported, each held to a length.

How far it goes without you: each turn its sessions end is counted, once, and kept. With turns per task set, one that
has had that many since you last had it go on starts nothing more by itself (`paused`): an answer from whoever handed
it over is kept, and one that waited for room waits on. What you do yourself lets it go on, with as many again
(`go_on`, and your answers, retries and messages in its session). What it used is its program's own report
(agentlens.metrics), never a share of your plan, whose window is only ever the program's own (`quota`).
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentlens import coordinator as coordinator_mod, keys as keys_mod, providers, workers
from agentlens.coordinator import Coordinator, Goal, Task, short
from agentlens.metrics import Used
from agentlens.preferences import home, write_whole
from agentlens.report import counted
from agentlens.workers import Choice

BRIEF_VERSION = 1  # of what a brief has in it
FILE_VERSION = 1  # of handoffs.json
WORKER = "worker"  # what the one that does a task is to it: no role for whoever hands it over
USER, CALLER = "user", "caller"  # who a question waits on, and who answered it: you, or whoever handed the task over

QUEUED = "queued"  # handed over, and not started
RUNNING = "running"
BLOCKED = "blocked"  # it asked something, or can't start: `why` says
REVIEW = "awaiting_review"  # its result is in
DONE = "done"  # that was accepted
CANCELLED = "cancelled"
FAILED = "failed"
OVER = {DONE, CANCELLED, FAILED}
# How each reads on the board, which knows three. One that's blocked before it has a session is planned there.
ON_BOARD = {QUEUED: coordinator_mod.PLANNED, RUNNING: coordinator_mod.RUNNING, BLOCKED: coordinator_mod.RUNNING,
            REVIEW: coordinator_mod.RUNNING, **{state: coordinator_mod.DONE for state in OVER}}

TEXT_CHARS = 4000  # one text: a question, a summary, an objective. Context for the task, not a conversation
ITEMS = 50  # in one list
LINE_CHARS = 300
LOCK_SECONDS = 5
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
LINEAR = re.compile(r"[A-Z][A-Z0-9]*-\d+|https://linear\.app/\S+")
OPTIONS = 7  # answers a question offers to pick from
CARRY_ON = "agentlens stopped while you were on this task. Carry on from where you were."
REVIEWED = "Is this result what's wanted?"  # what the record has you asked by, when you send a result back
# What the record has for a session whose program names it itself, until it has: nothing has been asked of it by then.
NOT_YET = "unnamed-"
IN_ITS_SESSION = "(answered in its session)"  # your reply to a question, when you wrote to the session itself


class HandoffError(ValueError):
    """It can't be done: why, and what to do about it, in a sentence for whoever asked."""


class BriefError(HandoffError):
    """The brief isn't one: everything that's wrong with it."""


class UnknownTask(HandoffError):
    """Nothing has been handed over under that id."""


class UsersToAnswer(HandoffError):
    """The question is for you, so whoever handed the task over can't answer it."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# What's handed over and what comes back ----------------------------------------------------------


@dataclass(frozen=True)
class Brief:
    """What's to be done, whole enough to start on without the conversation it came from."""

    task_id: str  # whoever hands it over names it: the same id is the same task, however often it's sent
    linear: str  # the Linear issue it's for: its id or its address
    repository: str  # the folder it's in on this computer
    objective: str
    criteria: tuple[str, ...]  # how it's judged done
    constraints: tuple[str, ...]  # what's out of scope, and what was decided. None: an empty list
    role: str  # whoever hands it over, by what they are to the task: "coordinator"
    runtime: str = ""  # the program they'd have do it ("claude"), if they mind
    version: int = BRIEF_VERSION

    @classmethod
    def parse(cls, data: Any) -> Brief:
        """A brief as another program gives it. Everything wrong with it at once, not one thing a try."""
        if not isinstance(data, dict):
            raise BriefError("A brief is an object with a version, task_id, linear, repository, objective, criteria, "
                             "constraints and role.")
        version = data.get("version")
        if version != BRIEF_VERSION or isinstance(version, bool):
            raise BriefError(f"This agentlens takes briefs of version {BRIEF_VERSION}, and this one " + (
                "doesn't say its version." if version is None else f"is of version {version!r}."))
        wrong: list[str] = []
        known = {f.name for f in fields(cls)}
        if unknown := sorted(str(name) for name in data if name not in known):
            wrong.append(f"a brief has no {', '.join(unknown)}")

        def text(name: str, limit: int, needed: bool = True) -> str:
            return _text(data.get(name), name, limit, wrong, needed)

        brief = cls(
            task_id=text("task_id", 64), linear=text("linear", LINE_CHARS), repository=text("repository", LINE_CHARS),
            objective=text("objective", TEXT_CHARS), criteria=_texts(data.get("criteria"), "criteria", wrong),
            constraints=_texts(data.get("constraints"), "constraints", wrong, empty=True),
            role=text("role", 64), runtime=text("runtime", 64, needed=False).lower())
        if brief.task_id and not TASK_ID.fullmatch(brief.task_id):
            wrong.append("task_id takes letters, digits, '.', '_' and '-', 64 at most")
        if brief.linear and not LINEAR.fullmatch(brief.linear):
            wrong.append("linear is an issue's id, like ABC-12, or its https://linear.app address")
        if wrong:
            raise BriefError(f"This brief can't be taken: {'; '.join(wrong)}.")
        return brief

    def message(self) -> str:
        """The brief, as the session that does it reads it."""
        parts = [self.objective, f"It's for {self.linear}.", "It's done when:\n" + _bullets(self.criteria)]
        if self.constraints:
            parts.append("Keep to this:\n" + _bullets(self.constraints))
        return "\n\n".join(parts)


@dataclass
class Question:
    number: int  # in the order they were asked, from 1
    text: str
    asked: str
    reply: str = ""
    replied: str = ""
    delivered: bool = False  # the session that asked has the reply
    for_user: bool = False  # only you can answer it: whoever handed the task over can't
    options: list[str] = field(default_factory=list)  # the answers to pick from, if it gave any
    replied_by: str = ""  # USER or CALLER


@dataclass
class Check:
    name: str  # what was run or looked at
    outcome: str  # what came of it


@dataclass
class Result:
    summary: str
    changed_files: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    pull_request: str = ""
    open_questions: list[str] = field(default_factory=list)
    at: str = ""
    diff: str = ""  # the size and shape of the change, as git diff --stat has it

    @classmethod
    def parse(cls, data: Any) -> Result:
        if not isinstance(data, dict):
            raise HandoffError("A result is an object with a summary, diff, changed_files, checks, pull_request and "
                               "open_questions.")
        wrong: list[str] = []
        if unknown := sorted(str(name) for name in data if name not in {f.name for f in fields(cls)}):
            wrong.append(f"a result has no {', '.join(unknown)}")
        checks = []
        for raw in data.get("checks") or [] if isinstance(data.get("checks") or [], list) else [None]:
            raw = raw if isinstance(raw, dict) else {}
            checks.append(Check(_text(raw.get("name"), "a check's name", LINE_CHARS, wrong),
                                _text(raw.get("outcome"), "a check's outcome", LINE_CHARS, wrong)))
        result = cls(
            summary=_text(data.get("summary"), "summary", TEXT_CHARS, wrong),
            changed_files=list(_texts(data.get("changed_files", []), "changed_files", wrong, empty=True, items=500)),
            checks=checks, pull_request=_text(data.get("pull_request"), "pull_request", LINE_CHARS, wrong, False),
            open_questions=list(_texts(data.get("open_questions", []), "open_questions", wrong, empty=True)),
            at=_now(), diff=_text(data.get("diff"), "diff", TEXT_CHARS, wrong, False) and _lines(data["diff"]))
        if result.pull_request and not re.fullmatch(r"https?://\S+", result.pull_request):
            wrong.append("pull_request is its address")
        if wrong:
            raise HandoffError(f"This result can't be taken: {'; '.join(dict.fromkeys(wrong))}.")
        return result


@dataclass
class Handoff:
    brief: Brief
    goal_id: str  # its goal on the board, where it's task 1
    state: str = QUEUED
    why: str = ""  # what it's blocked on, how it failed, or why it hasn't started
    runtime: str = ""  # the program that does it, settled as its first session starts, and kept: a retry has the same
    session_id: str = ""  # the session that does it, saved before it starts, or before it's told anything (NOT_YET)
    earlier_sessions: list[str] = field(default_factory=list)  # the ones that failed
    questions: list[Question] = field(default_factory=list)
    result: Result | None = None
    late: Result | None = None  # one that came once it was cancelled: kept, and it stays cancelled
    submitted: str = ""
    changed: str = ""
    caller: str = ""  # the program that handed it over, by its own account: not its role, nor who does the task
    picked: str = ""  # the program you picked for it, over what its brief and your settings say
    chosen_by: str = ""  # what `runtime` came from, as it started (workers.FROM)
    turns: int = 0  # the turns its sessions have ended, each counted once: all of them, yours too
    last_turn: str = ""  # the id of the last one counted, so the same one told twice is counted once
    go_ahead: int = 0  # `turns` when you last had it go on: the turns per task are counted from there

    @property
    def folder(self) -> Path:
        return Path(self.brief.repository).expanduser()

    @property
    def unnamed(self) -> bool:
        """Its session is starting, or never did: it has been told nothing."""
        return self.session_id.startswith(NOT_YET)

    @property
    def open_question(self) -> Question | None:
        """The first it waits on an answer to."""
        return next((q for q in self.questions if not q.replied), None)


def _undelivered(handoff: Handoff) -> list[Question]:
    return [q for q in handoff.questions if q.replied and not q.delivered]


def _answers(questions: list[Question]) -> str:
    return "\n\n".join(map(_answer, questions))


def _answer(question: Question) -> str:
    """A reply as its session reads it: whose it is, as only yours can allow what's yours to."""
    if question.text == REVIEWED:
        return f"The user looked at your result, and wants more: {question.reply}"
    whose = "The user's answer" if question.replied_by == USER else "The answer"
    return f"You asked: {question.text}\n\n{whose}: {question.reply}"


def _bullets(items: tuple[str, ...]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _text(value: Any, name: str, limit: int, wrong: list[str], needed: bool = True) -> str:
    if value is None or isinstance(value, str) and not value.strip():
        if needed:
            wrong.append(f"it has no {name}" if not name.startswith("a ") else f"{name} is missing")
        return ""
    if not isinstance(value, str):
        wrong.append(f"{name} isn't text")
        return ""
    value = value.strip()
    if len(value) > limit:
        wrong.append(f"{name} is {len(value):,} characters, and {limit:,} is the most")
    return value


def _lines(value: str) -> str:
    """A text whose lines line up, as git diff --stat's do: the blank lines around it go, and its first line's indent
    stays, as the others keep theirs."""
    return re.sub(r"\A(?:[ \t]*\r?\n)+", "", value.rstrip())


def _texts(value: Any, name: str, wrong: list[str], empty: bool = False, items: int = ITEMS) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        wrong.append(f"{name} isn't a list of texts" if value is not None else
                     f"it has no {name}{' (none is an empty list)' if empty else ''}")
        return ()
    if not value and not empty:
        wrong.append(f"{name} is empty")
    if len(value) > items:
        wrong.append(f"{name} has {len(value)}, and {items} is the most")
    if any(len(v) > TEXT_CHARS for v in value):
        wrong.append(f"one of {name} is over {TEXT_CHARS:,} characters")
    return tuple(v.strip() for v in value)


# The file -----------------------------------------------------------------------------------------


def path() -> Path:
    return home() / "handoffs.json"


def load(file: Path | None = None) -> tuple[dict[str, Handoff], list[Any]]:
    """The handoffs by task id, and the ones it can't read, to be written back as they were. No file: none. One
    that's of a newer agentlens, or isn't what it should be, is an error, so it's never written over."""
    file = file or path()
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, []
    except OSError as e:
        raise HandoffError(f"Couldn't read {file}: {e.strerror or e}.") from e
    try:
        data = json.loads(text)
        version, rows = data["version"], data["handoffs"]
    except (ValueError, KeyError, TypeError) as e:
        raise HandoffError(f"{file} isn't a list of handoffs agentlens can read. Put it right, or move it away to "
                           "start without it.") from e
    if version != FILE_VERSION or not isinstance(rows, list):
        raise HandoffError(f"{file} is from another version of agentlens ({version!r}, and this one reads "
                           f"{FILE_VERSION}). It's left as it is: update agentlens to use it.")
    found: dict[str, Handoff] = {}
    unread = []
    for row in rows:
        try:
            handoff = _handoff(row)
            found[handoff.brief.task_id] = handoff
        except (TypeError, ValueError, KeyError, AttributeError):
            unread.append(row)
    return found, unread


def _handoff(row: dict) -> Handoff:
    brief = dict(row["brief"])
    checked = Brief(**{**brief, "criteria": tuple(brief["criteria"]), "constraints": tuple(brief["constraints"])})
    results = {name: Result(**{**row[name], "checks": [Check(**c) for c in row[name]["checks"]]})
               for name in ("result", "late") if row.get(name)}
    handoff = Handoff(**{**row, "brief": checked, "questions": [Question(**q) for q in row["questions"]], **results})
    if handoff.state not in ON_BOARD:
        raise ValueError(handoff.state)
    return handoff


def save(handoffs: dict[str, Handoff], unread: list[Any], file: Path | None = None) -> None:
    file = file or path()
    file.parent.mkdir(parents=True, exist_ok=True)
    write_whole(file, json.dumps({"version": FILE_VERSION, "handoffs": [
        *(asdict(h) for h in handoffs.values()), *unread]}, indent=1))


@contextmanager
def _alone(file: Path) -> Iterator[None]:
    """One at a time, among every agentlens on this computer: two reading the file, then each writing what it
    made of it, would both take the same task."""
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.with_name(f".{file.name}.lock").open("a+b") as held:
        until = time.monotonic() + LOCK_SECONDS
        while not _lock(held):
            if time.monotonic() > until:
                raise HandoffError("Another agentlens is busy with the handoffs, and hasn't finished. Try again.")
            time.sleep(0.01)
        try:
            yield
        finally:
            _unlock(held)


if sys.platform == "win32":
    import msvcrt

    def _lock(held: Any) -> bool:
        held.seek(0)
        try:
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(held: Any) -> None:
        held.seek(0)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(held: Any) -> bool:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(held: Any) -> None:
        fcntl.flock(held, fcntl.LOCK_UN)


# What can be done with them -----------------------------------------------------------------------


class Handoffs:
    """The handoffs, and what each side can do with one. The app gives it what it needs from the panes:

    `launch(goal, task, session_id, more, runtime, by)` opens the session with that id in that program, and gives its
    pane's key, empty if it couldn't: one with no conversation yet starts on the task's brief, any other goes on with
    its own, told `more`, all of it from USER or else as from CALLER. `send(key, text, by)` gives a session a message, an answer from USER or CALLER, and says
    whether it could. `stop(key)` stops its turn, and leaves it open.
    `cannot(runtime)` says why that program can't do a task here, empty if it can. `project(folder)` is the one you
    picked for the project a folder is in, if you did, and `default()` the one for any. `checkout(brief)` says what's
    wrong with the folder a brief is for, beyond that it's there. `mode()` is the permission mode a session starts in,
    and `waits(key)` what the session there waits on you for, if it does, for whoever asks how its task stands.

    What it uses and how far it goes: `turn_limit()` is the turns a task has without you, by your settings (0: no
    limit). `quota(runtime)` is how much of that program's own plan window is used, None if that isn't known: by
    default the coordinator's reading of its five-hour window, as one program's quota says nothing of another's.
    `used(runtime, sessions)` is what those sessions of that program
    reported their replies used (agentlens.metrics), None if that isn't known. `names_it(runtime)`: that program gives a
    session its id itself: it's kept as `began` is told it, before the session is told anything."""

    def __init__(self, coordinator: Coordinator, *, launch: Callable[[Goal, Task, str, str, str, str], str],
                 send: Callable[[str, str, str], bool], stop: Callable[[str], None], cannot: Callable[[str], str],
                 default: Callable[[], str], project: Callable[[Path], str] = lambda folder: "",
                 checkout: Callable[[Brief], str] = lambda brief: "", mode: Callable[[], str] = lambda: "default",
                 waits: Callable[[str], str] = lambda key: "", file: Path | None = None,
                 turn_limit: Callable[[], int] = lambda: 0, quota: Callable[[str], float | None] | None = None,
                 used: Callable[[str, list[str]], list[Used] | None] = lambda runtime, sessions: None,
                 names_it: Callable[[str], bool] = lambda runtime: False) -> None:
        self.coordinator = coordinator
        self.launch, self.send, self.stop = launch, send, stop
        self.cannot, self.default, self.project, self.checkout = cannot, default, project, checkout
        self.mode, self.waits, self.file = mode, waits, file
        self.turn_limit, self.used, self.names_it = turn_limit, used, names_it
        self.quota = quota or (lambda runtime: coordinator.usage(runtime))
        self.held: set[str] = set()  # tasks that were to start and had no room: they start once there is (tick)
        self._seen: tuple[Any, list[Handoff]] | None = None  # the file as `listed` last read it, and which that was
        self._lock = threading.Lock()

    # Reading and writing ------------------------------------------------------------------------

    def all(self) -> list[Handoff]:
        return list(load(self.file)[0].values())

    def listed(self) -> list[Handoff]:
        """The same, to look at and not change, read again only once the file has changed: none if it can't be."""
        file = self.file or path()
        try:
            stat = file.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if self._seen is None or self._seen[0] != stamp:
                self._seen = stamp, self.all()
        except (OSError, HandoffError):
            return []
        return self._seen[1]

    def get(self, task_id: str) -> Handoff:
        return self._of(load(self.file)[0], task_id)

    @staticmethod
    def _of(handoffs: dict[str, Handoff], task_id: str) -> Handoff:
        handoff = handoffs.get(str(task_id))
        if handoff is None:
            raise UnknownTask(f"No task called {task_id} has been handed over.")
        return handoff

    @contextmanager
    def _changing(self, task_id: str | None = None) -> Iterator[Any]:
        """The handoff to change (or all of them, by id), as it is now in the file: saved after, and then on the
        board, unless what's done with it fails."""
        with self._lock:
            with _alone(self.file or path()):
                handoffs, unread = load(self.file)
                handoff = None if task_id is None else self._of(handoffs, task_id)
                before = {key: asdict(h) for key, h in handoffs.items()}
                yield handoffs if handoff is None else handoff
                changed = [h for key, h in handoffs.items() if asdict(h) != before.get(key)]
                for h in changed:
                    h.changed = _now()
                if changed:
                    save(handoffs, unread, self.file)
            for h in changed:
                self._to_board(h)

    def _to_board(self, handoff: Handoff) -> None:
        """Its goal and task on the board, as the handoff has it."""
        board = self.coordinator
        board.handed[handoff.goal_id] = handoff.brief.task_id
        goal = board.goals.get(handoff.goal_id)
        before = asdict(goal) if goal is not None else None
        if goal is None:
            goal = board.goals[handoff.goal_id] = Goal(handoff.goal_id, str(handoff.folder), "", self.mode(),
                                                       title=short(handoff.brief.objective))
        task = goal.task(1)
        if task is None:
            task = Task(1, short(handoff.brief.objective, 80), handoff.brief.message())
            goal.tasks.append(task)
        task.status = ON_BOARD[handoff.state] if handoff.session_id or handoff.state in OVER else coordinator_mod.PLANNED
        task.session_id = handoff.session_id
        goal.started = len(handoff.earlier_sessions) + bool(handoff.session_id)
        goal.done = handoff.state in OVER
        if handoff.state in OVER:
            said = handoff.result.summary if handoff.state == DONE and handoff.result else handoff.why
            task.report = short(f"{handoff.state}: {said}" if said else handoff.state, 300)
        if asdict(goal) != before:
            board.save()

    def settle(self) -> None:
        """When it's turned on, or agentlens starts: the board as the handoffs have it, where agentlens stopped
        between writing the two, or the board's file is an older one. Starts nothing."""
        for handoff in self.all():
            self._to_board(handoff)

    def _task(self, handoff: Handoff) -> tuple[Goal, Task]:
        goal = self.coordinator.goals.get(handoff.goal_id)
        task = goal.task(1) if goal is not None else None
        if goal is None or task is None:
            self._to_board(handoff)
            goal = self.coordinator.goals[handoff.goal_id]
            task = goal.tasks[0]
        return goal, task

    def key(self, handoff: Handoff) -> str:
        """The pane of the session that does it, if it's open here."""
        key = self.coordinator.key_of(*self._task(handoff))
        return key if key and self.coordinator.alive(key) else ""

    # Whoever hands it over ------------------------------------------------------------------------

    def submit(self, data: Any, caller: str = "") -> tuple[Handoff, bool]:
        """Takes a brief, and says whether it's new. The same one again is the one it has, however it stands, so
        sending it twice is safe, whoever does. Another under the same id isn't taken. `caller`: the program that
        hands it over, kept beside the brief and never read from it."""
        brief = Brief.parse(data)
        with self._changing() as handoffs:
            known = handoffs.get(brief.task_id)
            if known is None and brief.task_id in self._unread():
                raise HandoffError(f"{brief.task_id} was handed over to a newer agentlens, and this one can't read how it "
                                   "stands. Once the user has updated it, try again.")
            if known is None:
                known = handoffs[brief.task_id] = Handoff(brief, uuid.uuid4().hex[:8], submitted=_now(), caller=caller)
                return known, True
            if known.brief != brief:
                differs = ", ".join(f.name for f in fields(Brief) if getattr(brief, f.name) != getattr(known.brief, f.name))
                raise HandoffError(f"{brief.task_id} is already handed over, with another {differs}. Give a new task its "
                                   "own id, or cancel that one.")
            return known, False

    def _unread(self) -> set[str]:
        """The ids of those in the file that it can't read, as a newer agentlens kept them: taken, all the same."""
        return {str(row["brief"].get("task_id")) for row in load(self.file)[1]
                if isinstance(row, dict) and isinstance(row.get("brief"), dict)}

    def choice(self, brief: Brief, handoff: Handoff | None = None) -> Choice:
        """The program that does it: the one you picked for the task, or that its brief asks for; else the one you
        picked for its project; else your default. One that has had a session stays with the program of that. `handoff`:
        the task, if it's been handed over. If it can't do it, the choice says why, and is no other for that."""
        asked = [(handoff.picked, workers.PICKED), (handoff.runtime, handoff.chosen_by)] if handoff is not None else []
        runtime, by = next((found for found in (*asked, (brief.runtime, workers.BRIEF),
                                                (self.project(Path(brief.repository).expanduser()), workers.PROJECT))
                            if found[0]), (self.default(), workers.DEFAULT))
        if handoff is not None and handoff.state != FAILED and (handoff.session_id or handoff.state in OVER):
            return Choice(runtime, by)  # it's under way, or over: nothing is to start
        return Choice(runtime, by, self._in_the_way(brief, runtime))

    def _in_the_way(self, brief: Brief, runtime: str) -> str:
        """Why it can't start on the task, as things are: the brief's role, its folder, the program."""
        if brief.role.casefold() == WORKER:
            return (f"Its brief's role is {brief.role}, and that's what whoever does the task is to it. Cancel it, and "
                    "hand it over again with what whoever hands it over is, such as coordinator.")
        return self._no_folder(brief) or self.checkout(brief) or self.cannot(runtime)

    def dispatch(self, task_id: str) -> Handoff:
        """Starts the session that does it. Whoever asks first does: for anyone after, or once it's over, it's
        the handoff as it stands, so a task never has two."""
        with self._changing(task_id) as handoff:
            if handoff.session_id or handoff.state not in (QUEUED, BLOCKED):
                return handoff
            self.held.discard(task_id)
            choice = self.choice(handoff.brief, handoff)
            if choice.in_the_way:
                handoff.state, handoff.why = BLOCKED, choice.in_the_way
                return handoff
            if why := self._no_room(handoff, choice.runtime):
                handoff.state, handoff.why = QUEUED, why
                self.held.add(task_id)
                return handoff
            # Kept before it starts: should agentlens stop right here, the next try continues this session.
            handoff.runtime, handoff.chosen_by, handoff.session_id = choice.runtime, choice.by, (
                NOT_YET if self.names_it(choice.runtime) else "") + str(uuid.uuid4())
            handoff.state, handoff.why = RUNNING, ""
        # The pane of one that failed stays open, as a session of yours: what's said to this task goes to the new one.
        for key in [key for key, (goal_id, _) in self.coordinator.keys.items() if goal_id == handoff.goal_id]:
            del self.coordinator.keys[key]
        return self._launch(handoff, new=True)

    def began(self, task_id: str, before: str, session_id: str) -> Handoff:
        """The program has named the session that was to start as `before`: from here on that's the one doing it. Called
        before it's told anything, so of two started for one task, only the first here gets the brief."""
        with self._changing(task_id) as handoff:
            if handoff.session_id != before or handoff.state in OVER:
                raise HandoffError(f"{task_id} has gone on without this session: it isn't to start.")
            handoff.session_id = session_id
            return handoff

    def pick(self, task_id: str, runtime: str) -> Handoff:
        """You pick the program that does it, over what its brief and your settings say. Empty takes that back. It
        starts nothing, and one that has a session keeps it: a task never has two."""
        with self._changing(task_id) as handoff:
            if handoff.state in (DONE, CANCELLED):
                raise HandoffError(f"{task_id} is {handoff.state}.")
            if handoff.session_id and handoff.state != FAILED:
                raise HandoffError(f"{task_id} has a session in {handoff.runtime} already, and a task never has two.")
            handoff.picked = str(runtime or "").strip().lower()
            if not handoff.picked and handoff.chosen_by == workers.PICKED:
                handoff.runtime = handoff.chosen_by = ""  # it had that program only because you'd picked it
            return handoff

    def tick(self) -> None:
        """Now and then, while agentlens is open: a task that waited for room starts once there is some, and an answer
        given through another agentlens reaches its session here, if that's at work. Not one that has had its turns
        without you: that waits for you. Each that waits is tried in turn, as the room one has is another's quota."""
        for handoff in self.listed():
            task_id = handoff.brief.task_id
            if self._spent(handoff):
                continue
            if task_id in self.held:
                self.dispatch(task_id)
            elif handoff.state == RUNNING and _undelivered(handoff) and self.coordinator.at_work(self.key(handoff)):
                self._deliver(handoff)

    def _no_room(self, handoff: Handoff, runtime: str) -> str:
        """Why no session can start for it now, in `runtime`: the coordinator's limits, over every handoff. A plan
        window is the program's own, so another program's says nothing of it."""
        others = [h for h in self.all() if h.goal_id != handoff.goal_id]
        if sum(len(self.coordinator.running(self._task(h)[0])) for h in others) >= coordinator_mod.AT_ONCE:
            return (f"{coordinator_mod.AT_ONCE} handed-over tasks have a session open already, the most at once. "
                    "It can start once one of them is done.")
        used = self.quota(runtime)
        if used is not None and used >= coordinator_mod.USAGE_STOP:
            whose = "the" if runtime == providers.CLAUDE else f"{providers.get(runtime).name}'s"
            return (f"{used:.0%} of {whose} five-hour window is used, and none start past "
                    f"{coordinator_mod.USAGE_STOP:.0%}. It can start once that's down.")
        return ""

    # What it uses, and how far it goes without you ------------------------------------------------------

    def limit(self) -> int:
        """The turns a task has without you, by your settings: 0, no limit."""
        try:
            return max(0, int(self.turn_limit() or 0))
        except (TypeError, ValueError):
            return 0

    def _spent(self, handoff: Handoff) -> bool:
        """Whether it has had its turns without you: nothing more starts for it by itself."""
        limit = self.limit()
        return bool(limit) and handoff.turns - handoff.go_ahead >= limit

    def paused(self, handoff: Handoff) -> str:
        """Why it waits on you though nothing else of it does: it has had its turns without you. Empty if it hasn't,
        or it waits on you anyway, or it's over."""
        if not self._spent(handoff) or handoff.state in (*OVER, REVIEW):
            return ""
        question = handoff.open_question
        if handoff.state == BLOCKED and (not handoff.session_id or question is not None and question.for_user):
            return ""
        return (f"It has had {counted(handoff.turns - handoff.go_ahead, 'turn')} since the user last had it go on, and "
                f"{self.limit()} is the most a task has in their settings. Nothing more starts for it by itself until "
                "they let it go on, in agentlens.")

    def turned(self, task_id: str, session_id: str, turn_id: str = "") -> Handoff:
        """The session doing it ended a turn, which `turn_id` names if it can: counted once, however often it's told,
        and kept, so the count holds after a restart. A turn of any other session isn't the task's."""
        with self._changing(task_id) as handoff:
            if session_id and session_id == handoff.session_id and not (turn_id and turn_id == handoff.last_turn):
                handoff.turns += 1
                handoff.last_turn = turn_id
            return handoff

    def go_on(self, task_id: str) -> Handoff:
        """You let one that has had its turns without you go on: it has as many again from here, and what waited on
        that reaches it now."""
        with self._changing(task_id) as handoff:
            if handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state}.")
            handoff.go_ahead = handoff.turns
        if task_id in self.held or handoff.state == QUEUED and not handoff.session_id:
            return self.dispatch(task_id)
        return self.hear(task_id)

    def usage(self, handoff: Handoff) -> list[Used] | None:
        """What its sessions reported their replies used, by model: none yet if it hasn't had one, and None if it
        isn't known, as for a program agentlens can't read that of, or a session not on this computer."""
        sessions = [s for s in (*handoff.earlier_sessions, handoff.session_id) if s and not s.startswith(NOT_YET)]
        return self.used(handoff.runtime, sessions) if sessions else []

    @staticmethod
    def _no_folder(brief: Brief) -> str:
        folder = Path(brief.repository).expanduser()
        return "" if folder.is_absolute() and folder.is_dir() else (
            f"There's no folder {brief.repository} on this computer. Cancel it, and hand it over again with the "
            "folder the repository is in.")

    def _launch(self, handoff: Handoff, new: bool = False) -> Handoff:
        """Opens its session: a new one on the brief, or the one it has, with the answers it hasn't got."""
        goal, task = self._task(handoff)
        answers = _undelivered(handoff)
        by = USER if answers and all(q.replied_by == USER for q in answers) else CALLER
        opened = self.launch(goal, task, handoff.session_id, _answers(answers) or CARRY_ON, handoff.runtime, by)
        if opened and not answers:
            return handoff
        with self._changing(handoff.brief.task_id) as now:
            if opened:
                for question in now.questions:
                    question.delivered = question.delivered or any(question.number == q.number for q in answers)
            elif not new:  # it stands as it did: whoever has the session open may well be at work in it
                raise HandoffError(f"The session doing {now.brief.task_id} couldn't be opened here. If it's open in a "
                                   "terminal or another agentlens, it goes on there; else try again.")
            elif now.session_id == handoff.session_id and now.state == RUNNING:
                now.state, now.why = BLOCKED, f"agentlens couldn't open a session in {now.brief.repository}."
                now.session_id = now.runtime = now.chosen_by = ""  # it never was: the next try starts it
        return now

    def retry(self, task_id: str) -> Handoff:
        """Has another go at one that isn't getting anywhere. One with a session carries on in that one: a second
        is only ever started for one that failed, on the same program as before. It's yours to ask, so it has its turns
        without you again."""
        handoff = self.get(task_id)
        if handoff.state in (DONE, CANCELLED):
            raise HandoffError(f"{task_id} is {handoff.state}. Hand it over again under another id to have it done again.")
        if handoff.go_ahead != handoff.turns:
            with self._changing(task_id) as now:
                now.go_ahead = now.turns
        if handoff.state == FAILED:
            with self._changing(task_id) as now:
                if now.state == FAILED:  # else another got here first
                    now.earlier_sessions.append(now.session_id)
                    now.state, now.why, now.session_id = QUEUED, "", ""
            return self.dispatch(task_id)
        if not handoff.session_id:
            return self.dispatch(task_id)
        if handoff.state == REVIEW or handoff.open_question is not None:
            return handoff  # it waits on whoever handed it over, not on its session
        if key := self.key(handoff):
            if not self.coordinator.at_work(key):  # back from last time, paused
                if _undelivered(handoff):
                    self._deliver(handoff)
                else:
                    self.send(key, CARRY_ON, CALLER)
            return self.get(task_id)
        return self._launch(handoff)

    def reply(self, task_id: str, number: int, text: str, by: str = CALLER) -> Handoff:
        """Answers question `number`: always which, so an answer sent again can't end up on the next question. The
        same answer again is fine, and gives it to the session if it hadn't got it. `by`: USER, you, in agentlens, or
        CALLER, whoever handed it over, who can't answer one that's for you. Yours lets it go on whatever its turns; one
        of theirs, once it has had its turns without you, is kept for when you let it."""
        wrong: list[str] = []
        text = _text(text, "reply", TEXT_CHARS, wrong)
        if wrong:
            raise HandoffError(f"That can't be sent: {'; '.join(wrong)}.")
        with self._changing(task_id) as handoff:
            if handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state}: nothing is waiting on an answer.")
            question = next((q for q in handoff.questions if q.number == number), None)
            if question is None:
                raise HandoffError(f"{task_id} has no question {number}." + (
                    "" if handoff.questions else " It hasn't asked any."))
            if question.for_user and by != USER:
                raise UsersToAnswer(f"Question {question.number} of {task_id} is the user's to answer, in agentlens, "
                                    "under Decisions. Tell them it waits on them.")
            if question.replied and question.reply != text:
                raise HandoffError(f"Question {question.number} of {task_id} has been answered: {question.reply}")
            if not question.replied:
                question.reply, question.replied, question.replied_by = text, _now(), by
            if handoff.open_question is None and handoff.state == BLOCKED:
                handoff.state, handoff.why = RUNNING, ""
            elif handoff.open_question is not None:
                handoff.why = handoff.open_question.text
            if by == USER:
                handoff.go_ahead = handoff.turns  # yours: it has its turns without you again
        if not self._spent(handoff):  # else it's kept, and reaches it once you let it go on
            self._deliver(handoff)
        return self.get(task_id)

    def _deliver(self, handoff: Handoff) -> None:
        """Gives the session the answers it hasn't got, once. One that isn't open gets them when it's back."""
        key = self.key(handoff)
        if not key or not _undelivered(handoff):
            return
        with self._changing(handoff.brief.task_id) as now:
            for by in (CALLER, USER):  # each with its own note, so it's plain whose it is
                waiting = [q for q in _undelivered(now) if (q.replied_by == USER) == (by == USER)]
                if waiting and self.send(key, _answers(waiting), by):
                    for question in waiting:
                        question.delivered = True

    def answered_there(self, task_id: str, before: datetime) -> Handoff:
        """You wrote to its session itself, at `before`: what it had asked by then is answered, and not asked again.
        You've had it go on, so it has its turns without you again."""
        with self._changing(task_id) as handoff:
            for question in handoff.questions:
                if not question.replied and datetime.fromisoformat(question.asked) < before:
                    question.reply, question.replied, question.replied_by = IN_ITS_SESSION, _now(), USER
                    question.delivered = True
            handoff.go_ahead = handoff.turns  # you've had it go on
            if handoff.state == BLOCKED and handoff.session_id:
                asked = handoff.open_question
                handoff.state, handoff.why = (RUNNING, "") if asked is None else (BLOCKED, asked.text)
            return handoff

    def send_back(self, task_id: str, text: str) -> Handoff:
        """You want more of it than its result has: it goes on in the session it has, told `text` as from you. Kept
        among its questions, as your answer to whether the result is what was wanted, so it gets there once."""
        wrong: list[str] = []
        text = _text(text, "what you want", TEXT_CHARS, wrong)
        if wrong:
            raise HandoffError(f"That can't be sent: {'; '.join(wrong)}.")
        with self._changing(task_id) as handoff:
            if handoff.state != REVIEW:
                raise HandoffError(f"{task_id} is {handoff.state}: it has no result to send back.")
            now = _now()
            handoff.questions.append(Question(len(handoff.questions) + 1, REVIEWED, now, text, now, for_user=True,
                                              replied_by=USER))
            handoff.state, handoff.why = RUNNING, ""
            handoff.go_ahead = handoff.turns
        return self.hear(task_id)

    def hear(self, task_id: str) -> Handoff:
        """Its session gets the answers it hasn't got, opened again for them if it isn't."""
        handoff = self.get(task_id)
        if self.key(handoff):
            self._deliver(handoff)
            return self.get(task_id)
        return self._launch(handoff) if _undelivered(handoff) and handoff.state == RUNNING else handoff

    def accept(self, task_id: str) -> Handoff:
        """Its result has been reviewed, and is what was wanted: it's done, and its session closes."""
        with self._changing(task_id) as handoff:
            if handoff.state == DONE:
                return handoff
            if handoff.state != REVIEW:
                raise HandoffError(f"{task_id} is {handoff.state}: it has no result to accept.")
            handoff.state, handoff.why = DONE, ""
        if key := self.key(handoff):
            self.coordinator.close(key, "task done")
        return handoff

    def cancel(self, task_id: str, why: str = "") -> Handoff:
        """It's not wanted any more. Its session's turn stops, and the session stays open, yours."""
        with self._changing(task_id) as handoff:
            if handoff.state == CANCELLED:
                return handoff
            if handoff.state == DONE:
                raise HandoffError(f"{task_id} is {handoff.state} already.")
            handoff.state, handoff.why = CANCELLED, " ".join(str(why or "").split())[:LINE_CHARS]
        if key := self.key(handoff):
            self.stop(key)
        return handoff

    # Whoever does it --------------------------------------------------------------------------------

    def _doing(self, handoff: Handoff, session_id: str) -> None:
        if not session_id or handoff.session_id != session_id:
            raise HandoffError(f"That session isn't the one doing {handoff.brief.task_id}.")

    def ask(self, task_id: str, session_id: str, text: str, for_user: bool = False,
            options: Iterable[str] = ()) -> Question:
        """The session doing it needs an answer to go on. `for_user`: from you, and nobody else. `options`: the answers
        to pick from."""
        wrong: list[str] = []
        text = _text(text, "question", TEXT_CHARS, wrong)
        options = [" ".join(o.split())[:LINE_CHARS] for o in _texts(options, "options", wrong, empty=True, items=OPTIONS)]
        if wrong:
            raise HandoffError(f"That can't be asked: {'; '.join(wrong)}.")
        with self._changing(task_id) as handoff:
            self._doing(handoff, session_id)
            if handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state}: stop there.")
            if (known := handoff.open_question) is not None and known.text == text and known.for_user == for_user:
                return known  # asked again, as after a restart
            question = Question(len(handoff.questions) + 1, text, _now(), for_user=for_user, options=options)
            handoff.questions.append(question)
            handoff.state, handoff.why = BLOCKED, handoff.open_question.text
            return question

    def finish(self, task_id: str, session_id: str, data: Any) -> Handoff:
        """What came of it, for review. Once it's cancelled, that's kept beside, and it stays cancelled."""
        result = Result.parse(data)
        with self._changing(task_id) as handoff:
            if session_id in handoff.earlier_sessions:
                raise HandoffError(f"{task_id} has gone to another session since: this one's result isn't taken.")
            self._doing(handoff, session_id)
            if handoff.state == CANCELLED:
                handoff.late = result
            elif handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state} already.")
            else:
                handoff.result, handoff.state, handoff.why = result, REVIEW, ""
            return handoff

    def fail(self, task_id: str, session_id: str, why: str) -> Handoff:
        """Its session can't go on. One that was told nothing never was: the task hasn't started, and can with any
        program."""
        with self._changing(task_id) as handoff:
            self._doing(handoff, session_id)
            if handoff.unnamed and handoff.state not in OVER:
                handoff.state, handoff.why = BLOCKED, " ".join(str(why or "").split())[:TEXT_CHARS] or "It couldn't start."
                handoff.session_id = handoff.runtime = handoff.chosen_by = ""
            elif handoff.state not in OVER:
                handoff.state, handoff.why = FAILED, " ".join(str(why or "").split())[:LINE_CHARS] or "it didn't say why"
            return handoff

    # How it's going ------------------------------------------------------------------------------------------------

    def waiting_on(self, handoff: Handoff) -> str:
        """Who has to do something for it to go on: USER, CALLER, or nobody, while it's at work or over."""
        if handoff.state == BLOCKED and (question := handoff.open_question) is not None:
            return USER if question.for_user else CALLER
        if handoff.state in (BLOCKED, REVIEW) or handoff.state == QUEUED and handoff.brief.task_id not in self.held:
            return USER
        return USER if self.paused(handoff) or self.on_you(handoff) or self.not_open(handoff) else ""

    def on_you(self, handoff: Handoff) -> str:
        """What its session waits on you for though its record says it's running: a permission, say, or to carry on
        after a restart. Not in the record, as it's gone when the session is."""
        key = self.key(handoff) if handoff.state == RUNNING else ""
        return self.waits(key) if key else ""

    def not_open(self, handoff: Handoff) -> bool:
        """Whether its session should be at work and isn't open here: after a restart, or as you closed it. It may be
        open in another agentlens."""
        return handoff.state == RUNNING and not self.key(handoff)

    def turn_ended(self, task_id: str) -> tuple[bool, str] | None:
        """The session doing it ended a turn that wasn't yours: whether it waits quietly, and the line under its title.
        None if the turn says nothing of the task: it's yours then."""
        handoff = self.get(task_id)
        question = handoff.open_question
        where = f"Decisions ({keys_mod.name('decisions')})"
        if handoff.state == REVIEW:
            return False, f"its result is in, to review in {where}"
        if handoff.state == BLOCKED and question is not None:
            asked = "asks you" if question.for_user else f"asks {handoff.caller or 'whoever handed it over'}"
            return False, f"{asked}: {question.text}"
        if handoff.state == FAILED:
            return False, f"can't do it: {handoff.why}"
        if self.paused(handoff):
            spent = counted(handoff.turns - handoff.go_ahead, "turn")
            return False, f"has had {spent} without you · let it go on in {where}"
        return None
