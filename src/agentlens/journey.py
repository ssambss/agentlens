"""Experimental: a session's journey, so a change you didn't follow line by line is still one you can picture.

You give the work and make the decisions, the session does the work, and then it gives you the overview. With the
setting on, each session agentlens runs is told in its system prompt (INSTRUCTION) to ask what's yours to decide before
it starts, to say in a few plain lines how it will build bigger work, without waiting for an answer, to work without
reporting on the way, and to end work that changed the code's parts, or what happens in what order, with one full
picture: before and now, a map of the parts and what passes between them in which order, what differs from the plan.
Until 2026-12-31 the map was a tree of the parts with a list of steps under it: the tree didn't say what its branches
meant, and the steps named no files.
Until 2026-12-30 the how was a block of its own, with a note after each change and a summary of each discussion: they
said the same thing up to four times, buried the result and called you in while it worked. Those are still read in
older conversations.
What you discussed is summed up when you ask for it on the screen (SUM_UP), with where you left off, for a session you
come back to after days.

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

# The blocks' shapes in a reply, which SUM_UP gives and parse() reads: keep them in step.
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

# The how opens the first reply since Claude Code hands on what's written between two tool calls as thinking, which
# doesn't show in the conversation: asked for after a look at the code, it was never seen (tried 2026-12-30).
INSTRUCTION = """The user directs several sessions at once. They give you work and make the decisions, you do the \
work, and then you give them an overview of what was done. They don't follow along. From bigger work they \
read two messages: how you'll build it, as you start, and the overview at the end. Any other message on the way pulls \
them in to check whether you need something.

Before you start: if the work has a choice about how the code is built that is theirs to make, ask it then. Name the \
parts it's about and what each option means for them, in words that need no knowledge of the code. Settle the rest \
yourself.

For bigger work (a feature, a new project, anything that adds parts to the code or changes several), open your first \
reply, before you use any tool, with how you'll build it, after anything else you were told to open it with: two or \
three plain sentences that start "How I'll build it:". Say which parts you'll add or change, each by what it is, and \
how they'll work together, so they can stop you if it's the wrong way. If you haven't seen the code yet, say what you \
expect, and what you'll settle once you have. No heading, list or file names, and not the steps of your work. Then go \
on without waiting for a yes. A small change, a fix, a question and work that isn't code start without it.

While you work, after that: no progress reports, no other plan, no notes on what you just did or do next. Stop only \
for a decision that is theirs and that you can't go on without.

When the whole piece of work is done: start with the result, in a sentence or two: what works now, and what you found. \
If the work added, removed or connected parts of the project's own code, or changed what the code does in what order, \
however small the request was, the full picture comes next, once. Then a line with only ---, and whatever else they \
need, with a decision you ask of them last.

Everything else gets no picture, however important it is or how many steps it takes: setting up a project, installing \
tools, configuration, builds, tests and checks, git work, a discussion, a decision, a design, a plan or another \
document, research, a fix that leaves the parts as they were, a review, a question. Say in plain sentences what came \
of it. When work has both, the picture leaves the setup out. When in doubt, give none.

The picture is how they learn what the project is made of and keep that up to date, so its architecture is never \
left out. Write it for someone who has never seen the code and read nothing on the way: call each part by what it is \
("the battle rules"), with its file, say what it's for, and explain a term the first time. agentlens \
gathers the pictures on one screen, so give it exactly this shape: the heading, then each bold label alone on its \
line, with one or two short lines or a short list under it, and a blank line before the next. No tables and no \
paragraphs. Leave out any other label with nothing worth saying under it.

## Full picture: the work, in a few words

**Before**
How it was, in a line. Leave it out for something new.

**Now**
What they have now that they didn't, in a line or two.

**Architecture**
```
  you play a card
      │ 1  which card
      ▼
● the game screen              main.gd
      │ 2  "play this card"    ▲ 5  the damage, who won
      ▼                        │
+ the battle rules             combat.gd
      ├─ 3  which card? ─────────▶ + the cards      cards.gd
      │◀ 4  its cost and damage ───┘
      └─ 6  the deck, at the end ▶   the saved run  save.gd

+ new   ● changed
```

- **the battle rules**: whose turn it is, the damage, who wins
- **the cards**: what each card costs and does

A map like this one of what happens when the code runs, in place of any list of steps. It starts from what sets it \
going: the user, a command, a timer. Each arrow goes from the part that hands something on to the part that gets it, \
and says in a few words what that is: the thing itself or what's asked, never only "uses" or "calls". Number the \
arrows in the order they happen. An answer that matters gets an arrow back. A part is its plain name and its file, \
with no description in the map, and stands in it once.
Put in the parts this work touched and those they hand things to or get them from, for a new project all of them: \
eight at most, with small files grouped into one. The main path runs down the page, and a part off to the side takes \
one line, and its answer the line under it, as the cards do here. Keep it under 64 columns and 25 lines, line up the arrows and draw no boxes. When two \
paths through the code differ, draw the one this work is about.
Under the map, a line for each new or changed part, called what the map calls it: what it's for, and for a changed one \
what's different now. Say nothing there that an arrow already says.

**Different from the plan**
What you did otherwise than they asked or agreed to, and why.

**Still open**
What hasn't been tried or decided.

Never repeat in one part what another says. Never ask what they remember or test them on it."""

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
                    r"|architecture|question|path|found|decided|why|ruled out|last|waiting on you|next)\b)",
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


def read(path: Path | None, feed: Sequence[Event] = (), said: Iterable[tuple[datetime | None, str]] = ()) -> list[Work]:
    """A session's journey: from its transcript, if there's one here, or what its own program says it `said`, and from its
    conversation as the wall has it, for a machine whose transcripts aren't here, for a reply that isn't written yet and for what was said
    before a /clear, which starts a new transcript. Where you left off comes first, until
    the session gets another message. `feed` is all it has, tool calls too: it may start after that message."""
    replies: list[tuple[datetime | None, str]] = list(said)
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
