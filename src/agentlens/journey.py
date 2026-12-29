"""Experimental: a session's journey, so a change you didn't follow line by line is still one you can picture.

Notes in a conversation get buried: each says what the last step changed, and nothing adds them up. With the
setting on, each session agentlens runs is told in its system prompt (INSTRUCTION) to say, in blocks of a fixed
shape:
- the how, before any code: which parts it touches and what will happen differently; again, whole, if it changes;
- a short note after each change to the structure or the flow;
- the full picture once the whole work is done: before and now, the flow from start to end, what was dropped.

The journey screen (J) gathers them from one session, the newest work first, with its full picture on top. They're read
from the session's transcript when the screen opens, since the wall keeps only a long conversation's end; nothing of
them is kept anywhere else. The session never asks what you remember: this is for reading, not a test.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agentlens.model import Event

HOW, NOTE, PICTURE = "how", "note", "picture"
NAMES = {HOW: "How", NOTE: "Note", PICTURE: "Full picture"}  # what each block's heading starts with

# The blocks' shapes in a reply, which INSTRUCTION gives and parse() reads: keep the two in step.
INSTRUCTION = """The user directs several sessions at once and doesn't follow each change line by line. They know why \
they asked and what for; what they lose is how the work changed the project: its parts, what connects to what, and \
what happens in what order. So when your work changes that, show it in blocks they can take in at a glance. agentlens \
gathers the blocks of a session on one screen, so give each exactly its shape: the heading, then bold labels alone on \
their line, with one or two short lines or a short list under each, and a blank line between them. No tables and no \
paragraphs. Leave out a label with nothing under it.

Before any code, the how, whether or not they gave you one. If the plan changes on the way, give the whole new how \
again, not only the difference:

## How: the work, in a few words

**Structure**
The parts it adds, removes or connects.

**Flow**
What will happen, in what order.

**Not touched**
What they might expect to change that won't.

After each change to the structure or the flow, a short note, first in your reply:

## Note: the change, in a few words

**Structure**
What the parts are now.

**Flow**
one step → the next → the last

**Different from the plan**
What differs from the how, or: Nothing.

When the whole piece of work is finished, the full picture, once, as well as the notes:

## Full picture: the work, in a few words

**Before**
How it was.

**Now**
How it is.

**Flow**
1. Each step from start to end, with the user's own steps in bold

**Dropped**
What was planned on the way and left out.

**Not touched**
What stayed as it was.

**Still open**
What hasn't been tried or decided.

If they told you their how, correct it only where it's wrong or misses a connection that matters. Never ask what they \
remember or test them on it. Work that leaves the structure and the flow as they were, like a small fix, a question or \
a review, gets no block. A block holds only its labels: whatever else you have to say, like a question, a decision \
you need or commands to try, comes after it, below a line with only ---."""


@dataclass(frozen=True)
class Entry:
    kind: str  # HOW, NOTE or PICTURE
    title: str  # the work or the change, as its heading says
    body: str  # what's under the heading, as markdown
    at: datetime | None = None


@dataclass
class Work:
    """One piece of work: from its first block to its full picture."""

    entries: list[Entry] = field(default_factory=list)  # as they came

    def of(self, kind: str) -> list[Entry]:
        return [e for e in self.entries if e.kind == kind]

    @property
    def picture(self) -> Entry | None:
        return next(iter(reversed(self.of(PICTURE))), None)

    @property
    def title(self) -> str:
        """What its full picture calls it, else its newest how, else its first note."""
        hows = self.of(HOW)
        named = self.picture or (hows[-1] if hows else self.entries[0] if self.entries else None)
        return named.title if named else ""


# Reading blocks out of replies --------------------------------------------------------------------

_HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})\s+(?P<text>.+?)\s*#*\s*$")
_KIND = re.compile(r"^(?:\*\*)?(?P<name>how|note|full picture)(?:\*\*)?\s*:\s*(?:\*\*)?\s*(?P<title>.*)$", re.IGNORECASE)
_LABEL = re.compile(r"^\s*\*\*(?:[^*]+\*\*:?\s*$"  # alone on its line, as told; one of ours may have its text beside it
                    r"|(?:structure|flow|not touched|different from the plan|before|now|dropped|still open)\b)",
                    re.IGNORECASE)
_FENCE = re.compile(r"^ {0,3}(?P<mark>`{3,}|~{3,})")
_RULE = re.compile(r"^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")
# A decision card follows (decisions.parse), or a decision asked for in other words. "Decision: ..." in plain text is prose.
_CARD = re.compile(r"^\s*(?:#+\s*)?(?:\*\*|__)Decision\b|^\s*#+\s*Decision\s*:", re.IGNORECASE)
_KINDS = {name.casefold(): kind for kind, name in NAMES.items()}


def parse(reply: str, at: datetime | None = None) -> list[Entry]:
    """The blocks in a reply, in order. One runs from its heading to the next heading as high as it or higher, a rule or
    a decision card. A heading with no label under it ("## Note: tests are slow") is only a heading, and one in a code
    block is code."""
    entries: list[Entry] = []
    kind = title = fence = ""
    level = 0
    body: list[str] = []

    def close() -> None:
        nonlocal kind
        if kind and any(_LABEL.match(line) for line in body):
            entries.append(Entry(kind, title, "\n".join(body).strip(), at))
        kind = ""
        body.clear()

    for line in str(reply or "").splitlines():
        if mark := _FENCE.match(line):
            if not fence:
                fence = mark["mark"]
            elif mark["mark"].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif not fence:
            if _RULE.match(line) or _CARD.match(line):
                close()
                level = 0
                continue
            heading = _HEADING.match(line)
            named = _KIND.match(heading["text"]) if heading else None
            if heading and (named or len(heading["level"]) <= level):
                close()
                level = 0
                if named:
                    kind, level = _KINDS[named["name"].casefold()], len(heading["level"])
                    title = " ".join(named["title"].replace("**", "").split())
                continue
        if kind:
            body.append(line)
    close()
    return entries


def works(entries: Iterable[Entry]) -> list[Work]:
    """The entries by piece of work, the newest first: a work's full picture ends it, and what comes after belongs to
    the next. A full picture given again straight after one is that one corrected."""
    found: list[Work] = []
    for entry in entries:
        last = found[-1] if found else None
        if last is None or last.picture is not None and entry.kind != PICTURE:
            found.append(last := Work())
        last.entries.append(entry)
    return found[::-1]


# Where the replies come from ------------------------------------------------------------------------

_MARKS = tuple(name.encode() for name in ("how", "note", "full picture"))


def transcript_replies(path: Path) -> Iterator[tuple[datetime | None, str]]:
    """Claude's replies in a whole transcript that may have a block, without parsing the rest: one can be tens of
    megabytes, most of it tool results. Subagents' replies aren't in it, or are marked as theirs."""
    with path.open("rb") as lines:
        for raw in lines:
            if b'"assistant"' not in raw or b"#" not in raw:
                continue
            lowered = raw.lower()
            if not any(mark in lowered for mark in _MARKS):
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue  # the last line, still being written
            if not isinstance(record, dict) or record.get("type") != "assistant" or record.get("isSidechain"):
                continue
            try:
                at = datetime.fromisoformat(str(record.get("timestamp")).replace("Z", "+00:00"))
            except ValueError:
                at = None
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    yield at, block["text"]


def read(path: Path | None, feed: Iterable[Event] = ()) -> list[Work]:
    """A session's journey: from its transcript, if there's one here, and from its conversation as the wall has it, for
    a program or a machine whose transcripts aren't here, for a reply that isn't written yet and for what was said before
    a /clear, which starts a new transcript."""
    replies: list[tuple[datetime | None, str]] = []
    if path is not None:
        try:
            replies = list(transcript_replies(path))
        except OSError:
            pass  # deleted since, or not readable: what the wall has is left
    known = {text.strip() for _, text in replies}
    first = next((at for at, _ in replies if at is not None), None)
    rest = [(e.at, e.detail or e.text) for e in feed
            if e.kind == "claude" and (e.detail or e.text).strip() not in known]
    earlier = [reply for reply in rest if first is not None and reply[0] < first]
    later = [reply for reply in rest if first is None or reply[0] >= first]
    return works(entry for at, text in [*earlier, *replies, *later] for entry in parse(text, at))


def transcript(root: Path, session_id: str) -> Path | None:
    """A session's transcript under Claude Code's projects folder, if it has one."""
    return next(iter(root.glob(f"*/{session_id}.jsonl")), None) if session_id else None
