"""Live view of every open Claude Code session, including the interactive ones in a terminal
or an editor that Agent View (`claude agents`) leaves out until they're backgrounded.

Which sessions are open comes from `claude agents --json`, which is documented and
lists interactive and background sessions. What each one is doing comes from the
tail of its transcript.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.console import Console, Group
from rich.table import Table
from rich.text import Text

from agentlens import providers, timings
from agentlens.adapters.claude_transcripts import (
    DEFAULT_ROOT,
    DELEGATING_TOOLS,
    HANDBACK_TOOLS,
    load_tail,
    worktree_name,
)
from agentlens.advise import SESSION_NAME as ADVISE_SESSION_NAME
from agentlens.autopilot import SESSION_NAME as AUTOPILOT_SESSION_NAME
from agentlens.curate import SESSION_NAME as CURATE_SESSION_NAME
from agentlens.model import (
    ACTIVE_KINDS,
    PROGRAM,
    TURN_APPROVAL,
    TURN_ENDED,
    TURN_FAILED,
    TURN_NONE,
    TURN_QUESTION,
    TURN_STOPPED,
    TURN_WORKING,
    AgentRun,
    Event,
    FileChange,
    Reading,
    Session,
    Span,
)
from agentlens.terminal import claude_env
from agentlens.usage import SESSION_NAME as USAGE_SESSION_NAME

TAIL_BYTES = 4 * 1024 * 1024
# The first look at the wall's sessions: enough of each transcript for its pane's state and latest
# lines, and a fifth of the time to read. The full tail follows straight after.
QUICK_TAIL_BYTES = 1024 * 1024
SUBAGENT_RECENT = timedelta(minutes=10)  # a subagent with no activity for this long isn't running
# A turn agentlens can only read of, with nothing saved for this long and no end, isn't taken as under way.
UNFINISHED_AFTER = timedelta(hours=1)

# Live states, most urgent first.
QUESTION = "question"
APPROVAL = "approve plan"
PERMISSION = "approve tool"
WAITING = "waiting on you"
BACKGROUND = "waiting on agents"
WORKING = "working"
IDLE = "idle"  # nothing under way, and it isn't known to be waiting on you (from_reading)
OTHER = "other"
URGENCY = {QUESTION: 0, APPROVAL: 0, PERMISSION: 0, WAITING: 1, BACKGROUND: 2, WORKING: 3, IDLE: 4, OTHER: 4}
STATE_STYLE = {
    QUESTION: "bold black on yellow",
    APPROVAL: "bold black on yellow",
    PERMISSION: "bold black on yellow",
    WAITING: "bold yellow",
    BACKGROUND: "cyan",
    WORKING: "green",
    IDLE: "dim",
    OTHER: "dim",
}
# Context windows. Every model since the 4.6 generation has 1M tokens; older ones 200K, unless Claude
# Code asked for their 1M variant ("claude-sonnet-4-5[1m]").
SMALL_WINDOW = 200_000
LARGE_WINDOW = 1_000_000
MODEL_VERSION = re.compile(r"claude-(?:[a-z]+-)?(\d+)(?:[-.](\d)(?!\d))?")  # opus-4-5, 3-7-sonnet, opus-4-20250514
# A model's family and version, in both of the orders its ids have had: opus-4-5, 3-7-sonnet.
MODEL_NAME = re.compile(r"claude-(?:([a-z]+)-(\d+)(?:-(\d{1,2}))?|(\d+)(?:-(\d))?-([a-z]+))(?![\d.])")
READ_ONLY_WINDOW = timedelta(days=1)  # how far back the wall goes for sessions it can't tell are open (Codex's)
BUSY_STATUSES = {"busy", "working", "running"}
IDLE_STATUSES = {"idle", "waiting", "needs_input", "needs-input"}


@dataclass
class LiveSubagent:
    id: str
    description: str
    last_tool: str | None
    last_active: datetime
    started: datetime | None = None
    agent_type: str = ""
    background: bool = False
    parent: str = "main"  # who launched it: "main", or another subagent's id
    running: bool = False
    finished: bool = False  # handed back its report, or its foreground call returned
    spans: list[Span] = field(default_factory=list)


@dataclass
class LiveSession:
    name: str
    session_id: str
    project: str
    title: str
    kind: str  # interactive or background, as `claude agents` reports it
    state: str
    since: datetime | None
    detail: str
    subagents: list[LiveSubagent] = field(default_factory=list)  # still running
    past_subagents: list[LiveSubagent] = field(default_factory=list)  # finished or stalled
    main_spans: list[Span] = field(default_factory=list)  # what the main thread spent its time on, for the map
    feed: list[Event] = field(default_factory=list)
    started: datetime | None = None
    worktree: str = ""  # the Claude Code worktree it works in ("ui-latency"), if any
    cwd: str = ""
    job_id: str = ""  # the short id `claude agents` lists for a background session; stop and attach take it
    changes: list[FileChange] = field(default_factory=list)  # files it changed, most recent first
    context_tokens: int | None = None  # how full its context window is, when a model call has said
    context_window: int = 0  # how many tokens that window holds; 0: not known
    model: str = ""  # the model it runs on: the one that gave its newest reply, as Claude Code names it
    effort: str = ""  # its thinking effort, as its program reports it ("xhigh"); empty: not known
    effort_at: datetime | None = None  # when it was reported
    # When its newest message came through the Agent SDK, the times of those that did: a program runs it,
    # agentlens or another. by_program: another one, like a Claude's test script (see run_by_program).
    via_sdk: frozenset[datetime] = frozenset()
    by_program: bool = False
    # A session on another of your machines (agentlens.remote): which one; empty for this machine's.
    machine: str = ""
    # Its space, unless one of yours takes it, where this PC can't name it from its folder: its repository's name as
    # another machine found it, or the one all of Codex's chats share (Reading.place).
    repo: str = ""
    provider: str = providers.CLAUDE  # the program it runs in (agentlens.providers)

    @property
    def label(self) -> str:
        """What messages call it: its title, else Claude Code's name for it."""
        return self.title or self.name

    @property
    def context_fill(self) -> float | None:
        """How full its context window is, 0 to 1, when known."""
        if self.context_tokens is None or not self.context_window:
            return None
        return min(1.0, self.context_tokens / self.context_window)

    @property
    def context_said(self) -> str:
        """That in a word: "42%", or the tokens in it, "42K", where its program doesn't say how many it holds."""
        if (fill := self.context_fill) is not None:
            return f"{fill:.0%}"
        return "" if self.context_tokens is None else token_count(self.context_tokens)


def context_window(model: str, tokens: int = 0) -> int:
    """How many tokens a Claude model's context window holds, in Claude Code. A context already past 200K is in a 1M one,
    whatever the name says."""
    if "[1m]" in model.lower() or tokens > SMALL_WINDOW:
        return LARGE_WINDOW
    version = MODEL_VERSION.search(model)
    if version and (int(version[1]), int(version[2] or 0)) < (4, 6):
        return SMALL_WINDOW
    return LARGE_WINDOW


INSTALL = "https://code.claude.com/docs/en/setup"
NO_CLAUDE = (f"Claude Code isn't installed, or its `claude` isn't on your PATH. Install it ({INSTALL}), then start agentlens "
             "again from a new terminal.")


def open_sessions() -> list[dict]:
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError(NO_CLAUDE)
    # Not the console's input: on Windows, a claude sharing it puts back the mode it found when it
    # exits, and the first listing can still be running when the app takes the console over.
    result = subprocess.run(
        [claude, "agents", "--json"], capture_output=True, text=True, encoding="utf-8", timeout=30,
        stdin=subprocess.DEVNULL, env=claude_env()
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"`claude agents --json` exited with {result.returncode}")
    data = json.loads(result.stdout or "[]")
    # agentlens's own advice, curator, usage and autopilot runs are claude processes too, but not the user's
    # sessions.
    own = {ADVISE_SESSION_NAME, CURATE_SESSION_NAME, USAGE_SESSION_NAME, AUTOPILOT_SESSION_NAME}
    return [e for e in data if isinstance(e, dict) and e.get("sessionId") and e.get("name") not in own]


class EarlyListing:
    """`open_sessions`, with the first listing already under way while the app loads. Starting
    `claude` can take seconds where security software checks every program that starts, and
    until the listing is in, the wall has nothing to show."""

    def __init__(self) -> None:
        self._first: list[dict] | Exception = []
        self._thread: threading.Thread | None = threading.Thread(target=self._list_first, daemon=True)
        self._thread.start()

    def _list_first(self) -> None:
        started = time.perf_counter()
        try:
            self._first = open_sessions()
        except Exception as e:  # noqa: BLE001 - raised where the listing is used, as open_sessions would
            self._first = e
        timings.mark(f"`claude agents --json` answered, after {time.perf_counter() - started:.2f}s")

    def __call__(self) -> list[dict]:
        thread, self._thread = self._thread, None
        if thread is None:
            return open_sessions()
        thread.join()
        if isinstance(self._first, Exception):
            raise self._first
        return self._first


Tail = tuple[Session | None, dict[str, list[Event]]]


class TranscriptTails:
    """Session tails and activity feeds keyed by transcript; re-read only when a file changes."""

    def __init__(self, root: Path = DEFAULT_ROOT, tail_bytes: int = TAIL_BYTES):
        self.root = root
        self.tail_bytes = tail_bytes
        self._cache: dict[Path, tuple[tuple, Tail]] = {}
        self._paths: dict[str, Path] = {}  # where each transcript was found
        # A working session's transcript changes on every refresh; its subagents, mostly, don't.
        self._subagents: dict[Path, tuple] = {}

    def get(self, session_id: str) -> Tail:
        # Kept once found: looking goes through every project's folder, and doing that for every session
        # at every refresh held up the keys you pressed meanwhile.
        path = self._paths.get(session_id)
        if path is None or not path.is_file():
            path = next(iter(self.root.glob(f"*/{session_id}.jsonl")), None)
            if path is None:
                self._paths.pop(session_id, None)
                return None, {}
            self._paths[session_id] = path
        subagent_files = sorted((path.parent / session_id / "subagents").glob("*.jsonl"))
        key = (_stat(path), tuple(_stat(p) for p in subagent_files))
        cached = self._cache.get(path)
        if cached and cached[0] == key:
            return cached[1]
        tail = load_tail(path, self.tail_bytes, subagent_cache=self._subagents)
        self._cache[path] = (key, tail)
        return tail


def derive(
    entry: dict,
    session: Session | None,
    events: dict[str, list[Event]] | None = None,
    *,
    now: datetime,
) -> LiveSession:
    status = str(entry.get("status", "")).lower()
    events = events or {}
    started = entry.get("startedAt")
    live = LiveSession(
        name=entry.get("name") or entry["sessionId"][:8],
        session_id=entry["sessionId"],
        project=session.project if session else Path(str(entry.get("cwd", "")).replace("\\", "/")).name,
        title=session.title if session and session.title != "(untitled)" else "",
        kind=entry.get("kind", ""),
        state=OTHER,
        since=None,
        detail=status,
        feed=events.get("main", []),
        started=datetime.fromtimestamp(started / 1000, timezone.utc) if isinstance(started, (int, float)) else None,
        cwd=str(entry.get("cwd", "")),
        job_id=str(entry.get("id") or ""),
        worktree=session.worktree if session else worktree_name(str(entry.get("cwd", ""))),
    )
    if session is None:
        live.since = live.started
        if status in IDLE_STATUSES:
            live.state, live.detail = WAITING, "new session"
        elif status in BUSY_STATUSES:
            live.state, live.detail = WORKING, "starting"
        return live

    main = session.main
    set_context(live, session)
    live.subagents, live.past_subagents = subagent_lists(session, now)
    live.main_spans = main.spans
    live.changes = file_changes(session)
    turn_start = max(session.human_prompts) if session.human_prompts else None
    pending = [(name, t) for name, t in main.pending_tools if turn_start is None or t >= turn_start]
    pending_names = [name for name, _ in pending]

    # A question or plan blocks the turn whatever the reported status is.
    if "AskUserQuestion" in pending_names:
        live.state, live.detail = QUESTION, "asked you a question"
        live.since = _pending_since(pending, "AskUserQuestion")
    elif "ExitPlanMode" in pending_names:
        live.state, live.detail = APPROVAL, "plan waiting for your approval"
        live.since = _pending_since(pending, "ExitPlanMode")
    elif status in BUSY_STATUSES:
        live.state = WORKING
        live.since = _streak_start(main)
        if pending:
            name, called = pending[-1]
            live.detail = (
                "blocked on a subagent" if name in DELEGATING_TOOLS else f"running {name} {ago(now - called)}"
            )
        else:
            live.detail = "thinking"
    elif status in IDLE_STATUSES:
        live.since = main.end
        if live.subagents:
            live.state = BACKGROUND
            live.detail = f"{len(live.subagents)} subagent{'s' if len(live.subagents) != 1 else ''} still working"
        else:
            live.state, live.detail = WAITING, "turn finished"
    if live.kind == "interactive" and session.human_prompts and max(session.human_prompts) in set(session.sdk_prompts):
        live.via_sdk = frozenset(session.sdk_prompts)  # a program runs it: agentlens, or another (run_by_program)
    return live


def from_reading(reading: Reading, *, now: datetime, watching: datetime) -> LiveSession:
    """A session agentlens can only read, as the wall shows it. `watching`: since when agentlens has been
    open. Whether such a session is still open isn't known, so one whose turn ended before that is idle:
    it may be days done with. One that ends its turn while you watch waits on you, as any other does."""
    session, who = reading.session, providers.get(reading.session.provider).name
    live = LiveSession(
        name=session.name or providers.native_id(session.provider, session.id)[:8], session_id=session.id,
        project=session.project, title=session.title if session.title != "(untitled)" else "",
        kind="background" if reading.background else "",
        state=IDLE, since=reading.turn_at, detail="", feed=reading.feed, started=session.start,
        main_spans=session.main.spans, cwd=session.cwd, worktree=session.worktree, changes=file_changes(session),
        provider=session.provider, repo=reading.place)
    set_context(live, session)
    live.subagents, live.past_subagents = subagent_lists(session, now)
    fresh = reading.turn_at is not None and reading.turn_at >= watching
    if reading.turn == TURN_QUESTION:
        live.state, live.detail = QUESTION, "asked you a question"
    elif reading.turn == TURN_APPROVAL:
        live.state, live.detail = PERMISSION, "wants your approval"
    elif reading.turn == TURN_WORKING:
        if reading.background:
            live.state, live.detail = WORKING, "working in the background"
        elif now - session.main.end > UNFINISHED_AFTER:
            live.detail = f"its last turn has no end, and {who} has saved nothing more of it"
        else:
            live.state, live.detail = WORKING, f"working, as far as {who} has saved"
    elif reading.turn == TURN_ENDED:
        live.state, live.detail = WAITING if fresh else IDLE, "turn finished"
    elif reading.turn == TURN_FAILED:
        live.state = WAITING if fresh else IDLE
        live.detail = f"its turn failed{': ' + reading.error if reading.error else ''}"
    elif reading.turn == TURN_STOPPED:
        live.detail = "you stopped its turn"
    elif reading.turn == TURN_NONE:
        live.detail = "nothing under way"
    return live


def run_by_program(live: LiveSession) -> LiveSession:
    """An open session whose newest message came through the Agent SDK, that this agentlens doesn't
    run (only the app can tell its own apart): another program runs it, like a test script another
    Claude wrote. Its messages from that program show as the program's, not yours, and when its turn
    ends it waits on the program, not on you. The same session again changes nothing."""
    if not live.via_sdk:
        return live
    live.by_program = True
    live.feed = [replace(e, tag=PROGRAM) if e.kind == "you" and not e.tag and e.at in live.via_sdk else e
                 for e in live.feed]
    if live.state == WAITING:
        live.state, live.detail = BACKGROUND, "waiting on the program that runs it"
    return live


def set_context(live: LiveSession, session: Session | None) -> None:
    """Fill in how full its context window is, from its transcript, once a model call has said, and its model
    and thinking effort."""
    run = session.main if session else None
    if run is not None and run.context_tokens is not None:
        live.context_tokens = run.context_tokens
        live.context_window = run.context_window
        if not run.context_window and live.provider == providers.CLAUDE:  # it doesn't say; another's isn't guessed
            live.context_window = context_window(run.context_model, run.context_tokens)
    if run is not None and not live.model:  # one agentlens runs knows its own, newer than the transcript's
        live.model = run.last_model
    # One agentlens runs hears only some changes of effort itself, so the newest report counts, whoever has it.
    if run is not None and run.effort_at is not None and (live.effort_at is None or run.effort_at >= live.effort_at):
        live.effort, live.effort_at = run.last_effort, run.effort_at


def model_name(model: str) -> str:
    """A model as people call it: claude-opus-5-5 is Opus 5.5, claude-3-7-sonnet-20250219 Sonnet 3.7,
    and its 1M context variant says so. One that isn't Claude's is as Claude Code names it."""
    found = MODEL_NAME.search(model.lower())
    if found is None:
        return model
    family, major, minor = (found[1], found[2], found[3]) if found[1] else (found[6], found[4], found[5])
    name = f"{family.capitalize()} {major}{'.' + minor if minor else ''}"
    return name + (" 1M" if "[1m]" in model.lower() else "")


def subagent_lists(session: Session | None, now: datetime) -> tuple[list[LiveSubagent], list[LiveSubagent]]:
    """The subagents still running, and the finished or stalled ones; newest first."""
    if session is None:
        return [], []
    launcher = {call: run for run in [session.main, *session.subagents] for call in run.agent_calls}
    running: list[LiveSubagent] = []
    past: list[LiveSubagent] = []
    for run in sorted(session.subagents, key=lambda r: r.end, reverse=True):
        # The launching call is missing when it's older than the tail read; then main launched it.
        parent = launcher.get(run.launched_by or "")
        returned = parent is not None and parent.agent_calls[run.launched_by or ""]
        sub = LiveSubagent(
            run.id, run.description or run.id, run.last_tool, run.end, started=run.start, agent_type=run.agent_type,
            background=run.background, parent="main" if parent is None or parent is session.main else parent.id,
            finished=(_handed_back(run) or (not run.background and returned)) if run.finished is None else run.finished,
            spans=run.spans,
        )
        sub.running = not sub.finished and now - run.end < SUBAGENT_RECENT
        (running if sub.running else past).append(sub)
    return running, past


def file_changes(session: Session | None) -> list[FileChange]:
    """The files a session changed, its own edits and its subagents' together, most recent first.
    Live views read only the end of a transcript, so a long session's early edits can be missing."""
    merged: dict[str, FileChange] = {}
    for run in [session.main, *session.subagents] if session else []:
        for key, change in run.files_changed.items():
            seen = merged.get(key)
            if seen is None or change.at >= seen.at:
                merged[key] = replace(change, edits=change.edits + (seen.edits if seen else 0))
            else:
                seen.edits += change.edits
    return sorted(merged.values(), key=lambda c: c.at, reverse=True)


def snapshot(tails: TranscriptTails, now: datetime | None = None, project: str | None = None) -> list[LiveSession]:
    now = now or datetime.now(timezone.utc)
    sessions = [derive(e, *tails.get(e["sessionId"]), now=now) for e in open_sessions()]
    if project:
        sessions = [s for s in sessions if project.lower() in s.project.lower()]
    return sort_sessions(sessions, now)


def sort_sessions(sessions: list[LiveSession], now: datetime) -> list[LiveSession]:
    # Most urgent state first; within a state, whoever has waited longest.
    return sorted(sessions, key=lambda s: (URGENCY[s.state], s.since or now))


def render(sessions: list[LiveSession], now: datetime, shown: Sequence[str] = (providers.CLAUDE,)) -> Group:
    """`shown`: the programs whose sessions these are. With more than Claude Code, each row says its own."""
    table = Table(header_style="bold", expand=True, show_edge=False, pad_edge=False)
    table.add_column("state", no_wrap=True)
    table.add_column("for", justify="right", no_wrap=True)
    table.add_column("session", no_wrap=True)
    if apart := list(shown) != [providers.CLAUDE]:
        table.add_column("program", no_wrap=True)
    table.add_column("project", no_wrap=True)
    table.add_column("title", ratio=1, overflow="ellipsis", no_wrap=True)
    table.add_column("now", no_wrap=True)
    table.add_column("context", justify="right", no_wrap=True)
    for s in sessions:
        table.add_row(
            Text(f" {s.state} ", style=STATE_STYLE[s.state]),
            ago(now - s.since) if s.since else "",
            s.name + (" [bg]" if s.kind == "background" else ""),
            *([providers.get(s.provider).name] if apart else []),
            s.project,
            s.title,
            s.detail,
            s.context_said,
        )
        for sub in s.subagents:
            last = f"last {sub.last_tool} " if sub.last_tool else "active "
            table.add_row("", "", Text(f"  └ {sub.description}", style="dim"), *([""] if apart else []), "", "",
                          Text(f"{last}{ago(now - sub.last_active)} ago", style="dim"), "")
    counts = {state: sum(1 for s in sessions if s.state == state) for state in URGENCY}
    needs_you = counts[QUESTION] + counts[APPROVAL] + counts[WAITING]
    footer = (
        f"{needs_you} need you · {counts[WORKING]} working · {counts[BACKGROUND]} waiting on agents"
        f"   {now.astimezone():%H:%M:%S}"
    )
    if not sessions:
        return Group(Text(f"No open {providers.named(shown)} sessions.", style="dim"), Text(footer, style="dim"))
    return Group(table, Text(footer, style="dim"))


def pane_title(s: LiveSession, space: str) -> str:
    """What a pane leads with: Claude Code's title for the session, else its first prompt. A
    leading project name is dropped, since the pane shows its space: in the agentlens space,
    "Agentlens usage visualization" reads "Usage visualization"."""
    title = s.title or next((e.text for e in s.feed if e.kind == "you"), "")
    return _without_prefix(title, space or s.project) or "(untitled)"


def pane_place(s: LiveSession, space: str) -> str:
    """Where a session works, for its pane's border: its worktree, if it has one, and its space."""
    return " · ".join(dict.fromkeys(p for p in (s.worktree, space or s.project) if p))


def _without_prefix(title: str, name: str) -> str:
    words, target = title.split(), _letters(name)
    for n in range(1, min(len(words), 4)):  # "Agentlens", "Code lens", "Recipe box"; never every word
        prefix = _letters(" ".join(words[:n]))
        if not prefix or not target.startswith(prefix):
            break
        if prefix == target:
            rest = " ".join(words[n:]).lstrip("-–—:·|/ ")
            if rest.split(" ")[0].islower():  # "usage" becomes "Usage"; "iOS" stays as it is
                rest = rest[:1].upper() + rest[1:]
            return rest or title
    return title


def _letters(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def print_snapshot(console: Console, project: str | None = None, root: Path = DEFAULT_ROOT,
                   shown: Sequence[str] = (providers.CLAUDE,), others: Iterable[Reading] = ()) -> None:
    """`shown`: the programs whose sessions you picked. `others`: those of them besides Claude Code's."""
    now = datetime.now(timezone.utc)
    sessions = snapshot(TranscriptTails(root), now, project) if providers.CLAUDE in shown else []
    sessions += [from_reading(r, now=now, watching=now) for r in others
                 if not project or project.lower() in r.session.project.lower()]
    console.print(render(sort_sessions(sessions, now), now, shown))


def _handed_back(run: AgentRun) -> bool:
    return run.last_tool in HANDBACK_TOOLS and not run.pending_tools


def _streak_start(run: AgentRun) -> datetime:
    """When the current stretch of uninterrupted agent work began."""
    start = run.end
    for span in reversed(run.spans):
        if span.kind not in ACTIVE_KINDS:
            break
        start = span.start
    return start


def _pending_since(pending: list[tuple[str, datetime]], name: str) -> datetime:
    return next(t for n, t in pending if n == name)


def _stat(path: Path) -> tuple:
    try:
        st = path.stat()
    except OSError:
        return (str(path), None, None)
    return (str(path), st.st_size, st.st_mtime_ns)


def token_count(n: int) -> str:
    """950, 42K, 1.2M."""
    if round(n / 1000) >= 1000:
        return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M"
    return f"{round(n / 1000)}K" if n >= 1000 else str(n)


def ago(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
