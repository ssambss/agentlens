"""Experimental: a session's journey, so a change you didn't follow line by line is still one you can picture.

Notes in a conversation get buried: each says what the last step changed, and nothing adds them up. With the
setting on, each session agentlens runs is told in its system prompt (INSTRUCTION) to say, in blocks of a fixed
shape, for work big enough to lose track of (an errand like making a repository gets none):
- the how, before any code: which parts it touches and what will happen differently; again, whole, if it changes;
- a short note after each change to the structure or the flow, unless it's all done in one go;
- the full picture once the whole work is done: before and now, the flow from start to end, what was dropped;
- a long discussion, once it has come to something: the question, the path there, the outcome and why. Not a brief one
  or a plain decision, which your own message already says.
Any other discussion is summed up when you ask for it on the screen (SUM_UP), with where you left off, for
a session you come back to after days.

The journey screen (J) gathers them from one session, the newest work first, with its full picture on top. They're read
from the session's transcript when the screen opens, since the wall keeps only a long conversation's end; nothing of
them is kept anywhere else. The session never asks what you remember: this is for reading, not a test.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agentlens.model import Event

HOW, NOTE, PICTURE, DISCUSSION, LEFT = "how", "note", "picture", "discussion", "left"
# What each block's heading starts with.
NAMES = {HOW: "How", NOTE: "Note", PICTURE: "Full picture", DISCUSSION: "Discussion",
         LEFT: "Left off"}

# The blocks' shapes in a reply, which INSTRUCTION and SUM_UP give and parse() reads: keep them in step.
_DISCUSSED = """## Discussion: the topic, in a few words

**Question**
What they set out to find out or settle.

**Path**
1. Each thing that moved it on, in order: an idea, a fact that turned up, an objection. Six steps at most, a short \
line each, with the number or name that mattered, and which turns were theirs

**Found**
What turned out to be true, and how it's known.

**Decided**
What they settled, not what you recommend.

**Why**
The reasons that decided it.

**Ruled out**
What was dropped, and why.

**Still open**
What nobody has settled or checked."""

INSTRUCTION = """The user directs several sessions at once and doesn't follow each change line by line. They know why \
they asked and what for; what they lose is how the work changed the project: its parts, what connects to what, and \
what happens in what order. So when your work changes that, show it in blocks they can take in at a glance. agentlens \
gathers the blocks of a session on one screen, so give each exactly its shape: the heading, then bold labels alone on \
their line, with one or two short lines or a short list under each, and a blank line between them. No tables and no \
paragraphs. Leave out a label with nothing under it.

Most requests get no block at all. Blocks are for work on a project's code big enough to lose track of: several steps \
that change what its parts are, how they connect or what happens in what order. An errand or a chore gets none, even \
when it creates something new: making a repository or a folder, installing or configuring something, running commands, \
git work, a small fix, a review. Do it and say in a sentence or two what you did. When in doubt, give no block.

For work that is big enough, before any code, the how, whether or not they gave you one. If the plan changes on the \
way, give the whole new how again, not only the difference:

## How: the work, in a few words

**Structure**
The parts it adds, removes or connects.

**Flow**
What will happen, in what order.

**Not touched**
What they might expect to change that won't.

After each change to the structure or the flow on the way, a short note, first in your reply. Work done in one go \
gets no note, since its full picture says the same:

## Note: the change, in a few words

**Structure**
What the parts are now.

**Flow**
one step → the next → the last

**Different from the plan**
What differs from the how, or: Nothing.

When the whole piece of work is finished, the full picture, once:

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

When a long discussion or exploration has come to its outcome, with or without any code, sum it up once, so they can \
find their way back to how you got there. It's for a path that would be hard to retrace: several exchanges, or a long \
investigation, where facts, options or objections changed where it was heading. A brief conversation gets none, nor \
does a decision they simply state or a proposal they accept or turn down, however important it is: their own message \
already says it, so just act on it. While the topic is still moving, wait, and when in doubt, leave it out: they can \
ask for a summary at any time. If you've given one and the outcome changes, give the whole block again under the same \
heading:

""" + _DISCUSSED + """

If they told you their how, correct it only where it's wrong or misses a connection that matters. Never ask what they \
remember or test them on it. A question you simply answer gets no block. A block holds only its labels: \
whatever else you have to say, like a question, a decision you need or commands to try, comes after it, below a line \
with only ---."""

# What the screen's own key sends, for a discussion that ended without a block or a session never told of them.
SUM_UP = """Sum up what we've discussed in this conversation so far, from the start. Change nothing and look nothing \
up: use what's already here. The user has been away and wants to pick it up again at a glance, so keep it short: under \
each bold label one or two lines, or three short points at most, and no paragraphs. Leave out a label with \
nothing under it, and say plainly what wasn't settled.

First, where you left off:

## Left off: what you were on, in a few words

**Last**
What was done or said last.

**Waiting on you**
What needs their answer or their hands.

**Next**
The first step from here.

Then one block for each topic you discussed that went somewhere, closely related ones together. If you gave a topic's \
block before, use its heading again. Skip work that has a full picture already. If you were waiting for a decision \
from them, ask for it again last, below a line with only ---, in the same shape as before.

""" + _DISCUSSED


@dataclass(frozen=True)
class Entry:
    kind: str  # HOW, NOTE, PICTURE, DISCUSSION or LEFT
    title: str  # the work or the change, as its heading says
    body: str  # what's under the heading, as markdown
    at: datetime | None = None


@dataclass
class Work:
    """One piece of work, from its first block to its full picture, or a discussion that hasn't led to any."""

    entries: list[Entry] = field(default_factory=list)  # as they came

    def of(self, kind: str) -> list[Entry]:
        return [e for e in self.entries if e.kind == kind]

    @property
    def picture(self) -> Entry | None:
        return next(iter(reversed(self.of(PICTURE))), None)

    @property
    def changes(self) -> bool:
        """Whether it's work on the project, not only talk."""
        return any(e.kind not in (DISCUSSION, LEFT) for e in self.entries)

    @property
    def title(self) -> str:
        """What its full picture calls it, else its newest how, else its first block."""
        hows = self.of(HOW)
        named = self.picture or (hows[-1] if hows else self.entries[0] if self.entries else None)
        return named.title if named else ""


# Reading blocks out of replies --------------------------------------------------------------------

_HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})\s+(?P<text>.+?)\s*#*\s*$")
_KIND = re.compile(r"^(?:\*\*)?(?P<name>how|note|full picture|discussion|left off)(?:\*\*)?\s*:\s*(?:\*\*)?\s*"
                   r"(?P<title>.*)$", re.IGNORECASE)
_LABEL = re.compile(r"^\s*\*\*(?:[^*]+\*\*:?\s*$"  # alone on its line, as told; one of ours may have its text beside it
                    r"|(?:structure|flow|not touched|different from the plan|before|now|dropped|still open"
                    r"|question|path|found|decided|why|ruled out|last|waiting on you|next)\b)",
                    re.IGNORECASE)
_FENCE = re.compile(r"^ {0,3}(?P<mark>`{3,}|~{3,})")
_RULE = re.compile(r"^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")
# A decision card follows (decisions.parse), or a decision asked for in other words. In plain text it's prose.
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
    the next. A full picture given again straight after one is that one corrected. A discussion belongs to the work it's
    part of or leads to; one on another topic starts afresh, and one given again replaces what it said before."""
    found: list[Work] = []
    for entry in entries:
        if entry.kind == DISCUSSION:
            for work in found:
                if work.picture is None:
                    work.entries = [e for e in work.entries
                                    if e.kind != DISCUSSION or e.title.casefold() != entry.title.casefold()]
            found = [work for work in found if work.entries]
        last = found[-1] if found else None
        if last is None or last.picture is not None and entry.kind != PICTURE \
                or entry.kind == DISCUSSION and not last.changes:
            found.append(last := Work())
        last.entries.append(entry)
    return found[::-1]


# Where the replies come from ------------------------------------------------------------------------

_MARKS = tuple(name.encode() for name in ("how", "note", "full picture", "discussion", "left off"))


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


def read(path: Path | None, feed: Sequence[Event] = ()) -> list[Work]:
    """A session's journey: from its transcript, if there's one here, and from its conversation as the wall has it, for
    a program or a machine whose transcripts aren't here, for a reply that isn't written yet and for what was said
    before a /clear, which starts a new transcript. Where you left off comes first, until
    the session gets another message. `feed` is all it has, tool calls too: it may start after that message."""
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
    entries = [entry for at, text in [*earlier, *replies, *later] for entry in parse(text, at)]
    left = next((e for e in reversed(entries) if e.kind == LEFT), None)
    since = left is not None and left.at is not None and bool(feed) and (
        feed[0].at > left.at or any(e.kind == "you" and e.at > left.at for e in feed))
    now = [Work([left])] if left and not since else []
    return [*now, *works(e for e in entries if e.kind != LEFT)]


def transcript(root: Path, session_id: str) -> Path | None:
    """A session's transcript under Claude Code's projects folder, if it has one."""
    return next(iter(root.glob(f"*/{session_id}.jsonl")), None) if session_id else None
