"""Sessions agentlens runs itself, so you can type into them in its panes.

A DrivenSession is one pane's session, whichever program runs it: its engine (agentlens.engines) starts that
program and speaks its protocol. Claude Code's runs your own installed, unmodified `claude` through the Agent SDK
(agentlens.engines.claude); Codex's runs your own `codex app-server` (agentlens.engines.codex). Everything here is
the same for both: the wall, the coordinator and autopilot only ever talk to this.

The session's messages become the same Event feed the monitored panes show. Permission
prompts, questions and plan approvals become a PendingRequest the UI answers; the turn waits
until it does. With autopilot on, a turn that ends is read by it first, and it may answer for
you (see agentlens.autopilot).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentlens import attention as attention_mod, autopilot as autopilot_mod
from agentlens import decisions as decisions_mod
from agentlens import engines, peers, providers, usage
from agentlens.adapters.claude_transcripts import KEEP_PLANNING, image_marks
from agentlens.background import BackgroundWork
from agentlens.clipboard import PastedImage
from agentlens.commands import Catalog
from agentlens.config import repo_name
from agentlens.engines import Answer, ConversationGone, Engine, ProgramMissing
from agentlens.model import AUTOPILOT, Event
from agentlens.session_tools import Toolset

# Live states for driven sessions, matching agentlens.live's names where they overlap.
STARTING = "starting"
WORKING = "working"
WAITING = "waiting on you"
BACKGROUND = "waiting on agents"  # live.BACKGROUND: its turn ended, and work it started brings it back
PERMISSION = "approve tool"
QUESTION = "question"
APPROVAL = "approve plan"
ENDED = "ended"
FAILED = "failed"
PAUSED = "paused"  # not running its program (restored, or it stopped); connects when you next type

PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto")

# How long a session autopilot left waiting on Claude's own work stays waiting on agents once none of
# that work is left and Claude Code has sent nothing, before it's yours after all. Work that ends
# starts Claude's next turn within seconds, and a retried model call shows in the stream meanwhile,
# so five quiet minutes means no turn is coming; any longer only keeps you from a turn that's yours.
QUIET_SECONDS = 5 * 60

# The line under a session that does a task handed over, which ended its turn with work of its own still going.
ON_ITS_WORK = "waiting on work it started"

# What its program (Claude Code) last wrote to stderr, kept to explain a failure. Its terminal codes are
# dropped: one Claude Code writes on exit is "show the cursor".
STDERR_LINES = 20
TERMINAL_CODES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|[\x00-\x08\x0b-\x1f\x7f]")


@dataclass
class PendingRequest:
    kind: str  # permission | question | plan
    tool_name: str
    tool_input: dict
    summary: str
    suggestions: list = field(default_factory=list)
    future: asyncio.Future | None = None
    answers: dict[str, str] = field(default_factory=dict)  # question text -> chosen label(s)
    always_yours: str = ""  # a permission your rules can't give: what it would do (DrivenSession.always_yours)

    @property
    def questions(self) -> list[dict]:
        return [q for q in self.tool_input.get("questions") or [] if isinstance(q, dict)]

    @property
    def current_question(self) -> dict | None:
        return next((q for q in self.questions if q.get("question") not in self.answers), None)


def running(tool: str, summary: str) -> str:
    """What a session running a tool is doing, as its pane says: `running Bash: npm test`."""
    return f"running {tool}: {summary}" if summary else f"running {tool}"


def find_claude() -> str | None:
    """The user's own installed Claude Code. None lets the SDK use its bundled copy."""
    return shutil.which("claude")


def is_home(cwd: str) -> bool:
    return _norm(cwd) == _norm(str(Path.home()))


def folder_trust(cwd: str, config_file: Path | None = None) -> bool | None:
    """Whether terminal Claude Code trusts this folder (or a parent): True, False, or None if
    it has never been asked. Background sessions only start in trusted folders. Read-only,
    from Claude Code's own config file, whose format is internal: any surprise means None."""
    path = config_file or Path.home() / ".claude.json"
    try:
        projects = json.loads(path.read_text(encoding="utf-8")).get("projects") or {}
    except (OSError, ValueError, AttributeError):
        return None
    trust = {_norm(k): v.get("hasTrustDialogAccepted") for k, v in projects.items() if isinstance(v, dict)}
    folder = Path(cwd)
    for candidate in (folder, *folder.parents):
        value = trust.get(_norm(str(candidate)))
        if value is True:
            return True
        if value is False and candidate == folder:
            return False
    return None


TITLE_CHARS = 80  # of a session's title, at most


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").lower()


def _plain_name(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def name_apart(title: str, taken: Iterable[str]) -> str:
    """`title`, or if another session goes by it, it with the first number after it that none goes by:
    "Parser performance (2)". Two sessions under one name look alike on the wall, and a message for one
    by its name can't tell which."""
    taken = {_plain_name(t) for t in taken}
    if _plain_name(title) not in taken:
        return title
    n = 2
    while _plain_name(numbered := f"{title[:TITLE_CHARS - 6]} ({n})") in taken:
        n += 1
    return numbered


def _not_called(title: str) -> str:
    """What asking Claude Code again for a title tells it, when another session has the one it gave."""
    return (f'Note: "{title}" is the title of a different session, so it is taken. Give this session a '
            f'different title, by its own task: what this one does.')


async def _no_server() -> dict | None:
    return None


class DrivenSession:
    def __init__(
        self,
        cwd: str,
        *,
        resume: str | None = None,
        permission_mode: str = "default",
        model: str | None = None,
        name: str | None = None,
        on_change: Callable[[DrivenSession], None] = lambda s: None,
        on_rate_limit: Callable[[list[usage.Window]], None] = lambda windows: None,
        client_factory: Callable[[Any], Any] | None = None,
        cli_path: str | None = None,
        autopilot: str = "off",
        decide: Callable[..., Awaitable[autopilot_mod.Decision]] | None = None,
        on_pilot: Callable[[autopilot_mod.Entry], None] = lambda entry: None,
        engine: Engine | None = None,
    ) -> None:
        """`engine`: what runs it (agentlens.engines); none, Claude Code, through `client_factory`. `cli_path`: the
        `claude` it runs then, and the one autopilot asks, for any session."""
        self.key = "d-" + uuid.uuid4().hex[:10]  # stable id for the pane, before its program assigns one
        self.engine = engine or engines.make(providers.CLAUDE, client_factory=client_factory)
        self.provider = self.engine.provider
        self.cwd = cwd
        self.resume = resume
        self.session_id: str | None = resume
        # The id a new one's Claude Code starts under. It lists itself by it as an open session from the start, while
        # its conversation's id (session_id) only comes with the first message: known, that listing is this one's.
        self.new_id: str | None = None if resume else str(uuid.uuid4())
        self.permission_mode = permission_mode
        self.model = model
        # The model it runs on, as Claude Code says: the one it started on, then the one each reply came from.
        self.running_model = ""
        # Its thinking effort, as its program reports it while it runs, and when; empty: not known. Claude Code
        # says it here only in answer to /effort: a reply's is in its transcript (see live.set_context).
        self.running_effort = ""
        self.effort_at: datetime | None = None
        # How full its context window is, where its program says it as it runs, and what the window holds. Claude Code's is
        # read from its transcript (live.set_context).
        self.context_tokens: int | None = None
        self.context_window = 0
        self.name = name or f"new-{self.key[2:6]}"
        self.title = ""  # your first message until Claude Code titles the session (see _name)
        self.titled = False  # Claude Code has given it a title
        self.known_as = ""  # the name Claude Code has saved for it, which it takes back when resumed
        # The titles and names your other sessions go by, as the app knows them: the one it's given goes by none.
        self.names_taken: Callable[[], Iterable[str]] = lambda: ()
        self.worktree = ""  # the Claude Code worktree it moved into, read from its transcript
        self.on_change = on_change
        self.on_rate_limit = on_rate_limit
        self.on_pilot = on_pilot  # what autopilot decided about a turn: answered it, or left it to you
        self.cli_path = cli_path if cli_path is not None else find_claude()
        self.events: list[Event] = []
        self.partial = ""  # reply text streaming in right now
        self.state = STARTING
        self.detail = f"starting {self.engine.name}…"
        self.since = datetime.now(timezone.utc)
        self.started = self.since
        # The turn under way, for the line above the box: when it began (your message, or Claude
        # starting by itself), and the output tokens of the replies it has finished in it.
        self.turn_started: datetime | None = None
        self.turn_tokens = 0
        self._streamed: dict[str | None, int] = {}  # characters of each reply still streaming, by subagent
        self.pending: PendingRequest | None = None
        self.cost_usd = 0.0
        self.result_id = ""  # the id its program gave the last turn's end, so one told twice is one (handoffs)
        self.error: str | None = None
        self.program_missing = False  # the error is that its program isn't where agentlens looks
        self.parked = False  # restored from last time: connects to Claude Code when you next type
        self.remembered = False  # saved so agentlens restores it on the next launch
        self.cleared: list[str] = []  # conversations /clear replaced, for the app to stop restoring
        self.catalog: Catalog | None = None  # its slash commands, once Claude Code has started
        self.images: list[PastedImage] = []  # pasted into the box, to go with your next message
        self._client = None
        self._reader: asyncio.Task | None = None
        self._naming: asyncio.Task | None = None  # asking Claude Code for its title
        self._renaming: asyncio.Task | None = None  # a resumed session taking its name back
        self._connecting: asyncio.Future | None = None  # its program starting: a message waits for it
        self.just_said = False  # your message was just added to it: the wall shows that without waiting for its next batch
        self._stopping: asyncio.Future | None = None  # Claude Code shutting down under it, once it stopped
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self.autopilot = autopilot  # one of autopilot.LEVELS
        self.own_autopilot = False  # its level is this session's own, set with p, rather than your setting's
        self.piloted = 0  # autopilot's messages since yours
        self.decide = decide or self._decide
        # The rules autopilot learned that apply to this session, while learning is on (the app's: agentlens.learned).
        self.learned: Callable[[], list[str]] = lambda: []
        self._piloting: asyncio.Task | None = None  # autopilot reading the turn that just ended
        self._interrupted = False  # you stopped the turn under way: autopilot leaves it to you
        # A turn of the main conversation is under way, until its result: one a message sent to it starts, or
        # one Claude Code starts itself. A background subagent working on after a turn is no turn of it.
        self._in_turn = False
        # What Claude has left going that brings it back by itself (a command or subagent in the
        # background, a monitor, a wakeup), and whether it waits on agents because autopilot said it waits
        # on that, with the timer that makes it yours if nothing comes (QUIET_SECONDS).
        self.work = BackgroundWork()
        self._awaiting = False
        self._quiet: asyncio.TimerHandle | None = None
        # Whether agentlens sent a message (yours or autopilot's) since the last turn ended, and so
        # whether that turn was ours. Claude Code starts turns of its own too: another session's
        # message, a background task finishing. Your messages don't say what another session's are
        # about, so autopilot leaves those to you. A turn that Claude's own background work started,
        # such as a test run it left going, carries on the work and counts as ours.
        self._sent = False
        self._turn_ours = False
        self._first_waits = False  # start() was given a message, to send once its program runs
        self._closing = False  # you closed it, maybe while its program was starting
        self._yours_sent = False  # a message of yours, not autopilot's or the coordinator's, since the last turn ended
        self.last_yours: datetime | None = None  # when you last sent it one
        # The coordinator's, for its lead and the sessions it runs: what the session runs with on top of
        # Claude Code's own (the lead's instructions and tools), and what a turn ending does instead of
        # autopilot. That's given whether you sent a message in the turn, Claude's reply, and its error if
        # it failed, and says whether the session waits quietly and the line under its title, or None for
        # what it would do without it. A turn you stopped is given too: stopped_by_you says so.
        self.options_extra: dict = {}
        # agentlens's own tools for it (agentlens.session_tools), whichever program runs it. Claude Code gets them in this
        # process. Another gets the MCP server `tools_server` says to start, None if it can't reach agentlens here: with
        # a token of this session's own, new each time its program starts, so the server reaches these tools and no more.
        self.toolset: Toolset | None = None
        self.tools_token = ""
        self.tools_server: Callable[[], Awaitable[dict | None]] = _no_server
        # For one that does a task handed over (agentlens.workers): what a tool call would do that's yours to allow each
        # time, in words, empty for any other. Claude Code asks you then, whatever your permission rules allow.
        self.always_yours: Callable[[str, Any], str] | None = None
        # For a goal's task in another program than Claude Code: whether its lead has said yes to such a call in your
        # place (Coordinator.may_deliver, workers.plain). None: it's always you.
        self.goes_ahead: Callable[[str, Any], bool] | None = None
        # For a goal's lead in another program than Claude Code (whose options_extra say it): held to agentlens's own tools,
        # which only read and ask, or it isn't started. And those of them that end its turn.
        self.reads_only = False
        self.ends_turn: frozenset[str] = frozenset()
        # What it's told on top of Claude Code's system prompt (and the lead's instructions), each on its own: the
        # instructions of agentlens's settings that are on, such as decision cards. Read each time Claude Code
        # starts for it, so a setting changed meanwhile reaches it then.
        self.instructions: Callable[[], list[str]] = lambda: []
        # Called once its program has started and said which session it is, before it's given anything to do. If it raises,
        # the session doesn't start.
        self.before_first: Callable[[DrivenSession], None] | None = None
        # Decision cards (the setting): the card the reply that last ended a turn ends with, or autopilot's
        # for it, until a message goes to it or another turn starts. The app lists it while it waits on you.
        self.decision_cards = False
        self.card: decisions_mod.Card | None = None
        # Quiet alerts (the setting): whether the turn that last ended left you nothing to decide or do, so it's marked
        # rather than calling you. By autopilot, when it read the turn; else by the reply having no card nor question.
        self.quiet_alerts = False
        self.finished = False
        self.on_turn_end: Callable[[DrivenSession, bool, str, str], tuple[bool, str] | None] | None = None
        # And what it does when Claude Code stops under it, paused now: given whether that cut off a turn (one you
        # hadn't stopped, so no result comes for it), whether that turn was yours, Claude's reply so far, and why.
        self.on_stop: Callable[[DrivenSession, bool, bool, str, str], None] | None = None
        # As on_turn_end, for a session no goal has: what it and another program's session say to each other
        # (agentlens.exchange). None from it: an ordinary turn, autopilot's to read.
        self.on_exchange: Callable[[DrivenSession, bool, str, str], tuple[bool, str] | None] | None = None
        # What it puts in the attention log (M): when it starts to need you and your answer, autopilot's answers
        # and your corrections, the plans you approve and the commits and deliveries after them.
        self.attention = attention_mod.Tracker(self, needs_you=(WAITING, QUESTION, APPROVAL, PERMISSION),
                                               starting=STARTING)

    # Lifecycle --------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        """Claude Code is running for it, so closing waits for that to exit."""
        return self._client is not None

    @property
    def listed_as(self) -> str | None:
        """The id Claude Code lists it under among the open sessions: its conversation's, or before
        it has one, the one it started under."""
        return self.session_id or self.new_id

    @property
    def asked_by_you(self) -> bool:
        """The turn that just ended came of your message, or of work it had going since: not of autopilot's, another
        session's or one agentlens passed on."""
        last = next((e for e in reversed(self.events) if e.kind == "you"), None)
        return self._turn_ours and last is not None and last.tag in ("", "queued")

    @property
    def stopped_by_you(self) -> bool:
        """The turn ending now (as on_turn_end hears of it) is one you stopped."""
        return self._interrupted

    @property
    def tokens(self) -> int:
        """Output tokens so far this turn: the finished replies' counts, plus an estimate for the
        ones still streaming (about four characters a token) until Claude Code gives theirs."""
        return self.turn_tokens + sum(self._streamed.values()) // 4

    @property
    def message_waits(self) -> bool:
        """A message is to go once its program has started."""
        return self._sent or self._first_waits

    @property
    def in_turn(self) -> bool:
        """A turn of the main conversation is under way, until it ends."""
        return self._in_turn

    def _on_stderr(self, line: str) -> None:
        if line := TERMINAL_CODES.sub("", line).strip():
            self._stderr.append(line)

    async def start(self, first_prompt: str | None = None, images: list[PastedImage] | None = None,
                    note: str = "", by: str = "") -> None:
        """`note` and `by`: as send's, for the first message. It goes the way of one sent while the program starts, so
        another sent meanwhile waits with it, and goes after it."""
        self._first_waits = bool(first_prompt or images)
        self._connecting = asyncio.ensure_future(self._start_program())
        if self._first_waits:
            self.images = [*(images or []), *self.images]  # the first message's, then any pasted since
            await self.send(first_prompt or "", note, by=by)
        else:
            await asyncio.shield(self._connecting)

    async def _start_program(self) -> None:
        try:
            self._client = self.engine.make(self)
            await self.engine.connect(self, self._client)
            if self.before_first is not None:
                self.before_first(self)
        except Exception as e:  # noqa: BLE001 - shown in the pane, never fatal to the app
            if isinstance(e, ConversationGone) and self.always_yours is not None:
                # A task's, which can start afresh: paused, it would be tried again for ever.
                self.new_id, self.session_id = self.session_id, None
            if self._closing:
                self._client = None  # close() shuts it down: a message that waited for it goes nowhere
                return
            self.program_missing = isinstance(e, ProgramMissing)
            await self._stopped(self._client, f"Couldn't start {self.engine.name}: {e}")
            return
        catalog = await self.engine.commands(self._client)
        if catalog:
            self.catalog = catalog
        self.error, self.program_missing = None, False
        self._reader = asyncio.ensure_future(self._read(self._client))
        if self.state != WORKING:  # a message waits for it: it has that to do, and doesn't need you
            self._set(WAITING, "ready")
        if (self.resume or self.titled) and self.title and not self.known_as:
            # One of a goal's, which starts with its title: other sessions find it by that from the start.
            # One from before agentlens named its sessions, or one Claude Code never titled until now:
            # a named one takes its name back by itself, and a name you gave it stays.
            self._renaming = asyncio.ensure_future(self._give_name(self._client))

    def park(self, events: list[Event]) -> None:
        """Show a resumed session's past conversation without starting Claude Code yet."""
        self.parked = True
        self.events = list(events)
        if events:
            self.since = events[-1].at
        self.state, self.detail = PAUSED, "from last time · type to continue"
        self.on_change(self)

    async def wake(self, why: str = "ready") -> None:
        """Start its program for a paused session without a message, under its name: another session
        can message it then. Paused, Claude Code doesn't list it, so nothing could. `why`: what the
        pane says while it waits."""
        if self.parked:
            self.parked = False
            self._set(STARTING, f"starting {self.engine.name}…")
            self._connecting = asyncio.ensure_future(self._start_program())
        if self._connecting is not None:
            await asyncio.shield(self._connecting)
        if self._renaming is not None:
            await asyncio.shield(self._renaming)  # a message for it finds it by that name
        if self._client is not None and (self.state, self.detail) == (WAITING, "ready"):
            self._set(WAITING, why)

    async def send(self, text: str, note: str = "", first: Awaitable | None = None, by_autopilot: bool = False,
                   by: str = "", images: list[PastedImage] | None = None) -> None:
        """Your message, and a note for Claude with it that the pane doesn't show as yours: what the
        sessions it names are. `first`: what Claude reading it waits for, those sessions starting.
        `by_autopilot`: autopilot's message, which the pane shows as its own. `by`: another sender's
        tag, the coordinator's (coordinator.COORDINATOR, coordinator.BOARD), shown as theirs.
        `images`: the ones to go with it, instead of those pasted into its box (from another machine's)."""
        text = text.strip()
        if self._stopping is not None:
            # Its program stopped and is still shutting down: once it has, the session is paused, and this starts
            # it again. Sent meanwhile, it went nowhere. It shows while it waits, and then goes after what's said
            # of the program stopping.
            waits = Event(datetime.now(timezone.utc), "you", text.splitlines()[0][:240], text,
                          tag=AUTOPILOT if by_autopilot else by) if text else None
            if waits is not None:
                self.events.append(waits)
                self.just_said = not waits.tag
                self.on_change(self)
            await asyncio.shield(self._stopping)
            if waits is not None:
                self.events = [e for e in self.events if e is not waits]
                self.on_change(self)
        starting = self._connecting is not None and not self._connecting.done()
        given = images
        images = [] if text.startswith("/") else self.images if given is None else given  # a command leaves them
        if not (text or images) or (self._client is None and not self.parked and not starting):
            return
        if images and given is None:
            self.images = []
        self.card = None  # whoever sent it, this answers the turn the card was for
        by = AUTOPILOT if by_autopilot else by
        now = datetime.now(timezone.utc)
        if not by:
            self.piloted = 0
            self._yours_sent, self.last_yours = True, now
            if self._cancel_pilot() and self.state == WORKING:
                self.state, self.turn_started = WAITING, None  # yours is the next turn, not one it was reading
        busy = self.state == WORKING and not by
        self.attention.sent(by, now, busy)
        shown = f"{image_marks(len(images))} {text}".strip()
        tag = by or ("queued" if busy else "")
        self.events.append(Event(now, "you", shown.splitlines()[0][:240], shown, tag=tag))
        self.just_said = not by  # yours
        self._in_turn = True
        self._sent = self._sent or by != peers.TAG  # another session's isn't ours: autopilot leaves that turn to you
        if not self.title and text and not text.startswith("/") and not by:
            self.title = text.splitlines()[0][:TITLE_CHARS]
        if self._client is None or starting:
            # Show the message right away: starting its program takes a few seconds.
            if self.parked:
                self.parked = False
                self._connecting = asyncio.ensure_future(self._start_program())
            if not busy:
                self._set(WORKING, f"starting {self.engine.name}…")
            else:
                self.on_change(self)
            await asyncio.shield(self._connecting)
            if self._client is None:
                return  # start() has shown why
        if first is not None:
            if not busy:
                self._set(WORKING, "starting the sessions it names…")
            else:
                self.on_change(self)
            await first
            if self._client is None:
                return  # closed meanwhile
        if not busy:
            self._set(WORKING, "thinking")
        else:
            self.on_change(self)
        client = self._client
        said = f"{text}\n\n{note}" if note and not text.startswith("/") else text
        try:
            await self.engine.send(client, said, images)
        except Exception as e:  # noqa: BLE001
            await self._stopped(client, f"Couldn't send that to {self.engine.name} ({e}), so agentlens stopped it.")
            return
        if not self.titled and self._naming is None and text and not text.startswith("/") and not by:
            # What it's about: your first message, which it's called by until now, and this one.
            about = text if text.startswith(self.title) else f"{self.title}\n{text}"
            self._naming = asyncio.ensure_future(self._name(client, about))

    async def _name(self, client, about: str) -> None:
        """Have Claude Code title the session. It does that by itself in a terminal, but not for
        the SDK, so its sessions stayed called by your whole first message. It saves the title to
        the transcript, where History and /resume find it, and keeps the one it has, if any.
        Too little to go on ("test") gets no title: the next message asks again. One about another
        session ("what was the parser session doing?") can get that one's title: asked again, it gets
        one of its own, or failing that, that one's with a number after it."""
        try:
            title = (await self.engine.title(client, about))[:TITLE_CHARS]
            taken = list(self.names_taken())
            if title and name_apart(title, taken) != title:
                try:
                    again = await self.engine.title(client, f"{about}\n\n{_not_called(title)}")
                    title = again[:TITLE_CHARS] or title
                except Exception:  # noqa: BLE001 - numbered, it's still a name of its own
                    pass
            title = name_apart(title, taken) if title else ""
        except Exception:  # noqa: BLE001 - it keeps your first message as its title
            title = ""
        finally:
            self._naming = None
        if title and client is self._client:
            self.title, self.titled = title, True
            self.on_change(self)
            await self._give_name(client)

    async def _give_name(self, client) -> None:
        """Name the session after its title in Claude Code, so your other sessions, and Claude in
        them, can tell it from the others in its folder. Once: Claude Code keeps the name, and gives
        it back when the session is resumed. An older Claude Code keeps its own name. One whose title
        another session goes by gets it with a number after it, for its title and its name."""
        if self.known_as:
            return
        title = name_apart(self.title, self.names_taken())
        if title != self.title:
            self.title = title
            self.on_change(self)
        try:
            await self.engine.rename(client, title, self.session_id)
        except Exception:  # noqa: BLE001 - it's still the session it was, under its program's name
            return
        self.known_as = title

    async def interrupt(self) -> None:
        if self._cancel_pilot():
            self._note("Autopilot stopped reading the reply: this one is yours.")
            self._set(WAITING, "turn finished")
            return
        if self._client is not None and self.state in (WORKING, PERMISSION, QUESTION, APPROVAL):
            # With no turn under way (a background subagent asking after one), no turn ends saying it
            # stopped, and the next turn is taken as it would be.
            self._interrupted = self._in_turn
            self.attention.stopped()
            if self.pending and self.pending.future and not self.pending.future.done():
                self._resolve(Answer(False, message="Interrupted by the user.", interrupt=True))
            try:
                await self.engine.interrupt(self._client)
            except Exception as e:  # noqa: BLE001
                self._note(f"interrupt failed: {e}", kind="error")

    async def close(self) -> None:
        self._closing = True
        self._stop_waiting()
        for task in (self._reader, self._naming, self._renaming, self._piloting):
            if task is not None:
                task.cancel()
        if self._client is not None:
            try:
                await self.engine.disconnect(self._client)
            except Exception:  # noqa: BLE001 - closing anyway
                pass
        self._client = None
        if self.state not in (FAILED,):
            self._set(ENDED, "closed")

    # Answering requests -----------------------------------------------------------------

    def allow(self, always: bool = False) -> None:
        p = self.pending
        if p is None or p.kind != "permission":
            return
        self.attention.answered()
        self._resolve(Answer(True, always=always))

    def deny(self, reason: str = "") -> None:
        p = self.pending
        if p is None:
            return
        if p.kind == "plan":
            message = reason or KEEP_PLANNING
        elif p.kind == "question":
            message = reason or "The user declined to answer."
        else:
            message = reason or "The user denied this."
        self.attention.answered()
        self._resolve(Answer(False, message=message, yours=reason.strip()))

    def approve_plan(self) -> None:
        p = self.pending
        if p is not None and p.kind == "plan":
            self.attention.approved_plan()
            self._resolve(Answer(True))

    def choose(self, number: int) -> None:
        """Pick option `number` (1-based) for the current question."""
        p = self.pending
        q = p.current_question if p and p.kind == "question" else None
        options = [o for o in (q or {}).get("options") or [] if isinstance(o, dict)]
        if q is None or not 1 <= number <= len(options):
            return
        self.answer(str(options[number - 1].get("label", "")))

    def answer(self, text: str) -> None:
        """Answer the current question with an option label or free text ("Other")."""
        p = self.pending
        q = p.current_question if p and p.kind == "question" else None
        if q is None or not text.strip():
            return
        self.attention.answered()
        p.answers[str(q.get("question"))] = text.strip()
        if p.current_question is None:
            self._resolve(Answer(True, answers=dict(p.answers)))
        else:
            self.on_change(self)

    def say_quietly(self, detail: str) -> None:
        """Change the line under its title while it waits quietly (the coordinator's session, done),
        without calling you."""
        if self.state == BACKGROUND:
            self._set(BACKGROUND, detail[:200])

    def call_you(self, detail: str) -> None:
        """Have it wait on you, with `detail` under its title: the coordinator's, for one of a goal's sessions
        that nothing else would bring back. One that's paused stays so, and starts its program when you type."""
        self.finished = False
        self._set(WAITING, detail[:200])

    # Autopilot --------------------------------------------------------------------------

    def set_autopilot(self, level: str, read_now: bool = True) -> None:
        """Turn autopilot to `level` (one of autopilot.LEVELS). Turned on while the session waits on
        you after a turn, it reads that turn now, unless `read_now` is False (your setting changing
        for every session: then it starts at the next turn). Turned off, it stops reading one."""
        self.autopilot, self.piloted = level, 0
        reading = self._cancel_pilot()
        if level != "off" and self.state in (WAITING, WORKING) and (reading or read_now and self.state == WAITING) \
                and self._turn_ours and self._client is not None and self.pending is None and self._reply():
            self._set(WORKING, "autopilot is reading the reply")
            self._piloting = asyncio.ensure_future(self._pilot())
        elif reading:
            self._set(WAITING, "turn finished")
        else:
            self.on_change(self)

    def _pilot_due(self, failed: bool) -> bool:
        return (self.autopilot != "off" and self._turn_ours and not self._interrupted
                and not failed and self._client is not None and bool(self._reply()))

    def _cancel_pilot(self) -> bool:
        """Stop autopilot reading a turn. Whether it was."""
        task, self._piloting = self._piloting, None
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def said_this_turn(self) -> str:
        """What Claude has said since your last message (as _reply), such as before it asked you something."""
        return self._reply()

    def _reply(self) -> str:
        """What Claude has said since your last message: the turn autopilot reads. Nothing after a
        slash command, whose output is Claude Code's."""
        texts = []
        for e in reversed(self.events):
            if e.kind == "you":
                if (e.detail or e.text).startswith("/"):
                    return ""
                break
            if e.kind == "claude" and e.tag != "command":
                texts.append(e.detail or e.text)
        return "\n\n".join(reversed(texts))

    async def _decide(self, level: str, title: str, events: list[Event], reply: str):
        # With decision cards on, a reply that has none gets one from the same call, should it be yours.
        card = self.decision_cards and self.card is None
        # By the program the session runs in, never another: a Codex session's conversation doesn't go to Claude.
        program = self.cli_path if self.provider == providers.CLAUDE else self.engine.program
        return await asyncio.to_thread(autopilot_mod.decide, level, title, events, reply, program, card=card,
                                       learned=self.learned(), done=card and self.quiet_alerts,
                                       provider=self.provider)

    async def _pilot(self) -> None:
        """Have autopilot answer the turn that has just ended, or leave it for you saying why. It reads the
        whole session, as it is now: what comes in meanwhile isn't this turn's."""
        try:
            decision = await self.decide(self.autopilot, self.title, list(self.events), self._reply())
            failed = ""
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - it's yours, as it would be without autopilot
            decision, failed = None, str(e) or type(e).__name__
        if self._piloting is not asyncio.current_task() or self._client is None:
            return  # stopped meanwhile
        self._piloting = None
        in_a_row = autopilot_mod.IN_A_ROW.get(self.autopilot, 0)
        if decision is not None and decision.send and self.piloted < in_a_row:
            self.piloted += 1
            self.turn_started = None  # its message starts the next turn
            entry = self._entry(decision.reason, decision.send)
            self.on_pilot(entry)
            self.attention.piloted(entry.session_id, entry.at)
            await self.send(decision.send, autopilot_mod.NOTE, by_autopilot=True)
            return
        if decision is not None and decision.waiting and self.work.outstanding():
            # Nothing to answer, nor yours yet: what Claude waits on starts its next turn. With none of its
            # work left going, nothing would (a CI run, another session's work): then the turn is yours.
            self._set(BACKGROUND, decision.reason[:200] or f"{self.engine.speaker} is waiting on work it started")
            self._awaiting = True
            self._time_the_quiet()
            return
        if decision is not None:
            self.on_pilot(self._entry(decision.reason))  # left to you
            if self.decision_cards and self.card is None and decision.card is not None and not decision.send:
                decision.card.by, decision.card.at = decisions_mod.AUTOPILOT, datetime.now(timezone.utc)
                self.card = decision.card  # the reply had none: autopilot's, from the same call
        if decision is None:
            note, detail = f"Autopilot couldn't decide ({failed[:200]}), so this one is yours.", "turn finished"
        elif decision.send:
            note = (f"Autopilot has answered {in_a_row} times in a row, so this one is yours. "
                    f"It would have said: {decision.send}")
            detail = f"autopilot: {in_a_row} answers in a row, over to you"
        elif decision.rule:
            # One of the rules it learned leaves it to you (agentlens.learned): which, and what it would have said.
            why = ("Autopilot couldn't tell whether your rule holds here, so this one is yours" if decision.unsure
                   else "Your rule leaves this one to you")
            note = f"{why}: {decision.rule.rstrip('.')}. It would have said: {decision.would_say}"
            detail = decision.reason or "turn finished"
        else:
            # The reply above says it already; the line under its title is for the wall.
            note, detail = "", decision.reason or "turn finished"
        if note:
            self._note(note)
        self.finished = decision is not None and decision.done and self.card is None
        self._set(WAITING, detail[:200])

    def _time_the_quiet(self) -> None:
        """While it waits on Claude's work, (re)start the wait that makes the turn yours: QUIET_SECONDS
        from now once none of that work is left, or from when what's left lapses by its time (a wakeup,
        say). Work that only its end can finish, like a background command, holds it off until then."""
        if self._quiet is not None:
            self._quiet.cancel()
            self._quiet = None
        lapses = self.work.lapses_in() if self._awaiting else None
        if lapses is None:
            return
        try:
            self._quiet = asyncio.get_running_loop().call_later(lapses + QUIET_SECONDS, self._quiet_too_long)
        except RuntimeError:
            pass  # no loop running: nothing would come either

    def _quiet_too_long(self) -> None:
        self._quiet = None
        if not self._awaiting or self.state != BACKGROUND:
            return
        if self.work.outstanding():
            self._time_the_quiet()  # it went on with more meanwhile
            return
        speaker = self.engine.speaker
        self._note(f"The work {speaker} was waiting on has ended and {speaker} hasn't carried on, so this one is "
                   "yours.")
        self._set(WAITING, f"{speaker} didn't carry on after the work it waited on")

    def _stop_waiting(self) -> None:
        self._awaiting = False
        if self._quiet is not None:
            self._quiet.cancel()
            self._quiet = None

    def _entry(self, asked: str, said: str = "") -> autopilot_mod.Entry:
        # As its pane says it: the worktree, then the repository ("linux-build · Tubeless"), not the
        # worktree's folder twice.
        where = " · ".join(dict.fromkeys(part for part in (self.worktree, repo_name(self.cwd)) if part))
        return autopilot_mod.Entry(datetime.now(timezone.utc), self.session_id or "", self.title, where, asked, said,
                                   self.provider)

    # Internals --------------------------------------------------------------------------

    # What its program tells it (agentlens.engines): the same calls for every provider ---------------

    def turn_began(self) -> None:
        """A turn of the main conversation is under way: one a message started, or one the program started itself."""
        self._in_turn = True
        if self.state in (WAITING, BACKGROUND):
            self.card = None  # another turn: it has moved on from it
            self._set(WORKING, "thinking")

    def reply_began(self, stream: str | None = None) -> None:
        """A reply starts streaming: the main conversation's (None) or a subagent's, by its own id."""
        self._streamed[stream] = 0

    def reply_grew(self, stream: str | None, characters: int) -> None:
        self._streamed[stream] = self._streamed.get(stream, 0) + characters

    def reply_ended(self, stream: str | None, tokens: int) -> None:
        """The reply's own count of its output tokens, at its end."""
        self.turn_tokens += tokens
        self._streamed.pop(stream, None)

    def writing(self, text: str) -> None:
        """More of the reply being written, shown as it comes."""
        self.partial += text
        self.on_change(self)

    def doing(self, detail: str) -> None:
        """What it's at, for the line under its title."""
        if detail != self.detail:
            self.detail = detail
            self.on_change(self)

    def retitled(self, title: str) -> None:
        """Its program gave it a title."""
        self.title, self.titled = title[:TITLE_CHARS], True

    async def asks(self, kind: str, tool_name: str, tool_input: dict, summary: str, suggestions: list | None = None,
                   then: str = "", yours: str = "") -> Answer:
        """It asks you something and waits for your answer: a permission, a question (tool_input has its
        questions, as Claude Code's AskUserQuestion gives them) or a plan to approve. `summary`: what it's about, in
        a line. `suggestions`: what allowing it always would add, as its program says. `then`: what it's doing once
        you've allowed a permission. `yours`: what it would do that's yours to allow each time, if that's known already."""
        if kind == "question":
            state, detail = QUESTION, "asked you a question"
        elif kind == "plan":
            state, detail = APPROVAL, "plan waiting for your approval"
        else:
            state, detail = PERMISSION, f"wants to use {tool_name}"
        future = asyncio.get_running_loop().create_future()
        self.pending = PendingRequest(kind, tool_name, tool_input, summary, list(suggestions or []), future)
        if kind == "permission" and self.always_yours is not None:
            self.pending.always_yours = yours or self.always_yours(tool_name, tool_input)
        self._set(state, detail)
        try:
            return await future
        finally:
            self.pending = None
            if self.state in (PERMISSION, QUESTION, APPROVAL):
                self._set(WORKING, then if kind == "permission" else "thinking")  # over your answer, or the plan

    def turn_ended(self, errors: list | None = None, origin: Any = None, its_own_work: bool = False) -> None:
        """Its turn has ended. `errors`: what went wrong, if it failed (one you stopped can end as an error too:
        that shows none). `origin`: what its program says started the turn. `its_own_work`: a task it had left
        going, finishing, started it: it carries on that work, so it counts as ours."""
        now = datetime.now(timezone.utc)
        self.partial = ""
        self.turn_started, self._in_turn = None, False
        # A message of yours sent while it worked: you answered this turn yourself. It went in at a
        # step of the turn, or goes in now as the next one, and autopilot's answer would only follow it.
        queued = False
        for event in self.events:
            if event.tag == "queued":
                event.tag, queued = "", True  # whatever was queued has been read by now
        failed = ""
        # A turn you stopped ends as an error too (Claude Code 2.1.318: error_during_execution, with its own
        # diagnostic): it didn't fail, so it shows none.
        if errors is not None and not self._interrupted:
            errors = errors or ["the turn failed"]
            failed = str(errors[0])[:240]
            self.events.append(Event(now, "error", failed, "\n".join(map(str, errors))))
        self._cancel_pilot()  # another turn ended meanwhile (another session's message started it)
        self.attention.turn_ended()
        self.work.turn_ended(origin, ours=self._sent)
        self._turn_ours, self._sent = self._sent or its_own_work, False
        yours, self._yours_sent = self._yours_sent, False
        self.card = self._card_in(self._reply(), now) if self.decision_cards and not failed else None
        instead = None
        # One you stopped too (stopped_by_you): it's yours, and it hears so.
        if (hears := self.on_turn_end or self.on_exchange) is not None:
            try:
                instead = hears(self, yours, self._reply(), failed)
            except Exception as e:  # noqa: BLE001 - it's yours, as it would be without the coordinator
                self.events.append(Event(now, "error", f"agentlens couldn't take this turn: {e}"[:240]))
        if instead is not None:
            quiet, detail = instead
            self._set(BACKGROUND if quiet else WAITING, detail[:200])
            if detail == ON_ITS_WORK:  # as when autopilot leaves it to that: yours if nothing comes of it
                self._awaiting = True
                self._time_the_quiet()
        elif self.on_turn_end is None and not queued and self._pilot_due(errors is not None):
            self._set(WORKING, "autopilot is reading the reply")
            self._piloting = asyncio.ensure_future(self._pilot())
        else:
            reply = self._reply()
            self.finished = (self.decision_cards and self.card is None and errors is None and not self._interrupted
                             and bool(reply) and not decisions_mod.asks(reply))
            self._set(WAITING, "turn finished")
        self._interrupted = False

    def handle(self, message) -> None:
        """Fold one message from its program into the feed and state (its engine's fold). Public for tests."""
        self.engine.fold(self, message)
        if self._awaiting:
            self._time_the_quiet()  # anything from its program starts the quiet over

    # Internals --------------------------------------------------------------------------

    def _resolve(self, answer: Answer) -> None:
        p = self.pending
        if p and p.future and not p.future.done():
            p.future.set_result(answer)

    async def _read(self, client) -> None:
        try:
            async for message in self.engine.messages(client):
                self.handle(message)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            await self._stopped(client, self.engine.why_stopped(e))
            return
        await self._stopped(client, f"{self.engine.name} exited.")

    async def _stopped(self, client, why: str) -> None:
        """Its program stopped under this session: shut it down and pause the session, so your
        next message starts it again on the same conversation rather than leaving the pane dead."""
        if client is not self._client:
            return  # already handled, or a client this session has since replaced
        self._client = None
        # A message for it while its program shuts down waits for that (see send), then starts it again.
        stopping = self._stopping = asyncio.get_running_loop().create_future()
        try:
            self._cancel_pilot()
            # A turn under way that you hadn't stopped is cut off: no result will come for it.
            cut_off, yours, reply = self._in_turn and not self._interrupted, self._yours_sent, self._reply()
            self._in_turn = self._interrupted = False  # a turn it was in, stopped or not, ended with it
            self._sent = self._yours_sent = False
            self.work.clear()  # what it had going stopped with it
            if self.pending and self.pending.future and not self.pending.future.done():
                self.pending.future.cancel()
            self.pending = None
            self.partial = ""
            if client is not None:
                try:
                    await self.engine.disconnect(client)  # it may still be running: one client at a time on a session
                except Exception:  # noqa: BLE001 - stopping anyway
                    pass
            if not self.session_id:
                self._fail(why)  # it never started a conversation to come back to
                return
            self.resume, self.parked, self.error = self.session_id, True, why
            self.events.append(Event(datetime.now(timezone.utc), "error", why[:240], why))
            self._set(PAUSED, f"{self.engine.name} stopped · type to continue")
            if self.on_stop is not None:
                try:
                    self.on_stop(self, cut_off, yours, reply, why)
                except Exception as e:  # noqa: BLE001 - it's paused, as it would be without the coordinator
                    self._note(f"The coordinator couldn't take {self.engine.name} stopping: {e}", kind="error")
        finally:
            self._stopping = None
            stopping.set_result(None)

    @staticmethod
    def _card_in(reply: str, at: datetime) -> decisions_mod.Card | None:
        """The decision card Claude's reply ends with, as the instruction gives its shape; None if none."""
        card = decisions_mod.parse(reply)
        if card is not None:
            card.at = at
        return card

    def _note(self, text: str, kind: str = "notice") -> None:
        self.events.append(Event(datetime.now(timezone.utc), kind, text[:240], text))
        self.on_change(self)

    def _set(self, state: str, detail: str) -> None:
        self._stop_waiting()  # a new turn, your message, closing or stopping: whatever it is, it's not that wait
        now = datetime.now(timezone.utc)
        if state != WAITING:
            self.finished = False
        if state != self.state:
            self.since = now
            self.attention.moved(self.state, state, now, calls=not (self.finished and self.quiet_alerts))
        if state == WORKING and self.turn_started is None:
            self.turn_started, self.turn_tokens, self._streamed = now, 0, {}
        elif state in (PAUSED, ENDED, FAILED):
            self.turn_started = None  # Claude Code stopped, maybe mid-turn
        self.state, self.detail = state, detail
        self.on_change(self)

    def _fail(self, message: str) -> None:
        self.error = message
        detail = message + (f"\n\n{self.engine.name}'s last output:\n" + "\n".join(self._stderr) if self._stderr else "")
        self.events.append(Event(datetime.now(timezone.utc), "error", message[:240], detail))
        self._set(FAILED, message[:120])
