"""What runs a session agentlens drives: one engine per provider, behind one interface.

A pane you type into is a DrivenSession (agentlens.driver). It keeps what every pane has, whichever program runs
it: the conversation, how the session stands, what it waits on you for, autopilot, decision cards, pausing when
the program stops. What only the program can do is its engine's: starting the program on a new session or one to
continue, sending your message, stopping a turn, answering what it asked, and reading what it says back. The wall,
the coordinator and autopilot talk to the DrivenSession, never to an engine, so another provider is another engine.

What an engine hears from its program it tells the session through the session's own calls (turn_began, said,
tool_called, asks, turn_ended and the like), the same for every provider. What it can't do, its provider says
(agentlens.providers), and the pane tells you why.

Claude Code's engine is agentlens.engines.claude; Codex's is agentlens.engines.codex.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agentlens import providers

if TYPE_CHECKING:
    from agentlens.clipboard import PastedImage
    from agentlens.commands import Catalog
    from agentlens.driver import DrivenSession


class ConversationGone(Exception):
    """The program has nothing saved of the conversation that was to go on."""


class ProgramMissing(Exception):
    """The program isn't where agentlens looks for it, so nothing that needs it would start either."""


@dataclass
class Answer:
    """Your answer to what a session asked (driver.PendingRequest), as the pane takes it: the engine puts it in its
    program's terms."""

    allow: bool
    always: bool = False  # and don't ask again: for this session, or as the program keeps such rules
    message: str = ""  # why not, for the program to read
    yours: str = ""  # the reason you typed, if you typed one: message without the words agentlens puts there
    interrupt: bool = False  # and stop the turn: you stopped it while it asked
    answers: dict[str, str] = field(default_factory=dict)  # a question's text -> the answer you gave it


class Engine:
    """One provider's program, for one pane. `client` is whatever one run of the program is (connect makes it):
    the session keeps it, so one that stopped and another started since are told apart."""

    provider = providers.CLAUDE
    program: str | None = None  # the one your settings name for it, if they do and it isn't Claude Code

    @property
    def name(self) -> str:
        """The program, as the pane says it: "Claude Code"."""
        return providers.get(self.provider).name

    @property
    def speaker(self) -> str:
        """Who replies in its conversations: "Claude"."""
        return providers.get(self.provider).speaker

    def make(self, session: DrivenSession) -> Any:
        """A run of the program for the session, not started yet: a new conversation, or session.resume's."""
        raise NotImplementedError

    async def connect(self, session: DrivenSession, client: Any) -> None:
        """Start it. Raises, saying why, if it can't."""
        raise NotImplementedError

    async def commands(self, client: Any) -> Catalog | None:
        """Its slash commands, for the box's menu. None: none it says (and the box offers none of its own)."""
        return None

    def messages(self, client: Any) -> AsyncIterator[Any]:
        """What it says, until it stops: each goes to fold, through the session's handle."""
        raise NotImplementedError

    def fold(self, session: DrivenSession, message: Any) -> None:
        """Tell the session what one message means."""
        raise NotImplementedError

    def why_stopped(self, error: Exception) -> str:
        """What the pane says when reading from it failed."""
        return f"{self.name} stopped: {error}"

    async def send(self, client: Any, text: str, images: list[PastedImage]) -> None:
        """Your message: a turn starts, or it goes into the one under way."""
        raise NotImplementedError

    async def may_run(self, session: DrivenSession, call: dict) -> str:
        """For a program that asks agentlens before each tool call through the link (agentlens.link, role "stop"), in a
        session with always_yours or reads_only: why it may not run, or empty if it may. One that's yours waits for your
        answer."""
        raise NotImplementedError

    async def interrupt(self, client: Any) -> None:
        """Stop the turn under way."""
        raise NotImplementedError

    async def disconnect(self, client: Any) -> None:
        """Stop the program. The conversation stays, to continue."""
        raise NotImplementedError

    async def title(self, client: Any, about: str) -> str:
        """A title for the session, from what it's about; raises if the program gives none (it keeps your first
        message as its title then)."""
        raise NotImplementedError(f"{self.name} doesn't title sessions for agentlens")

    async def rename(self, client: Any, name: str, session_id: str | None) -> None:
        """Name the session in the program, as your other sessions list it; raises if it can't."""
        raise NotImplementedError(f"agentlens doesn't name {self.name}'s sessions")


def make(provider: str, **given: Any) -> Engine:
    """The engine for a provider's sessions. `given`: what that engine takes (Claude Code's client_factory, Codex's
    program)."""
    return providers.get(provider).engine(**given)
