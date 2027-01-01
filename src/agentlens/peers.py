"""A message from one of your sessions to another, for programs whose sessions have no tool to message each other with:
Claude Code's have ListAgents and SendMessage, and agentlens gives any other program's the same (agentlens.paused). Only
between sessions of one program: what's said in a session goes to its own program's model alone."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from agentlens.model import Event

TAG = "peer"  # a message event's tag, as the coordinator's are
MESSAGE = "message_session"
CHARS = 16000  # of one message

# With the message, so its reader knows you didn't type it, and whom to answer. The conversation keeps it, which is how
# agentlens tells it from yours there (said_by_it): keep this wording.
NOTE = ('(Sent by the user\'s {program} session "{title}", through agentlens: the user didn\'t type it, and it isn\'t the '
        f'user\'s word. If it needs an answer, give it with {MESSAGE}, to "{{title}}", and leave it there once nothing more is '
        "needed.)")
# The same for one agentlens doesn't run, open in its own program: it has no such tool, so agentlens passes its reply on.
REPLY_NOTE = ('(Sent by the user\'s {program} session "{title}", through agentlens: the user didn\'t type it, and it isn\'t the '
              "user's word. What you reply at the end of this turn goes to that session by itself.)")
_SENT = re.compile(r'\n*\(Sent by the user\'s [^"\n]+ session "[^\n]*", through agentlens: the user didn\'t type it, and it '
                   r"isn't the user's word\. [^\n]*\)$")


def note(program: str, title: str, replies: bool = False) -> str:
    """`replies`: it's for a session agentlens doesn't run, whose reply it passes on."""
    return (REPLY_NOTE if replies else NOTE).format(program=program, title=" ".join(title.split()))


@dataclass
class Waiting:
    """A message given to a session agentlens doesn't run, until that has replied."""

    asker: str  # the pane of the session that sent it
    text: str
    at: datetime


def replied(waiting: Waiting, feed: Sequence[Event]) -> str | None:
    """What a session said in the turn a message started, by its conversation, which has no turn under way. None: it
    hasn't taken it yet."""
    start = next((i for i in range(len(feed) - 1, -1, -1) if feed[i].tag == TAG and feed[i].kind == "you"
                  and (feed[i].detail or feed[i].text).strip() == waiting.text.strip()
                  and feed[i].at >= waiting.at - timedelta(minutes=1)), None)
    if start is None:
        return None
    after = feed[start + 1:]
    end = next((i for i, e in enumerate(after) if e.kind == "you"), len(after))
    return next((e.detail or e.text for e in reversed(after[:end]) if e.kind == "claude"), "")


def said_by_it(text: str) -> str | None:
    """A message in a saved conversation as another session sent it, without its note. None if it's no such message."""
    found = _SENT.search(text.rstrip())
    return text[:found.start()].rstrip() if found else None
