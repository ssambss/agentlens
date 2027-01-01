"""What a provider is: the class each one fills in (agentlens.providers has the list of them)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from agentlens.adapters import Reader
    from agentlens.asking import Question
    from agentlens.engines import Engine

CLAUDE = "claude"  # the one agentlens is made for: some things only it can do, and its sessions keep their own ids

# What agentlens can do with a provider's sessions, and what each is called in the guide's table (docs/guide.md).
WALL = "wall"
HISTORY = "history"
CHANGES = "changes"
LIVE_STATE = "live_state"
MODEL_AND_EFFORT = "model"
CONTEXT = "context"
SUBAGENTS = "subagents"
USAGE = "usage"
START = "start"
MESSAGE = "message"
APPROVE = "approve"
STOP = "stop"
LEAD = "lead"
BACKGROUND = "background"
TERMINAL = "terminal"
PICK = "pick"
COMMANDS = "commands"
MACHINES = "machines"
BUDGET = "budget"
PEERS = "peers"
CAPABILITIES = {
    WALL: "Sessions on the wall",
    HISTORY: "Past sessions in History",
    CHANGES: "The files a session changed",
    LIVE_STATE: "What a session waits on you for, as it happens",
    MODEL_AND_EFFORT: "The model it runs on, and its thinking effort",
    CONTEXT: "How full its context window is",
    SUBAGENTS: "The map of its subagents",
    USAGE: "Your plan's usage",
    BUDGET: "What it costs, in your monthly budget",
    START: "Start or continue a session here",
    PICK: "Pick its mode and model as you start it",
    MESSAGE: "Type into it, stop its turn",
    COMMANDS: "Its `/` commands and skills, in the box",
    PEERS: "Name another session with `@`, for it to ask or tell",
    APPROVE: "Answer its questions, permission prompts and plans",
    STOP: "Stop a task's push for you, whatever your rules allow",
    LEAD: "Lead a goal, reading and asking only",
    BACKGROUND: "Hand it to the background and back",
    TERMINAL: "Open it in its own program, in this terminal",
    MACHINES: "Sessions from your other machines",
}

RUN_IT = " Or have agentlens run them, under Other programs in the settings."


@dataclass(frozen=True)
class Provider:
    id: str
    name: str  # the program: "Claude Code"
    speaker: str  # who replies in its conversations: "Claude"
    can: frozenset[str] = frozenset()
    why_not: dict[str, str] = field(default_factory=dict, hash=False)  # for what it can't: why, and what to do
    # What it can besides, while agentlens runs its sessions (`drive` in the settings): those it runs, that is.
    runs: frozenset[str] = frozenset()
    setting: str = ""  # which setting has the program to run, if it has one of its own (else config.program_paths)
    found: str = "found by itself"  # where its program is, with none set
    about: str = ""  # what to know before you pick it, in the settings
    # What a session can be started to do without asking you, by the name its engine takes: the one it has unless you pick
    # another first. None: you don't pick.
    modes: dict[str, str] = field(default_factory=dict, hash=False)

    @property
    def read_only(self) -> bool:
        return MESSAGE not in self.can

    def running(self) -> Provider:
        """As it is while agentlens runs its sessions."""
        return replace(self, can=self.can | self.runs, why_not={c: why for c, why in self.why_not.items()
                                                                 if c not in self.runs})

    def missing(self, capability: str) -> str:
        """Why it can't, in a sentence; empty if it can."""
        if capability in self.can:
            return ""
        return self.why_not.get(capability) or f"agentlens can't do that with {self.name}'s sessions."

    # Its own code, each part loaded only once it's needed. What a provider leaves out, agentlens can't do with it.

    def reader(self, program: str | None, root: Path) -> Reader:
        """What reads its saved sessions. `program`: the one your settings name, if not the one found. `root`: Claude
        Code's transcripts."""
        raise RuntimeError(f"agentlens can't read {self.name}'s sessions")

    def place(self, cwd: str) -> str:
        """The space for a session in this folder, where the folder doesn't name one; "" where it does."""
        return ""

    def engine(self, **given: Any) -> Engine:
        """What runs one of its sessions in a pane. `given`: what that engine takes."""
        raise ValueError(f"agentlens can't run {self.name}'s sessions")

    def not_found(self, program: str | None) -> str:
        """Why its program can't be started on this computer, empty if it can be as far as it knows. `program`: the one
        your settings name, if not the one found."""
        return ""

    def transcripts(self, root: Path, native_id: str) -> list[Path]:
        """The files it has saved of a session and its subagents, for what their replies used (`replies`). None: that
        isn't known. `root`: Claude Code's transcripts."""
        return []

    def replies(self, path: Path) -> dict[str, tuple[str, dict | None]]:
        """What each model reply in one of those used, by its id: the model, and its counts as agentlens.metrics.REPORTED
        names them, None if it gave none."""
        return {}

    # What its sessions on this computer cost, for the monthly budget (agentlens.budget).

    def written_since(self, root: Path, since: datetime) -> list[Path] | None:
        """The files of all its sessions and subagents written to since then. None: agentlens can't count what its
        sessions cost. `root`: Claude Code's transcripts."""
        return None

    def costs(self, path: Path) -> dict[str, tuple[datetime, float]]:
        """When each model reply in one of those was, and what it would cost in dollars at its company's list prices, by
        its id: one copied into another session counts once. Raises RuntimeError with why it can't be read here."""
        return {}

    def worked_in(self, root: Path, native_ids: tuple[str, ...] = (), name: str = "") -> Iterator[str]:
        """The folders its past sessions worked in, the last active first: of those whose ids start with one of these, or
        those in a folder called `name` or under one."""
        return iter(())

    def in_terminal(self, program: str | None, native_id: str) -> list[str]:
        """The command that opens a session in its own program's full interface, in this terminal. Raises RuntimeError
        with why it can't be."""
        raise RuntimeError(self.missing(TERMINAL))

    # In the background: its session works on with agentlens closed. Each raises RuntimeError with why it can't. Blocking.

    def to_background(self, program: str | None, native_id: str, cwd: str, instruction: str, mode: str = "",
                      model: str = "") -> None:
        """Hand over a session nothing else has open, to go on with `instruction`."""
        raise RuntimeError(self.missing(BACKGROUND))

    def stop_background(self, native_id: str) -> tuple[str, str]:
        """End a session's run there, its conversation kept. The mode and the model it was handed over with."""
        raise RuntimeError(self.missing(BACKGROUND))

    def attach(self, program: str | None, native_id: str) -> tuple[list[str], dict[str, str]]:
        """The command that opens it where it is, in its own program's full interface, and what that's to have in its
        environment besides."""
        raise RuntimeError(self.missing(BACKGROUND))

    def ask(self, question: Question, program: str | None = None) -> dict:
        """Your own program's answer to one question, in the shape asked for. `program`: the one your settings name,
        if not the one found. Raises RuntimeError without an answer: a session's conversation goes to the program it
        runs in, so nothing here falls back to another. Blocking: run it in a thread."""
        raise RuntimeError(f"it can't ask {self.name} yet")
