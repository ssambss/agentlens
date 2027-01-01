"""The tools a session agentlens runs has for your sessions paused here.

Claude finds your other sessions through Claude Code, which lists only the ones running: those are
the ones it can message. When you reopen agentlens, the sessions from last time come back paused,
without Claude Code running for them until you type into one, so another session's Claude couldn't
find one unless you named it with @. With these it can find them itself: list them, read what one
said without starting it, and start one, under its name, so it can message it.

Another program's session (`Program`) has these for that program's own, never another's: what was said in a session goes
to its own program's model alone. Its program has no ListAgents and SendMessage of its own, so agentlens gives it the
same (`Talk`): a list of those running here, and a message to one, which says whom it's from (agentlens.peers).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agentlens import coordinator, exchange, peers, providers, session_tools
from agentlens.model import APPROVED, AUTOPILOT, DECLINED, PROGRAM, SENT_BACK, Event
from agentlens.session_tools import Tool, Toolset, said as _text

SERVER = session_tools.SERVER  # one agentlens server for a session: these tools, and the delegate tool beside them
LIST, READ, START = "paused_sessions", "read_paused_session", "start_paused_session"
OPEN, MESSAGE = "open_sessions", peers.MESSAGE  # for a program without its own
TOOL_NAMES = [f"mcp__{SERVER}__{name}" for name in (LIST, READ, START)]
MESSAGES = 10  # of a paused session's conversation that read_paused_session gives, unless Claude asks for more
MOST_MESSAGES = 40
MESSAGE_CHARS = 4000  # of one message, from its end, as the coordinator reads a reply
READ_CHARS = 16000  # of all it gives: the newest messages, as many as fit

# What Claude Code puts in the session's system prompt with the server, as any MCP server's: the tools' names
# alone, which is all Claude sees of them until it looks one up, don't say when to reach for them.
INSTRUCTIONS = (
    "The user runs this session in agentlens, beside their other Claude Code sessions. Those agentlens has "
    "paused (it pauses every session when it reopens) aren't running, so ListAgents doesn't list them and "
    "SendMessage can't reach them. When the user refers to another session you don't find in ListAgents, look "
    f"for it with {LIST}. For what it did, said or decided, {READ} reads its conversation without starting it. "
    f"Only to ask it something or tell it something, {START} starts it so you can message it.")

LIST_ABOUT = ("The user's Claude Code sessions that agentlens has paused, which ListAgents doesn't list as they "
              "aren't running: each one's title, folder, and when it was last at work.")
READ_ABOUT = ("Read the end of a paused session's conversation, the user's messages and Claude's replies, without "
              "starting it.")
START_ABOUT = ("Start a paused session, without a message, so you can message it with SendMessage. It takes "
               "memory while it runs: if what you need is what it said or decided, read it instead.")
# The same, for a session of another program's.
OTHER_INSTRUCTIONS = (
    "The user runs this session in agentlens, beside their other {name} sessions. When the user refers to another session, "
    f"look for it with {OPEN}, which lists those running, and {LIST}, those agentlens has paused (it pauses every session "
    f"when it reopens). For what a paused one did, said or decided, {READ} reads its conversation without starting it. "
    f"{MESSAGE} messages one that's running. Only to ask a paused one something or tell it something, {START} starts it so "
    "you can message it. An answer comes as a message later: end your turn rather than wait for it. Message one only when "
    "the user asks you to, or when it knows or is changing something your work depends on, and give it no go-ahead for the "
    "user.")
OPEN_ABOUT = ("The user's other {name} sessions running in agentlens, or outside it in the past day: each one's title, folder, "
              "and whether it's at work. "
              f"{MESSAGE} can message these.")
MESSAGE_ABOUT = ("Send one of the user's other {name} sessions a message: one that {open} lists. It's told which "
                 "session it's from. Its answer, if it gives one, comes to you as a message later.")
OTHER_START_ABOUT = START_ABOUT.replace("SendMessage", MESSAGE)
OTHER_LIST_ABOUT = ("The user's {name} sessions that agentlens has paused: each one's title, folder, and when it was last "
                    "at work.")
SESSION = {"type": "string",
           "description": "The session's title as paused_sessions lists it, or its id where it gives one"}

# Who a message in its conversation was from, when it wasn't the user (an event's tag) or wasn't a message.
FROM = {AUTOPILOT: "agentlens's autopilot, for the user", PROGRAM: "a program running the session",
        coordinator.COORDINATOR: "agentlens's coordinator", coordinator.BOARD: "agentlens, to the coordinator",
        coordinator.HANDOVER: "another session, handing a goal over",
        coordinator.DEBATE: "the sessions it debated, passed on by agentlens",
        coordinator.HANDOFF: "whoever handed the task over, passed on by agentlens",
        coordinator.YOUR_ANSWER: "The user, answering in agentlens",
        exchange.TAG: "another program's session, passed on by agentlens",
        peers.TAG: "another of the user's sessions"}
SAID = {"claude": "Claude", "question": "Claude asked", "plan": "Claude's plan"}
ANSWERED = {APPROVED: "The user approved the plan", SENT_BACK: "The user sent the plan back",
            DECLINED: "The user didn't answer"}


@dataclass(frozen=True)
class Program:
    """The program whose session has these tools, which your sessions paused here are of too."""

    name: str  # "Claude Code"
    speaker: str  # who replies in them: "Claude"
    messages: bool = False  # by its own ListAgents and SendMessage it can message your other sessions, once they run
    id: str = providers.CLAUDE

    def said(self, text: str) -> str:
        return text if self.messages else text.replace("Claude", self.speaker)


CLAUDE = Program("Claude Code", "Claude", messages=True)


@dataclass(frozen=True)
class Paused:
    """One of your sessions paused here."""

    key: str  # its pane's, which also tells apart two with one title
    name: str  # what Claude Code lists it by once it runs: what SendMessage takes
    title: str  # what the wall calls it
    cwd: str
    worktree: str = ""
    last: datetime | None = None  # when it was last at work
    doing: str = ""  # for one that's running: "at work", say
    when: str = ""  # when it gets a message, if not at once


@dataclass(frozen=True)
class Talk:
    """How a session whose program has no way of its own messages your others of that program."""

    running: Callable[[], list[Paused]]  # those it can message now
    # To the one at this key, this message: why it couldn't, empty if it could.
    send: Callable[[str, str], str | Awaitable[str]]
    refused: Callable[[str], str] = lambda key: ""  # why that one isn't to be messaged so, a goal's own task say


def when(at: datetime) -> str:
    """'Sat 2026-11-15 14:02', in your time: Claude matches "the one from Friday" by it."""
    return at.astimezone().strftime("%a %Y-%m-%d %H:%M")


def _plain(text: Any) -> str:
    """A session as Claude names it, to match on: without the @ and quotes of a mention, any case."""
    return " ".join(str(text or "").strip().lstrip("@").strip("\"'").split()).casefold()


def matching(sessions: Sequence[Paused], wanted: Any) -> list[Paused]:
    """The sessions `wanted` names: by its pane's key, its title or its name, or failing that, those whose title
    or name has it in."""
    q = _plain(wanted)
    if not q:
        return []
    exact = [s for s in sessions if q in (s.key.casefold(), _plain(s.title), _plain(s.name))]
    return exact or [s for s in sessions if q in _plain(s.title) or q in _plain(s.name)]


def _shared(sessions: Sequence[Paused]) -> set[str]:
    """Titles more than one has: those are told apart by their keys."""
    return {t for t, n in Counter(_plain(s.title) for s in sessions).items() if n > 1}


def _called(s: Paused, shared: set[str]) -> str:
    return f'"{s.title}" (id {s.key})' if _plain(s.title) in shared else f'"{s.title}"'


def running(sessions: Sequence[Paused], by: Program) -> str:
    """Those running, for a program that has no list of its own."""
    if not sessions:
        return f"No other {by.name} session of the user's is running in agentlens now. {LIST} lists those paused."
    shared = _shared(sessions)
    return "\n".join([f"The user's other {by.name} sessions that you can message. Give {MESSAGE} one's title as it's written "
                      "here.", *(f"- {_called(s, shared)}: {s.cwd}; {s.doing}" for s in sessions)])


def listing(sessions: Sequence[Paused], by: Program = CLAUDE) -> str:
    """The paused sessions, the last at work first."""
    if not sessions and not by.messages:
        return f"None of the user's {by.name} sessions is paused in agentlens now."
    if not sessions:
        return ("None of the user's sessions is paused in agentlens now. ListAgents lists those running, which "
                "you can message.")
    shared = _shared(sessions)
    lines = [f"The user's sessions paused in agentlens, the last at work first. Give "
             f"{READ} or {START} one's title as it's written here."]
    for s in sorted(sessions, key=lambda s: s.last.timestamp() if s.last else 0.0, reverse=True):
        about = [s.cwd + (f", worktree {s.worktree}" if s.worktree else "")]
        if by.messages and s.name != s.title:
            about.append(f"ListAgents lists it as {s.name} once it runs")
        if s.last is not None:
            about.append(f"last at work {when(s.last)}")
        lines.append(f"- {_called(s, shared)}: {'; '.join(about)}")
    return "\n".join(lines)


def _speaker(e: Event, by: Program) -> str:
    if e.kind == "you":
        return FROM.get(e.tag, "The user")  # "queued" too: yours, sent while Claude worked
    if e.kind == "answer":
        return ANSWERED.get(e.tag, "The user answered")
    return by.said(SAID[e.kind])


def _cut(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MESSAGE_CHARS else "…" + text[-MESSAGE_CHARS:].lstrip()


def conversation(session: Paused, events: Sequence[Event], messages: Any = None, by: Program = CLAUDE) -> str:
    """The end of its conversation, oldest first: its last `messages`, as many of those as fit."""
    try:
        wanted = max(1, min(MOST_MESSAGES, int(messages)))
    except (TypeError, ValueError):
        wanted = MESSAGES
    said = [e for e in events if e.kind in ("you", "answer", *SAID)]
    where = f'"{session.title}", paused in agentlens, in {session.cwd}'
    if not said:
        return f"{where}: agentlens has none of its conversation to read."
    blocks: list[str] = []
    total = 0
    for e in reversed(said[-wanted:]):
        body = _cut(e.detail or e.text)
        block = f"[{when(e.at)}] {_speaker(e, by)}:" + (f"\n{body}" if body else "")
        if blocks and total + len(block) > READ_CHARS:
            break
        blocks.append(block)
        total += len(block)
    more = len(said) - len(blocks)
    shown = "its last message" if len(blocks) == 1 else f"its last {len(blocks)} messages"
    earlier = f" ({more} earlier not shown)" if more else ""
    head = f"{where}: {shown}, oldest first{earlier}."
    return "\n\n".join([head, *reversed(blocks)])


def _one(sessions: Sequence[Paused], wanted: Any, by: Program = CLAUDE, state: str = "paused") -> Paused | dict:
    """The session `wanted` names, or what to tell the model when it names none, or more than one. `state`: what those
    are, paused or running."""
    found = matching(sessions, wanted)
    if len(found) == 1:
        return found[0]
    if not found:
        paused = ", ".join(_called(s, _shared(sessions)) for s in sessions)
        return _text(f'No session {state} in agentlens goes by "{" ".join(str(wanted or "").split())}". '
                     + (f"{state.capitalize()} now: {paused}. " if paused else f"None is {state} now. ")
                     + (f"{LIST} lists those paused." if state != "paused" else
                        f"One that's running is in {'ListAgents' if by.messages else OPEN}."),
                     error=True)
    shared = _shared(found)
    return _text(f"More than one {state} session goes by that: "
                 + "; ".join(f"{_called(s, shared)}, in {s.cwd}" for s in found)
                 + ". Give one's whole title" + (", or its id" if shared else "") + ".", error=True)


def tools(paused: Callable[[], list[Paused]], conversation_of: Callable[[str], Sequence[Event]],
          start: Callable[[str], Awaitable[tuple[bool, str]]], by: Program = CLAUDE, talk: Talk | None = None) -> list[Tool]:
    """The tools, for the session the app gives these for. `paused()`: your other sessions paused now.
    `conversation_of(key)`: one's conversation, as its pane has it. `start(key)` starts one, and says whether
    it could: with the name it runs under, or why not. `by`: the program the session with these tools runs in, whose own
    sessions `paused` gives. `talk`: how it messages those running, if its program can't by itself."""
    async def list_them(args: dict) -> dict:
        return _text(listing(paused(), by))

    async def read(args: dict) -> dict:
        found = _one(paused(), args.get("session"), by)
        if isinstance(found, dict):
            return found
        return _text(conversation(found, conversation_of(found.key), args.get("messages"), by))

    async def start_it(args: dict) -> dict:
        found = _one(paused(), args.get("session"), by)
        if isinstance(found, dict):
            return found
        ok, said = await start(found.key)
        if not ok:
            return _text(f'agentlens couldn\'t start "{found.title}": {said}', error=True)
        return _text(f'"{found.title}" is running now, with nothing to do until it hears from you: message it with '
                     f'{"SendMessage" if by.messages else MESSAGE}, to "{said}".')

    async def list_running(args: dict) -> dict:
        return _text(running(talk.running(), by))

    async def message(args: dict) -> dict:
        found = _one(talk.running(), args.get("session"), by, "running")
        if isinstance(found, dict):
            return found
        text = str(args.get("message") or "").strip()
        if not text:
            return _text("Say what to send it.", error=True)
        if len(text) > peers.CHARS:
            return _text(f"That's too long: {peers.CHARS:,} characters is the most.", error=True)
        why = talk.refused(found.key) or talk.send(found.key, text)
        if why := why if isinstance(why, str) else await why:
            return _text(why, error=True)
        return _text(f'Sent to "{found.title}".{f" {found.when}" if found.when else ""} If it answers, that comes to you as a message: don\'t wait for it.')

    messages = {"type": "integer", "minimum": 1, "maximum": MOST_MESSAGES,
                "description": f"How many of its last messages to read (default {MESSAGES})"}
    made = [
        Tool(LIST, LIST_ABOUT if by.messages else OTHER_LIST_ABOUT.format(name=by.name),
             {"type": "object", "properties": {}}, list_them),
        Tool(READ, by.said(READ_ABOUT), {"type": "object", "required": ["session"],
                                         "properties": {"session": SESSION, "messages": messages}}, read)]
    if by.messages or talk is not None:
        made.append(Tool(START, START_ABOUT if by.messages else OTHER_START_ABOUT, {
            "type": "object", "required": ["session"], "properties": {"session": SESSION}}, start_it))
    if talk is not None:
        made += [Tool(OPEN, OPEN_ABOUT.format(name=by.name), {"type": "object", "properties": {}}, list_running),
                 Tool(MESSAGE, MESSAGE_ABOUT.format(name=by.name, open=OPEN), {
                     "type": "object", "required": ["session", "message"],
                     "properties": {"session": {"type": "string", "description":
                                                f"The session's title as {OPEN} lists it, or its id where it gives one"},
                                    "message": {"type": "string", "description":
                                                "For a session that hasn't seen this conversation"}}}, message)]
    return made


def toolset(paused: Callable[[], list[Paused]], conversation_of: Callable[[str], Sequence[Event]],
            start: Callable[[str], Awaitable[tuple[bool, str]]],
            hand_over: Callable[[str, str], tuple[bool, str]] | None = None, more: Sequence[Tool] = (),
            by: Program = CLAUDE, talk: Talk | None = None) -> Toolset:
    """What a session agentlens runs gets on top of its program's own: these tools, and with `hand_over`, the
    coordinator's delegate tool beside them (see coordinator.delegate_tool). `more`: others of its own, as a task
    handed over has (agentlens.workers)."""
    made = tools(paused, conversation_of, start, by, talk)
    if hand_over is not None:
        made.append(coordinator.delegate_tool(hand_over, by.id))
    return Toolset((*made, *more), INSTRUCTIONS if by.messages else OTHER_INSTRUCTIONS.format(name=by.name))


def options(*given: Any, **more: Any) -> dict:
    """`toolset`, as Claude Code takes it."""
    from agentlens.engines.claude import in_process

    return in_process(toolset(*given, **more))
