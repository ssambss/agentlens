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

Nothing here starts work by itself: not a brief coming in, not agentlens starting, not the setting coming back on.
`dispatch` does, when it's called. No conversation is kept, only what's handed over, asked, answered and reported,
each held to a length.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentlens import coordinator as coordinator_mod
from agentlens.coordinator import Coordinator, Goal, Task, short
from agentlens.preferences import home, write_whole

BRIEF_VERSION = 1  # of what a brief has in it
FILE_VERSION = 1  # of handoffs.json
CLAUDE = "claude"  # what a brief calls Claude Code: for now, the one program that can do a task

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
CARRY_ON = "agentlens stopped while you were on this task. Carry on from where you were."


class HandoffError(ValueError):
    """It can't be done: why, and what to do about it, in a sentence for whoever asked."""


class BriefError(HandoffError):
    """The brief isn't one: everything that's wrong with it."""


class UnknownTask(HandoffError):
    """Nothing has been handed over under that id."""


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

    @classmethod
    def parse(cls, data: Any) -> Result:
        if not isinstance(data, dict):
            raise HandoffError("A result is an object with a summary, changed_files, checks, pull_request and "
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
            at=_now())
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
    runtime: str = ""  # the program that does it, settled when it's first dispatched, and kept: a retry has the same
    session_id: str = ""  # the session that does it, saved before it starts
    earlier_sessions: list[str] = field(default_factory=list)  # the ones that failed
    questions: list[Question] = field(default_factory=list)
    result: Result | None = None
    late: Result | None = None  # one that came once it was cancelled: kept, and it stays cancelled
    submitted: str = ""
    changed: str = ""
    caller: str = ""  # the program that handed it over, by its own account: not its role, nor who does the task

    @property
    def folder(self) -> Path:
        return Path(self.brief.repository).expanduser()

    @property
    def open_question(self) -> Question | None:
        """The first it waits on an answer to."""
        return next((q for q in self.questions if not q.replied), None)


def _undelivered(handoff: Handoff) -> list[Question]:
    return [q for q in handoff.questions if q.replied and not q.delivered]


def _answers(questions: list[Question]) -> str:
    return "\n\n".join(f"You asked: {q.text}\n\nThe answer: {q.reply}" for q in questions)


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

    `launch(goal, task, session_id, more)` opens the session with that id, and gives its pane's key, empty if it
    couldn't: one with no conversation yet starts on the task's brief, any other goes on with its own, told `more`.
    `send(key, text)` gives a session a message, and says whether it could. `stop(key)` stops its turn, and
    leaves it open.
    `cannot(runtime)` says why that program can't do a task here, empty if it can; `default()` is the one that
    does it when nobody minds. `mode()` is the permission mode a session starts in."""

    def __init__(self, coordinator: Coordinator, *, launch: Callable[[Goal, Task, str, str], str],
                 send: Callable[[str, str], bool], stop: Callable[[str], None], cannot: Callable[[str], str],
                 default: Callable[[], str], mode: Callable[[], str] = lambda: "default",
                 file: Path | None = None) -> None:
        self.coordinator = coordinator
        self.launch, self.send, self.stop = launch, send, stop
        self.cannot, self.default, self.mode, self.file = cannot, default, mode, file
        self._lock = threading.Lock()

    # Reading and writing ------------------------------------------------------------------------

    def all(self) -> list[Handoff]:
        return list(load(self.file)[0].values())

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
            if known is None:
                known = handoffs[brief.task_id] = Handoff(brief, uuid.uuid4().hex[:8], submitted=_now(), caller=caller)
                return known, True
            if known.brief != brief:
                differs = ", ".join(f.name for f in fields(Brief) if getattr(brief, f.name) != getattr(known.brief, f.name))
                raise HandoffError(f"{brief.task_id} is already handed over, with another {differs}. Give a new task its "
                                   "own id, or cancel that one.")
            return known, False

    def dispatch(self, task_id: str) -> Handoff:
        """Starts the session that does it. Whoever asks first does: for anyone after, or once it's over, it's
        the handoff as it stands, so a task never has two."""
        with self._changing(task_id) as handoff:
            if handoff.session_id or handoff.state not in (QUEUED, BLOCKED):
                return handoff
            runtime = handoff.runtime or handoff.brief.runtime or self.default()
            if why := self.cannot(runtime) or self._no_folder(handoff):
                handoff.state, handoff.why = BLOCKED, why
                return handoff
            if why := self._no_room(handoff):
                handoff.state, handoff.why = QUEUED, why
                return handoff
            # Kept before it starts: should agentlens stop right here, the next try continues this session.
            handoff.runtime, handoff.session_id = runtime, str(uuid.uuid4())
            handoff.state, handoff.why = RUNNING, ""
        return self._launch(handoff, new=True)

    def _no_room(self, handoff: Handoff) -> str:
        """Why no session can start for it now: the coordinator's limits, over every handoff."""
        others = [h for h in self.all() if h.goal_id != handoff.goal_id]
        if sum(len(self.coordinator.running(self._task(h)[0])) for h in others) >= coordinator_mod.AT_ONCE:
            return (f"{coordinator_mod.AT_ONCE} handed-over tasks have a session open already, the most at once. "
                    "It can start once one of them is done.")
        used = self.coordinator.usage()
        if used is not None and used >= coordinator_mod.USAGE_STOP:
            return (f"{used:.0%} of the five-hour window is used, and none start past "
                    f"{coordinator_mod.USAGE_STOP:.0%}. It can start once that's down.")
        return ""

    @staticmethod
    def _no_folder(handoff: Handoff) -> str:
        return "" if handoff.folder.is_absolute() and handoff.folder.is_dir() else (
            f"There's no folder {handoff.brief.repository} on this computer. Cancel it, and hand it over again with the "
            "folder the repository is in.")

    def _launch(self, handoff: Handoff, new: bool = False) -> Handoff:
        """Opens its session: a new one on the brief, or the one it has, with the answers it hasn't got."""
        goal, task = self._task(handoff)
        answers = _undelivered(handoff)
        opened = self.launch(goal, task, handoff.session_id, _answers(answers) or CARRY_ON)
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
                now.session_id = ""  # it never was: the next try starts it
        return now

    def retry(self, task_id: str) -> Handoff:
        """Has another go at one that isn't getting anywhere. One with a session carries on in that one: a second
        is only ever started for one that failed, on the same program as before."""
        handoff = self.get(task_id)
        if handoff.state in (DONE, CANCELLED):
            raise HandoffError(f"{task_id} is {handoff.state}. Hand it over again under another id to have it done again.")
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
                    self.send(key, CARRY_ON)
            return self.get(task_id)
        return self._launch(handoff)

    def reply(self, task_id: str, number: int, text: str) -> Handoff:
        """Answers question `number`: always which, so an answer sent again can't end up on the next question. The
        same answer again is fine, and gives it to the session if it hadn't got it."""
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
            if question.replied and question.reply != text:
                raise HandoffError(f"Question {question.number} of {task_id} has been answered: {question.reply}")
            if not question.replied:
                question.reply, question.replied = text, _now()
            if handoff.open_question is None and handoff.state == BLOCKED:
                handoff.state, handoff.why = RUNNING, ""
            elif handoff.open_question is not None:
                handoff.why = handoff.open_question.text
        self._deliver(handoff)
        return self.get(task_id)

    def _deliver(self, handoff: Handoff) -> None:
        """Gives the session the answers it hasn't got, once. One that isn't open gets them when it's back."""
        key = self.key(handoff)
        if not key or not _undelivered(handoff):
            return
        with self._changing(handoff.brief.task_id) as now:
            waiting = _undelivered(now)
            if waiting and self.send(key, _answers(waiting)):
                for question in waiting:
                    question.delivered = True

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
            if handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state} already.")
            handoff.state, handoff.why = CANCELLED, " ".join(str(why or "").split())[:LINE_CHARS]
        if key := self.key(handoff):
            self.stop(key)
        return handoff

    # Whoever does it --------------------------------------------------------------------------------

    def _doing(self, handoff: Handoff, session_id: str) -> None:
        if not session_id or handoff.session_id != session_id:
            raise HandoffError(f"That session isn't the one doing {handoff.brief.task_id}.")

    def ask(self, task_id: str, session_id: str, text: str) -> Question:
        """The session doing it needs an answer to go on."""
        wrong: list[str] = []
        text = _text(text, "question", TEXT_CHARS, wrong)
        if wrong:
            raise HandoffError(f"That can't be asked: {'; '.join(wrong)}.")
        with self._changing(task_id) as handoff:
            self._doing(handoff, session_id)
            if handoff.state in OVER:
                raise HandoffError(f"{task_id} is {handoff.state}: stop there.")
            if (known := handoff.open_question) is not None and known.text == text:
                return known  # asked again, as after a restart
            question = Question(len(handoff.questions) + 1, text, _now())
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
        """Its session can't go on."""
        with self._changing(task_id) as handoff:
            self._doing(handoff, session_id)
            if handoff.state not in OVER:
                handoff.state, handoff.why = FAILED, " ".join(str(why or "").split())[:LINE_CHARS] or "it didn't say why"
            return handoff
