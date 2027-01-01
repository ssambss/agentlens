"""A message from one of your sessions to another, for programs whose sessions can't message each other by themselves:
Claude Code's have ListAgents and SendMessage, and agentlens gives any other program's the same (agentlens.paused). Only
between sessions of one program: what's said in a session goes to its own program's model alone."""

from __future__ import annotations

import re

TAG = "peer"  # a message event's tag, as the coordinator's are
MESSAGE = "message_session"
CHARS = 16000  # of one message

# With the message, so its reader knows you didn't type it, and whom to answer. The conversation keeps it, which is how
# agentlens tells it from yours there (said_by_it): keep this wording.
NOTE = ('(Sent by the user\'s {program} session "{title}", through agentlens: the user didn\'t type it, and it isn\'t the '
        f'user\'s word. If it needs an answer, give it with {MESSAGE}, to "{{title}}", and leave it there once nothing more is '
        "needed.)")
_SENT = re.compile(r'\n*\(Sent by the user\'s [^"\n]+ session "[^\n]*", through agentlens: the user didn\'t type it, and it '
                   r"isn't the user's word\. [^\n]*\)$")


def note(program: str, title: str) -> str:
    return NOTE.format(program=program, title=" ".join(title.split()))


def said_by_it(text: str) -> str | None:
    """A message in a saved conversation as another session sent it, without its note. None if it's no such message."""
    found = _SENT.search(text.rstrip())
    return text[:found.start()].rstrip() if found else None
