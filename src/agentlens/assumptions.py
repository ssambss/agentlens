"""Experimental: assume and flag, for the sessions agentlens runs.

With it on, each session agentlens runs (a goal's lead and its sessions too) is told in its system
prompt to make the choices that can be undone itself, keep working, and stop only for what can't be
undone or what it can't go on without; and to end each report with the assumptions it made, in a
fixed shape (INSTRUCTION). When a turn ends, agentlens reads that list from the reply and keeps the
assumptions for you to review, as cards on the decisions screen (b) among the decisions: fine, or change
this, which sends the session a message to change it.

A goal's lead, on balanced and autonomous, also answers its sessions' questions that can be undone
itself, and gives each such answer as an assumption of its own (coordinator.LEAD_ASSUMES). Changing
one of those goes to the lead, which passes it on.

Sessions in a terminal or an editor aren't told anything: only the ones agentlens runs. Nothing more
leaves your machine: the instruction goes to Claude with the session's own system prompt.

Kept in ~/.agentlens/assumptions.json, the newest KEPT, with what you said of each.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agentlens import decisions
from agentlens.preferences import home, write_whole

HEADING = "Assumptions"  # what the list starts with, as INSTRUCTION gives its shape
NONE = "none"  # "Assumptions: none", when it made none
KEPT = 500  # assumptions kept, the newest
CHARS = 300  # of one assumption

# Their cards on the decisions screen: the kind, and the two options. Typed there, an answer is what you want instead.
KIND = "assumption"
decisions.KINDS[KIND] = "Assumption"
FINE_LABEL, CHANGE_LABEL = "Fine", "Change this"

# Appended to the system prompt of each session agentlens runs while the setting is on. The shape at its end
# is what parse() reads: keep the two in step.
INSTRUCTION = f"""The user runs several Claude Code sessions at once in agentlens, and reads each one's reports \
when they can, so every stop to ask them holds the work up until they get to it. In this session:

- Make the choices that can easily be undone or changed later yourself: take the option you'd recommend, or \
the sensible default that fits what the user asked for, note it as an assumption, and keep working. Don't stop \
to ask about those, with AskUserQuestion or in a reply.
- Stop and ask only when going on would do something that can't easily be undone (delete or overwrite what \
can't be got back, push, merge, release, deploy, publish, or anything others see), or when you can't go on \
without their answer.
- End each reply that ends your turn with the assumptions you made since your last such reply, in exactly this \
shape, one line each, saying what you chose and what you passed over:

{HEADING}:
- <what you chose, and the alternative you passed over>

If you made none, end with "{HEADING}: {NONE}". agentlens lists them for the user to review. If they want one \
changed, their message says so: change it then, and say what else that changes."""

OPEN, FINE, CHANGED = "open", "fine", "changed"

# The line that starts the list: "Assumptions:", or as a heading or in bold, as models write it anyway; after the
# colon, "none" or a first assumption. A sentence that starts with the word ("Assumptions aside, ...") isn't it.
_START = re.compile(rf"^\s*(?:#+\s*)?(?:\*\*|__)?{HEADING}(?:\*\*|__)?\s*"
                    r"(?::(?:\*\*|__)?\s*(?P<rest>.*)|(?:\*\*|__)?\s*)$", re.IGNORECASE)
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(?P<text>.+)$")


def parse(reply: str) -> list[str]:
    """The assumptions a reply ends with, in INSTRUCTION's shape: the last list in it, one line each, without
    their bullets and markdown. None if it has no list or says it made none."""
    lines = str(reply or "").splitlines()
    start = next((i for i in range(len(lines) - 1, -1, -1) if _START.match(lines[i])), None)
    if start is None:
        return []
    rest = (_START.match(lines[start]).group("rest") or "").strip()
    if rest.strip(" .*_").lower() == NONE:
        return []
    found: list[str] = [rest] if rest and not rest.startswith(("(", "<")) else []
    for line in lines[start + 1:]:
        if not line.strip():
            if found:
                break  # the list is over
            continue
        item = _ITEM.match(line)
        if item is None:
            if found and line.startswith((" ", "\t")):
                found[-1] += " " + line.strip()  # a long one wrapped onto the next line
                continue
            break
        found.append(item.group("text"))
    return [clean for text in found if (clean := _plain(text)) and clean.lower() != NONE]


_TASK = re.compile(r"^task\s+(?P<task>\d+)\s*[:.,\-]\s*(?P<text>.+)$", re.IGNORECASE)


def of_task(text: str) -> tuple[int, str]:
    """A lead's assumption, as the task whose session it answered and what it assumed ("Task 2: told it ..."):
    0 and the whole of it, for one of its own."""
    found = _TASK.match(text.strip())
    return (int(found.group("task")), found.group("text").strip()) if found else (0, text)


def _plain(text: str) -> str:
    text = " ".join(text.replace("**", "").replace("__", "").split()).strip()
    return text[:CHARS]


@dataclass
class Assumption:
    """One assumption a session made, for you to review."""

    id: str
    at: datetime
    session_id: str  # the session that made it, which a change goes to: for an answer a lead gave, the lead
    title: str  # what the session was called then
    where: str  # its worktree and repository, as its pane says
    text: str
    cwd: str = ""  # its folder, to continue it in if it's closed by the time you have one changed
    goal: str = ""  # the goal's id, for a goal's lead or one of its sessions
    task: int = 0  # the task: the session's own, or the one a lead answered
    by_lead: bool = False  # a goal's lead answered a session with it
    status: str = OPEN  # OPEN, FINE or CHANGED
    decided: datetime | None = None  # when you said fine or had it changed
    change: str = ""  # what you asked for instead
    ref: str = ""  # the measures' (attention.assumed), which a change is recorded by


@dataclass
class Counts:
    """For the measures: how many assumptions sessions made, and of those, how many you had changed or said
    were fine, and how many you haven't looked at."""

    made: int = 0
    changed: int = 0
    fine: int = 0
    open: int = 0


def path() -> Path:
    return home() / "assumptions.json"


def _key(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


@dataclass
class Book:
    """The assumptions sessions made, newest last, kept in the file as they change."""

    file: Path | None = None
    items: list[Assumption] = field(default_factory=list)

    @classmethod
    def load(cls, file: Path | None = None) -> Book:
        try:
            data = json.loads((file or path()).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(file)
        items = []
        for raw in data if isinstance(data, list) else []:
            try:
                raw = dict(raw)
                raw["at"] = datetime.fromisoformat(raw["at"])
                raw["decided"] = datetime.fromisoformat(raw["decided"]) if raw.get("decided") else None
                items.append(Assumption(**raw))
            except (TypeError, ValueError, KeyError):
                continue  # written by another version
        return cls(file, items[-KEPT:])

    def save(self) -> None:
        file = self.file or path()
        rows = [{**asdict(a), "at": a.at.isoformat(), "decided": a.decided.isoformat() if a.decided else ""}
                for a in self.items[-KEPT:]]
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            write_whole(file, json.dumps(rows, indent=1, ensure_ascii=False))
        except OSError:
            pass  # only a restart forgets them

    def add(self, texts: list[str], *, session_id: str, title: str, where: str = "", cwd: str = "", goal: str = "",
            task: int = 0, by_lead: bool = False, at: datetime | None = None) -> list[Assumption]:
        """Keep these, as one session made them. One it listed before, still open, isn't kept twice: a
        session can repeat its earlier assumptions in a later report. The ones kept."""
        at = at or datetime.now(timezone.utc)
        listed = {(a.session_id, a.task, _key(a.text)) for a in self.items if a.status == OPEN}
        added = []
        for text in texts:
            text = _plain(text)
            if not text or (session_id, task, _key(text)) in listed:
                continue
            listed.add((session_id, task, _key(text)))
            # Each a microsecond after the one before: they keep the reply's order, and each card is its own.
            added.append(Assumption(uuid.uuid4().hex[:8], at + timedelta(microseconds=len(added)), session_id, title,
                                    where, text, cwd=cwd, goal=goal, task=task, by_lead=by_lead))
        if added:
            self.items = (self.items + added)[-KEPT:]
            self.save()
        return added

    def get(self, assumption_id: str) -> Assumption | None:
        return next((a for a in self.items if a.id == assumption_id), None)

    def to_review(self) -> list[Assumption]:
        """Those you haven't said fine to or had changed, oldest first."""
        return [a for a in self.items if a.status == OPEN]

    def decide(self, assumption_id: str, status: str, change: str = "") -> Assumption | None:
        """You said it's fine, or had it changed (with what you want instead). The assumption, or None if it's gone."""
        found = self.get(assumption_id)
        if found is None or status not in (FINE, CHANGED):
            return None
        found.status, found.decided, found.change = status, datetime.now(timezone.utc), change.strip()
        self.save()
        return found

    def counts(self, since: datetime | None = None) -> Counts:
        """Made since `since` (all kept, if None), and what you said of those."""
        made = [a for a in self.items if since is None or a.at >= since]
        return Counts(len(made), sum(a.status == CHANGED for a in made), sum(a.status == FINE for a in made),
                      sum(a.status == OPEN for a in made))


def made_by(a: Assumption) -> str:
    """Who made it, as its card says after a goal's name: a task's session, or the goal's coordinator."""
    if a.by_lead:
        return f"coordinator, answering task {a.task} ({a.title})"
    if a.goal and not a.task:
        return "coordinator"
    if a.task:
        return f"task {a.task}, {a.title or '(untitled)'}"
    return a.title or "(untitled)"


def change_message(a: Assumption, instead: str) -> str:
    """What "change this" sends the session that made it: the assumption, and what you want instead, or to be
    asked if you didn't say."""
    want = (f"Change that: {instead.strip()}" if instead.strip() else
            "Change that: undo it, and ask me what I want instead.")
    if a.by_lead:
        return (f"You answered task {a.task} ({a.title}) yourself, assuming: {a.text}\n{want}\n"
                "Pass it on to its session in my words.")
    return f"You assumed: {a.text}\n{want}"
