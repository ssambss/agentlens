"""What reads a provider's saved sessions into agentlens's own model (agentlens.model): one Reader per provider.

A provider gives its reader (Provider.reader in agentlens.providers), and the wall, History, plan usage and the
suggestions go through it, each asking only for what the provider says it can do. Claude Code's sessions on the wall and
in History come another way, as they always have: from its list of open sessions and the transcripts beside it
(agentlens.live, agentlens.adapters.claude_transcripts). So its reader gives only whole conversations.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from agentlens.live import LiveSession
    from agentlens.model import Event, Reading, Session
    from agentlens.usage import Window


class Conversation(NamedTuple):
    session: str  # what it goes by in agentlens
    cwd: str
    feed: list[Event]


class Reader:
    """Each raises RuntimeError, saying why, if the provider can't be read. All of them block: they're called off the
    app's thread, more than one at a time."""

    passes_on = False  # whether it can give a session agentlens doesn't run a message (pass_on)

    def recent(self, since: datetime) -> list[Reading]:
        """The sessions active since then, as the wall shows them: the end of each conversation."""
        raise NotImplementedError

    def sessions(self, since: datetime | None = None) -> Iterator[Session]:
        """The sessions active since then, or all of them, each read whole, for History."""
        raise NotImplementedError

    def conversation(self, native_id: str) -> Reading:
        """One session as the wall shows it, by the provider's own id: what a pane that continues it begins with."""
        raise NotImplementedError

    def replies(self, native_id: str) -> list[tuple[datetime | None, str]]:
        """All it said in one session, with when: more than `conversation` has of a long one."""
        return [(e.at, e.detail or e.text) for e in self.conversation(native_id).feed if e.kind == "claude"]

    def pass_on(self, native_id: str, text: str) -> None:
        """Give a session that agentlens doesn't run a message from another of yours, for whichever of its programs has it
        open, or will, to start a turn on."""
        raise NotImplementedError

    def whole(self, since: datetime, skip: Callable[[str], bool] = lambda cwd: False) -> Iterator[Conversation]:
        """The conversations active since then, from start to end, but those in a folder to `skip`."""
        raise NotImplementedError

    def limits(self) -> tuple[list[Window], list[str]]:
        """Your plan's limits, and what else the provider says of your plan."""
        raise NotImplementedError

    def models(self) -> list[str]:
        """The models the provider offers you, by the names its sessions take. None: it doesn't say."""
        return []

    def close(self) -> None:
        """agentlens is done with it: stop whatever it runs."""


@dataclass
class Source:
    """What the wall has of a provider's sessions, read through its reader."""

    reader: Reader | None = None  # made once it's needed
    sessions: list[LiveSession] = field(default_factory=list)
    current: bool = False  # they've been read since they were picked
    reading: bool = False
    error: str = ""  # why they couldn't be, as you've been told
    retry: float = 0.0  # not before this, on the monotonic clock
