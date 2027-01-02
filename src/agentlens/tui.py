"""agentlens: the app. A monitoring wall of every open Claude Code session, grouped into
spaces, with your history, report, advice, profile and rules one key away.

Panes keep their place (a wall where panes jump around is unreadable); state shows as
border colour. Each pane reads as a conversation: your messages, Claude's replies as
markdown, tool calls folded into one line.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import hmac
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from weakref import WeakSet

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.rule import Rule
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events, on, work
from textual.color import Color, ColorParseError
from textual.app import App, ComposeResult, SuspendNotSupported, SystemCommand
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.driver import Driver
from textual.geometry import Region, Size
from textual.reactive import Reactive
from textual.markup import escape
from textual.notifications import Notification, Notify
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import (
    DataTable, Footer, Input, Label, LoadingIndicator, Markdown, OptionList, Static, TextArea, Tree,
)
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode
from textual.worker import WorkerFailed, get_current_worker

from agentlens import activity as activity_mod, advise, analysis as analysis_mod, clipboard, commands as commands_mod
from agentlens import attention as attention_mod
from agentlens import autopilot as autopilot_mod, coordinator as coordinator_mod
from agentlens import batching, decisions as decisions_mod, goal_wall as goal_wall_mod, handoffs as handoffs_mod
from agentlens import handoff_cards as handoff_cards_mod, workers as workers_mod
from agentlens import config as config_mod, crash, version as version_mod
from agentlens import tidying, wall_layout
from agentlens import editor as editor_mod, keys as keys_mod, preferences, settings_file, terminal, timings
from agentlens import budget as budget_mod, paused as paused_mod, usage as usage_mod
from agentlens import adaptations as adaptations_mod, engines as engines_mod, learned as learned_mod, noticing
from agentlens import exchange as exchange_mod, peers as peers_mod, session_tools, setups
from agentlens import journey as journey_mod, link as link_mod, providers, remote as remote_mod, tasks as tasks_mod
from agentlens.clipboard import PastedImage
from agentlens.header import Header
from agentlens.remote import RemoteDriven
from agentlens.adapters import Reader, Source, claude_transcripts
from agentlens.adapters.claude_transcripts import (
    DEFAULT_ROOT,
    SessionCache,
    load_tail,
    recent_transcripts,
    short_path,
)
from agentlens.analysis import Analysis
from agentlens.other_panes import OtherPanes
from agentlens.read import ReadSessions
from agentlens.store import SessionStore
from agentlens.driver import (
    ENDED,
    FAILED,
    ON_ITS_WORK,
    PAUSED,
    PERMISSION,
    PERMISSION_MODES,
    STARTING,
    DrivenSession,
    folder_trust,
    is_home,
    name_apart,
)
from agentlens.engines.claude import default_client_factory, read_catalog
from agentlens.keys import binding as bind
from agentlens.tui_driven import (
    ACTIVE,
    SPIN_SECONDS,
    SPINNER,
    ChoiceScreen,
    Composer,
    ComposerInput,
    DetachScreen,
    Mention,
    NewSessionScreen,
    NotHereYet,
    as_live,
    mention_note,
    mentions_in,
    own_autopilot,
    pilot_label,
)
from agentlens.textbox import MessageBox, TextInput
from agentlens.tui_attention import AttentionScreen
from agentlens.tui_adaptations import AdaptationsScreen
from agentlens.tui_learned import LearnedScreen
from agentlens.tui_keys import KeysScreen
from agentlens.tui_settings import SettingsScreen
from agentlens.feed import Palette, activity_log, conversation, markdown, palette_from
from agentlens.frames import PacedScreen
from agentlens.live import (
    READ_ONLY_WINDOW,
    APPROVAL,
    BACKGROUND,
    IDLE,
    NO_CLAUDE,
    OTHER,
    QUESTION,
    WAITING,
    WORKING,
    LiveSession,
    QUICK_TAIL_BYTES,
    TAIL_BYTES,
    TranscriptTails,
    ago,
    derive,
    from_reading,
    run_by_program,
    file_changes,
    model_name,
    open_sessions,
    pane_place,
    pane_title,
    set_context,
    subagent_lists,
    token_count,
)
from agentlens import metrics as metrics_mod
from agentlens.metrics import session_metrics
from agentlens.model import Event, FileChange, Session
from agentlens.report import counted, fmt_min, report_parts, session_parts, style_panel
from agentlens.subagent_map import SubagentMap
from agentlens.selectable import Selectable

ALL = "All sessions"
# A coordinator's entry in the spaces list, under Coordinators: its goal's lead and sessions, from
# whichever space they're in. Then the goal's id. No folder has a colon in its name, so no space has it.
GOAL_VIEW = "goal:"
# A machine's entry in the spaces list, under Machines, once the settings list another of yours: this one's
# sessions (it alone), or another's (then its name), from whichever space they're in.
MACHINE_VIEW = "machine:"
OPENING_SECONDS = 60  # how long a session you asked another machine to start may take to come on, to be focused
NEEDS_YOU = {QUESTION, APPROVAL, PERMISSION, WAITING}
AT_WORK = {WORKING, BACKGROUND}  # what F shows: busy without you, on its own turn or its subagents'
STATE_CLASS = {
    QUESTION: "st-question",
    APPROVAL: "st-question",
    PERMISSION: "st-question",
    WAITING: "st-waiting",
    BACKGROUND: "st-background",
    WORKING: "st-working",
    STARTING: "st-other",
    ENDED: "st-other",
    PAUSED: "st-other",
    FAILED: "st-failed",
    IDLE: "st-other",
    OTHER: "st-other",
}
# Colours come from the settings file as CSS variables ($al-<name>); see resolve_colors.
STATE_COLOR = {
    "st-question": "$al-question",
    "st-waiting": "$al-waiting",
    "st-background": "$al-background",
    "st-working": "$al-working",
    "st-failed": "$al-failed",
    "st-other": "$al-other",
}
READ_ONLY_RETRY = 60  # seconds before trying again to read them, once it couldn't
HOLD_CLICK = 0.5  # seconds a quieter wall's panes stay where they are after a click: time for a second one
ZOOM_BLOCKS = 200  # how much of a conversation a zoomed-in session has: messages, and runs of tool calls
ZOOM_FIRST = 12  # and in its first frame, the end of it: laying out a long one takes longer than all the rest
LAYOUTS = 4  # at most, for one frame: sizes that depend on each other could go on for ever
KEY_COMES = 0.02  # seconds the wall waits for a key that's been read before it paints without it
# Seconds before a thread that waits for its turn gets it. What's painted reaches the terminal from a thread of its own, and
# with Python's 5 ms a finished frame waited 35 ms and more while the next was being made, and keys waited to be read.
THREAD_TURN = 0.0005
HOLD_DRAG = 10.0  # and while the button is down, as you select text
METER_LEAVES = 16  # columns of its line the usage meter leaves for what else is there, in a narrow terminal
TASKS_SHOWN = 20  # tasks handed over that the usage screen says what they used of, the newest first
LEAD_COLORED = ("st-working", "st-background", "st-other")  # a goal's lead takes its own colour in these


def _state_css() -> str:
    rules = []
    for cls, color in STATE_COLOR.items():
        border = "heavy" if cls == "st-question" else "round"
        rules.append(f"SessionPane.{cls} {{ border: {border} {color}; border-title-color: {color}; }}")
    # The pane you're on, also while you type in its box: its own colour, so it stands out
    # from the state colours around it. The title keeps the state colour.
    rules.append("SessionPane:focus-within { border: heavy $al-selected; background: $al-selected 7%; "
                 "border-title-style: bold; }")
    # The coordinator's panes, a goal's lead and its sessions: double lines, the colour still the
    # state's. One that needs you, and the one you're on, keep their heavy lines.
    for cls, color in STATE_COLOR.items():
        if cls != "st-question":
            rules.append(f"SessionPane.coordinated.{cls} {{ border: double {color}; }}")
    # The lead has a colour of its own, to tell it from its sessions, unless it needs you or failed:
    # the wall still shows those as it does every session's.
    for cls in LEAD_COLORED:
        rules.append(f"SessionPane.coordinated.lead.{cls} {{ border: double $al-coordinator; "
                     "border-title-color: $al-coordinator; }")
    rules.append("SessionPane.fold:focus { background: $al-selected 30%; }")  # a line has no border to show you're on it
    rules.append("SessionPane.coordinated:focus-within { border: heavy $al-selected; }")
    rules.append("SessionPane.coordinated.lead:focus-within { border: heavy $al-selected; }")  # as specific
    return "\n".join(rules)


def _parse_color(value: str, variables: dict[str, str]) -> Color | None:
    if value.startswith("$"):
        value = variables.get(value[1:], "")
    try:
        return Color.parse(value)
    except ColorParseError:
        return None


def resolve_colors(colors: dict[str, str], variables: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The configured colours as CSS variables, plus the settings that weren't colours."""
    resolved, bad = {}, []
    for name, default in config_mod.DEFAULT_COLORS.items():
        value = colors.get(name, default)
        color = _parse_color(value, variables)
        if color is None:
            bad.append(f"{name}: {value}")
            color = _parse_color(default, variables) or Color(128, 128, 128)
        resolved[f"al-{name}"] = color.hex6
    return resolved, bad


def look_themes() -> list[Theme]:
    """agentlens's own themes, one for each look: its near-black, with its colours as the theme's,
    so the theme's colours (the default) are the look's."""
    return [
        Theme(name=key, primary=look.colors["claude"], secondary=look.colors["you"],
              accent=look.colors["background"], warning=look.colors["question"], error=look.colors["failed"],
              success=look.colors["working"], foreground=look.colors["selected"], background=look.background,
              surface=look.surface, panel=look.panel, dark=True)
        for key, look in config_mod.LOOKS.items()
    ]


BUSY = {WORKING, PERMISSION, QUESTION, APPROVAL}  # mid-turn: ending or detaching affects running work
UNDER_WAY = BUSY | {BACKGROUND}  # stopping a background session cuts off this, its subagents included
FLUSH_SECONDS = 0.15  # a streaming reply repaints at most ~7 times a second
STREAMING_PANES = 3  # with more replies streaming at once, the panes you're not on repaint less often
# Once the wall is filled in, history is read in the background, so the report screens open at once.
# None: only when one asks for it (tests).
PRELOAD_SECONDS: float | None = 2.0
# A report screen opened on history read longer ago than this shows it at once, and reads it again quietly.
HISTORY_FRESH = timedelta(minutes=1)
# The timed usage check doesn't ask while another machine's /usage is younger than this share of the time
# between checks: that one has asked for both, and each ask is a Claude Code session of yours.
FRESH_ELSEWHERE = 0.9
# How often the settings file is looked at for what you changed in it by hand: a few kilobytes read.
SETTINGS_CHECK_SECONDS = 2.0
SPACE_SAVE_SECONDS = 1.0  # after switching spaces, the one you're in is saved: going through several saves once
LINK_SECONDS = 5.0  # how long a session's tools wait for this agentlens to listen, as it opens
NOTICE_AFTER = 120.0  # after launch, once the wall has settled: whether it's time to look for suggestions
NOTICE_CHECK = 3600.0  # and then this often


# What a session hears when it moves while working: detached as agentlens quits, or brought back
# here, which stops its run there. Without it, it waits: "No response requested".
CARRY_ON = "Continue where you left off."


def background_ids(list_sessions: Callable[[], list[dict]]) -> set[str]:
    try:
        return {e["sessionId"] for e in list_sessions() if e.get("kind") == "background"}
    except (RuntimeError, OSError, ValueError):
        return set()


def background_resume(
    claude: str | None, session_id: str, cwd: str, mode: str, instruction: str, name: str = "",
    list_sessions: Callable[[], list[dict]] = open_sessions, wait_seconds: float = 8.0,
) -> tuple[bool, str]:
    """Hand a conversation to Claude Code's background service (`claude --resume <id> --bg`),
    under `name`, the one it has or its title. Without one, the service names it anew from the
    conversation ("resume plan review"), and other sessions can't find it by the name they know.

    Success is judged by a background session actually appearing, not by output wording:
    on a false "failed" the caller would reopen the session here and two clients would
    write to it."""
    if not claude:
        return False, NO_CLAUDE
    before = background_ids(list_sessions)
    cmd = [claude, "--resume", session_id, *named_after(name), "--bg", "--permission-mode", mode, "--", instruction]
    try:
        result = subprocess.run(cmd, cwd=cwd or None, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=120, stdin=subprocess.DEVNULL, env=terminal.claude_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    deadline = time.monotonic() + wait_seconds
    while True:
        now_ids = background_ids(list_sessions)
        if session_id in now_ids or now_ids - before:
            lines = [ln for ln in output.splitlines() if ln.strip() and not ln.startswith("  claude ")]
            return True, "\n".join(lines[:3]) or "backgrounded"
        if time.monotonic() > deadline:
            return False, output or f"claude exited with {result.returncode}"
        time.sleep(0.5)


def named_after(title: str) -> list[str]:
    """The flag that names a session where Claude Code resumes it. In a terminal, one with a name
    takes it back by itself, so there it's for one with none yet, from before agentlens named its
    sessions. The background service needs it for every one (see background_resume)."""
    return ["--name", title] if title and title != "(untitled)" else []


def stop_background(claude: str | None, session_id: str, name: str = "", job_id: str = "") -> tuple[bool, str]:
    if not claude:
        return False, NO_CLAUDE
    output = ""
    # `claude stop` matches the short job id; the full session id gets "No job matching".
    for ident in (job_id, session_id, name):
        if not ident:
            continue
        try:
            result = subprocess.run([claude, "stop", ident], capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60, stdin=subprocess.DEVNULL, env=terminal.claude_env())
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
        if result.returncode == 0:
            return True, output
    return False, output


def visible_events(events: list[Event], show_tools: bool) -> list[Event]:
    return events if show_tools else [e for e in events if e.kind != "tool"]


def file_link(href: str, cwd: str) -> tuple[Path, int | None] | None:
    """The file and line a link points at, like the ones Claude writes in VS Code:
    `src/app.py#L42`, `D:/work/app.py:42`. None for web addresses and other schemes."""
    # A scheme (mailto:, vscode://), unless all that follows is a line number (app.py:42).
    # One letter before the colon is a drive.
    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]+:(?!\d+(?::\d+)?$)", href):
        return None
    target = unquote(href)
    line = None
    if match := re.search(r"(?:#L(\d+)(?:C\d+)?(?:-L?\d+(?:C\d+)?)?|:(\d+)(?::\d+)?)$", target):
        line = int(match.group(1) or match.group(2))
        target = target[: match.start()]
    target = target.split("#", 1)[0]
    if re.match(r"/[a-zA-Z]:", target):  # /d:/work/app.py
        target = target[1:]
    if not target:
        return None
    path = Path(target)
    return (path if path.is_absolute() or not cwd else Path(cwd) / path), line


COPY_FAILED = ("This terminal doesn't let programs put text on the clipboard, and agentlens couldn't reach it "
               "itself. Installing wl-clipboard (on Wayland) or xclip (on X) lets it.")


def describe_copy(text: str) -> str:
    lines = text.count("\n") + 1
    if lines > 1:
        return f"{lines} lines"
    return f"“{text}”" if len(text) <= 60 else f"“{text[:59]}…”"


def continue_keys(provider: str = providers.CLAUDE) -> str:
    """How History continues a past session, with your keys: `o continues it here, c in Claude Code`."""
    return (f"{keys_mod.name('bring-here')} continues it here, {keys_mod.name('claude-code')} in "
            f"{providers.get(provider).name}")


# Widgets --------------------------------------------------------------------------------


class Feed(VerticalScroll, can_focus=False):
    """A scrolling feed that follows new content unless you've scrolled up. Its text can be
    selected and copied, and its links clicked."""

    _pending: RenderableType | None = None
    _room: Size | None = None  # the size it's being laid out at, until Textual has told it

    def _get_scrollable_region(self, region: Region) -> Region:
        self._room = region.size
        return super()._get_scrollable_region(region)

    def _size_updated(self, size: Size, virtual_size: Size, container_size: Size, layout: bool = True) -> bool:
        self._room = None
        return super()._size_updated(size, virtual_size, container_size, layout)

    @property
    def container_size(self) -> Size:
        """Textual keeps an anchored feed at its end by this, as it was before the layout under way. As you sent a
        message, the line above the box came and made the feed shorter, and your message was under its edge for a frame."""
        return self._room or super().container_size

    def to_end(self) -> None:
        """Back to the end, following it again, wherever you've scrolled."""
        self._anchor_released = False
        self.anchor()

    def compose(self) -> ComposeResult:
        yield Selectable(classes="feed-body")  # the anchor keeps it at the end, in the same frame

    def on_mount(self) -> None:
        # Textual keeps an anchored feed at the end as it grows, in the same frame, until you
        # scroll up; scrolling back down to the end anchors it again.
        self.anchor()
        if self._pending is not None:
            self.show(self._pending)

    def show(self, renderable: RenderableType) -> None:
        try:
            body = self.query_one(".feed-body", Selectable)
        except NoMatches:
            self._pending = renderable  # a pane painted as it's mounted; shown once composed
            return
        self._pending = None
        body.show(renderable)


# Parts of a pane that the rules for a fold, brief or open one are about, besides its feed and its box (the app's CSS).
OPEN_OR_FOLDED = frozenset({"headline", "composer-input", "composer-hint"})


class SessionPane(Vertical, can_focus=True):
    def __init__(self, session_id: str, prefix: str = "s-") -> None:
        super().__init__(id=prefix + session_id)
        self.session_id = session_id
        self.data: LiveSession | None = None
        self.now: datetime | None = None
        self.space = ""
        self._feed_key: tuple | None = None
        # What's on screen now. Updating a widget costs a repaint, and a layout of the whole
        # screen for most, so paint() only touches what changed.
        self._shown: dict[str, object] = {}
        self._told: Size | None = None  # the size Textual last told it
        self._line: tuple[tuple[Text, str, str, Text], str, str] | None = None  # quieter: its line, last said and detail

    def _changed(self, part: str, value: object) -> bool:
        if part in self._shown and self._shown[part] == value:
            return False
        self._shown[part] = value
        return True

    def compose(self) -> ComposeResult:
        yield Static(classes="headline")
        yield Feed()
        yield Static(classes="subagents")

    def on_mount(self) -> None:
        self.paint()

    def on_resize(self, event: events.Resize) -> None:
        self._told = event.size
        self.paint_line()  # cut to fit

    def catch_up(self) -> None:
        """Tell the pane and what's in it their size, if Textual didn't: when something scrolls just before a new
        layout, its compositor counts them as laid out already, and their text stays wrapped for the old width."""
        if self.display and self._told is not None and self.outer_size != self._told:
            for widget in self.walk_children(with_self=True):
                if isinstance(widget, Widget) and widget.is_on_screen:
                    widget.post_message(events.Resize(widget.outer_size, widget.virtual_size, widget.container_size))

    def has_draft(self) -> bool:
        """Whether you've begun a message here, so a quieter wall doesn't put it away."""
        return False

    def paint_line(self) -> None:
        """Quieter walls: the headline is what the session is doing, where nothing else says it. For one that has a
        line, or little more, it's all there is to see of it."""
        if self._line is None or not self.is_attached:
            return
        try:
            headline = self.query_one(".headline", Static)
        except NoMatches:
            return
        line, said, detail = self._line
        if self.has_class("fold"):
            text = wall_layout.one_line(*line, self.content_size.width or self.app.size.width)
        else:
            text = Text(said if self.has_class("brief") else detail, style="dim", no_wrap=True, overflow="ellipsis")
        if self._changed("line", text):
            headline.update(text, layout=False)  # one line, always
        headline.display = bool(text)

    def on_click(self, event) -> None:
        if getattr(event, "chain", 1) == 2:
            self.screen.clear_selection()  # a double click selects the feed too; zooming is what you meant
            self.app.action_zoom()
        else:
            self.app.enlarge(self.session_id)

    def watch_has_focus(self, _has_focus: bool) -> None:
        self.restyle()

    def lay_out_as(self, classes: dict[str, bool]) -> None:
        """Give the pane its classes on a quieter wall (wall_layout.arrange). When it only opens, folds or the like,
        just what the rules for that are about is styled: it's done twice on each arrow key, for some 30 parts each."""
        if all(self.has_class(name) == on for name, on in classes.items()):
            return
        if self.has_class("quiet") != classes["quiet"]:
            self.update_classes(classes)
            return
        self.update_classes(classes, update=False)
        self.restyle(part for part in self.walk_children(Widget)
                     if isinstance(part, (Feed, Composer)) or not OPEN_OR_FOLDED.isdisjoint(part.classes))

    def restyle(self, parts: Iterable[Widget] = ()) -> None:
        """Style the pane alone: no rule is about what's in it for the pane having the keys. Textual goes through
        the rules for everything in it, twice on each arrow key for the pane you leave and the one you go to.
        `parts`: what's in it that has rules about what has changed."""
        self.app.stylesheet.update_nodes([self, *parts], animate=True)
        for widget in self.walk_children():
            widget.notify_style_update()  # its text is drawn on the pane's background, which it remembers

    def on_focus(self, event) -> None:
        if self.has_focus or self.screen.focused is not self:
            # An arrow key came here, which did all there is to do at once (AgentlensApp._step_to). Textual would paint
            # the pane again, or take it for the one you're on when, with the key held down, you're further on.
            event.prevent_default()
        else:
            self.app.visited(self.session_id)  # type: ignore[attr-defined]

    def on_blur(self, event) -> None:
        if not self.has_focus or self.screen.focused is self:  # likewise: left by an arrow key, or come back to since
            event.prevent_default()

    def on_descendant_focus(self, event) -> None:
        self.app.visited(self.session_id)  # type: ignore[attr-defined]
        self.app.enlarge(self.session_id)  # type: ignore[attr-defined]  # you're in its box

    def show(self, data: LiveSession, now: datetime) -> None:
        self.data, self.now = data, now
        self.paint()

    def paint(self, force: bool = False) -> None:
        data, now = self.data, self.now
        if data is None or now is None:
            return
        try:
            headline = self.query_one(".headline", Static)
            subagents = self.query_one(".subagents", Static)
            feed = self.query_one(Feed)
        except NoMatches:
            return  # not composed yet; on_mount paints
        app: AgentlensApp = self.app  # type: ignore[assignment]
        state_class = STATE_CLASS[data.state if data.state not in NEEDS_YOU or app.needs_you(data) else OTHER]
        self.update_classes({cls: cls == state_class for cls in set(STATE_CLASS.values())})
        quiet = app.config.wall != config_mod.WALL_FULL  # what's as usual goes without saying
        # Another machine's: its name, and bg there. One its agentlens runs is no more "here" than its others.
        kinds = {"background": " · bg"} if data.machine else {"background": " · bg", "agentlens": "" if quiet else " · here"}
        suffix = (f" · {data.machine}" if data.machine else "") + (
            " · run by a program" if data.by_program else kinds.get(data.kind, ""))
        runs_in = app.provider_of(data.provider)
        if len(app.config.providers) > 1 or data.provider != providers.CLAUDE:  # else it goes without saying
            suffix += f" · {runs_in.name}{' · read only' if runs_in.read_only else ''}"
        if data.model and not (quiet and data.model == app.usual_model()):  # after here or bg, as the zoom names it
            suffix += f" · {model_name(data.model)}"
        driven = app.typeable(self.session_id)
        title: str | Text = pane_place(data, self.space) + suffix
        box_says = False  # what's above its box says what it's doing
        if quiet:
            title = Text.assemble((pane_title(data, self.space), "bold"), f" · {title}".rstrip(" ·"))
            box_says = driven is not None and driven.state in ACTIVE
        # A goal's lead and its sessions: double lines in the state's colour, the lead's in the coordinator's
        # own, and the goal's name first, in the coordinator's colour.
        role = app.goal_role(self.session_id) if driven is not None else None
        self.set_class(role is not None, "coordinated")
        self.set_class(role is not None and role[1] is None, "lead")
        if role is not None:
            title = Text.assemble((f"◆ {role[0].title or 'a goal'}", app.coordinator_color), " · ", title)
        if self._changed("title", title):
            self.border_title = title
        when = f" {ago(now - data.since)}" if data.since else ""
        if app.done(data):  # quiet alerts: marked until you've read it
            unread = app.unread(data)
            subtitle = Text(f"{'✓ ' if unread else ''}finished{when}",
                            style=Style(color=app.palette.claude, bold=True) if unread else "")
        elif quiet:
            word = wall_layout.state_word(data, box_says, app.unread(data))
            subtitle = Text(f"{word}{when}" if word else "")
        else:
            subtitle = Text(f"{data.state}{when}")
        if driven is not None and (part := app.goal_label(self.session_id)):
            subtitle.append(" · ")
            subtitle.append(part, style=app.coordinator_color)
        elif driven is not None and (pilot := pilot_label(driven)):
            subtitle.append(" · ")
            subtitle.append(pilot, style=app.palette.notice)
        fill = data.context_fill or 0.0
        if data.context_said and (not quiet or fill >= usage_mod.WARN_AT):  # in the border's colour until it's nearly full
            subtitle.append(" · ")
            subtitle.append(f"{data.context_said} context",
                            style=usage_mod.fill_color(fill, app.meter_colors) if fill >= usage_mod.WARN_AT else "")
        if quiet and subtitle.plain.startswith(" · "):  # its state is above its box
            subtitle = subtitle[3:]
        if self._changed("subtitle", subtitle):
            self.border_subtitle = subtitle
        if quiet:
            asks = driven is not None and driven.pending is not None
            self._line = (self._on_a_line(data, when, role), wall_layout.last_said(data),
                          wall_layout.detail(data, box_says or asks))
            self.paint_line()
            self._shown.pop("headline", None)
        elif self._line is not None:  # back to the full wall
            self._line = None
            self._shown.pop("line", None)
            headline.display = True
        shown_title = pane_title(data, self.space)  # depends on the space as well as the session
        if not quiet and self._changed("headline", (shown_title, data.detail)):
            head = Text(shown_title, style="bold", no_wrap=True, overflow="ellipsis")
            head.append(f"\n{data.detail}", style="italic dim")
            headline.update(head, layout=False)  # fixed height: no need to lay out the screen again

        cfg = app.config
        last = data.feed[-1].at if data.feed else None
        key = (len(data.feed), last, sum(1 for e in data.feed if e.tag), app.view_mode, cfg.show_tools,
               cfg.show_times, app.palette)
        if force or key != self._feed_key:
            self._feed_key = key
            events = visible_events(data.feed, cfg.show_tools)
            if app.view_mode == "activity":
                feed.show(activity_log(events, app.palette, show_times=cfg.show_times))
            else:
                feed.show(conversation(events, app.palette, show_times=cfg.show_times, speaker=runs_in.speaker))

        subagents.display = bool(data.subagents)
        rows = [(sub.description, f"last {sub.last_tool} " if sub.last_tool else "", ago(now - sub.last_active))
                for sub in data.subagents]
        previous = self._shown.get("subagents")
        if rows and self._changed("subagents", rows):
            lines = Text(no_wrap=True, overflow="ellipsis")
            for i, (description, last_tool, when) in enumerate(rows):
                lines.append(("\n" if i else "") + f"└ {description}  ", style="bold")
                lines.append(f"{last_tool}{when} ago", style="dim")
            # One line per subagent: only a different number of them changes the pane's layout.
            subagents.update(lines, layout=not isinstance(previous, list) or len(previous) != len(rows))

    def _on_a_line(self, data: LiveSession, when: str, role) -> tuple[Text, str, str, Text]:
        """What a line has room for: a goal's mark, the session's name, its project and its state. The rest shows once
        it's opened, but for a context window that's nearly full."""
        app: AgentlensApp = self.app  # type: ignore[assignment]
        mark, name, part = Text(), pane_title(data, self.space), ""
        if role is not None and (label := app.goal_label(self.session_id)):
            goal, task = role
            mark = Text("◆", style=app.coordinator_color)
            part = "coordinator" if task is None else "handed over" if label.startswith("handed over") else "task"
            if task is None:
                name = goal.title or name
        place = " · ".join(p for p in (self.space or data.project, data.machine) if p)
        unread, done = app.unread(data), app.done(data)
        said = wall_layout.line_state(data, unread, done, part, when.strip())
        state = Text(said, style=Style(color=app.palette.claude, bold=True) if done and unread else "")
        if part:
            state.stylize(app.coordinator_color, 0, len(part))
        fill = data.context_fill or 0.0
        if data.context_said and fill >= usage_mod.WARN_AT:
            state.append(f" · {data.context_said} context", style=usage_mod.fill_color(fill, app.meter_colors))
        return mark, name, place, state


class DrivenPane(SessionPane):
    """A pane for a session you can type into: the feed plus a box."""

    def compose(self) -> ComposeResult:
        yield Static(classes="headline")
        yield Feed()
        yield Static(classes="subagents")
        yield Static(classes="goal-tasks")  # a goal's lead's, with goals, not sessions on: a line for each task
        yield Composer(self.session_id)

    def has_draft(self) -> bool:
        driven = self.app.typeable(self.session_id)  # type: ignore[attr-defined]
        try:
            return bool(self.query_one(ComposerInput).value or (driven is not None and driven.images))
        except NoMatches:
            return False

    def on_mount(self) -> None:
        super().on_mount()
        # Again once its box is composed, for what it asks you and the line above it: another machine's session
        # that asked before its pane came is shown again only when something about it changes.
        self.call_after_refresh(self.paint)

    def paint(self, force: bool = False) -> None:
        super().paint(force)
        app: AgentlensApp = self.app  # type: ignore[assignment]
        driven = app.typeable(self.session_id)
        if driven is not None:
            try:
                self.query_one(Composer).show(driven, app.palette)
            except NoMatches:
                pass
        self.paint_tasks()

    def paint_tasks(self) -> None:
        """A goal's lead, with goals, not sessions on: its tasks, a line each, under its conversation. They lay
        themselves out for the pane's width as it's drawn (goal_wall.TaskLines), so a resize needs nothing here."""
        try:
            widget = self.query_one(".goal-tasks", Static)
        except NoMatches:
            return  # not composed yet; on_mount paints
        lines = self.app.goal_lines(self.session_id)  # type: ignore[attr-defined]
        if not self._changed("goal-tasks", lines):
            return
        if lines is not None:
            widget.update(lines)
        widget.display = lines is not None


class SpacesTree(Tree[str]):
    """The spaces list. Its cursor is always on the space you're in, so up and down switch
    space as you go (like [ and ]); enter or right goes back to the sessions."""

    BINDINGS = [
        Binding("up", "app.space(-1, False)", "Switch space", key_display="↑↓"),
        Binding("down", "app.space(1, False)", show=False),
        Binding("enter", "app.focus_sessions", "Sessions"),
        Binding("right,escape", "app.focus_sessions", show=False),
    ]

    def on_resize(self, event: events.Resize) -> None:
        self.app._update_sidebar()  # type: ignore[attr-defined]  # the names are cut to fit its width

    def label_width(self) -> int:
        """How wide a line can be without the list scrolling sideways: a column kept for the scrollbar
        it has when there are more spaces than lines. 0 until it's laid out."""
        return max(0, self.size.width - 1)


class KeyFooter(Footer):
    """The footer, rebuilt only when the keys it shows change.

    Textual's rebuilds all its key widgets whenever focus moves, even when the keys stay the
    same (moving between panes, usually). That was a third of the time an arrow key took."""

    def __init__(self) -> None:
        super().__init__(show_command_palette=True)
        self._shown_keys: tuple | None = None
        # Show the keys from the first compose; Textual's composes an empty footer first.
        ready = getattr(Footer, "_bindings_ready", None)  # internal to Textual: skip if it's gone
        if ready is not None:
            self.set_reactive(ready, True)

    def _keys(self) -> tuple:
        return tuple((binding.key, binding.action, binding.description, enabled, tooltip)
                     for _, binding, enabled, tooltip in self.screen.active_bindings.values() if binding.show)

    def bindings_changed(self, screen: Screen) -> None:
        if not self.is_attached or screen is not self.screen:
            return
        if screen is not self.app.screen:
            return  # covered by another screen, whose keys are the ones that apply; this catches up on return
        if self._keys() != self._shown_keys:
            super().bindings_changed(screen)

    def compose(self) -> ComposeResult:
        self._shown_keys = self._keys()
        yield from super().compose()


class UsageMeter(Static):
    """Your plan's session and weekly limits, top right of the wall and of a zoomed-in session: on the
    wall the provider's you picked, zoomed in the session's own. Click (or U) for details."""

    def on_mount(self) -> None:
        # A zoom's is new each time; until the first check answers, the last launch's reading. Once it's laid
        # out, its line has it painted again, as much of it as there's room for.
        self.paint()

    @property
    def provider(self) -> str:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        return self.screen.provider if isinstance(self.screen, ZoomScreen) else app.config.meter_provider()

    def _room(self) -> int | None:
        """The columns there are for it in its line, with some left for where you are; None before it's laid out."""
        line = self.parent.size.width if isinstance(self.parent, Widget) else 0
        if not line:
            return None
        beside = sum(widget.outer_size.width for widget in self.screen.query("#zoom-context") if widget.display)
        return max(0, line - beside - METER_LEAVES)

    def paint(self) -> None:
        if not self.is_attached:
            return  # its zoom closed first
        app: AgentlensApp = self.app  # type: ignore[assignment]
        provider, name = self.provider, app.usage_name(self.provider)
        if app.config.usage_minutes <= 0 and not app.usages[provider].windows:
            text = Text()  # the meter is off
        elif not app.config.shows(provider):  # one agentlens runs still, of a provider you've since turned off
            text = Text(f"{name} usage off", style="dim")
        elif providers.get(provider).missing(providers.USAGE) and not app.usages[provider].windows:
            text = Text(f"{name} usage unavailable", style="dim")
        else:
            text = usage_mod.meter(app.usages[provider], datetime.now(timezone.utc), app.meter_colors, name=name,
                                   fit=self._room())
        self.update(text)

    def on_click(self) -> None:
        self.app.action_usage(self.provider)  # type: ignore[attr-defined]


class MeterLine(Horizontal):
    """The line the usage meter is in. The meter goes by this line's width, so it's painted again when that has
    changed: a resize of the terminal comes before the new layout, and would find the old width."""

    def on_resize(self, event: events.Resize) -> None:
        for meter in self.query(UsageMeter):
            meter.paint()


class ZoomContext(Static):
    """A zoomed-in session's model and context window, left of the usage meter, which has the room this leaves."""

    def on_resize(self, event: events.Resize) -> None:
        self._make_room()

    def on_hide(self, event: events.Hide) -> None:
        self._make_room()

    def _make_room(self) -> None:
        if self.is_attached:
            for meter in self.screen.query(UsageMeter):
                meter.paint()


class Activity(Static):
    """What agentlens is doing in the background, left of the usage meter: shown while a job
    runs, once it has for a moment (see agentlens.activity)."""

    def on_mount(self) -> None:
        self._width = 0
        self._timer = self.set_interval(SPIN_SECONDS, self.paint, pause=True)
        self.wake()

    def wake(self) -> None:
        """A job started: paint while there are any."""
        self._timer.resume()
        self.paint()

    def paint(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        now = time.monotonic()
        if not app.jobs.running:
            self._timer.pause()
        jobs = app.jobs.shown(now)
        if self.display != bool(jobs):
            self.display = bool(jobs)
        if jobs:
            text = activity_mod.line(jobs, SPINNER[int(now / SPIN_SECONDS) % len(SPINNER)], now, app.palette.claude)
            # Twice a second or more: lay out the bar again only when the line's length changes.
            self.update(text, layout=text.cell_len != self._width)
            self._width = text.cell_len


class Sidebar(Vertical):
    def compose(self) -> ComposeResult:
        yield Label("SPACES", classes="sidebar-title")
        tree = SpacesTree("spaces", id="spaces")
        tree.show_root = False
        tree.guide_depth = 2
        yield tree


# Screens --------------------------------------------------------------------------------


class QuietFocusScreen(PacedScreen):
    """A screen that doesn't repaint all of itself whenever focus moves.

    Textual repaints the whole screen on every focus change, although the widgets whose
    look depends on focus restyle themselves anyway. On a big terminal that full repaint
    was most of the time an arrow key took on the wall."""

    focused: Reactive[Widget | None] = Reactive(None, repaint=False)


class WallScreen(QuietFocusScreen):
    """The wall of sessions: the app's first screen."""

    _measuring = False  # laying out to know the widths, with nothing to paint yet

    def _forward_event(self, event: events.Event) -> None:
        # Before the click moves focus: panes that moved between a double click's two would have it zoom another.
        if isinstance(event, (events.MouseDown, events.MouseUp)):
            self.app.hold_wall(isinstance(event, events.MouseDown))  # type: ignore[attr-defined]
        super()._forward_event(event)

    def _update_focus_styles(self, focused: Widget | None = None, blurred: Widget | None = None) -> None:
        # From pane to pane, only the panes themselves: see SessionPane.watch_has_focus.
        panes = [widget for widget in (focused, blurred) if isinstance(widget, SessionPane)]
        super()._update_focus_styles(None if focused in panes else focused, None if blurred in panes else blurred)
        for pane in panes:
            pane.restyle()

    def hold_frames(self) -> None:
        """Paint nothing until paint_now."""
        self._update_timer.hold()

    def paint_now(self, grid: Grid, panes: Iterable[SessionPane]) -> None:
        """Lay out and paint the wall, with all that has changed in these panes, before anything else is done. Left to
        Textual, each widget tells the screen once it's idle, and a frame came when only some had."""
        inside = [widget for pane in panes for widget in pane.walk_children(Widget, with_self=True)]
        inside += [widget.vertical_scrollbar for widget in inside if isinstance(widget, Feed)]
        self._take_changes([grid, *inside])
        self._dirty_widgets.update(panes)
        # A conversation that hasn't been at this width yet is laid out for it first, or it would show as it was; that
        # can give it a scrollbar, which takes a column of it. One that has been is right the first time.
        feeds = [widget for widget in inside if isinstance(widget, Feed)]
        for _ in range(LAYOUTS):
            if not self._layout_required or not self.is_current:
                break
            bars = [feed.show_vertical_scrollbar for feed in feeds]
            self._measuring = True
            try:
                self._refresh_layout()
            finally:
                self._measuring = False
            self._layout_required = False
            fitted = [widget.fit() for widget in inside if isinstance(widget, Selectable) and widget.is_on_screen]
            if not any(fitted) and bars == [feed.show_vertical_scrollbar for feed in feeds]:
                for widget in inside:
                    widget._layout_required = False  # asked for by the size this layout gave it
            self._take_changes(inside)
        self._update_timer.now()

    def _take_changes(self, widgets: Iterable[Widget]) -> None:
        """What Widget._check_refresh has each widget tell the screen, as Textual 8.2 has it, told at once."""
        for widget in widgets:
            if widget._layout_required:
                widget._layout_required = False
                for ancestor in widget.ancestors:
                    if not isinstance(ancestor, Widget):
                        break
                    ancestor._clear_arrangement_cache()
                    ancestor._layout_updates += 1
                    if not ancestor.styles.auto_dimensions:
                        break
                self._layout_required = True
            if widget._repaint_required:
                widget._repaint_required = False
                if widget.display:
                    self._dirty_widgets.add(widget)

    def _compositor_refresh(self) -> None:
        # Textual also calls it past the pacer: what it would have painted is in the frame that's held back.
        if not self._measuring and not self._update_timer.held:
            super()._compositor_refresh()


class ZoomFeed(Feed, can_focus=True):
    """The zoomed conversation: focusable, so arrow keys and PgUp/PgDn scroll it. → moves over
    to the column beside it: the files the session changed, then its subagents."""

    BINDINGS = [Binding("right", "screen.focus_side", "Files, subagents", key_display="→")]


class SubagentScroll(VerticalScroll, can_focus=True):
    """The subagent map, under the changed files. ↑ ↓ scroll it, and ↑ from its top goes back
    up to the files."""

    BINDINGS = [Binding("left", "screen.focus_conversation", "Conversation", key_display="←")]

    def action_scroll_up(self) -> None:
        files = self.screen.query_one("#zoom-files", ChangedFiles)
        if self.scroll_y <= 0 and files.display:
            files.focus()
            files.action_last()  # coming up from below: the file just above
        else:
            super().action_scroll_up()


class ChangedFiles(OptionList):
    """The files a session changed, newest first; Enter opens one in your editor at the change.
    ↓ past the last one goes on down to the subagent map."""

    BINDINGS = [
        Binding("enter", "select", "Open in editor"),
        Binding("left", "screen.focus_conversation", "Conversation", key_display="←"),
    ]

    def __init__(self, **kwargs) -> None:
        super().__init__(compact=True, **kwargs)
        self.cwd = ""
        self.changes: dict[str, FileChange] = {}

    def on_focus(self) -> None:
        if self.highlighted is None:
            self.action_first()  # so Enter opens one straight away
        self.screen.show_files_head()  # type: ignore[attr-defined]

    def on_blur(self) -> None:
        self.screen.show_files_head()  # type: ignore[attr-defined]

    def _enabled(self) -> list[int]:
        return [i for i, option in enumerate(self.options) if not option.disabled]

    def action_cursor_down(self) -> None:
        enabled = self._enabled()
        if enabled and self.highlighted == enabled[-1]:
            self.screen.action_focus_map()  # type: ignore[attr-defined]
        else:
            super().action_cursor_down()

    def action_cursor_up(self) -> None:
        enabled = self._enabled()
        if not enabled or self.highlighted != enabled[0]:
            super().action_cursor_up()
        else:
            self.scroll_home(animate=False)  # the top stays put, showing its label: the column doesn't wrap

    def show(self, changes: list[FileChange], cwd: str, since: datetime | None, show_times: bool) -> None:
        """`since` is your last message: what changed after it is listed first, under its own label."""
        current = self.highlighted_option.id if self.highlighted_option else None
        self.cwd = cwd
        self.changes = {c.path: c for c in changes}
        recent = [c for c in changes if since is not None and c.at >= since]
        earlier = changes[len(recent):]
        options: list[Option] = []
        if since is not None and recent:
            options.append(Option(Text("Since your last message", style="italic"), disabled=True))
        options += [self._option(c, show_times) for c in recent]
        if since is not None and earlier:
            options.append(Option(Text("Earlier", style="italic"), disabled=True))
        options += [self._option(c, show_times) for c in earlier]
        self.set_options(options)
        if current in self.changes:
            self.highlighted = self.get_option_index(current)

    def _option(self, change: FileChange, show_times: bool) -> Option:
        label = Text(short_path(change.path, self.cwd))
        if change.line:
            label.append(f":{change.line}", style="dim")
        extra = [f"×{change.edits}"] if change.edits > 1 else []
        if show_times:
            extra.append(f"{change.at.astimezone():%H:%M}")
        if extra:
            label.append("  " + " · ".join(extra), style="dim")
        if not Path(editor_mod.absolute(change.path, self.cwd)).exists():
            label.append("  not on disk", style="dim italic")  # deleted or moved since
        return Option(label, id=change.path)


def context_meter(data: LiveSession, colors: tuple[str, str, str], width: int = 8) -> Text:
    """How full a session's context window is: `Context ███▍░░░░ 42% 420K of 1M`, or `Context 420K` where its program
    doesn't say how many it holds."""
    fill = data.context_fill
    if fill is None:
        return Text.assemble(("Context ", "dim"), (data.context_said, "bold"))
    color = usage_mod.fill_color(fill, colors)
    filled, empty = usage_mod.bar(fill, width)
    return Text.assemble(("Context ", "dim"), (filled, color), (empty, "dim"),
                         (f" {fill:.0%}", f"bold {color}" if fill >= usage_mod.WARN_AT else "bold"),
                         (f" {token_count(data.context_tokens or 0)} of {token_count(data.context_window)}", "dim"))


def model_and_context(data: LiveSession, colors: tuple[str, str, str]) -> Text:
    """What a zoomed-in session says top right, as far as it's known: the model it runs on, its thinking effort,
    and how full its context window is. `Model Opus 5.5 · xhigh   Context ███▍░░░░ 42% 420K of 1M`."""
    parts = []
    if data.model:
        effort = f" · {data.effort}" if data.effort else ""
        parts.append(Text.assemble(("Model ", "dim"), (model_name(data.model), "bold"), effort))
    if data.context_said:
        parts.append(context_meter(data, colors))
    return Text("   ").join(parts)


class ZoomScreen(QuietFocusScreen):
    """One session at full size: the whole conversation in a readable column, and beside it
    the files it changed and a map of its subagents."""

    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        bind("toggle-view", "app.toggle_view", "Conversation/activity"),
        bind("toggle-tools", "app.toggle_tools", "Tool calls"),
        bind("copy-reply", "app.copy_reply", "Copy reply"),
        bind("attach", "app.attach", "Attach (bg)"),
    ]

    def __init__(self, session_id: str) -> None:
        super().__init__()
        self.session_id = session_id
        self._key: tuple | None = None
        self._changes_key: tuple | None = None
        self._head_text: tuple[Text, Text] | None = None
        self._context_text: Text | None = None
        self._subs_key: tuple | None = None
        self._runs_in = ""  # the session's provider, kept for once it's off the wall
        self._filled = False  # the first layout is done, with the conversation in it
        self._filling = False  # it's being done: nothing to paint yet
        self._whole = False  # all of the conversation is laid out, not only its end

    def _on_screen_resume(self, event: events.ScreenResume) -> None:
        if not self._filled:
            event.refresh_styles = False  # everything on it was styled just now, as it was put there

    def _refresh_layout(self, size: Size | None = None, scroll: bool = False) -> None:
        """The first time, the conversation is laid out at the width it gets, and the box has the keys, before
        anything is painted. Otherwise each came a layout and a frame later: you saw it empty first, and what you
        typed right away missed the box."""
        if not self._filled and self.query("#zoom-main .feed-body"):
            self._filled = self._filling = True
            try:
                super()._refresh_layout(size, scroll)
                for text in self.query(Selectable):
                    text.fit()
                main = self.query_one("#zoom-main", ZoomFeed)
                if len(main.query_one(".feed-body", Selectable).text.splitlines()) < main.size.height:
                    self._show_whole()  # its end doesn't fill the screen
                else:
                    self.call_after_refresh(self._show_whole)
                for composer in self.query("#zoom-composer .composer-input"):
                    self._show_box()
                    if not composer.disabled:
                        self.set_focus(composer, scroll_visible=False)
                for widget in self.walk_children(Widget):
                    widget._check_refresh()  # Textual does this when it's next idle: the sizes kept until now go
            finally:
                self._filling = False
        super()._refresh_layout(size, scroll)

    def _show_whole(self) -> None:
        """All of the conversation, above the end of it that showed first."""
        session = self.app.sessions.get(self.session_id)  # type: ignore[attr-defined]
        self._whole = True
        if session is not None and self.is_attached:
            self.show(session, datetime.now(timezone.utc))
            self.query_one("#zoom-main .feed-body", Selectable).fit()

    def _compositor_refresh(self) -> None:
        if self._filled and not self._filling:  # before that, its parts are still being put there
            super()._compositor_refresh()

    @property
    def provider(self) -> str:
        """The program the session runs in, whose plan's usage shows here."""
        app: AgentlensApp = self.app  # type: ignore[assignment]
        if (session := app.sessions.get(self.session_id)) is not None:
            self._runs_in = session.provider
        return self._runs_in or app.config.meter_provider()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Vertical(id="zoom-head"):
            with MeterLine(id="zoom-head-top"):
                yield Static(id="zoom-where")
                yield ZoomContext(id="zoom-context")
                yield UsageMeter(id="zoom-usage")
            yield Static(id="zoom-title")
        with Horizontal(id="zoom-row"):
            yield ZoomFeed(id="zoom-main")
            with Vertical(id="zoom-subs"):
                yield Static(id="zoom-files-head")
                yield ChangedFiles(id="zoom-files")
                with SubagentScroll(id="zoom-map"):
                    yield Selectable(id="zoom-subs-body")
        if self.app.typeable(self.session_id) is not None:  # type: ignore[attr-defined]
            yield Composer(self.session_id, id="zoom-composer")
        else:
            session = self.app.sessions.get(self.session_id)  # type: ignore[attr-defined]
            if session is not None and (why := self.app.provider_of(session.provider).missing(  # type: ignore[attr-defined]
                    providers.MESSAGE)):
                yield Static(Text(f"Read only. {why}"), id="zoom-read-only")
        yield KeyFooter()

    def on_mount(self) -> None:
        # Fill in the conversation before the first frame rather than after it: one layout, no blank flash.
        session = self.app.sessions.get(self.session_id)  # type: ignore[attr-defined]
        if session is not None:
            self.show(session, datetime.now(timezone.utc))
            self.app.mark_read(session)  # type: ignore[attr-defined]
        composers = list(self.query(Composer))
        if composers:
            self.call_after_refresh(composers[0].focus_input)
            self.call_after_refresh(self._show_box)
        else:
            self.query_one("#zoom-main", ZoomFeed).focus()

    def _show_box(self) -> None:
        """What the session asks you, in the box's card, once the box is composed."""
        app: AgentlensApp = self.app  # type: ignore[assignment]
        driven = app.typeable(self.session_id)
        if driven is not None:
            for composer in self.query(Composer):
                composer.show(driven, app.palette)

    def show(self, data: LiveSession, now: datetime) -> None:
        try:
            where_widget = self.query_one("#zoom-where", Static)
            title_widget = self.query_one("#zoom-title", Static)
            main = self.query_one("#zoom-main", ZoomFeed)
            subs = self.query_one("#zoom-subs-body", Selectable)
        except NoMatches:
            return
        app: AgentlensApp = self.app  # type: ignore[assignment]
        driven = app.typeable(self.session_id)
        for composer in self.query(Composer):
            if driven is not None:
                composer.show(driven, app.palette)
        if data.machine:  # its id there, not this wall's key for it
            shown_id = (driven.session_id if driven is not None else "") or remote_mod.host_key(data.session_id)
        else:
            shown_id = ((driven.session_id or "starting") if driven else
                        providers.native_id(data.provider, data.session_id))
        runs_in = providers.get(data.provider)
        named = runs_in.name if len(app.config.providers) > 1 or data.provider != providers.CLAUDE else ""
        since = f" for {ago(now - data.since)}" if data.since else ""
        where = Text.assemble((" · ".join(dict.fromkeys(
            p for p in (data.project, data.worktree, data.machine, named, shown_id) if p)), "dim"))
        if app.front and app.in_front(self.session_id):  # first: a narrow window cuts the line's end
            where = Text.assemble(("in front", "bold"), app.front_note(keys_mod.show(keys_mod.IN_FRONT_TYPING)),
                                  ("  ·  ", "dim"), where)
        title = Text(data.title or "(untitled)", style="bold")
        title.append(f"   {data.state}{since}: {data.detail}", style="italic")
        if (where, title) != self._head_text:  # this runs on every streamed word
            self._head_text = (where, title)
            where_widget.update(where, layout=False)  # fixed size, beside the usage meter
            title_widget.update(title, layout=False)
        context = model_and_context(data, app.meter_colors)
        if context != self._context_text:
            # Its width changes only with the token counts' digits; then the line is laid out again.
            relayout = self._context_text is None or context.cell_len != self._context_text.cell_len
            self._context_text = context
            meter = self.query_one("#zoom-context", Static)
            meter.display = bool(context)
            meter.update(context, layout=relayout)
        last = data.feed[-1].at if data.feed else None
        key = (len(data.feed), last, sum(1 for e in data.feed if e.tag), app.view_mode, app.config.show_tools,
               app.config.show_times, app.palette, self._whole)
        if key != self._key:
            self._key = key
            events = visible_events(data.feed, app.config.show_tools)
            if app.view_mode == "activity":
                main.show(activity_log(events, app.palette, show_times=app.config.show_times, limit=300))
            else:
                main.show(conversation(events, app.palette, full=True, show_times=app.config.show_times,
                                       max_blocks=ZOOM_BLOCKS if self._whole else ZOOM_FIRST, speaker=runs_in.speaker))
        self._show_changes(data, app.config.show_times)
        agents = [*data.subagents, *data.past_subagents]
        running = any(a.running for a in agents)  # only then does the map move with the clock
        subs_key = (app.palette, now.replace(microsecond=0) if running else now.date(), tuple(data.main_spans),
                    tuple((a.id, a.description, a.agent_type, a.parent, a.started, a.last_active, a.running,
                           a.finished, len(a.spans)) for a in agents))
        if subs_key != self._subs_key:  # this runs on every streamed word
            self._subs_key = subs_key
            unread = runs_in.missing(providers.SUBAGENTS)  # not "none": it isn't known
            subs.show(Text(unread, style="dim") if unread and not agents else
                      SubagentMap(agents, data.main_spans, now, app.palette))

    def _show_changes(self, data: LiveSession, show_times: bool) -> None:
        files = self.query_one("#zoom-files", ChangedFiles)
        last_prompt = next((e.at for e in reversed(data.feed) if e.kind == "you"), None)
        key = (tuple((c.path, c.at, c.line, c.edits) for c in data.changes), last_prompt, data.cwd, show_times)
        if key == self._changes_key:
            return  # rebuilding the list on every refresh would lose your place in it
        self._changes_key = key
        files.display = bool(data.changes)
        if data.changes:
            files.show(data.changes, data.cwd, last_prompt, show_times)
        self.show_files_head()

    def show_files_head(self) -> None:
        """The list's heading, with the key that applies: → to get to it, then Enter to open one."""
        try:
            head = self.query_one("#zoom-files-head", Static)
            files = self.query_one("#zoom-files", ChangedFiles)
        except NoMatches:
            return  # the screen is closing
        if not files.display:
            head.update(Text("No file edits seen yet.", style="dim"))
            return
        # The screen's focus, not has_focus: Textual sets that after the list's own on_focus has run.
        hint = "Enter opens it in your editor" if self.focused is files else "→ to choose one"
        head.update(Text.assemble(("Changed files", "bold"), (f"   {hint}", "dim")))

    def action_focus_conversation(self) -> None:
        self.query_one("#zoom-main", ZoomFeed).focus()

    def action_focus_side(self) -> None:
        """The column beside the conversation: the files it changed, or its subagents if none."""
        files = self.query_one("#zoom-files", ChangedFiles)
        if files.display:
            files.focus()
        else:
            self.action_focus_map()

    def action_focus_map(self) -> None:
        self.query_one("#zoom-map", SubagentScroll).focus()

    @on(OptionList.OptionSelected, "#zoom-files")
    def _open_change(self, event: OptionList.OptionSelected) -> None:
        files = self.query_one("#zoom-files", ChangedFiles)
        change = files.changes.get(event.option.id or "")
        if change is not None:
            app: AgentlensApp = self.app  # type: ignore[assignment]
            session = app.sessions.get(self.session_id)
            if session is not None and app.elsewhere(session, "the file is there, not on this machine."):
                return
            app.open_in_code_editor(editor_mod.absolute(change.path, files.cwd), change.line)


class AnalysisScreen(QuietFocusScreen):
    """Base for screens built from full history: shows a loading state until it's ready."""

    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), bind("refresh", "reload", "Re-read history")]
    LOADING_TEXT = "Reading your session history…"
    SUB_TITLE = ""  # each names itself, without the version: see AgentlensApp._show_version

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with VerticalScroll(classes="reading"):
            yield Static(self.LOADING_TEXT, id="loading-text")
            yield LoadingIndicator()
            yield from self.compose_body()
        yield KeyFooter()

    def compose_body(self) -> Iterable:
        yield Static(id="body", classes="reading-body")

    def on_mount(self) -> None:
        self._progress = self.set_interval(SPIN_SECONDS, self._paint_progress)  # until it's ready
        self.app.request_analysis(self._ready)  # type: ignore[attr-defined]

    def action_reload(self) -> None:
        self._loading(True)
        self.app.request_analysis(self._ready, force=True)  # type: ignore[attr-defined]

    def _loading(self, on: bool) -> None:
        for widget in self.query("#loading-text, LoadingIndicator"):
            widget.display = on
        if on:
            self._progress.resume()
        else:
            self._progress.pause()

    def _paint_progress(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        job = app.jobs.get("history")
        if job is None:
            return
        text = Text(self.LOADING_TEXT)
        if job.total:
            fraction = job.fraction(time.monotonic()) or 0.0
            text.append(f"\n{activity_mod.bar(fraction, 30)} {job.done} of {job.total} transcripts", style="dim")
        if job.note:
            text.append(f"\n{job.note}", style="dim")
        self.query_one("#loading-text", Static).update(text)

    def _ready(self, data: Analysis) -> None:
        if not self.is_attached:  # closed while history was still loading
            return
        self._loading(False)
        self.populate(data)

    def populate(self, data: Analysis) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


class ReportScreen(AnalysisScreen):
    TITLE = "Report"

    def populate(self, data: Analysis) -> None:
        body = self.query_one("#body", Static)
        if not data.sessions or data.profile is None:
            body.update("No sessions in your history yet.")
            return
        footer = (f"Why each rule matters: Rules ({keys_mod.name('rules')}). "
                  f"What to do about these: Advice ({keys_mod.name('advise')}).") if data.findings else ""
        body.update(Group(*report_parts(data.sessions, data.profile, data.findings, data.muted, data.stale,
                                        data.prefs.goals, hints=False, broken=data.broken, trend=data.trend,
                                        footer=footer)))


class ProfileScreen(AnalysisScreen):
    TITLE = "Your profile"
    BINDINGS = [bind("profile-edit", "edit", "Edit preferences")]

    def populate(self, data: Analysis) -> None:
        prefs = data.prefs
        stated = Text("\nWhat you told agentlens", style="bold")
        stated.append(f"   {prefs.path}\n", style="dim")
        if prefs.path and prefs.path.exists():
            stated.append(f"  goals: {', '.join(prefs.goals) or '-'}\n  style: {prefs.style or '-'}\n"
                          f"  muted: {', '.join(prefs.mute) or '-'}\n")
            for value in prefs.ignored:
                stated.append(f"  ignoring {value}\n", style="yellow")
        else:
            stated.append(f"  Nothing yet. Press {keys_mod.name('profile-edit')} to create your preferences file.\n")
        stated.append(
            "\nGoals rank findings (speed, cost, quality, focus, learning). A deliberate style "
            "(steering: close, for example) mutes rules that would nag you about it. Both change what "
            "agentlens tells you, not how Claude works.", style="dim")
        parts: list[RenderableType] = [style_panel(data.profile)] if data.profile else []
        self.query_one("#body", Static).update(Group(*parts, stated))

    def action_edit(self) -> None:
        self.app.edit_file(preferences.ensure_file())  # type: ignore[attr-defined]
        self.app.reevaluate_analysis(self._ready)  # type: ignore[attr-defined]


ADVICE_STEPS = 8  # of what Claude did, the latest, while it writes advice


class AdviseScreen(AnalysisScreen):
    TITLE = "Advice"
    BINDINGS = [bind("advice-new", "generate", "Get fresh advice")]
    LOADING_TEXT = "Preparing…"

    def compose_body(self) -> Iterable:
        yield Static(id="advice-meta", classes="reading-body")
        yield Markdown(id="advice", classes="reading-body")

    def populate(self, data: Analysis) -> None:
        self.data = data
        saved = advise.latest()
        meta = self.query_one("#advice-meta", Static)
        key = keys_mod.name("advice-new")
        if saved:
            meta.update(Text(f"Last advice, from {saved.at:%Y-%m-%d %H:%M}. Press {key} for fresh advice, which "
                             "follows up on this one (Claude searches the web for current practice first).", style="dim"))
            self.query_one("#advice", Markdown).update(saved.text)
        else:
            meta.update(Text(f"No advice yet. Press {key}: Claude reads your profile and findings, checks the "
                             "current Claude Code docs, and writes recommendations.", style="dim"))

    def action_generate(self) -> None:
        if not hasattr(self, "data") or self.data.profile is None:
            return
        app: AgentlensApp = self.app  # type: ignore[assignment]
        if app.jobs.get("advice") is not None:
            return  # Claude is on it already
        app.start_job("advice", "getting advice")
        self._loading(True)
        self._run_advice(self.data)

    def _ready(self, data: Analysis) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        if app.jobs.get("advice") is not None:  # history read again while Claude writes: keep its steps showing
            self.data = data
            return
        super()._ready(data)

    def _paint_progress(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        job = app.jobs.get("advice")
        if job is None:
            super()._paint_progress()
            return
        text = Text("Asking Claude for advice. It checks the current Claude Code docs first.")
        spinner = SPINNER[int(time.monotonic() / SPIN_SECONDS) % len(SPINNER)]
        shown = job.steps[-ADVICE_STEPS:]
        for i, step in enumerate(shown):
            last = i == len(shown) - 1  # what it's on now; the ones before, dimmed
            text.append(f"\n  {spinner if last else '·'} ", style=f"bold {app.palette.claude}" if last else "dim")
            text.append(step, style="" if last else "dim")
        self.query_one("#loading-text", Static).update(text)

    @work(thread=True, exclusive=True)
    def _run_advice(self, data: Analysis) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        prompt = advise.build_prompt(data.profile, data.prefs, data.findings, data.rules, data.sessions,
                                     previous=advise.latest(), context=data.context)
        try:
            text = advise.run(prompt, on_step=lambda step: app.call_from_thread(app.job_step, "advice", step),
                              on_rate_limit=lambda windows: app.call_from_thread(app._rate_limit_seen, windows))
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            app.call_from_thread(app.finish_job, "advice")
            app.call_from_thread(app.notify, str(e), title="Advice failed", severity="error")
            app.call_from_thread(self._loading, False)
            return
        advise.save(text)
        app.call_from_thread(app.finish_job, "advice")
        app.call_from_thread(self._ready, data)


class RulesScreen(AnalysisScreen):
    TITLE = "Rules"
    BINDINGS = [bind("rules-mute", "toggle_mute", "Mute/unmute")]

    def compose_body(self) -> Iterable:
        yield DataTable(id="rules", cursor_type="row", zebra_stripes=True)
        yield Static(id="rule-detail", classes="reading-body")

    def populate(self, data: Analysis) -> None:
        self.data = data
        table = self.query_one("#rules", DataTable)
        if not table.columns:
            table.add_columns("rule", "applies to", "pack", "reviewed", "status", "findings")
        table.clear()
        stale = {r.id: age for r, age in data.stale}
        broken = {r.id for r, _ in data.broken}
        counts: dict[str, int] = {}
        for f in data.findings:
            counts[f.rule.id] = counts.get(f.rule.id, 0) + 1
        for rule in data.rules:
            status = []
            if rule.id in data.prefs.mute:
                status.append("muted")
            if rule.id in stale:
                status.append("possibly outdated")
            if rule.id in broken:
                status.append("unknown metric, never fires")
            table.add_row(rule.id, rule.applies_to, rule.pack, str(rule.reviewed), ", ".join(status) or "active",
                          str(counts.get(rule.id, "")), key=rule.id)
        table.focus()
        self._detail(data.rules[0].id if data.rules else None)

    @on(DataTable.RowHighlighted)
    def _highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._detail(event.row_key.value if event.row_key else None)

    def _detail(self, rule_id: str | None) -> None:
        rule = next((r for r in getattr(self, "data", None).rules if r.id == rule_id), None) if rule_id else None
        if rule is None:
            return
        text = Text(f"\n{rule.title}\n", style="bold")
        text.append(f"{rule.advice}\n", style="italic")
        text.append(f"source: {rule.source}  ·  reviewed {rule.reviewed}  ·  goals: {', '.join(rule.goals) or '-'}",
                    style="dim")
        missing = next((metrics for r, metrics in self.data.broken if r.id == rule.id), None)
        if missing:
            text.append(f"\nNever fires: no {rule.applies_to} metric called {', '.join(missing)}", style="red")
        self.query_one("#rule-detail", Static).update(text)

    def action_toggle_mute(self) -> None:
        table = self.query_one("#rules", DataTable)
        if table.row_count == 0:
            return
        rule_id = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        if rule_id in self.data.prefs.mute:
            preferences.remove_mute(rule_id)
        else:
            preferences.add_mute(rule_id)
        self.app.reevaluate_analysis(self._ready)  # type: ignore[attr-defined]


class HistoryScreen(QuietFocusScreen):
    """Past sessions, the latest started first. Reading every transcript whole took long, so only
    the sessions active in the window picked in the settings are read, and each shows as soon as
    it has been; m reaches further back. What's been read stays read until it changes."""

    TITLE = "History"
    SUB_TITLE = ""
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("enter", "open", "Details"),
        bind("bring-here", "continue_here", "Continue here"),
        bind("claude-code", "continue_in_claude", "Open in Claude Code"),
        bind("history-older", "older", "Older sessions"),
        bind("refresh", "reload", "Re-read history"),
    ]
    COLUMNS = [("started", "started"), ("project", "project"), ("title", "title"), ("length", "length"),
               ("working", "working"), ("waiting on you", "waiting"), ("prompts", "prompts"),
               ("subagents", "subagents")]

    def __init__(self) -> None:
        super().__init__()
        self.days = 7  # how far back it reads: the setting's, until m reaches further
        self.sessions: dict[str, Session] = {}
        self.rows: list[dict] = []
        self._analysis: Analysis | None = None
        self._reading = 0  # which read is under way, so one that was replaced can't add its rows
        self.deleted: set[str] = set()  # sessions Claude Code has deleted, that agentlens kept

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with VerticalScroll(classes="reading"):
            yield Static(id="history-status")
            yield TextInput(placeholder="Filter by title or project…", id="history-filter")
            yield DataTable(id="history", cursor_type="row", zebra_stripes=True)
        yield KeyFooter()

    def on_mount(self) -> None:
        table = self.query_one("#history", DataTable)
        for label, key in self.COLUMNS:
            table.add_column(label, key=key)
        table.focus()
        self.days = self.app.config.history_days  # type: ignore[attr-defined]
        self._read_window()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return bool(self.days) if action == "older" else True  # nothing older than all of it

    def action_older(self) -> None:
        self.days = min((d for d in config_mod.HISTORY_WINDOWS if d == 0 or d > self.days),
                        key=lambda d: d or float("inf"))
        self.refresh_bindings()
        self._read_window()

    def action_reload(self) -> None:
        self._read_window()  # what changed since; the rest comes from what was read

    def _window(self) -> str:
        if not self.days:
            return "all your history"
        return "the " + config_mod.HISTORY_WINDOWS.get(self.days, f"Past {self.days} days").lower()

    def _read_window(self) -> None:
        self._reading += 1
        self.sessions, self.rows, self._analysis, self.deleted = {}, [], None, set()
        self.query_one("#history", DataTable).clear()
        self.query_one("#history-status", Static).update(f"Reading the sessions active in {self._window()}…")
        since = datetime.now(timezone.utc) - timedelta(days=self.days) if self.days else None
        self._read(self.app, self._reading, since)

    @work(thread=True, exclusive=True, group="history")
    def _read(self, app: AgentlensApp, reading: int, since: datetime | None) -> None:
        claude = app.config.shows(providers.CLAUDE)
        # The latest written first: most likely what you want.
        paths = recent_transcripts(app.root, since) if claude else []
        worker = get_current_worker()
        batch: list[Session] = []
        posted = float("-inf")  # the first at once
        for done, path in enumerate(paths, 1):
            if worker.is_cancelled:
                return
            session = app.session_cache.get(path)
            if session is not None and (since is None or session.end >= since):
                batch.append(session)
            if time.perf_counter() - posted > 0.1:  # a few times a second
                app.call_from_thread(self._add, reading, batch, f"{done} of {len(paths)}")
                batch, posted = [], time.perf_counter()
        for provider in app.config.others():
            app.call_from_thread(self._add, reading, batch, f"and {providers.get(provider).name}'s")
            batch = app.saved_history(provider, since)
            if worker.is_cancelled:
                return
        # Then the ones only agentlens has now: Claude Code has deleted their transcripts.
        app.call_from_thread(self._add, reading, batch, None,
                             app.session_cache.gone(app.root, since) if claude else [])

    def _add(self, reading: int, sessions: list[Session], progress: str | None,
             deleted: list[Session] | None = None) -> None:
        """Rows for sessions just read, and how far it got, or None once it's done."""
        if reading != self._reading or not self.is_attached:
            return  # a read that was replaced, or History was closed
        table = self.query_one("#history", DataTable)
        needle = self.query_one("#history-filter", Input).value.lower()
        self.deleted.update(s.id for s in deleted or [])
        for session in [*sessions, *(deleted or [])]:
            if session.id in self.sessions:
                continue  # a copy of a transcript already listed
            row = session_metrics(session)
            self.sessions[session.id] = session
            self.rows.append(row)
            if self._matches(row, needle):
                self._add_row(table, row, self._note(session.id))
        if sessions or deleted:
            self._analysis = None  # findings in the details come from the sessions read by then
            self._sort(table)
        status = self.query_one("#history-status", Static)
        if progress is not None:
            status.update(f"Reading the sessions active in {self._window()}… {progress}")
        elif self.days:
            status.update(f"{counted(len(self.rows), 'session')} active in {self._window()}. "
                          f"{keys_mod.name('history-older')} shows older ones; how far back History goes is in the "
                          f"settings ({keys_mod.name('settings')}).")
        else:
            status.update(f"{counted(len(self.rows), 'session')} in all your history.")

    @staticmethod
    def _matches(row: dict, needle: str) -> bool:
        return not needle or needle in row["title"].lower() or needle in row["project"].lower()

    def _note(self, session_id: str) -> str:
        """What its title is followed by: which program has it, if not Claude Code, or that it's gone there."""
        if session_id in self.deleted:
            return "deleted by Claude Code"
        provider = self.sessions[session_id].provider
        return "" if provider == providers.CLAUDE else providers.get(provider).name

    @staticmethod
    def _add_row(table: DataTable, row: dict, note: str = "") -> None:
        title = Text.assemble(row["title"], (f" · {note}", "dim") if note else "")
        table.add_row(f"{row['start'].astimezone():%Y-%m-%d %H:%M}", row["project"], title,
                      fmt_min(row["wall_min"]), fmt_min(row["active_min"]), fmt_min(row["waiting_on_you_min"]),
                      str(row["human_prompts"]), str(row["subagents"] or ""), key=row["id"])

    def _sort(self, table: DataTable) -> None:
        """The latest started first. Rows come in as they're read; the one you're on stays yours."""
        key = self._cursor_key() if table.cursor_row > 0 else None
        table.sort("started", reverse=True)
        table.move_cursor(row=table.get_row_index(key) if key is not None else 0, animate=False)

    @on(Input.Changed, "#history-filter")
    def _filter(self, event: Input.Changed) -> None:
        table = self.query_one("#history", DataTable)
        table.clear()
        needle = event.value.lower()
        for row in self.rows:
            if self._matches(row, needle):
                self._add_row(table, row, self._note(row["id"]))
        self._sort(table)

    def _cursor_key(self) -> str | None:
        table = self.query_one("#history", DataTable)
        if not table.row_count:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    def _selected_session(self, capability: str = providers.START) -> Session | None:
        """The session you're on, if it can be continued (`capability`: here, or in its own program in this
        terminal): Claude Code can't resume one it deleted."""
        key = self._cursor_key()
        if key in self.deleted:
            self.notify("Claude Code has deleted this session's transcript (by default it does 30 days after a "
                        "session was last active), so it can't continue it. agentlens kept what it found in it, "
                        "under Details.", title="Can't continue it")
            return None
        session = self.sessions.get(key) if key is not None else None
        if session is not None and (why := self.app.provider_of(session.provider).missing(  # type: ignore[attr-defined]
                capability)):
            self.notify(why, title="Can't continue it here")
            return None
        return session

    def _details(self, key: str) -> None:
        session = self.sessions.get(key)
        if session is not None and session.provider != providers.CLAUDE:
            # On its own: what's found in sessions, and what they're compared with, is about Claude Code's.
            self.app.push_screen(SessionDetailScreen(key, analysis_mod.from_sessions([session])))
            return
        if self._analysis is None:
            self._analysis = analysis_mod.from_sessions(
                [s for s in self.sessions.values() if s.provider == providers.CLAUDE])
        self.app.push_screen(SessionDetailScreen(key, self._analysis))

    def action_continue_here(self) -> None:
        session = self._selected_session()
        if session is not None:
            self.app.pop_screen()
            self.app.open_driven(session.cwd, resume=session.id, title=session.title,  # type: ignore[attr-defined]
                                 provider=session.provider)

    def action_continue_in_claude(self) -> None:
        session = self._selected_session(providers.TERMINAL)
        if session is not None:
            unnamed = "" if session.name else session.title
            self.app.handoff(session.id, session.cwd, unnamed, session.provider)  # type: ignore[attr-defined]

    @on(DataTable.RowSelected, "#history")
    def _selected(self, event: DataTable.RowSelected) -> None:
        self._details(event.row_key.value)

    def action_open(self) -> None:
        key = self._cursor_key()
        if key is not None:
            self._details(key)


class SessionDetailScreen(QuietFocusScreen):
    BINDINGS = [Binding("escape", "app.pop_screen", "Back")]

    def __init__(self, session_id: str, data: Analysis) -> None:
        super().__init__()
        self.session_id, self.data = session_id, data

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with VerticalScroll(classes="reading"):
            yield Static(id="body", classes="reading-body")
        yield KeyFooter()

    def on_mount(self) -> None:
        session = self.data.session(self.session_id)
        if session is None:
            return
        rows = {r["id"]: r for r in self.data.entities["subagent"] if r["session_id"] == session.id}
        findings = self.data.findings_for(session.id) if session.provider == providers.CLAUDE else []
        self.query_one("#body", Static).update(Group(*session_parts(session, rows, findings)))


class AutopilotScreen(PacedScreen):
    """What autopilot answered for you, in every session, newest first: what Claude asked, and what
    it said. Enter opens that session. The turns it left you are only counted: their replies say it.
    With learning on (agentlens.learned), marking one wrong asks for a line on what made it yours,
    in the box below the list, which autopilot learns a rule from; L lists its rules."""

    TITLE = "Autopilot"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "back", "Back"), bind("mark", "mark_wrong", "Mark wrong"),
                bind("autopilot-rules", "rules", "Its rules")]

    def __init__(self) -> None:
        super().__init__()
        self.marking: autopilot_mod.Entry | None = None  # the answer the box below marks wrong

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="pilot-head")
        yield OptionList(id="pilot-answers")
        yield TextInput(id="pilot-why")
        yield KeyFooter()

    def on_mount(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        self.seen = app.pilot_seen  # new: since you last looked, though you're looking now
        self.shown: list[autopilot_mod.Entry] = []
        events = attention_mod.load()
        self.wrong = attention_mod.marks(events, attention_mod.WRONG)  # what you marked wrong (x)
        self.why = learned_mod.why_marked(events)  # and the line you gave with it
        self.query_one("#pilot-why").display = False
        app.saw_autopilot()
        self.paint()
        self.query_one("#pilot-answers", OptionList).focus()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("mark_wrong", "rules"):  # in the box, the keys type
            return self.marking is None
        return True

    def paint(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        palette, today = app.palette, datetime.now(timezone.utc).astimezone().date()
        todays = [e for e in app.pilot_log if e.at.astimezone().date() == today]
        answered = sum(1 for e in todays if e.said)
        self.shown = [e for e in reversed(app.pilot_log) if e.said]
        head = Text()
        head.append("What autopilot answered for you\n", style="bold")
        head.append(f"Today it answered {answered} and left {len(todays) - answered} for you. ")
        if self.shown:
            head.append(f"Enter opens the session; {keys_mod.name('mark')} marks the answer you're on wrong, or not.",
                        style="dim")
            if app.config.autopilot_learns:
                head.append(f" With a line on what made it yours, autopilot learns a rule from it, which only "
                            f"ever leaves you more: {keys_mod.name('autopilot-rules')} lists them.", style="dim")
        else:
            head.append(f"\nNothing yet. Once it answers a turn in a session it's on for "
                        f"({keys_mod.name('autopilot')}, or the settings), what Claude asked and what it said "
                        "show here.", style="dim")
        self.query_one("#pilot-head", Static).update(head)
        answers = self.query_one("#pilot-answers", OptionList)
        was = answers.highlighted
        answers.clear_options()
        rows: list[Option | None] = []
        for i, e in enumerate(self.shown):
            rows += [None] if rows else []  # a line between them
            rows.append(Option(self._answer(e, palette, today), id=str(i)))
        answers.add_options(rows)
        answers.display = bool(self.shown)
        if self.shown:  # so Enter has one to open: the newest, or where you were
            answers.highlighted = min(was or 0, len(self.shown) - 1)

    def _answer(self, e: autopilot_mod.Entry, palette: Palette, today) -> Text:
        local = e.at.astimezone()
        new = self.seen is None or e.at > self.seen
        text = Text()
        text.append("● " if new else "  ", style=palette.notice)
        text.append(f"{local:%H:%M}" if local.date() == today else f"{local:%b %d %H:%M}", style="dim")
        text.append(f"  {e.title or '(untitled)'}", style="bold")
        if e.where:
            text.append(f"  {e.where}", style="dim")
        text.append(f"\n    {e.asked or 'Claude stopped there'}\n")
        text.append(f"    → {e.said}", style=palette.you)
        ref = attention_mod.pilot_ref(e.session_id, e.at)
        if self.wrong.get(ref):
            text.append("\n    ✗ you marked this wrong", style=palette.error)
            if self.why.get(ref):
                text.append(f": {self.why[ref]}", style=palette.error)
        return text

    def action_mark_wrong(self) -> None:
        """Mark the answer you're on wrong, for the measures (M), or take that back. With learning on, the box
        below asks first for a line on what made it yours."""
        option = self.query_one("#pilot-answers", OptionList).highlighted_option
        if option is None or not self.shown:
            return
        e = self.shown[int(option.id or 0)]
        ref = attention_mod.pilot_ref(e.session_id, e.at)
        if not self.wrong.get(ref) and self.app.config.autopilot_learns:  # type: ignore[attr-defined]
            self.marking = e
            box = self.query_one("#pilot-why", TextInput)
            box.placeholder = ("What made this one yours? Like: it changed what's stored, or it was a big change I "
                               "hadn't seen. Enter marks it wrong, with or without a line; Esc doesn't")
            box.value = ""
            box.display = True
            box.focus()
            self.refresh_bindings()
            return
        self._mark(e, not self.wrong.get(ref))

    def _mark(self, e: autopilot_mod.Entry, wrong: bool, why: str = "") -> None:
        ref = attention_mod.pilot_ref(e.session_id, e.at)
        if not wrong and self.why.get(ref):
            self.notify(f"The rule autopilot learned from it stays: {keys_mod.name('autopilot-rules')} lists them, "
                        "to change or delete it.", title="Mark taken back", timeout=6)
        self.wrong[ref], self.why[ref] = wrong, why if wrong else ""
        attention_mod.mark(ref, attention_mod.WRONG, wrong, answered=e.at, why=why)
        self.paint()

    @on(Input.Submitted, "#pilot-why")
    def _marked(self, event: Input.Submitted) -> None:
        e, why = self.marking, " ".join(event.value.split())
        if e is None:
            return
        self._close_box()
        self._mark(e, True, why)
        if why:
            self.app.learn_from(e, why)  # type: ignore[attr-defined]

    def _close_box(self) -> None:
        self.marking = None
        self.query_one("#pilot-why", TextInput).display = False
        self.query_one("#pilot-answers", OptionList).focus()
        self.refresh_bindings()

    def action_back(self) -> None:
        if self.marking is not None:
            self._close_box()
        else:
            self.app.pop_screen()

    def action_rules(self) -> None:
        self.app.push_screen(LearnedScreen())

    @on(OptionList.OptionSelected, "#pilot-answers")
    def _open(self, event: OptionList.OptionSelected) -> None:
        self.app.open_pilot_entry(self.shown[int(event.option.id or 0)])  # type: ignore[attr-defined]


BATCH_LINES = 3  # the sessions a batch's toast names, oldest first; the rest it counts


def waits_how(s: LiveSession) -> str:
    """How a session waits on you, after its name in an alert."""
    return {QUESTION: "has a question", APPROVAL: "has a plan to approve"}.get(s.state, "is waiting on you")


def shortened(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


ASKED_CHARS = 240


def first_asked(driven: DrivenSession) -> str:
    """What you asked a session first, as a card says what it's working on when its writer didn't: a slash command
    isn't that."""
    said = next((e.detail or e.text for e in driven.events
                 if e.kind == "you" and not (e.detail or e.text).lstrip().startswith("/")), "")
    return shortened(" ".join(said.split()), ASKED_CHARS)


# Who wrote a card, after the session's name on it: nothing for Claude's own, which the session wrote.
CARD_BY = {decisions_mod.AUTOPILOT: "card by autopilot", decisions_mod.COORDINATOR: "the coordinator asks"}


CARD_INDENT = 2  # a card's parts, under its first line
OPTION_LABEL_WIDTH = 28  # an option's name wraps past this, so what it leads to keeps its room


def _card_fields(rows: list[tuple[str, RenderableType]], width: int, palette: Palette) -> RenderableType:
    """A card's parts as a label and its text, a row each: the text wraps under itself, never back under the label."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column(width=width, no_wrap=True)
    grid.add_column(ratio=1)
    for label, value in rows:
        grid.add_row(Text(label, style="dim" if label != "Urgent" else f"bold {palette.error}"), value)
    return Padding(grid, (0, 0, 0, CARD_INDENT))


def card_text(card: decisions_mod.Card, place: str, palette: Palette, today) -> RenderableType:
    """A card as the decisions screen lists it, laid out to answer at a glance: first which session it's from, where
    and since when, and what that session is working on; then what happened, the question, the options and what each
    leads to, the recommendation, and whether it can be undone. Each part wraps under its own start."""
    local = card.at.astimezone() if card.at else None
    who = Text()
    who.append(decisions_mod.KINDS.get(card.kind, card.kind.capitalize()), style=f"bold {palette.you}")
    who.append("  ")
    who.append(card.title or "(untitled)", style="bold")
    if place:
        who.append(f"  {place}", style="dim")
    when = Text(style="dim")
    if card.by in CARD_BY:
        when.append(f"{CARD_BY[card.by]}  ")
    if local is not None:
        when.append(f"{local:%H:%M}" if local.date() == today else f"{local:%b %d %H:%M}")
    head = Table.grid(expand=True, padding=(0, 2))
    head.add_column(ratio=1)
    head.add_column(justify="right", no_wrap=True)
    head.add_row(who, when)

    above: list[tuple[str, RenderableType]] = []
    if card.urgent:
        above.append(("Urgent", Text(card.urgent_why or "waiting on it holds up other work", style=palette.error)))
    if card.goal:
        above.append(("Working on", Text(card.goal)))
    elif card.asked:
        above.append(("You asked", Text(card.asked)))
    if card.happened:
        above.append(("What happened", Text(card.happened)))
    lists: list[tuple[str, RenderableType]] = []
    for label, items in card.sections:  # a goal's summary: its lists, an item a line
        listed = Table.grid(padding=(0, 1))
        listed.add_column(no_wrap=True, style="dim")
        listed.add_column(ratio=1)
        for item in items:
            listed.add_row("-", item)
        lists.append((label, listed))
    below = [(label, Text(value)) for label, value in (("Recommended", card.why), ("Can be undone", card.undo))
             if value]
    width = max((len(label) for label, _ in above + lists + below), default=0)

    # Three groups, a blank line apart: the session and what led here; the decision and its options; the advice.
    parts: list[RenderableType] = [head]
    if above:
        parts += [_card_fields(above, width, palette), Text()]
    parts.append(Padding(Text(card.question, style="bold"), (0, 0, 0, CARD_INDENT)))  # a summary keeps its lines
    if lists:
        parts += [_card_fields(lists, width, palette), *([Text()] if card.options else [])]
    if card.options:
        options = Table.grid(padding=(0, 2))
        options.add_column(no_wrap=True, style=f"bold {palette.you}")
        options.add_column(max_width=OPTION_LABEL_WIDTH)
        options.add_column(ratio=1)
        for n, option in enumerate(card.options, start=1):
            name = Text(option.label, style="bold")
            if n == card.recommended:
                name.append("\nrecommended", style=f"not bold {palette.notice}")
            options.add_row(str(n), name, option.leads_to)
        parts.append(Padding(options, (0, 0, 0, CARD_INDENT)))
    if below:
        parts += [Text(), _card_fields(below, width, palette)]
    return Group(*parts)


def cards_counted(cards: list[decisions_mod.Card]) -> str:
    """How many cards of each kind, in the words the line at the top of the wall counts them in."""
    ended = sum(1 for card in cards if card.kind == goal_wall_mod.KIND)
    decide = len(cards) - ended
    parts = [f"{decide} to decide"] if decide else []
    parts += [f"{counted(ended, 'goal')} done"] if ended else []
    return ", ".join(parts)


class DecisionsScreen(PacedScreen):
    """What your sessions wait on you to decide, as cards, oldest first. A number picks that option on the
    card you're on and sends it to its session as your answer; i types an answer of your own; Enter opens
    the session. A card leaves the list once it's answered, here or anywhere, or its session moves on."""

    TITLE = "Decisions"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "back", "Back"), keys_mod.binding("decision-type", "type_answer", "Your answer"),
                *[Binding(str(n), f"pick({n})", show=False) for n in range(1, 10)]]

    def __init__(self) -> None:
        super().__init__()
        self.shown: list[decisions_mod.Card] = []
        self.answering: decisions_mod.Card | None = None  # the card the box below the list answers

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="decisions-head")
        yield OptionList(id="decisions-list")
        yield TextInput(id="decisions-answer")
        yield KeyFooter()

    def on_mount(self) -> None:
        self.query_one("#decisions-answer").display = False
        self.paint()
        self.query_one("#decisions-list", OptionList).focus()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("pick", "type_answer"):  # in the box, a number or the key types
            return self.answering is None and bool(self.shown)
        return True

    def _on(self) -> int | None:
        """Where the card you're on is in the list."""
        listing = self.query_one("#decisions-list", OptionList)
        if listing.highlighted is None or not self.shown:
            return None
        return int(listing.get_option_at_index(listing.highlighted).id or 0)

    def current(self) -> decisions_mod.Card | None:
        """The card you're on."""
        at = self._on()
        return None if at is None else self.shown[at]

    def paint(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        was, at = self.current(), self._on() or 0
        listing = self.query_one("#decisions-list", OptionList)
        self.shown = app.open_cards()
        today = datetime.now(timezone.utc).astimezone().date()
        head = Text()
        head.append("What your sessions wait on you to decide", style="bold")
        if batched := app.batch_line():
            head.append(f"  ·  {batched}", style=app.palette.notice)
        head.append("\n")
        if self.shown:
            head.append(f"{cards_counted(self.shown)}, oldest first. ")
            head.append(f"A number picks that option on the card you're on and sends it as your answer, "
                        f"{keys_mod.name('decision-type')} types your own, Enter opens the session.", style="dim")
        else:
            shows = []
            if app.config.decision_cards:
                shows.append("When a session agentlens runs asks you something, or waits on a plan or a permission, "
                             "it shows here as a card, to answer without opening it.")
            if app.goal_mode():
                shows.append("A goal's lead asks you here, and its summary shows here once the goal is done.")
            if app.handoffs is not None:
                shows.append("A task another program handed over shows here when it needs you: it can't start, it asks "
                             "something, or its result is in, to accept.")
            head.append(" ".join(["Nothing to decide right now.", *shows]), style="dim")
        self.query_one("#decisions-head", Static).update(head)
        listing.clear_options()
        rows: list[Option | None] = []
        for i, card in enumerate(self.shown):
            rows += [None] if rows else []  # a line between them
            rows.append(Option(card_text(card, app.card_place(card.key), app.palette, today), id=str(i)))
        listing.add_options(rows)
        listing.display = bool(self.shown)
        if self.shown:  # where you were: the card you were on, else the one in its place
            ids = [c.id for c in self.shown]
            keep = ids.index(was.id) if was is not None and was.id in ids else min(at, len(self.shown) - 1)
            listing.highlighted = listing.get_option_index(str(keep))
        if self.answering is not None and self.answering.id not in {c.id for c in self.shown}:
            self._close_box()  # answered elsewhere, or its session moved on
        self.refresh_bindings()

    def action_pick(self, number: int) -> None:
        card = self.current()
        if card is None:
            return
        if not 1 <= number <= len(card.options):
            self.notify(f"This card has {counted(len(card.options), 'option')}: "
                        f"{keys_mod.name('decision-type')} types an answer." if card.options else
                        f"It has no options to pick: {keys_mod.name('decision-type')} types your answer.", timeout=4)
            return
        self.app.answer_card(card, number=number)  # type: ignore[attr-defined]

    def action_type_answer(self) -> None:
        card = self.current()
        if card is None:
            return
        self.answering = card
        box = self.query_one("#decisions-answer", TextInput)
        box.placeholder = f"Your answer to {card.title or 'this session'}: Enter sends it, Esc doesn't"
        box.value = ""
        box.display = True
        box.focus()
        self.refresh_bindings()

    @on(Input.Submitted, "#decisions-answer")
    def _typed(self, event: Input.Submitted) -> None:
        card, text = self.answering, event.value.strip()
        if card is None or not text:
            return
        self._close_box()
        self.app.answer_card(card, text=text)  # type: ignore[attr-defined]

    def _close_box(self) -> None:
        self.answering = None
        box = self.query_one("#decisions-answer", TextInput)
        box.display = False
        self.query_one("#decisions-list", OptionList).focus()
        self.refresh_bindings()

    def action_back(self) -> None:
        if self.answering is not None:
            self._close_box()
        else:
            self.app.pop_screen()

    @on(OptionList.OptionSelected, "#decisions-list")
    def _open(self, event: OptionList.OptionSelected) -> None:
        self.app.action_open_session(self.shown[int(event.option.id or 0)].key)  # type: ignore[attr-defined]


def journey_parts(works: list[journey_mod.Work], palette: Palette, today: date) -> list[RenderableType]:
    """A session's journey, the newest work first. In each: its full picture, then the how as it is now, the notes and
    the discussions in the order they came, and the hows it had before."""
    parts: list[RenderableType] = []
    for work in works:
        hows = work.of(journey_mod.HOW)
        shown = [*([("Full picture", work.picture)] if work.picture else []),
                 *([("The how", hows[-1])] if hows else []),
                 *[(journey_mod.NAMES[e.kind], e) for e in work.entries
                   if e.kind in (journey_mod.NOTE, journey_mod.DISCUSSION, journey_mod.LEFT)],
                 *[("An earlier how", how) for how in reversed(hows[:-1])]]
        if parts:
            parts += [Text(), Rule(style="dim"), Text()]
        parts.append(Text(work.title or "(untitled)", style=f"bold {palette.claude}"))
        if work.picture is None and work.changes:
            parts.append(Text("Not finished: its full picture comes at the end.", style="dim"))
        for label, entry in shown:
            head = Text(label, style=f"bold {palette.you}")
            if entry.title and entry.title != work.title:
                head.append(f"  {entry.title}", style="bold")
            if entry.at is not None:
                local = entry.at.astimezone()
                head.append(f"  {local:%H:%M}" if local.date() == today else f"  {local:%b %d %H:%M}", style="dim")
            body = re.sub(r"(?<=\S)[ \t]*$", "  ", entry.body, flags=re.M)  # its lines as written: a label has its own
            parts += [Text(), head, Text(), Padding(markdown(body, palette.code_theme), (0, 0, 0, CARD_INDENT))]
    return parts


class JourneyScreen(QuietFocusScreen):
    """How a session's work changed the project, gathered from its replies (agentlens.journey): the full picture, the
    how, the notes along the way and what its discussions came to. It's read as the screen opens, and
    again as the session goes on."""

    TITLE = "Journey"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"),
                keys_mod.binding("journey-sum-up", "sum_up", "Where did we leave off?")]
    EVERY = 2.0  # seconds between looks at whether the session has said more
    SENT_WITHIN = 5.0  # seconds a message may take to show the session as working, on another machine too

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.works: list[journey_mod.Work] | None = None  # None: not read yet
        self._read_at: tuple | None = None
        self._asked: float | None = None  # when you asked where you left off, while it answers

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action == "sum_up":  # only a session you can type to here
            return self.app.typeable(self.key) is not None  # type: ignore[attr-defined]
        return True

    def action_sum_up(self) -> None:
        if self._asked is None and self.app.ask_journey_summary(self.key):  # type: ignore[attr-defined]
            self._asked = time.monotonic()
            self.paint()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="journey-head")
        with VerticalScroll(classes="reading", id="journey-scroll"):
            yield Selectable(id="journey-body", classes="reading-body")
        yield KeyFooter()

    def on_mount(self) -> None:
        self.query_one("#journey-scroll").focus()
        self.paint()
        self.look()
        self.set_interval(self.EVERY, self.look)

    def look(self) -> None:
        """Read it again if the session has said something since."""
        app: AgentlensApp = self.app  # type: ignore[assignment]
        if self._asked is not None and time.monotonic() - self._asked > self.SENT_WITHIN:
            driven = app.typeable(self.key)
            if driven is None or driven.state != WORKING:  # answered, or stopped before it did
                self._asked = None
                self.paint()
        session = app.sessions.get(self.key)
        if session is None:
            return  # closed: what was read stays
        feed = list(session.feed)
        at = (app.transcript_id(session), len(feed), feed[-1].at if feed else None)
        if at != self._read_at:
            self._read_at = at
            self._read(app, at[0], feed)

    @work(thread=True, exclusive=True, group="journey")
    def _read(self, app: AgentlensApp, session_id: str, feed: list[Event]) -> None:
        found = (journey_mod.read(journey_mod.transcript(app.root, session_id), feed)
                 if (provider := providers.of(session_id)) == providers.CLAUDE
                 else journey_mod.read(None, feed, app.replies_of(provider, session_id)))
        if not get_current_worker().is_cancelled:
            app.call_from_thread(self.show, found)

    def show(self, works: list[journey_mod.Work]) -> None:
        if self.is_mounted and works != self.works:
            self.works = works
            self.paint()

    def paint(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        session = app.sessions.get(self.key)
        head = Text((session.label if session else "") or "(untitled)", style="bold")
        head.append("\n")
        if self._asked is not None:
            head.append("Asked where you left off. It shows here once the session has answered.", style="dim")
        elif self.works is None:
            head.append("Reading its conversation…", style="dim")
        elif self.works:
            head.append("How its work changed the project, the newest first.",
                        style="dim")
        else:
            head.append("Nothing yet. A session agentlens runs gives the full picture here once it has done work "
                        "that changes the code's parts. "
                        f"{keys_mod.name('journey-sum-up')} asks it where you left off and what you've discussed.",
                        style="dim")
        self.query_one("#journey-head", Static).update(head)
        today = datetime.now(timezone.utc).astimezone().date()
        self.query_one("#journey-body", Selectable).show(Group(*journey_parts(self.works or [], app.palette, today)))


class UsageScreen(PacedScreen):
    """One provider's plan limits as meters, and for Claude Code what it says is using them (its /usage)."""

    TITLE = "Usage"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), bind("refresh", "check", "Check now")]

    def __init__(self, provider: str = providers.CLAUDE) -> None:
        super().__init__()
        self.provider = provider  # the one whose meter you came from, for as long as it's open

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with VerticalScroll(classes="reading"):
            yield Static(id="body", classes="reading-body")
        yield KeyFooter()

    def on_mount(self) -> None:
        self.paint()
        app: AgentlensApp = self.app  # type: ignore[assignment]
        usage = app.usages[self.provider]
        if (usage.checked is None or usage.last_run
                or datetime.now(timezone.utc) - usage.checked > timedelta(minutes=1)):
            app.refresh_usage(self.provider)

    def action_check(self) -> None:
        self.app.refresh_usage(self.provider)  # type: ignore[attr-defined]
        self.paint()

    def paint(self) -> None:
        app: AgentlensApp = self.app  # type: ignore[assignment]
        usage, now = app.usages[self.provider], datetime.now(timezone.utc)
        program, claude = providers.get(self.provider).name, self.provider == providers.CLAUDE
        checking = self.provider in app.usage_asking
        text = Text()
        text.append("Plan usage" + (f" · {name}" if (name := app.usage_name(self.provider)) else "") + "\n",
                    style="bold")
        if checking:
            text.append(f"Asking {program}…\n", style="italic dim")
        windows = usage.ordered()
        width = max((len(w.title) for w in windows), default=0) + 2
        for w in windows:
            color = usage_mod.level_color(w, app.meter_colors)
            filled, empty = usage_mod.bar(w.used, 40)
            text.append(f"\n{w.title.ljust(width)}", style="bold")
            text.append(filled, style=color)
            text.append(empty, style="dim")
            text.append(f"  {'limit reached' if w.status == 'rejected' else f'{w.used:.0%} used'}",
                        style=f"bold {color}")
            if w.detail:
                text.append(f"  {w.detail}", style="dim")
            when = usage_mod.resets_text(w, now)
            if w.expired(now):
                text.append("  has reset since this was read", style="dim")
            elif when:
                text.append(f"  resets {when}", style="dim")
        if not windows and not checking:
            text.append("\nNo plan limits to show." if usage.checked else "\nNot checked yet.", style="dim")
        if usage.error:
            text.append(f"\n\nCouldn't ask {program}: {usage.error}", style=app.palette.error)
        if usage.notes:
            text.append("\n\n")
            for line in usage.notes:
                heading = line.strip().endswith("?") or line.startswith("Last ")
                text.append(line + "\n", style="bold" if heading else "")
        self._spending(text, app)
        if app.machines:
            text.append("\n\nYour other machines\n", style="bold")
            for machine in app.machines.values():
                text.append(f"\n{machine.name.ljust(width)}", style="bold")
                text.append(*self._machine_line(machine, now))
        on = f" on {app.usage_from}" if app.usage_from and claude else ""
        checked = f"Checked {usage.checked.astimezone():%H:%M}{on}. " if usage.checked else ""
        if usage.checked and usage.last_run:
            checked = f"These are from when agentlens last ran ({usage.checked.astimezone():%b %d, %H:%M}). "
        others = (" Your other machines' checks come here too, and while one of them has checked lately, this one "
                  "doesn't ask" if app.machines else
                  " Your other computers and claude.ai show up once it asks again")
        every = (f"agentlens asks again every {app.config.usage_minutes:g} min while Claude Code is at work on "
                 "this PC (usage_minutes in the settings file; 0 turns the meter off), since each ask counts as a "
                 f"Claude Code session of yours.{others}"
                 if app.usage_on() else "The meter is off (usage_minutes: 0 in the settings file)"
                 if app.config.usage_minutes <= 0 else "The meter is off: it's Claude Code's, whose sessions you "
                 "don't have on the wall")
        if claude:
            text.append(f"\n{checked}From your own Claude Code's /usage: no model call, nothing from your sessions "
                        f"is sent. {every}. Sessions agentlens runs update the session meter as they work. "
                        f"{keys_mod.name('refresh')} checks now.", style="dim")
        else:
            text.append(f"\n\n{checked}{self._about_other(app, program)}", style="dim")
        if app.handoffs is not None:
            self._tasks(text, app.handoffs)
        try:
            self.query_one("#body", Static).update(text)
        except NoMatches:
            pass

    def _spending(self, text: Text, app: AgentlensApp) -> None:
        """What each program's sessions on this PC are of the budget, where there's more than one or one isn't counted."""
        spend, shown = app.spending(), app.config.providers
        if spend is None or shown == [providers.CLAUDE]:
            return
        found, cant = spend
        text.append("\n\nThe budget, this month on this PC\n", style="bold")
        width = max(len(providers.get(p).name) for p in shown) + 2
        for provider in shown:
            text.append(f"\n{providers.get(provider).name.ljust(width)}", style="bold")
            if provider in found:
                text.append(f"${found[provider]:,.2f}")
            elif provider in cant:
                text.append(f"not counted: {cant[provider]}", style="dim")
        text.append("\n\nAn estimate: what its replies used, at list prices for its models. Your plan may well cost you "
                    "something else.", style="dim")

    def _about_other(self, app: AgentlensApp, program: str) -> str:
        """Where a provider's reading besides Claude Code's comes from, and when it's asked again."""
        if why := providers.get(self.provider).missing(providers.USAGE):
            return why
        if not app.config.shows(self.provider):
            return f"{program}'s sessions aren't picked in the settings, so agentlens doesn't ask it."
        every = (f"agentlens asks again every {app.config.usage_minutes:g} min" if app.usage_on(self.provider)
                 else "The meter is off (usage_minutes: 0 in the settings file)")
        return (f"From your own {program}, which asks for your plan's limits with its own sign-in: no model call, "
                f"nothing from your sessions is sent, and tokens aren't counted into it. {every}. Its sessions that "
                f"agentlens runs update it as they work. {keys_mod.name('refresh')} checks now.")

    def _tasks(self, text: Text, record: handoffs_mod.Handoffs) -> None:
        """What the tasks handed over used, the newest first, as their programs reported it: apart from your plan's
        usage above, and never a share of it."""
        listed = sorted(record.listed(), key=lambda h: h.changed or h.submitted, reverse=True)[:TASKS_SHOWN]
        if not listed:
            return
        text.append("\n\nTasks handed over\n", style="bold")
        limit = record.limit()
        for handoff in listed:
            turns = counted(handoff.turns, "turn") + (
                f", {handoff.turns - handoff.go_ahead} of {limit} without you" if limit else "")
            by = providers.get(handoff.runtime).name if handoff.runtime else "not started"
            text.append(f"\n{handoff.brief.task_id}", style="bold")
            text.append(f"  {handoff.state} · {by} · {turns}", style="dim")
            used = record.usage(handoff)
            if used is None:
                text.append("\n  what its replies used isn't known: agentlens can't read that of its sessions here",
                            style="italic dim")
            for each in used or []:
                text.append(f"\n  {each.in_words()}")
        text.append("\n\nAs each task's own sessions reported it, their subagents' too, each reply once. Not a share "
                    "of your plan's limits above, which count all you run, and not priced. Turns are agentlens's own "
                    "count.", style="dim")

    def _machine_line(self, machine: remote_mod.RemoteMachine, now: datetime) -> tuple[str, str]:
        """How one of your other machines is doing, for the list under the plan's usage."""
        app: AgentlensApp = self.app  # type: ignore[assignment]
        if machine.status == remote_mod.CONNECTED:
            parts = [counted(len(machine.sessions), "session") + " open there"]
            parts.append("you can type into those its agentlens runs" if machine.driving
                         else "agentlens isn't running there, so they can only be read")
            if machine.budget is not None and app.config.budget_dollars > 0:
                parts.append(f"${float(machine.budget.get('spent') or 0):,.0f} this month")
            return " · ".join(parts), ""
        if machine.status == remote_mod.FAILED:
            return f"can't connect: {machine.error}. Trying again.", app.palette.error
        return "connecting…", "italic dim"


class MoveToSpaceScreen(PacedScreen, ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, spaces: list[str]) -> None:
        super().__init__()
        self.session_title, self.spaces = title, spaces

    def compose(self) -> ComposeResult:
        with Vertical(id="move-dialog"):
            yield Static(Text.assemble("Move ", (self.session_title or "this session", "bold"), " to a space"))
            yield OptionList(*self.spaces, id="move-options")
            yield TextInput(placeholder="…or type a new space name and press Enter", id="move-new")

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.prompt))

    @on(Input.Submitted, "#move-new")
    def _typed(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


def _sessions_in(analysis: Analysis) -> list[tuple[str, datetime]]:
    """What a read of history found, to tell whether reading it again changed anything."""
    return [(s.id, s.end) for s in analysis.sessions]


# App ------------------------------------------------------------------------------------


class AgentlensApp(App):
    TITLE = "agentlens"
    AUTO_FOCUS = "SessionPane"  # start on the grid, not the sidebar
    CSS = (
        """
        #body-row { height: 1fr; }
        Sidebar { width: 30; border-right: solid $panel-lighten-1; padding: 0 1; }
        Sidebar.hidden { display: none; }
        .sidebar-title { color: $text-muted; text-style: bold; padding: 1 0 0 1; }
        #spaces { background: transparent; overflow-x: hidden; }  /* names are cut to fit, never scrolled to */
        #main { width: 1fr; }
        #summary { height: 1; padding: 0 1; background: $panel; link-color: $al-waiting; }
        /* The one link in an alert is its Open button. */
        Toast { link-background: $primary; link-color: $text; link-style: bold;
                link-background-hover: $primary-lighten-2; link-color-hover: $text; link-style-hover: bold; }
        #topbar { height: 1; background: $panel; }
        /* One line that runs out of room ends in an ellipsis, rather than wrapping onto a line that isn't shown.
           Where you are has a widget of its own, so the counts are what gives way. */
        #topbar #summary { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
        #where { width: auto; max-width: 75%; height: 1; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
        /* Docked, here and zoomed in: in a narrow terminal the rest of the line gives way, not the meter. */
        #usage-meter { dock: right; width: auto; max-width: 100%; height: 1; padding: 0 1; }
        #activity { width: auto; max-width: 60%; height: 1; padding: 0 1; display: none; }
        #grid { layout: grid; grid-size: 2; grid-gutter: 0 1; padding: 0 1; }
        SessionPane { border: round $panel-lighten-2; padding: 0 1; height: 1fr; min-height: 8; }
        SessionPane .headline { height: 2; text-wrap: nowrap; text-overflow: ellipsis; }
        SessionPane Feed { height: 1fr; scrollbar-size-vertical: 1; }
        SessionPane .subagents { height: auto; max-height: 4; text-wrap: nowrap; text-overflow: ellipsis; }
        SessionPane .goal-tasks { height: auto; max-height: 11; text-wrap: nowrap; text-overflow: ellipsis;
                                  border-top: solid $panel-lighten-2; display: none; }
        /* The quieter walls (wall_layout). */
        SessionPane.quiet { min-height: 3; }
        SessionPane.quiet .headline { height: 1; }
        SessionPane.quiet .composer-input, SessionPane.quiet .composer-hint { display: none; }
        SessionPane.quiet.open .composer-input { display: block; }
        SessionPane.quiet.open .composer:focus-within .composer-hint { display: block; }
        SessionPane.quiet.fold { border: none !important; min-height: 1; padding: 0 2; }  /* over its state's, and a goal's */
        SessionPane.fold Feed, SessionPane.fold Composer { display: none; }
        SessionPane.brief Feed, SessionPane.brief Composer { display: none; }
        #empty, #looking { padding: 2 4; color: $text-muted; }
        #zoom-head { height: 2; padding: 0 2; background: $panel; }
        #zoom-head-top { height: 1; }
        #zoom-where { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
        #zoom-context { width: auto; height: 1; padding-left: 2; }
        #zoom-usage { dock: right; width: auto; max-width: 100%; height: 1; padding-left: 2; }
        #zoom-title { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        #zoom-main { width: 2fr; padding: 1 2; align-horizontal: center; border-right: solid $panel-lighten-1; }
        #zoom-main .feed-body { max-width: 104; }
        #zoom-subs { width: 1fr; padding: 1 2; }
        #zoom-files { max-height: 16; margin-bottom: 1; background: transparent; }
        #zoom-map { height: 1fr; scrollbar-size-vertical: 1; }
        #zoom-map:focus { background-tint: $foreground 5%; }  /* as the files list shows it has the keys */
        .reading { align-horizontal: center; padding: 1 2; }
        #journey-head { height: auto; padding: 1 2 0 2; }
        .reading-body { max-width: 110; }
        #loading-text { color: $text-muted; max-width: 110; }
        LoadingIndicator { height: 3; }
        #rules { max-height: 24; }  /* leaves room for the rule's details below */
        #history { height: 1fr; }
        #history-status { color: $text-muted; margin-bottom: 1; }
        #history-filter { max-width: 60; margin-bottom: 1; }
        MoveToSpaceScreen { align: center middle; }
        /* Dialogs keep their width, or the terminal's where that's narrower, so their text wraps inside. */
        #keys-dialog { width: 84; max-width: 100%; height: 90%; padding: 1 2; border: round $accent;
                       background: $surface; }
        #keys-list { height: 1fr; margin: 1 0; background: transparent; scrollbar-size-vertical: 1; }
        #keys-list > .option-list--option-disabled { color: $foreground; }  /* keys you can't change read alike */
        #pilot-answers { height: 1fr; }  /* the room left: a long list doesn't push the box for your line off */
        /* A tint, not the block cursor: the answer keeps its colour where you are, and reads. */
        #pilot-answers >.option-list--option-highlighted, #pilot-answers:focus > .option-list--option-highlighted {
            color: $foreground; background: $primary 20%; text-style: none; }
        #decisions-list { height: 1fr; }
        #decisions-list > .option-list--option-highlighted,
        #decisions-list:focus > .option-list--option-highlighted {
            color: $foreground; background: $primary 20%; text-style: none; }
        #decisions-answer { margin: 0 1 1 1; }
        KeyCaptureScreen { align: center middle; }
        #capture-dialog { width: 64; max-width: 100%; height: auto; padding: 1 2; border: round $accent;
                          background: $surface; }
        #capture-dialog .capture-ask { margin-top: 1; }
        #capture-note { height: auto; margin-top: 1; }
        ColorsScreen, ColorPickScreen { align: center middle; }
        #colors-dialog { width: 84; max-width: 100%; height: auto; max-height: 90%; padding: 1 2; border: round $accent;
                         background: $surface; }
        #pick-dialog { width: 56; max-width: 100%; height: 90%; padding: 1 2; border: round $accent;
                       background: $surface; }
        /* As tall as it is, and scrolling in a terminal too short for that. */
        #colors-list { height: auto; max-height: 100%; margin: 1 0; background: transparent; scrollbar-size-vertical: 1; }
        #pick-list { height: 1fr; margin: 1 0; background: transparent; scrollbar-size-vertical: 1; }
        #colors-list > .option-list--option-disabled, #pick-list > .option-list--option-disabled { color: $foreground; }
        /* A tint, not the block cursor, so the colour you're on still shows as itself. */
        #colors-list > .option-list--option-highlighted, #colors-list:focus > .option-list--option-highlighted,
        #pick-list > .option-list--option-highlighted, #pick-list:focus > .option-list--option-highlighted {
            color: $foreground; background: $foreground 15%; text-style: none; }
        #pick-preview { height: auto; margin-top: 1; }
        SettingsScreen { align: center middle; }
        /* As tall on every topic, so nothing jumps as you go through them. */
        #settings-dialog { width: 112; max-width: 100%; height: 90%; max-height: 42; padding: 1 2;
                           border: round $accent; background: $surface; }
        #settings-file { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        #settings-body { height: 1fr; margin-top: 1; }
        #settings-topics { width: 25; height: 100%; background: transparent; border-right: solid $panel-lighten-2; }
        #settings-topics > .option-list--option { padding: 0 1; }
        #settings-topics > .option-list--option-highlighted { color: $foreground; background: $foreground 12%; text-style: bold; }
        #settings-topics:focus > .option-list--option-highlighted { background: $primary 40%; }
        Page { width: 1fr; height: 100%; padding: 0 0 0 2; scrollbar-size-vertical: 1; }
        #settings-about { height: 8; border-top: solid $panel-lighten-2; scrollbar-size-vertical: 1; }
        #settings-about:focus { background-tint: $foreground 5%; }
        #settings-keys { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        SettingsScreen.-low #settings-about { height: 5; }
        SettingsScreen.-low #settings-dialog { height: 100%; padding: 0 2; }
        SettingsScreen.-narrow #settings-topics { width: 23; }
        SettingsScreen.-narrow .settings-row Label { width: 13; }
        #settings-dialog .settings-section { text-style: bold; }
        #settings-dialog .settings-row { height: auto; }
        #settings-dialog .settings-row.gap { margin-top: 1; }
        #set-setup { height: auto; max-height: 100vh; }
        #set-setup > .option-list--option-highlighted, #set-setup:focus > .option-list--option-highlighted {
            color: $foreground; background: $foreground 15%; text-style: none; }
        .settings-row Label { width: 18; padding-right: 1; color: $text-muted; }
        #settings-dialog .settings-row Select, #settings-dialog .settings-row Input { width: 1fr; }
        #settings-dialog .settings-row Checkbox { margin-right: 1; }
        .settings-note { color: $text-muted; height: auto; }
        .settings-sample { padding-left: 18; height: auto; }
        #set-browse, #set-import { margin-left: 1; }
        #set-browse, #set-export, #set-import { width: auto; min-width: 0; }  /* room for the path */
        #move-dialog { width: 64; max-width: 100%; height: auto; max-height: 24; padding: 1 2; border: round $accent;
                       background: $surface; }
        #move-options { height: auto; max-height: 12; margin: 1 0; }
        .composer { height: auto; }
        .composer .request { height: auto; max-height: 20; margin-top: 1; }
        .composer-input { margin-top: 1; }
        /* While Claude works: the activity line, right above the box. */
        .composer-status { display: none; height: 1; margin-top: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        .composer.working .composer-status { display: block; }
        .composer.working .composer-input { margin-top: 0; }
        .composer-images { height: 1; margin-top: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        DrivenPane .request { max-height: 9; }
        .command-menu { height: auto; max-height: 10; background: $surface; }
        DrivenPane .command-menu { max-height: 7; }
        .composer-hint { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
        #zoom-row { height: 1fr; }
        #zoom-composer { padding: 0 2 1 2; max-height: 50%; }
        #zoom-read-only { height: auto; padding: 0 2; color: $text-muted; background: $panel; }
        NewSessionScreen { align: center middle; }
        #new-dialog { width: 80; max-width: 100%; height: auto; padding: 1 2; border: round $accent;
                      background: $surface; }
        #new-dialog Input, #new-dialog MessageBox, #new-dialog Select { margin-top: 1; }
        #new-dialog #new-model { margin-top: 0; }
        #new-error { height: auto; }
        #new-folder-row { height: auto; }
        #new-folder-row Input { width: 1fr; }
        #new-browse { margin: 1 0 0 1; }
        FolderPickerScreen { align: center middle; }
        #folder-dialog { width: 90; max-width: 100%; height: 80%; padding: 1 2; border: round $accent;
                         background: $surface; }
        #folder-bar, #folder-buttons { height: auto; margin-top: 1; }
        #folder-bar Button, #folder-buttons Button { margin-right: 1; }
        #folder-drive { width: 14; }
        #folder-tree { height: 1fr; margin-top: 1; border: round $panel; }
        #folder-chosen { height: auto; margin-top: 1; }
        """
        + _state_css()
    )
    # The footer shows the keys for the focused session (Move to space among them), then
    # Needs you (while a session does), New, Settings, All keys and Quit, with Commands (ctrl+p)
    # at its right end; the rest are on the keys screen (?) and in the command palette.
    # Their keys are in keys.py, where you can change them (? lists them, Enter on one changes it).
    BINDINGS = [
        bind("compose", "compose", "Type"),
        bind("interrupt", "interrupt", "Stop turn"),
        bind("bring-here", "bring_here", "Bring here"),
        bind("zoom", "zoom", "Zoom"),
        bind("open-folder", "open_folder", "Editor"),
        bind("detach", "detach", "Detach"),
        bind("close", "end_session", "Close"),
        bind("move-to-space", "move_to_space", "Move to space"),
        bind("jump", "jump", "Needs you"),
        bind("new-session", "new_session", "New"),
        bind("new-goal", "new_goal", "Goal", show=False),
        bind("settings", "settings", "Settings"),
        bind("show-keys", "show_keys", "All keys"),
        bind("quit", "quit", "Quit"),
        # Textual's own palette key, named for what it does; the footer puts it at its right end.
        Binding("ctrl+p", "command_palette", "Commands", show=False, priority=True,
                tooltip="Search every command by name"),
        bind("claude-code", "handoff_focused", "Claude Code", show=False),
        bind("copy-reply", "copy_reply", "Copy reply", show=False),
        bind("autopilot", "autopilot", "Autopilot", show=False),
        Binding("e", "end_session", show=False),
        Binding("ctrl+w", "end_session", show=False),
        *[Binding(str(n), f"choose({n})", show=False) for n in range(1, 10)],
        bind("toggle-filter", "toggle_filter", "Needs you", show=False),
        bind("toggle-working", "toggle_working", "Working", show=False),
        bind("in-front", "in_front", "In front", show=False),
        # Also in a box, where z is a letter. Priority: terminals send Alt+Z as a z too, which the box would type.
        Binding(keys_mod.IN_FRONT_TYPING, "in_front_typing", show=False, priority=True),
        bind("toggle-view", "toggle_view", "View", show=False),
        bind("report", "report", "Report", show=False),
        bind("advise", "advise", "Advise", show=False),
        bind("history", "history", "History", show=False),
        bind("profile", "profile", "Profile", show=False),
        bind("rules", "rules", "Rules", show=False),
        bind("usage", "usage", "Usage", show=False),
        bind("autopilot-log", "autopilot_log", "What autopilot answered", show=False),
        bind("measures", "measures", "Measures", show=False),
        bind("decisions", "decisions", "Decisions", show=False),
        bind("journey", "journey", "Journey", show=False),
        bind("toggle-sidebar", "toggle_sidebar", "Sidebar", show=False),
        bind("toggle-tools", "toggle_tools", "Tool calls", show=False),
        bind("space-prev", "space(-1)", "Prev space", show=False),
        bind("space-next", "space(1)", "Next space", show=False),
        bind("columns-more", "columns(1)", "+ column", show=False),
        bind("columns-fewer", "columns(-1)", "- column", show=False),
        bind("attach", "attach", "Attach", show=False),
        bind("refresh", "refresh", "Refresh", show=False),
        bind("move-left", "move(-1, 0)", show=False),
        bind("move-right", "move(1, 0)", show=False),
        bind("move-up", "move(0, -1)", show=False),
        bind("move-down", "move(0, 1)", show=False),
    ]

    def __init__(
        self,
        provider: Callable[[], list[dict]] = open_sessions,
        root: Path = DEFAULT_ROOT,
        interval: float | None = None,
        project: str | None = None,
        config: config_mod.Config | None = None,
    ) -> None:
        super().__init__()
        for theme in look_themes():
            self.register_theme(theme)
        self.provider = provider
        self.root = root
        self.tails = TranscriptTails(root)
        self.config = config or config_mod.load()
        self._settings_broken: str | None = None  # the file as saved with a mistake in it
        self._save_pending = False  # settings changed here while the file couldn't be read
        self._save_timer: Timer | None = None  # until the space you're in is saved
        self._saves_held = False  # sessions are coming back: one save once they all have
        self._save_held = False  # and there's something to save then
        self._settings_seen()
        keys_mod.use(self.config.keys)
        self.set_keymap(self.config.keys)  # the keys you changed, over the bindings' own
        self.interval = interval or self.config.refresh_seconds
        self.project = project
        self.sessions: dict[str, LiveSession] = {}
        self.space_of: dict[str, str] = {}
        self.current_space = self.config.last_space or ALL
        self.settings_topic = "setup"  # the page the settings open on: the one you were last on
        self.only_needs_you = False
        self.only_working = False
        self.view_mode = "conversation"
        self.palette = Palette()
        self.coordinator_color = "#0178D4"  # the coordinator's (a goal's lead, its goal's name); set from the theme
        self.waiting_color = "#FEA62B"  # a pane's that waits on you, for a goal's task lines; likewise
        self.analysis: Analysis | None = None
        # Sessions read whole, for History and the report screens; kept between launches too.
        self.session_cache = SessionCache(SessionStore())
        self._analysis_waiters: list[Callable[[Analysis], None]] = []
        # Screens showing history read a while ago, for when it's read again: told only if it changed.
        self._stale_waiters: list[Callable[[Analysis], None]] = []
        # Until the wall is filled in the first time. Only the report screens need it, and turning
        # them on in the settings reads it then.
        self._preload_due = PRELOAD_SECONDS is not None and self.config.findings_and_advice
        self.jobs = activity_mod.Jobs()  # what it's doing in the background, for the line at the top
        self._learnings = 0  # cases autopilot was sent to learn from, for their jobs' keys
        self._seen_states: dict[str, str] = {}
        self._alerts: dict[str, Notification] = {}  # sessions whose alert you haven't followed yet: its toast
        # Batched alerts (the setting, with decision cards on): sessions agentlens runs that started needing you
        # since the last batch, held for the next one, and since when; when that is; and the batch's toast, up
        # until you follow it or nothing it called you for needs you any more.
        self._held: dict[str, datetime] = {}
        self._next_batch: datetime | None = None
        self._batch_toast: Notification | None = None
        self._batch_rung: set[str] = set()
        # Quiet alerts (the setting, instead of batched): the session you last wrote to, and when; and what you've put
        # in front, a session's key or a goal's view, while the others wait.
        self._wrote: tuple[str, datetime] | None = None
        self.front = ""
        self.read = ReadSessions()  # sessions needing you that you've read: they don't count until they next do
        self.other_panes = OtherPanes()  # other programs' sessions agentlens runs, to bring back: not in config.yaml
        self.pilot_log = autopilot_mod.load()  # what autopilot decided, oldest first: D lists its answers
        self.pilot_seen = autopilot_mod.load_seen()  # when you last had that list open
        self._needing: frozenset[str] = frozenset()  # sessions that need you, as the footer last saw them
        self._finished: frozenset[str] = frozenset()  # and, with quiet alerts, those that are just done
        self._space_nodes: dict[str, TreeNode[str]] = {}
        self._sidebar_rows: list[str | None] = []  # the spaces list's lines: a space, a coordinator, or a heading
        self.driven: dict[str, DrivenSession] = {}  # sessions agentlens runs itself, by pane key
        self.driven_space: dict[str, str] = {}  # space a driven session was started in
        self._dirty: set[str] = set()
        self._at_once: set[str] = set()  # those to show without waiting for the next batch
        self._monitored: list[LiveSession] = []
        # Transcript tails of the sessions agentlens runs, by session id: their subagents and changed files.
        self._driven_tails: dict[str, Session | None] = {}
        self.client_factory = default_client_factory  # tests swap in a fake Claude Code
        self.client_factories: dict[str, Callable[..., Any]] = {}  # and in stand-ins for the other providers' programs
        self.decide = None  # what autopilot asks; tests swap in a fake one (None: Sonnet, see DrivenSession)
        self._usage_timer = None  # every usage_minutes, asks /usage if it's due
        self._spend = budget_mod.Spend()
        # What tasks handed over used (handoffs), by program.
        self._reported = {p: metrics_mod.Reported(provider.replies) for p, provider in providers.PROVIDERS.items()}
        self.launch_editor = editor_mod.launch  # tests swap in a recorder
        self._last_key: str | None = None
        self._wall_plan: wall_layout.Plan | None = None  # where the panes are
        self._large: str | None = None  # the session picked as the large one, on a wall that has one
        self._wall_shown = ""  # the layout they were last put in
        self._wall_held = 0.0  # until when a click keeps them there
        self._wall_timer = None
        self._busy_at = 0.0  # when you last did anything here, the mouse too
        self.tidier = tidying.Tidier(self._let_go_of_the_closed)
        self._following: asyncio.TimerHandle | None = None  # the wall is about to lay itself out for where you are
        self._stepped: set[SessionPane] = set()  # the panes the arrow keys left and came to since it last did
        self._keys_coming: WeakSet[events.Key] = WeakSet()  # read while you're on a pane, and not yet done
        self._restored = False
        self._restored_others: set[str] = set()  # other programs' sessions from last time, brought back
        self._waiting: set[str] = set()  # saved sessions open elsewhere at launch, restored once they aren't
        # Your plans' limits, each provider's its own: Claude Code's from /usage and sessions' rate-limit events,
        # Codex's from its app-server. Until the first check answers (seconds, where starting `claude` is slow),
        # the meter shows the last launch's, dimmed. `usage` is Claude Code's.
        self.usages: defaultdict[str, usage_mod.Usage] = defaultdict(usage_mod.Usage)
        for name in providers.PROVIDERS:
            if self.usage_on(name):
                self.usages[name] = usage_mod.load_cached(datetime.now(timezone.utc), usage_mod.cache_path(name))
        self.usage_asking: set[str] = set()  # the providers being asked right now
        self._usage_timed = False  # the first check's time is in the startup timings
        # When the plan's windows last changed (a check, a session's rate-limit event, or another machine's
        # reading), the machine whose /usage the reading is from ("" for this one), and when another machine
        # last checked: with a reading that fresh from it, this one needn't ask.
        self._usage_at: datetime | None = self.usage.checked
        self.usage_from = ""
        self._remote_checked: datetime | None = None
        # This machine's share of the budget, as last counted, and what each program's sessions are of that.
        self._local_spent: float | None = None
        self._spent_in: dict[str, float] = {}
        self._counting = self._count_again = False
        # Your other machines (the settings' machines), whose sessions show here too, by name. How each
        # connects; tests swap in their own.
        self.machines: dict[str, remote_mod.RemoteMachine] = {}
        # A session you asked another machine to start, by its name: the sessions its agentlens ran then, and when.
        self._opening: dict[str, tuple[set[str], float]] = {}
        self.remote_connect = remote_mod.ssh_connect
        self._told_unreachable: set[str] = set()  # machines you've been told can't be reached, until they can
        # The other providers' sessions, of those you picked: read only, each on its own, so neither they nor a program
        # that doesn't answer holds up Claude Code's, or each other's. Tests swap in readers of their own.
        self.sources: defaultdict[str, Source] = self._no_sources()
        self._not_here: dict[str, NotHereYet] = {}  # the boxes of those you can type into, but which don't run here yet
        self.reader_factories: dict[str, Callable[[str | None], Reader]] = {}
        self._opened = datetime.now(timezone.utc)  # a turn that ended before this doesn't wait on you (from_reading)
        self._cant_list = False  # Claude Code's sessions couldn't be listed, the last time
        # This machine's end of a link: what another machine's agentlens shows of its sessions, and types into.
        self.serve_link = True
        self.link: link_mod.LinkServer | None = None
        self._link_tried = asyncio.Event()  # it listens, or couldn't
        # Experimental: goals a lead Claude runs across sessions (G), and which panes are theirs.
        self.coordinator = coordinator_mod.Coordinator(
            open_task=self._open_task, send=self._send_from, alive=lambda key: key in self.driven,
            yours_since=self._yours_since, level=lambda: self.config.autopilot, usage=self._five_hour_used,
            close=self._close_task, call_you=self._call_you_if_quiet,
            at_work=lambda key: key in self.driven and self.driven[key].state not in (PAUSED, FAILED, ENDED),
            models=self._models_of, cards=lambda: self.config.decision_cards,
            goals_not_sessions=self.goal_mode, names=self._names_of, paused_tools=self._paused_tools_for_lead,
            programs=self.goal_programs, cannot=self._cannot_do_tasks)
        self._models_asked: set[str] = set()  # the programs asked for those for another machine's dialog
        self._program_models: dict[str, list[str]] = {}  # those a program besides Claude Code offers, once it has said
        # Experimental: sessions of different programs handing each other work, or talking, when you ask.
        self.exchanges = exchange_mod.Exchanges(
            others=self._can_ask, open=self._open_partner, call_you=self._call_you_if_quiet,
            send=lambda key, text, note: self._send_from(key, text, note, exchange_mod.TAG))
        # Experimental: tasks handed over as briefs, on that board too, by other programs on this computer
        # (_link_tasks). None with the setting off: then nothing reads their file, makes it, or takes one.
        self.handoffs: handoffs_mod.Handoffs | None = None
        # The programs agentlens can have do one, each with how (agentlens.workers); tests add stand-ins.
        self._idle_tasks: set[str] = set()  # the sessions of those that ended a turn with nothing asked or reported
        self.task_drivers = {p: workers_mod.Driver(
            partial(self._open_handoff, runtime=p), self._claude_code_ready if p == providers.CLAUDE
            else partial(self._other_ready, p), names_it=p != providers.CLAUDE) for p in providers.PROVIDERS}
        # Where the decisions screen (b) finds its cards besides the sessions' own: each gives cards of a kind of
        # its own (decisions.KINDS), to list among them by when they came. One whose cards change calls cards_changed.
        self.card_sources: list[Callable[[], Iterable[decisions_mod.Card]]] = []
        self._noticing = False  # a look for ways you could work with your agents better is under way
        self._named: set[str] = set()  # the providers whose earlier suggestions this launch has had named
        self._cards_seen: tuple[tuple[str, str], ...] = ()  # the open cards as last shown: id and question
        self.card_sources.append(self._goal_summary_cards)  # goals, not sessions: each goal's summary, at its end
        self.card_sources.append(self._task_cards)  # tasks handed over: each that waits on you
        self._kept_yours: set[str] = set()  # a goal's sessions it kept open, as you'd written to them: told once
        self.meter_colors = ("#0178D4", "#FEA62B", "#B93C5B")  # normal, nearly full, full; set from the theme
        # Slash commands for boxes whose session hasn't started, and the models the new-session dialog offers.
        self.catalog = commands_mod.load_cached()
        self._waiting_for: dict[str, list[peers_mod.Waiting]] = {}  # replies from sessions agentlens doesn't run
        self.catalogs: dict[str, commands_mod.Catalog] = {}  # the same of each other program's, once it's wanted
        self._asked_claude = ""  # the version of Claude Code last asked for its list: see _check_claude_code
        self._summary_text: Text | None = None
        self._where_text: Text | None = None
        self._empty_text = ""  # what the wall says while it shows no panes
        self._loads = 0  # refreshes started, so a listing can be told apart from one fetched earlier
        self._listing = False  # a refresh is under way
        self._refresh_due = False  # and another came due meanwhile
        # Sessions agentlens is closing, kept off the wall: None while Claude Code shuts down, then
        # the number of refreshes started by the time it had.
        self._closing_sessions: dict[str, int | None] = {}
        self._flush_timer = None
        self._last_flush = 0.0
        self._painted: dict[str, float] = {}  # when each session agentlens runs was last repainted

    def get_default_screen(self) -> Screen:
        return WallScreen(id="_default")

    def get_driver_class(self) -> type[Driver]:
        return terminal.read_keys(terminal.ask_for_whole_frames(terminal.fit_glyphs_to_console(super().get_driver_class())))

    def _handle_exception(self, error: Exception) -> None:
        # Textual's, for an error nothing handled, which stops the app: kept in the crash log, as the
        # traceback Textual prints is gone with the console. A worker's comes wrapped, without one.
        crash.write(error.error if isinstance(error, WorkerFailed) else error, "stopped agentlens")
        super()._handle_exception(error)

    @property
    def _background_screens(self) -> list[Screen]:
        # The screens that show through the one on top. Textual always counts the one beneath,
        # though a screen like the zoom is opaque and covers it: every word streamed into a pane
        # on the wall then repainted all of the zoom, twenty times a second with three replies
        # coming in, and kept you waiting as you typed. A screen hidden like that is brought up
        # to date when it shows again.
        stack = self._screen_stack
        if stack and stack[-1].styles.background.a == 1:
            return []
        return super()._background_screens

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body-row"):
            yield Sidebar(classes="" if self.config.sidebar else "hidden")
            with Vertical(id="main"):
                with MeterLine(id="topbar"):
                    yield Static(id="summary")
                    yield Static(id="where")  # the space you're in, and what a filter hides
                    yield Activity(id="activity")
                    yield UsageMeter(id="usage-meter")
                with Grid(id="grid"):
                    yield Static(f"Looking for your {self._whose()} sessions…", id="looking")
        yield KeyFooter()

    def on_mount(self) -> None:
        if self.config.theme in self.available_themes:
            self.theme = self.config.theme
        self.refresh_css(animate=False)  # apply the colours from the settings file
        self._update_palette()
        self._warn_bad_colors()
        self._warn_key_clashes()
        self.theme_changed_signal.subscribe(self, self._theme_changed)
        self.call_after_refresh(timings.mark, "wall drawn")
        self._sync_machines()  # before the first listing: the spaces list has them, and the view you left in one
        self._handoffs_changed()  # before it too: the sessions that come back are known by the board
        self.action_refresh()
        self.set_interval(self.interval, self.action_refresh)
        self._schedule_usage()  # the first check comes with the first listing: see _load
        self.tidier.start()
        self.set_interval(tidying.CHECK_SECONDS, self._tidy)
        self.set_interval(30, self._paint_usage)  # "resets in 2h 10m" counts down
        self.set_interval(SETTINGS_CHECK_SECONDS, self._watch_settings)  # what you change in the file, taken
        self.set_timer(10, self._forget_old_sessions)  # once the wall is busy with more urgent things
        self._show_version()
        self._check_claude_code()
        attention_mod.record(attention_mod.OPEN)  # and every few minutes: how long agentlens is open, for M
        self.set_interval(attention_mod.BEAT_SECONDS, lambda: attention_mod.record(attention_mod.OPEN))
        self._schedule_batch()
        self.set_timer(NOTICE_AFTER, self._notice)
        self.set_interval(NOTICE_CHECK, self._notice)
        # By the clock, not a timer: a PC that slept past a batch time rings for it as it wakes.
        self.set_interval(batching.TICK_SECONDS, self._batch_check)
        if self.serve_link:
            self.run_worker(self._serve_link(), group="link", exclusive=True)

    def _tidy(self) -> None:
        self.tidier.check(time.monotonic() - self._busy_at, loaded=self._loads > 0 and not self._listing,
                          in_front=self.app_focus)

    def _let_go_of_the_closed(self, everything: bool = True) -> None:
        """Drop what Textual holds on to closed widgets with. Those that watch a value (each header the app's title,
        each key in a footer its `compact`) it drops only as that changes, which these hardly ever do: every session
        you opened stayed in memory. With `everything`, what it looked up and laid out last too: it's looked up again
        as it's needed."""
        for node in (self, *(n for screen in self.screen_stack for n in (screen, *screen.walk_children()))):
            for watchers in getattr(node, "__watchers", {}).values():
                if any(watcher._closing for watcher, _ in watchers):
                    watchers[:] = [(watcher, told) for watcher, told in watchers if not watcher._closing]
            if everything:
                node._query_one_cache.clear()
                node._nodes._displayed_nodes = node._nodes._displayed_visible_nodes = (-1, [])
                if node is not self:
                    node._clear_arrangement_cache()

    async def on_unmount(self) -> None:
        self._save_space()
        self.tidier.stop()
        for machine in list(self.machines.values()):
            await machine.stop()
        if self.link is not None:
            await self.link.close()
        for source in self.sources.values():
            if source.reader is not None:
                await asyncio.to_thread(source.reader.close)

    @work(thread=True, group="version")
    def _show_version(self) -> None:
        """Which agentlens this is, after its name in the title bar: git counts, which launch needn't wait for.
        The app's, so the wall, a session zoomed in and every other screen titled agentlens have it. The screens
        that name themselves (History, Usage…) blank it with their SUB_TITLE."""
        number = version_mod.number()
        self.call_from_thread(setattr, self, "sub_title", number)

    def on_resize(self, event: events.Resize) -> None:
        self._hide_cursor()
        self.call_after_refresh(self._rearrange)  # how much fits beside a large one

    def _hide_cursor(self) -> None:
        """Hide the cursor again in Windows' own console window, which shows it when resized."""
        if terminal.classic_console() and self._driver is not None:
            self._driver.write(terminal.HIDE_CURSOR)

    WALL_ONLY = {"zoom", "toggle_filter", "toggle_working", "space", "columns", "toggle_sidebar", "move"}
    WALL_OR_ZOOM = {"move_to_space", "new_session", "new_goal", "handoff_focused", "open_folder", "copy_reply",
                    "in_front", "in_front_typing"}
    DRIVEN_ONLY = {"compose", "interrupt", "choose", "detach"}
    FINDINGS_AND_ADVICE = {"report", "advise", "profile", "rules"}  # experimental: the settings turn them on
    TYPED_KEY_ACTIONS = {
        "quit", "zoom", "new_session", "compose", "interrupt", "handoff_focused", "detach", "end_session",
        "bring_here", "choose", "move_to_space", "toggle_filter", "toggle_view", "report", "advise", "history",
        "profile", "rules", "toggle_sidebar", "toggle_tools", "space", "columns", "attach", "refresh", "move",
        "show_keys", "open_folder", "copy_reply", "usage", "jump", "settings", "toggle_working", "new_goal",
        "decisions", "journey", "in_front",
    }

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        """Hide keys from the footer (and disable them) on screens where they mean nothing."""
        if isinstance(self.focused, (Input, TextArea)) and action in self.TYPED_KEY_ACTIONS:
            return False  # in a text box these keys type; the box's hint says to press Esc first
        if action in self.FINDINGS_AND_ADVICE:
            return self.config.findings_and_advice
        if action == "decisions":  # experimental: the settings turn it on, any of those that give it cards
            return self.decisions_on() and not isinstance(self.screen, ModalScreen)
        if action == "jump":  # on every screen but a dialog, while a session you're not in needs you
            here = self._focused_session(strict=True)
            waiting = self._needing | self._finished
            elsewhere = waiting - {here.session_id} if here else waiting
            return bool(elsewhere) and not isinstance(self.screen, ModalScreen)
        if action == "journey" and isinstance(self.screen, JourneyScreen):
            return True  # its key closes it too
        on_wall = self.screen is self.screen_stack[0]
        in_zoom = isinstance(self.screen, ZoomScreen)
        if action == "journey":  # experimental: the settings turn it on
            return self.config.journey and (on_wall or in_zoom)
        if action in self.WALL_ONLY:
            return on_wall
        if action in self.WALL_OR_ZOOM:
            return on_wall or in_zoom
        if action in ("end_session", "bring_here", "attach"):
            focused = self._focused_session(strict=True) if (on_wall or in_zoom) else None
            if focused is None:
                return False
            if action == "bring_here" and self._continues_here(focused):
                return True
            if action in ("bring_here", "attach"):
                return focused.kind == "background" and not focused.machine
            return True  # close works on every pane: ends, stops, or hides one in a terminal or an editor
        if action in self.DRIVEN_ONLY:
            driven = self._focused_typeable(strict=True) if (on_wall or in_zoom) else None
            if driven is None or (action == "detach" and (
                    not isinstance(driven, DrivenSession) or self.provider_of(driven.provider).missing(providers.BACKGROUND))):
                focused = self._focused_session(strict=True) if (on_wall or in_zoom) else None
                if action == "compose" and focused is not None and self.provider_of(focused.provider).read_only:
                    return None  # dimmed in the footer: its pane says it's read only, and zoomed in, why
                return False
            if action == "choose":
                return driven.pending is not None
            if action == "interrupt":
                return driven.state in BUSY
            return True
        return True

    async def run_action(self, action, default_namespace=None, namespaces=None) -> bool:
        """Textual's, but a key that can't do anything where you are says why, rather than nothing at all."""
        if await super().run_action(action, default_namespace, namespaces):
            return True
        if not isinstance(action, str) or default_namespace not in (None, self):
            return False
        why = self._why_not(action.removeprefix("app.").partition("(")[0])
        if why is None:
            return False
        self.notify(why[1], title=why[0], timeout=8, markup=False)
        return True

    def _why_not(self, action: str) -> tuple[str, str] | None:
        """Why a key of the wall's does nothing just now, and what would: a title and a sentence or two. None where
        there's nothing worth saying: in a box or a dialog, on another screen, or with no session to do it to."""
        on_wall = self.screen is self.screen_stack[0]
        if isinstance(self.focused, (Input, TextArea)) or not (on_wall or isinstance(self.screen, ZoomScreen)):
            return None
        if self.check_action(action, ()):
            return None  # it could, and did
        settings = keys_mod.name("settings")
        if action == "decisions":
            return "Decision cards are off", (f"With them on, what your sessions ask you is in one list. In settings ({settings}), "
                                              f"pick “{setups.SETUPS['list'].name}” to turn them on.")
        if action == "journey":
            return "The journey is off", (f"With it on, this shows how a session's work changed the project. In settings "
                                          f"({settings}), pick “{setups.SETUPS['run'].name}” to turn it on, or Journey, under Sessions.")
        if action not in ("compose", "interrupt", "choose", "detach", "bring_here", "attach"):
            return None
        session = self._focused_session(strict=True)
        if session is None:
            return None
        title = session.label or "This session"
        if self._continues_here(session):  # you can type into it, and it isn't run here until you do
            name = self.provider_of(session.provider).name
            then = f"Your first message continues it here ({keys_mod.name('compose')} types into it)."
            here = {"interrupt": f"agentlens doesn't run it yet: a turn {name} has under way is stopped there. {then}",
                    "attach": then,
                    "detach": "Only a session that agentlens runs on this PC can go to the background."}
            return (title, here[action]) if action in here else None
        if self.typeable(session.session_id) is not None:  # you can type into it here
            here = {"interrupt": "It isn't in the middle of a turn, so there's nothing to stop.",
                    "bring_here": f"It's here already: {keys_mod.name('compose')} types into it.",
                    "attach": f"It's here already: {keys_mod.name('compose')} types into it.",
                    "detach": "Only a session that agentlens runs on this PC can go to the background."}
            return (title, here[action]) if action in here else None  # a number with nothing asked: nothing to say
        if action == "detach" and session.kind == "background" and not session.machine:
            return title, "It's in the background already."
        return title, self._how_to_type(session)

    def _how_to_type(self, session: LiveSession) -> str:
        """What to do about a session here that you can only read."""
        bring = keys_mod.name("bring-here")
        if session.machine and session.provider != providers.CLAUDE:
            return f"It's on {session.machine}, and agentlens there doesn't run it, so you can only read it here."
        if session.machine:
            return (f"It's on {session.machine}, in a terminal or an editor or with no agentlens running there, so you can "
                    "only read it here.")
        if self._continues_here(session):
            return f"Your first message to it continues it here, or {bring} does without one."
        if session.kind == "background" and not self.provider_of(session.provider).missing(providers.BACKGROUND):
            return f"It's in the background: {bring} brings it here, to type into."
        if session.provider != providers.CLAUDE:
            return self.provider_of(session.provider).missing(providers.MESSAGE)
        return ("It's open in a terminal or an editor, so you can only read it here: answer it there. To have it here, close "
                f"it there, then {bring} in History ({keys_mod.name('history')}) continues it.")

    # Settings ---------------------------------------------------------------------------

    def _save_config(self) -> None:
        # What you changed in the file by hand first, so this doesn't save over it. While the file can't be read,
        # as with a mistake in it, it isn't saved over: this keeps what it has until then.
        if self._saves_held:
            self._save_held = True
            return
        self._stop_save_timer()  # this saves the space you're in too
        if not self._take_hand_edits():
            self._save_pending = True
            return
        try:
            saved = config_mod.write(self.config)
        except OSError as e:
            self.notify(f"Couldn't save settings: {e}", severity="error")
            return
        self._settings_stamp, self._settings_read = saved.stamp, saved.config
        self._save_pending = False

    @contextlib.contextmanager
    def _one_save(self) -> Iterator[None]:
        """What's saved meanwhile is saved once, at the end: each of last time's sessions saved the settings as it
        came back. Until then the file has them all, as they were."""
        if self._saves_held:
            yield
            return
        self._take_hand_edits()  # what you changed in the file by hand first, as each of those saves did
        self._saves_held, self._save_held = True, False
        try:
            yield
        finally:
            self._saves_held = False
            if self._save_held:
                self._save_config()

    def _save_space_soon(self) -> None:
        """Save the space you're in a moment from now, or with the next save: not in the key that switched to it."""
        self._stop_save_timer()
        self._save_timer = self.set_timer(SPACE_SAVE_SECONDS, self._save_space)

    def _save_space(self) -> None:
        if self._save_timer is not None:
            self._save_config()

    def _stop_save_timer(self) -> None:
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_timer = None

    def _settings_path(self) -> Path:
        return self.config.path or config_mod.config_path()

    def _settings_seen(self) -> None:
        """The settings file as this app last read or wrote it: what changes in it after that is yours."""
        path = self._settings_path()
        self._settings_stamp = config_mod.stamp(path)
        try:
            self._settings_read = config_mod.reread(path) if self._settings_stamp else config_mod.Config(path=path)
        except config_mod.Unreadable:
            self._settings_read = replace(self.config)

    def _watch_settings(self) -> None:
        if self._take_hand_edits() and self._save_pending:
            self._save_config()  # what changed here while the file couldn't be read

    def _take_hand_edits(self, tell: bool = True) -> bool:
        """What you changed in the settings file while this ran, by hand or with `agentlens import`, taken in
        place of what this has for those settings; the others stay as this has them. False while the file
        can't be read."""
        path = self._settings_path()
        now = config_mod.stamp(path)
        if now is None or now == self._settings_stamp:
            return True
        try:
            after = config_mod.reread(path)
        except config_mod.Unreadable as e:
            if self._settings_broken != now:  # once for each time it's saved like that
                self._settings_broken = now
                self.notify(f"{e}. agentlens keeps its settings as they were, and doesn't save over the file "
                            "until it can read it.", title="Can't read the settings file", severity="warning",
                            timeout=10)
            return False
        changed = config_mod.edits(self._settings_read, after)
        self._settings_stamp, self._settings_read, self._settings_broken = now, after, None
        for name, value in changed.items():
            setattr(self.config, name, value)
        if changed:
            self.call_later(self._settings_changed, list(changed), tell)
        return True

    def _settings_changed(self, names: list[str], tell: bool) -> None:
        """The settings file changed under this: what it shows follows it, as after editing it from here."""
        self._apply_colors()
        self._sync_machines()  # and the machines whose sessions show here
        if "handoffs" in names:
            self._handoffs_changed()
        if "goal_programs" in names:
            self._goal_mode_changed()
        if any(name.startswith("handoff") for name in names):
            self.cards_changed()
        self._use_keys()
        self._warn_bad_colors()
        self._warn_key_clashes()
        self._batch_changed()  # when the next batch is, as the file says now
        if config_mod.of_providers() & set(names):
            self._providers_changed()
        self._paint_usage()  # whose plan the wall's meter shows
        self.action_refresh()
        if tell:
            self.notify(f"Took what you changed in it: {', '.join(names)}.", title="Settings file", timeout=4)

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()
        config = getattr(self, "config", None)  # Textual asks before __init__ has loaded it
        resolved, self._bad_colors = resolve_colors(config.colors if config else {}, variables)
        return {**variables, **resolved}

    def _warn_bad_colors(self) -> None:
        if getattr(self, "_bad_colors", None):
            self.notify("Those aren't colours, so the defaults are used: " + "; ".join(self._bad_colors),
                        title="Check colors in the settings file", severity="warning", timeout=10)

    def _warn_key_clashes(self) -> None:
        """Keys edited in the file that two actions share: Textual gives the key to only one."""
        clashes = [f"{keys_mod.show(key)} for {a.id} and {b.id}" for key, a, b in keys_mod.clashes(self.config.keys)]
        if clashes:
            self.notify("Two actions have the same key, so it does only one of them: " + "; ".join(clashes)
                        + f". Change one in the keys list ({keys_mod.name('show-keys')}).",
                        title="Check keys in the settings file", severity="warning", timeout=10)

    def _update_palette(self) -> None:
        variables = self.get_css_variables()
        self.palette = palette_from(variables, self.current_theme.dark)

        def pick(name: str, default: str) -> str:
            value = variables.get(name, "")
            return value[:7] if value.startswith("#") else default

        self.meter_colors = (pick("primary", "#0178D4"), pick("warning", "#FEA62B"), pick("error", "#B93C5B"))
        self.coordinator_color = pick("al-coordinator", pick("primary", "#0178D4"))
        self.waiting_color = pick("al-waiting", pick("warning", "#FEA62B"))

    def _theme_changed(self, theme) -> None:
        self.config.theme = theme.name
        self._save_config()
        self._update_palette()
        self._repaint()

    def change_setting(self, name: str, value: object) -> None:
        """Save a setting picked in the settings screen, and show it straight away."""
        if name == "theme":
            self.theme = str(value)  # _theme_changed saves it
            return
        setattr(self.config, name, value)
        self._save_config()
        if name == "colors":
            self._apply_colors()
        elif name == "columns":
            self._layout()
        elif name == "wall":
            self._repaint()
            self._apply_visibility()
        elif name == "sidebar":
            self._show_sidebar()
        elif name in ("show_tools", "show_times"):
            self._repaint()
        elif name == "history_keep_days":
            self._forget_old_sessions()
        elif name in ("usage_minutes", "budget_dollars"):
            self._schedule_usage()
            if name == "budget_dollars" and (self.config.usage_minutes > 0 or not self.config.budget_dollars):
                self._count_spending()  # the plans' limits are as they were
                self._paint_usage()
            for provider in self.config.providers:
                if name == "usage_minutes" and self.usage_on(provider):
                    self.refresh_usage(provider)
        elif name == "usage_provider":
            self._paint_usage()
        elif name in config_mod.of_providers():
            self._providers_changed()
            self._count_spending()
            self.action_refresh()
        elif name == "keys":
            self._use_keys()
        elif name == "notice":
            self._notice()
        elif name == "findings_and_advice" and value:
            self.preload_history()  # so their screens open at once
        elif name == "autopilot":
            self._autopilot_for_all(str(value))
        elif name == "decision_cards":
            for driven in self.driven.values():
                found = self.coordinator.role(driven.key)
                if found is not None and found[1] is None:  # a goal's lead: its ask_you takes a card's fields
                    self._use_lead_tools(driven, found[0])
                self._use_cards(driven)
            self._batch_changed()  # batched only with cards on
        elif name in ("batch_minutes", "batch_times", "quiet_alerts"):  # an import: settings use change_batch
            self._batch_changed()
        elif name == "handoffs":
            self._handoffs_changed()
            self.cards_changed()
        elif name in ("handoff_projects", "handoff_worker", "handoff_workers"):
            self.cards_changed()  # who would do a task that hasn't started, and whether it could
        if name in ("coordinator", "goals_not_sessions", "goal_programs") or (
                name in ("drive", "providers") and self.config.goal_programs):
            self._goal_mode_changed()

    def change_setup(self, settings: dict[str, object]) -> None:
        """Your pick of a setup (agentlens.setups): each of its settings that's different here, as if picked by itself."""
        for name, value in settings.items():
            if value != getattr(self.config, name):
                self.change_setting(name, list(value) if isinstance(value, list) else value)

    def _autopilot_for_all(self, level: str) -> None:
        """Your setting changed: the sessions here without their own level take it, from their next
        turn. Not the one that has just ended: every session waiting on you would be read at once."""
        own = [d for d in self.driven.values() if d.own_autopilot]
        for driven in self.driven.values():
            if not driven.own_autopilot and driven.autopilot != level:
                driven.set_autopilot(level, read_now=False)
        if len(own) < len(self.driven):
            but = (f", except {len(own)} with their own ({keys_mod.name('autopilot')} changes one)" if own
                   else "")
            self.notify(f"For every session here{but}, from its next turn.", title=f"Autopilot: {level}",
                        timeout=6)

    def change_keys(self, changes: dict[str, str]) -> None:
        """Keys changed in the keys list (?), by action id: saved like a setting."""
        self.change_setting("keys", keys_mod.changed(self.config.keys, changes))

    def _use_keys(self) -> None:
        """The keys you picked, on every binding and in every hint that names one."""
        keys_mod.use(self.config.keys)
        self.set_keymap(self.config.keys)
        self._repaint()
        for screen in self.screen_stack:
            for composer in screen.query(Composer):
                composer.update_menu(composer.query_one(MessageBox).value)  # its hint names a key

    def _apply_colors(self) -> None:
        self.refresh_css()
        self._update_palette()
        self._repaint()

    def _repaint(self) -> None:
        for pane in self._wall_panes():
            pane.paint(force=True)
        for screen in self.screen_stack:  # also under a dialog, like the settings screen
            if isinstance(screen, ZoomScreen) and screen.session_id in self.sessions:
                screen._key = None
                screen.show(self.sessions[screen.session_id], datetime.now(timezone.utc))

    # Live data ---------------------------------------------------------------------------

    def action_refresh(self) -> None:
        self._hide_cursor()  # also after a resize the console didn't report
        self._read_others()
        if self._listing:
            # One at a time. Where listing and reading take longer than the interval, a worker
            # thread can't be stopped, so they piled up and slowed each other down.
            self._refresh_due = True
            return
        self._listing, self._refresh_due = True, False
        self._loads += 1
        if self._loads == 1:
            self.start_job("sessions", "reading your sessions", paced=True)
        else:  # shows only where a refresh is slow
            self.start_job("refresh", "refreshing your sessions")
        self._load(self._loads)

    @work(thread=True, exclusive=True, group="live")
    def _load(self, generation: int = 0) -> None:
        try:
            self._list_and_read(generation)
        finally:
            self.call_from_thread(self._loaded)

    def _loaded(self) -> None:
        self._listing = False
        self.finish_job("sessions")
        self.finish_job("refresh")
        if self._refresh_due:  # one came due while this one ran: it starts now, with what's new
            self.action_refresh()

    def _list_and_read(self, generation: int) -> None:
        now = datetime.now(timezone.utc)
        try:
            entries = self.provider() if self.config.shows(providers.CLAUDE) else []
        except (RuntimeError, OSError, ValueError) as e:
            self.call_from_thread(self._listing_failed, str(e))
            return
        finally:
            if generation == 1 and self.usage_on():
                # Not before: where starting a program is slow, a second `claude` holds up the listing.
                self.call_from_thread(self.refresh_usage)
        pasts = self._saved_pasts(entries)
        if pasts:
            timings.mark(f"last time's conversations read, {counted(len(pasts), 'session')}")
        if generation == 1:
            # A long session's full tail takes a while to read, so the wall first shows the panes from
            # less of each transcript, then fills in the rest: older conversation, files, subagents.
            quick = TranscriptTails(self.root, QUICK_TAIL_BYTES)
            sessions, driven_tails = self._read_sessions(entries, quick, now)
            timings.mark(f"transcripts' ends read, {counted(len(entries), 'session')}")
            self.call_from_thread(self._apply, sessions, now, driven_tails, generation, first_look=True, pasts=pasts)
            if get_current_worker().is_cancelled:
                return  # a newer refresh is reading them in full already
            self.call_from_thread(self.job_step, "sessions", "filling in the rest")
        sessions, driven_tails = self._read_sessions(entries, self.tails, now)
        if generation == 1:
            timings.mark(f"transcripts read in full, {counted(len(entries), 'session')}")
        self.call_from_thread(self._apply, sessions, now, driven_tails, generation, pasts=pasts)

    def _saved_pasts(self, entries: list[dict]) -> dict[str, tuple[Session | None, list[Event]]]:
        """The conversations so far of last time's sessions about to come back, by id: read here, on the listing's
        thread, as on the app's own no key is answered meanwhile."""
        if not self.config.shows(providers.CLAUDE) or (self._restored and not self._waiting):
            return {}
        not_now = {e["sessionId"] for e in entries} | {d.session_id for d in list(self.driven.values())}
        return {sid: self._past(sid) for saved in list(self.config.driven_sessions)
                if (sid := saved["session_id"]) not in not_now and (not self._restored or sid in self._waiting)
                and Path(saved["cwd"]).is_dir()}

    def _read_sessions(self, entries: list[dict], tails: TranscriptTails,
                       now: datetime) -> tuple[list[LiveSession], dict[str, Session | None]]:
        sessions = [derive(e, *tails.get(e["sessionId"]), now=now) for e in entries]
        if self.project:
            sessions = [s for s in sessions if self.project.lower() in s.project.lower()]
        # The SDK doesn't report a session's subagents or the files it changed, so read them from its transcript.
        driven_ids = [d.session_id for d in list(self.driven.values()) if d.session_id]
        return sessions, {sid: tails.get(sid)[0] for sid in driven_ids}

    def _listing_failed(self, error: str) -> None:
        self._stop_looking()
        self._cant_list = True
        self.notify(error, title="Can't list sessions", severity="error")
        if any(source.sessions for source in self.sources.values()):  # they don't depend on it
            self._apply(self._monitored, datetime.now(timezone.utc), listed=False)

    def _stop_looking(self) -> None:
        """The first listing is in, or failed: the wall isn't waiting for it any more."""
        for widget in self.screen_stack[0].query("#looking"):  # also under a dialog
            widget.remove()

    def _apply(self, monitored: list[LiveSession], now: datetime,
               driven_tails: dict[str, Session | None] | None = None, generation: int | None = None,
               first_look: bool = False, listed: bool = True,
               pasts: dict[str, tuple[Session | None, list[Event]]] | None = None) -> None:
        """`listed`: Claude Code's sessions have been, so it's known which of last time's are open elsewhere.
        `pasts`: those ones' conversations so far, as far as they've been read (_saved_pasts)."""
        if not self.query("#grid"):
            return  # agentlens is closing, and its wall is gone: a listing under way came in after that
        self._monitored = monitored
        if driven_tails is not None:
            self._driven_tails = driven_tails
        if generation is not None:
            self._cant_list = False
            self._stop_looking()
            # A listing fetched after a session finished closing no longer has it.
            self._closing_sessions = {sid: closed for sid, closed in self._closing_sessions.items()
                                      if closed is None or closed >= generation}
        first = not self._restored
        # Otherwise last time's sessions stay saved, and come back once Claude Code's are listed.
        claudes = listed and self.config.shows(providers.CLAUDE) and (first or bool(self._waiting))
        others = self._others_to_restore()
        if claudes or others:
            with self._one_save():
                if claudes:
                    self._restore_driven(monitored, pasts or {})
                self._restore_others(others)
        if claudes and first:
            timings.mark(f"restored {counted(len(self.driven), 'session')} agentlens ran last time")
        self._adopt_names(monitored)
        # A session agentlens runs also shows up as an open session, a new one before you've written to it too;
        # keep only the driven pane. One it's closing does too, until its Claude Code has exited and a fresh
        # listing is in.
        driven_ids = {d.listed_as for d in self.driven.values() if d.listed_as}
        hidden = {*self.config.hidden_sessions, *self._closing_sessions}
        # Of the others, one a program drives through the Agent SDK is that program's, not yours.
        sessions = [run_by_program(s) for s in monitored
                    if s.session_id not in driven_ids and s.session_id not in hidden]
        sessions += [self._driven_live(d, now) for d in self.driven.values()]
        # Your other machines' (agentlens.remote), under keys of this wall's own.
        sessions += [s for m in self.machines.values() for s in m.sessions.values()
                     if s.session_id not in hidden and self.config.shows(s.provider)]
        # The other providers', but those agentlens runs, whose own panes are above.
        sessions += [s for source in self.sources.values() for s in source.sessions if s.session_id not in hidden and s.session_id not in driven_ids]
        self._not_here = {key: box for key, box in self._not_here.items() if any(s.session_id == key for s in sessions)}
        # Stable order: by when the session started, so panes don't jump around.
        sessions.sort(key=lambda s: (s.started or now, s.name))
        self.space_of = {s.session_id: self._space_for(s) for s in sessions}
        grid = self.query_one("#grid", Grid)
        panes = {pane.session_id: pane for pane in self._wall_panes()}
        current = {s.session_id for s in sessions}
        # A pane with a box for one you can type into, without for the others. Another machine's session can
        # stop being one its agentlens runs, under the same key: its pane goes, and one without a box comes.
        gone = [pane for session_id, pane in panes.items()
                if session_id not in current or isinstance(pane, DrivenPane) != (self.typeable(session_id) is not None)]
        replacement = self._focus_past(gone)
        going = {pane.id for pane in gone}  # still there a moment, as the pane that takes a session's over comes
        for pane in gone:
            pane.remove()
            panes.pop(pane.session_id, None)
        for s in sessions:
            pane = panes.get(s.session_id)
            if pane is None:
                kind = DrivenPane if self.typeable(s.session_id) is not None else SessionPane
                pane = kind(s.session_id, "t-" if f"s-{s.session_id}" in going else "s-")
                grid.mount(pane)
            if s.session_id == replacement:
                # At once, not with focus(), which waits: the wall coming back from a zoom gives an
                # unfocused wall's first pane focus, and that's the session beside this one.
                self.screen_stack[0].set_focus(pane)
            pane.space = self.space_of[s.session_id]
            pane.show(s, now)
            if not first_look:  # read from less of the transcript, a state can still change on the full read
                self._notify_if_needed(s)
        self.sessions = {s.session_id: s for s in sessions}
        if self.front and not any(self.in_front(sid) for sid in self.sessions):
            self._leave_front()  # it's closed
        for sid in [sid for sid in self._alerts if sid not in self.sessions]:
            self._drop_alert(sid)
        self._batch_check()
        if generation is not None and not first_look:  # a fresh listing, read in full
            # Another machine's sessions are kept while it isn't connected: they're there, if not here.
            away = [m for m in self.machines.values() if m.status != remote_mod.CONNECTED]
            # Nor are another provider's forgotten before they've been read.
            unread = tuple(providers.key(p, "") for p in self.config.others() if not self.sources[p].current)
            self.read.keep_only(self.sessions, also=lambda sid: any(m.owns(sid) for m in away) or (
                sid.startswith(unread)))
        self._update_sidebar()
        self._apply_visibility()
        if isinstance(self.screen, ZoomScreen) and self.screen.session_id in self.sessions:
            self.screen.show(self.sessions[self.screen.session_id], now)
        if generation is not None and not first_look:
            self._tick_tasks()
        if generation == 1:
            self.call_after_refresh(timings.mark, "sessions on the wall" if first_look else "all of them filled in")
        if generation is not None and not first_look and self._preload_due:
            self._preload_due = False
            if PRELOAD_SECONDS:
                self.set_timer(PRELOAD_SECONDS, self.preload_history)
            else:
                self.call_later(self.preload_history)

    # The other providers' sessions, read only (experimental) ---------------------------------------

    def _whose(self) -> str:
        """Whose sessions the wall shows, for what it says while it has none."""
        if not self.config.others():
            return "open Claude Code"
        return providers.named(self.config.providers)

    def _no_sources(self) -> defaultdict[str, Source]:
        """Nothing read yet of those that show. They're all in it from the start, as History reads on another thread."""
        return defaultdict(Source, {p: Source() for p in self.config.others()})

    def _reader(self, provider: str) -> Reader:
        source = self.sources[provider]
        if source.reader is None:
            program = self.config.program(provider)
            make = self.reader_factories.get(provider)
            source.reader = make(program) if make else providers.get(provider).reader(program, self.root)
        return source.reader

    def _read_others(self) -> None:
        for provider in self.config.others():
            source = self.sources[provider]
            if not source.reading and time.monotonic() >= source.retry:
                source.reading = True
                self._load_saved(provider, self._reader(provider))

    @work(thread=True, group="saved")
    def _load_saved(self, provider: str, reader: Reader) -> None:
        now, error, found = datetime.now(timezone.utc), "", []
        try:
            found = [from_reading(r, now=now, watching=self._opened) for r in reader.recent(now - READ_ONLY_WINDOW)
                     if not self.project or self.project.lower() in r.session.project.lower()]
        except RuntimeError as e:
            error = str(e)
        if self.is_running and not get_current_worker().is_cancelled:
            self.call_from_thread(self._saved_read, provider, reader, found, now, error)

    def _saved_read(self, provider: str, reader: Reader, found: list[LiveSession], now: datetime, error: str) -> None:
        source = self.sources.get(provider)
        if source is None or reader is not source.reader:
            return  # turned off, or its program changed, since
        source.reading = False
        if self.usage_on(provider) and self.usages[provider].asked is None:
            self.refresh_usage(provider)  # the first check, once its sessions needn't wait for it
        if error:
            source.retry = time.monotonic() + READ_ONLY_RETRY
            if error != source.error:  # once, not at every try
                source.error = error
                self._cant_read(provider, error, timeout=10)
                if not self.screen_stack[0].query("#looking"):  # else the first listing's end shows it
                    self._summary()
            return
        changed = found != source.sessions or not source.current
        source.sessions, source.current, source.error = found, True, ""
        self._take_replies(found)
        if self.config.shows(providers.CLAUDE) and not self._restored and not self._cant_list:
            return  # the first listing of Claude Code's is under way, and shows these with them
        if changed:
            self._apply(self._monitored, now, listed=False)

    def _cant_read(self, provider: str, error: str, timeout: float | None = None) -> None:
        self.notify(error, title=f"Can't read {providers.get(provider).name}'s sessions", severity="warning",
                    timeout=timeout)

    def _providers_changed(self) -> None:
        """Whose sessions show, or which program runs, has changed: what's no longer picked goes, and stops."""
        readers = [source.reader for source in self.sources.values() if source.reader is not None]
        self.sources = self._no_sources()
        for machine in self.machines.values():
            machine.say_shown()
        for reader in readers:
            self.run_worker(reader.close, thread=True, group="saved-close", exclusive=False)
        self._schedule_usage()
        for provider in providers.PROVIDERS:
            if provider != providers.CLAUDE:
                # Its usage starts over with its reader: an answer still to come is the old one's, and isn't taken.
                self.usages[provider] = usage_mod.Usage()
                self._usage_asked(provider)
        if not self.config.shows(providers.CLAUDE):
            self._monitored = []  # the ones agentlens runs stay: they're yours to close
            self.usage = usage_mod.Usage()
        elif self.usage_on() and not self.usage.windows:
            self.refresh_usage()
        self._paint_usage()
        self._apply(self._monitored, datetime.now(timezone.utc), listed=False)
        self._repaint()  # every pane says whose it is once there are two

    def saved_history(self, provider: str, since: datetime | None) -> list[Session]:
        """Another provider's sessions for History, read in full. Called off the app's thread."""
        try:
            return list(self._reader(provider).sessions(since))
        except RuntimeError as e:
            self.call_from_thread(self._cant_read, provider, str(e))
            return []

    def replies_of(self, provider: str, key: str) -> list[tuple[datetime | None, str]]:
        """All another program's session said, for its journey. Called off the app's thread. None if it can't be read: the
        wall has the end of it."""
        try:
            return self._reader(provider).replies(providers.native_id(provider, key))
        except RuntimeError:
            return []

    def _cant(self, session: LiveSession, capability: str) -> bool:
        """Whether agentlens can't do this with the session, as it only reads its provider's: you're told why."""
        why = self.provider_of(session.provider).missing(capability)
        if why:
            self.notify(why, title=session.label, timeout=6)
        return bool(why)

    def provider_of(self, provider: str) -> providers.Provider:
        """What agentlens can do with a provider's sessions, as your settings have it: more, while it runs them."""
        return providers.get(provider, runs=self.config.drives(provider))

    def _continues_here(self, session: LiveSession) -> bool:
        """It's another provider's, on the wall but not run here, and agentlens runs that provider's sessions: what
        you type into its pane, or bring here, continues it here."""
        return (session.provider != providers.CLAUDE and not session.machine and session.session_id not in self.driven
                and session.kind != "background" and self.config.drives(session.provider))

    def _needs_claude_code(self, or_others: bool = False) -> bool:
        """What you asked for starts Claude Code, whose sessions you don't have on: you're told so. `or_others`: or
        another program whose sessions agentlens runs."""
        if self.config.shows(providers.CLAUDE) or or_others and self._runs_others():
            return False
        self.notify("The sessions agentlens starts are Claude Code's, which are off. Turn them on in settings "
                    f"({keys_mod.name('settings')}), under Other programs.", title=f"Only {self._whose()}'s sessions show",
                    timeout=6)
        return True

    def _focus_past(self, gone: list[SessionPane]) -> str | None:
        """Before panes come off the wall, move focus from the one you're in to the pane that takes
        its place (the one before it if it was last), so you're still on the wall. Left to Textual,
        focus goes to what's before it in the focus chain: the box of the session next to it.

        A session brought here from the background stays the one you're in, in the pane agentlens
        runs for it: its key comes back, to focus once that pane is on the wall. Moving to the one
        beside it would take that one's alert as seen, and a zoom opened again would show it."""
        screen = self.screen_stack[0]  # the wall's, also while a dialog or zoom is on top
        focused = screen.focused
        leaving = next((p for p in gone if focused is not None and p in focused.ancestors_with_self), None)
        if leaving is None:
            return None
        replacement = next((d.key for d in self.driven.values() if d.session_id == leaving.session_id), None)
        if replacement is not None:
            screen.set_focus(None)
            return replacement
        panes = self._visible_panes()
        index = panes.index(leaving) if leaving in panes else len(panes)
        after = [p for p in panes[index + 1:] if p not in gone]
        before = [p for p in panes[:index] if p not in gone]
        screen.set_focus(after[0] if after else before[-1] if before else None)
        return None

    def _space_for(self, s: LiveSession) -> str:
        driven = self.driven.get(s.session_id)
        if driven is not None:
            return self.driven_space.get(s.session_id) or self.config.space_for(
                driven.session_id or s.session_id, s.cwd, s.title, repo=s.repo)
        # Its folders are on another machine, whose name for its repository it has, or don't name it (Codex's chats).
        if s.machine or s.repo:
            return self.config.space_for(s.session_id, s.cwd, s.title, repo=s.repo)
        return self.config.space_for(s.session_id, s.cwd, s.title)

    # Sessions agentlens runs ---------------------------------------------------------------

    def open_driven(self, cwd: str, *, prompt: str = "", images: list | None = None, mode: str | None = None,
                    model: str | None = None, resume: str | None = None, title: str = "", force: bool = False,
                    start: bool = True, apply: bool = True, focus: bool = True, own_autopilot: str | None = None,
                    prepare: Callable[[DrivenSession], None] | None = None, first_note: str = "",
                    first_by: str = "", in_space: str | None = None,
                    provider: str = providers.CLAUDE, on_wall: LiveSession | None = None,
                    past: tuple[Session | None, list[Event]] | None = None) -> DrivenSession | None:
        """`model`: the one it starts on, None for its program's default.
        `own_autopilot`: the session's own level, set with p; None, it follows your setting.
        `prepare`: what to do with the session before its program starts. `first_note`, `first_by`:
        the first message's note and sender, as send's. `in_space`: the space it goes in, instead of
        the one you're in. `provider`: the program it runs in (agentlens.providers), as your settings let it.
        `on_wall`: the session it continues, on the wall but not run here until now. It keeps its pane and its place.
        `past`: what _past gives for the session it continues, if that's been read already."""
        if provider != providers.CLAUDE and not self.config.drives(provider):
            self.notify(self.provider_of(provider).missing(providers.START), title="Can't run it here", timeout=6)
            return None
        if provider == providers.CLAUDE and resume and not force and resume in {s.session_id for s in self._monitored}:
            self.notify("That session is open somewhere else (a terminal or an editor). Close it there first, "
                        "so two clients don't write to it at once.", title="Already open", severity="warning")
            return None
        if not cwd or not Path(cwd).is_dir():
            self.notify(f"Folder not found: {cwd or '(unknown)'}", severity="error")
            return None
        driven = DrivenSession(
            cwd, resume=resume, permission_mode=mode or self._mode_to_start(provider, resume), model=model or None,
            on_change=self._driven_changed, on_rate_limit=lambda windows: self._rate_limit_seen(windows, provider),
            cli_path=self.config.cli_path,
            client_factory=self.client_factory, decide=self.decide, on_pilot=self._autopilot_decided,
            autopilot=own_autopilot if own_autopilot in autopilot_mod.LEVELS else self.config.autopilot,
            engine=None if provider == providers.CLAUDE else self._engine(provider),
        )
        if on_wall is not None:
            driven.key, driven.started = on_wall.session_id, on_wall.started or driven.started
            driven.events = list(on_wall.feed)  # what its pane shows now, until its whole conversation is read
        driven.own_autopilot = own_autopilot in autopilot_mod.LEVELS
        driven.title = title if title != "(untitled)" else ""  # what History calls one it has no title for
        driven.names_taken = lambda: self._names_besides(driven.key)
        driven.instructions = lambda: [*self._goal_instructions(driven), *self._card_instructions(driven),
                                       *self._task_instructions(driven), *self._journey_instructions(driven),
                                       *self._exchange_instructions(driven), *self._adaptation_instructions(driven)]
        driven.on_exchange, driven.on_stop = self._exchange_turn_ended, self._exchange_stopped
        driven.learned = lambda: learned_mod.for_session(driven.cwd) if self.config.autopilot_learns else []
        self.driven[driven.key] = driven
        if resume in self.config.hidden_sessions:  # closed before, and wanted again
            self.config.hidden_sessions.remove(resume)
        if resume and self.coordinator.adopt(driven.key, resume):
            self._coordinate(driven)  # a goal's lead or one of its sessions, back from last time
        if prepare is not None:
            prepare(driven)
        self._use_tools(driven)
        self._use_cards(driven)
        if focus and not self.in_front(driven.key):
            self._leave_front()  # you've gone to another
        if not resume and (space := self._made_space() if in_space is None else in_space):
            # One you start goes in the space you're in. One that comes back (at launch, from History)
            # keeps its own: restored at launch, every session would go in the space you quit in.
            self.driven_space[driven.key] = space
        if resume and provider != providers.CLAUDE:
            # Its conversation so far comes from its program, read meanwhile: the pane is there at once.
            if not start:
                driven.park(driven.events)
                self._back_from_last_time(driven)
            self._remember(driven)
            self._read_past(driven)
        elif resume:
            known, feed = past or self._past(resume)
            if known is not None:
                driven.title = known.title if known.title != "(untitled)" else driven.title
                driven.worktree = known.worktree
                driven.known_as = known.name
            self._name_apart(driven)
            if start:
                driven.events = feed
            else:
                driven.park(feed)
                self._back_from_last_time(driven)
            self._remember(driven)
        self.config.last_folder = cwd
        self._save_config()
        if start:
            self.run_worker(driven.start(prompt or None, images, note=first_note, by=first_by), group="driven",
                            exclusive=False)
        if apply:
            self._apply(self._monitored, datetime.now(timezone.utc))
        if focus:
            if self.current_space.startswith(GOAL_VIEW) and not self._in_view(driven.key):
                # Started from a coordinator's view: shown where it is, in its own coordinator's if it leads a goal.
                found = self.coordinator.role(driven.key)
                self._set_space(GOAL_VIEW + found[0].id if found else self.space_of.get(driven.key, ALL))
            elif self.current_space.startswith(MACHINE_VIEW) and not self._in_view(driven.key):
                self._set_space(MACHINE_VIEW)  # started from another machine's: it runs on this one
            self.call_after_refresh(self._focus_key, driven.key)
        return driven

    def _mode_to_start(self, provider: str, resume: str | None) -> str:
        """The mode a session starts in when none is given: your setting's. One of another program's that's continued stays
        as that program has it: your setting is for those you start here."""
        return "" if resume and provider != providers.CLAUDE else self.config.mode_for(provider)

    def _use_tools(self, driven: DrivenSession) -> None:
        """What a session's program starts with on top of its own, whichever it is (agentlens.session_tools). Not a
        goal's lead's, which come with the board's (_paused_tools_for_lead): any other can find its own program's
        sessions paused here, and message them (_talk). Part of no goal, when you ask, it can hand the work planned in it
        to the coordinator, whose lead then runs in the same program: what's said in it is no other's to read. One that
        does a task handed over has its tools to ask and report, and asks you before each push, merge or pull request. So
        does a goal's task in another program than Claude Code or its lead's; one in another than Claude Code goes ahead
        with a plain one on its lead's word, on autonomous. Where its lead or those it may debate run in
        another program, it writes to them with a tool."""
        provider = self.provider_of(driven.provider)
        claude = driven.provider == providers.CLAUDE
        driven.tools_server = lambda: self._tools_server(driven)
        role = self.coordinator.role(driven.key)
        if role is not None and role[1] is None:
            return
        hand_over = ((lambda goal, plan: self._hand_over(driven, goal, plan))
                     if role is None and self.config.coordinator and driven.provider in self._leads() else None)
        task_id = self._handed_over(driven.key)
        more = workers_mod.tools(lambda: self.handoffs, task_id, lambda: driven.listed_as or "") if task_id else []
        apart = self._goal_task(driven.key) and self.coordinator.apart(*role)
        if self._goal_task(driven.key) and (apart or self.coordinator.others(role[0])):
            more = [self.coordinator.tell_tool(driven.key)]
        if task_id or self._goal_task(driven.key) and (apart or not claude):
            driven.always_yours = workers_mod.delivery
        if self._goal_task(driven.key) and not claude:
            driven.goes_ahead = lambda tool, given: (workers_mod.plain(tool, given)
                                                     and self.coordinator.may_deliver(driven.key))
        driven.toolset = paused_mod.toolset(
            lambda: self._paused_for_claude(driven.key), self._conversation_of,
            lambda key: self._start_for(driven, key), hand_over=hand_over, more=more,
            by=self._program_of(provider.id), talk=self._talk(lambda: driven.key, provider.id))

    @staticmethod
    def _program_of(provider: str) -> paused_mod.Program:
        found = providers.get(provider)
        return paused_mod.CLAUDE if provider == providers.CLAUDE else paused_mod.Program(found.name, found.speaker, id=provider)

    def _talk(self, key: Callable[[], str], provider: str, goal_id: str = "") -> paused_mod.Talk | None:
        """How the session at `key` messages your others of its program that agentlens runs; None for Claude Code's, which
        do by themselves. `goal_id`: the goal it leads, whose own sessions it messages with message_task."""
        if provider == providers.CLAUDE:
            return None
        name = providers.get(provider).name

        def running() -> list[paused_mod.Paused]:
            return [paused_mod.Paused(d.key, d.known_as or d.title, d.title, d.cwd, d.worktree, doing=
                                      "at work" if d.state in BUSY else "waiting")
                    for d in self.driven.values() if d.provider == provider and d.key != key() and d.connected and d.title
                    and d.session_id not in self.config.hidden_sessions] + [
                paused_mod.Paused(s.session_id, s.title, s.title, s.cwd, s.worktree, doing=f"not run by agentlens; {s.state}",
                                  when=f"It gets it between turns, in the {name} that has it open, or once one has.")
                for s in self._outside(provider)]

        def send(to: str, text: str) -> str | Awaitable[str]:
            sender = self.driven.get(key())
            if sender is None:
                return "This session was closed."
            if to not in self.driven:
                return self._pass_on(sender, to, text)
            note = peers_mod.note(sender.engine.name, sender.title or "a session")
            return "" if self._send_from(to, text, note, peers_mod.TAG) else "That session has closed."

        def refused(to: str) -> str:
            role = self.coordinator.role(to)
            own = goal_id and role is not None and role[0].id == goal_id and role[1] is not None
            return f"That's task {role[1].id}, one of your own: use message_task." if own else ""

        return paused_mod.Talk(running, send, refused)

    def _outside(self, provider: str) -> list[LiveSession]:
        """A program's sessions on the wall that agentlens doesn't run, where that program can be given a message for one."""
        source = self.sources.get(provider)
        if source is None or source.reader is None or not source.reader.passes_on:
            return []
        here = {d.listed_as for d in self.driven.values() if d.listed_as}
        return [s for s in source.sessions if s.title and s.session_id not in here
                and s.session_id not in self.config.hidden_sessions]

    async def _pass_on(self, sender: DrivenSession, to: str, text: str) -> str:
        """A message from a session here to one of its program's that agentlens doesn't run. Why it couldn't, empty if it
        could. What that one replies comes back to the sender (_take_replies)."""
        if not any(s.session_id == to for s in self._outside(sender.provider)):
            return "That session has closed."
        note, now = peers_mod.note(sender.engine.name, sender.title or "a session", replies=True), datetime.now(timezone.utc)
        try:
            await asyncio.to_thread(self._reader(sender.provider).pass_on, providers.native_id(sender.provider, to),
                                    f"{text}\n\n{note}")
        except RuntimeError as e:
            return f"{sender.engine.name} didn't take it: {e}"
        self._waiting_for.setdefault(to, []).append(peers_mod.Waiting(sender.key, text, now))
        return ""

    def _take_replies(self, sessions: list[LiveSession]) -> None:
        """What sessions agentlens doesn't run replied to those here that messaged them, now that their turn has ended."""
        for s in sessions:
            if s.session_id not in self._waiting_for or s.state in BUSY:
                continue
            left = []
            for waiting in self._waiting_for.pop(s.session_id):
                asker = self.driven.get(waiting.asker)
                if asker is None or asker.provider != s.provider:
                    continue  # closed meanwhile
                if (reply := peers_mod.replied(waiting, s.feed)) is None:
                    left.append(waiting)
                elif reply:
                    self._send_from(waiting.asker, reply, peers_mod.note(asker.engine.name, s.title), peers_mod.TAG)
            if left:
                self._waiting_for[s.session_id] = left

    def _use_lead_tools(self, driven: DrivenSession, goal: coordinator_mod.Goal) -> None:
        """What a goal's lead's program starts with: the board's tools, and what it's held to. Claude Code's options say
        that; another program's engine sees to it."""
        driven.toolset = self.coordinator.lead_tools(goal)
        if driven.provider == providers.CLAUDE:
            driven.options_extra = self.coordinator.lead_options(goal)
        else:
            driven.reads_only, driven.ends_turn = True, frozenset({coordinator_mod.ASK_YOU})

    async def _tools_server(self, driven: DrivenSession) -> dict | None:
        """The MCP server that a session's program starts for the tools agentlens gives it, with a token for this run
        of it: the one before is no good any more. None if it has none, or nothing here listens (agentlens.link)."""
        if driven.toolset is None or not self.serve_link:
            return None
        with contextlib.suppress(asyncio.TimeoutError):  # a pane you reopen can start before it does
            await asyncio.wait_for(self._link_tried.wait(), LINK_SECONDS)
        if self.link is None:
            return None
        driven.tools_token = secrets.token_urlsafe(24)
        return session_tools.server(self.link.port, driven.tools_token)

    def _tools_for(self, token: str) -> session_tools.Toolset | None:
        """The tools of the session whose token that is, while it's open here; None if it's no session's."""
        return next((d.toolset for d in self.driven.values() if d.tools_token
                     and hmac.compare_digest(d.tools_token.encode(), token.encode())), None)

    async def _may_run(self, token: str, call: dict) -> str:
        """Why a tool call of the session whose token that is may not run, empty if it may: its engine asks you, if it's
        yours to allow (workers.delivery)."""
        driven = next((d for d in self.driven.values() if d.tools_token
                       and hmac.compare_digest(d.tools_token.encode(), token.encode())), None)
        return "agentlens has closed this session." if driven is None else await driven.engine.may_run(driven, call)

    def _names_of(self, key: str) -> list[str]:
        """What another session's Claude can call the session at `key` to message it."""
        driven = self.driven.get(key)
        return [n for n in (driven.known_as, driven.title, driven.listed_as) if n] if driven is not None else []

    def _paused_tools_for_lead(self, goal_id: str) -> list:
        """A goal's lead's tools for your sessions paused here. Not for its own tasks': message_task starts those."""
        def lead() -> str:
            return self.coordinator.lead_keys.get(goal_id, "")

        def paused() -> list[paused_mod.Paused]:
            return [p for p in self._paused_for_claude(lead())
                    if (role := self.coordinator.role(p.key)) is None or role[0].id != goal_id]

        async def start(key: str) -> tuple[bool, str]:
            by = self.driven.get(lead())
            return await self._start_for(by, key) if by is not None else (False, "this goal's lead was closed")

        goal = self.coordinator.goals.get(goal_id)
        program = goal.program if goal is not None else providers.CLAUDE
        return paused_mod.tools(paused, self._conversation_of, start, self._program_of(program),
                                self._talk(lead, program, goal_id))

    def _engine(self, provider: str) -> Any:
        """What runs a session of a program besides Claude Code (agentlens.engines)."""
        given = {"client_factory": self.client_factories[provider]} if provider in self.client_factories else {}
        return engines_mod.make(provider, program=self.config.program(provider), **given)

    def _read_past(self, driven: DrivenSession) -> None:
        """Fill in a pane that continues another program's session with its conversation so far, as the wall
        shows it, once it's read."""
        if self.config.shows(driven.provider):
            self._load_past(driven, self._reader(driven.provider), len(driven.events))

    @work(thread=True, group="saved-past", exclusive=False)
    def _load_past(self, driven: DrivenSession, reader: Reader, shown: int) -> None:
        """`shown`: how much of it the pane has already, from the wall, which this takes the place of."""
        try:
            reading = reader.conversation(providers.native_id(driven.provider, driven.resume or ""))
        except RuntimeError as e:
            self.call_from_thread(driven._note, f"agentlens couldn't read this session's conversation so far: {e}",
                                  "error")
            return
        if self.is_running:
            self.call_from_thread(self._past_read, driven, reading, shown)

    def _past_read(self, driven: DrivenSession, reading: Any, shown: int) -> None:
        if self.driven.get(driven.key) is not driven:
            return  # closed meanwhile
        driven.events[:shown] = list(reading.feed)  # before what's happened in the pane since, if anything has
        if driven.parked and reading.feed:
            driven.since = reading.feed[-1].at
        session = reading.session
        if session.title and session.title != "(untitled)" and not driven.titled:
            driven.title = name_apart(session.title, self._names_besides(driven.key))
        driven.on_change(driven)

    def _names_besides(self, key: str) -> list[str]:
        """The titles and names your sessions but the one at `key` go by: those the wall shows them under,
        and those Claude Code lists them by and messages them by."""
        own = self.driven[key].listed_as if key in self.driven else None
        names = [n for d in self.driven.values() if d.key != key for n in (d.known_as, d.title)]
        names += [n for s in self._monitored if s.session_id != own for n in (s.name, s.title)]
        return [n for n in names if n and n != "(untitled)"]

    def _name_apart(self, driven: DrivenSession) -> None:
        """A session that comes back under a title another of yours goes by gets it with a number after it; under
        a name another goes by, it takes its title as its name when it starts. The one here first keeps theirs.
        Before agentlens made sure the title Claude Code gives one is no other's, a session about another one
        could get that one's ("what was the parser session doing?")."""
        taken = self._names_besides(driven.key)
        if driven.title:
            driven.title = name_apart(driven.title, taken)
        if driven.known_as and name_apart(driven.known_as, taken) != driven.known_as:
            driven.title, driven.known_as = driven.title or name_apart(driven.known_as, taken), ""

    def _past(self, session_id: str) -> tuple[Session | None, list[Event]]:
        """The session and its conversation so far, from its transcript, so a resumed pane isn't
        blank and has the title Claude Code gave it."""
        path = next(iter(self.root.glob(f"*/{session_id}.jsonl")), None)
        if path is None:
            return None, []
        session, events = load_tail(path, TAIL_BYTES)
        return session, events.get("main", [])

    def _adopt_names(self, monitored: list[LiveSession]) -> None:
        """Claude Code titles the sessions agentlens runs (when asked: see DrivenSession._name),
        and lists them as open sessions: take their title and worktree from there, and keep the
        title for next launch."""
        listed = {s.session_id: s for s in monitored}
        for driven in self.driven.values():
            seen = listed.get(driven.session_id or "")
            if seen is None:
                continue
            driven.worktree = seen.worktree
            # A goal's lead goes by its goal's name: Claude Code titles it from what agentlens tells it.
            found = self.coordinator.role(driven.key)
            title = found[0].title if found and found[1] is None and found[0].title else seen.title
            if title and title != driven.title:
                driven.title = title
                if driven.remembered:
                    self._remember_entry(driven)
                    self._save_config()

    def _remember(self, driven: DrivenSession) -> None:
        if driven.cleared:
            # /clear started a new conversation in this pane: bring that one back next time.
            for old in driven.cleared:
                self.config.forget_driven(old)
                if space := self.config.unassign(old):
                    self.driven_space[driven.key] = space  # and keep it in the space you moved it to
            driven.cleared = []
            driven.remembered = False
            self._save_config()
        if driven.session_id and not driven.remembered:
            self._remember_entry(driven)
            driven.remembered = True
            self._save_config()
        elif driven.remembered and driven.provider != providers.CLAUDE:
            self._remember_entry(driven)  # its title, and its mode once you've approved its plan: kept if they changed
        elif driven.remembered and self.config.retitle_driven(driven.session_id or "", driven.title):
            self._save_config()  # saved under your first message, before Claude Code titled it

    def _remember_entry(self, driven: DrivenSession) -> None:
        if driven.provider != providers.CLAUDE:  # kept apart, where an agentlens from before doesn't look
            self.other_panes.remember(driven.session_id or "", driven.cwd, driven.title, driven.permission_mode,
                                      own_autopilot(driven) or "", driven.model or "", driven.provider)
            return
        self.config.remember_driven(driven.session_id or "", driven.cwd, driven.title, driven.permission_mode,
                                    own_autopilot(driven) or "", driven.model or "")

    def _restore_driven(self, monitored: list[LiveSession],
                        pasts: dict[str, tuple[Session | None, list[Event]]]) -> None:
        """Bring back last time's agentlens sessions, paused. One that's open elsewhere stays saved and
        comes back once it isn't: two clients mustn't share a session, but just after you quit, Claude
        Code can still list one that agentlens ran, and forgetting it then lost it for good."""
        open_elsewhere = {s.session_id for s in monitored}
        here = {d.session_id for d in self.driven.values()}
        first, self._restored = not self._restored, True
        waiting, forgot = set(), False
        for saved in list(self.config.driven_sessions):
            session_id, cwd = saved["session_id"], saved["cwd"]
            if session_id in here or not (first or session_id in self._waiting):
                continue  # here already (brought back from History, say), or not one still to restore
            if not Path(cwd).is_dir():
                self.config.forget_driven(session_id)
                forgot = True
            elif session_id in open_elsewhere:
                waiting.add(session_id)
            else:
                self.open_driven(cwd, resume=session_id, title=saved.get("title", ""),
                                 mode=saved.get("mode") or None, model=saved.get("model") or None, force=True,
                                 start=False, apply=False, focus=False,
                                 own_autopilot=saved.get("own_autopilot") or None, past=pasts.get(session_id))
        self._waiting = waiting
        if first or forgot:
            self._save_config()

    def _others_to_restore(self) -> list[dict]:
        """Last time's sessions of the programs besides Claude Code still to bring back, once agentlens runs that
        program's sessions: a saved one stays saved until it does. Each comes back once."""
        here = {d.session_id for d in self.driven.values()}
        return [saved for saved in self.other_panes.entries if self.config.drives(saved["provider"])
                and saved["session_id"] not in here and saved["session_id"] not in self._restored_others]

    def _restore_others(self, entries: list[dict]) -> None:
        """Bring them back, paused."""
        for saved in entries:
            session_id, cwd, provider = saved["session_id"], saved["cwd"], saved["provider"]
            if session_id in self._restored_others:
                continue  # in the file twice
            self._restored_others.add(session_id)
            if not Path(cwd).is_dir():
                self.other_panes.forget(session_id)
                continue
            self.open_driven(cwd, resume=session_id, title=saved["title"], mode=saved["mode"] or None,
                             model=saved["model"] or None, force=True, start=False, apply=False, focus=False,
                             own_autopilot=saved["own_autopilot"] or None, provider=provider)

    def _driven_live(self, driven: DrivenSession, now: datetime) -> LiveSession:
        live = as_live(driven, now)
        if driven.provider != providers.CLAUDE:
            # What its program has saved of it, as the wall reads that program's: the files it changed.
            read = next((s for s in self.sources[driven.provider].sessions if s.session_id == driven.listed_as), None)
            live.changes = read.changes if read is not None else []
            if read is not None:
                live.subagents, live.past_subagents = read.subagents, read.past_subagents
                live.main_spans = read.main_spans
                if live.context_tokens is None:  # it says once it runs: until then, as saved
                    live.context_tokens, live.context_window = read.context_tokens, read.context_window
                live.context_window = live.context_window or read.context_window
            return live
        tail = self._driven_tails.get(driven.session_id or "")
        live.subagents, live.past_subagents = subagent_lists(tail, now)
        live.main_spans = tail.main.spans if tail else []
        live.changes = file_changes(tail)
        set_context(live, tail)
        return live

    def _focus_key(self, key: str) -> None:
        for pane in self._wall_panes():
            if pane.session_id == key:
                pane.focus()
                self.enlarge(key)

    def _driven_changed(self, driven: DrivenSession) -> None:
        if driven.just_said:
            driven.just_said = False
            self._show_now(driven.key)
        else:
            self._mark_dirty(driven.key)
        if driven.state == FAILED:
            self.call_later(self.exchanges.left, driven.key, "couldn't start")
        if driven.state == FAILED and self._handed_over(driven.key):
            self.call_later(self._task_never_started, driven)
        elif driven.state == FAILED and driven.provider != providers.CLAUDE and self._goal_task(driven.key):
            self.call_later(self.coordinator.never_started, driven.key,
                            driven.error or f"{driven.engine.name} couldn't start")

    def _mark_dirty(self, key: str) -> None:
        """Show a change to a session agentlens runs: on the next frame if nothing was shown just
        now (your message, an answered prompt), else with the next batch, so a streaming reply
        repaints a few times a second rather than on every word."""
        self._dirty.add(key)
        if self._flush_timer is None:
            wait = max(0.001, self._last_flush + FLUSH_SECONDS - time.monotonic())  # Textual's timers need > 0
            self._flush_timer = self.set_timer(wait, self._flush_when_due)

    def _show_now(self, key: str) -> None:
        """Show what you just did in a session agentlens runs, a message or an answer, without waiting for the next
        batch. Only that session: the others streaming are in the batch."""
        self._dirty.add(key)
        if not self._at_once:
            self.call_next(self._flush_at_once)
        self._at_once.add(key)

    def _flush_at_once(self) -> None:
        keys, self._at_once = self._at_once & self._dirty, set()
        if keys and self.is_running:
            self._dirty -= keys
            self._paint_driven(keys, time.monotonic())

    def _flush_when_due(self) -> None:
        self._flush_timer = None
        self._flush_driven()

    def _flush_driven(self) -> None:
        if self._flush_timer is not None:  # called directly, ahead of the timer
            self._flush_timer.stop()
            self._flush_timer = None
        clock = self._last_flush = time.monotonic()
        if not self._dirty or not self.is_running:  # not while quitting: the screens may be gone
            return
        # The session you're on repaints every time. With many replies streaming at once, the
        # others repaint less often, so the wall keeps answering keys; a change of state (a
        # question, a permission prompt) still shows at once.
        looking_at = self.screen.session_id if isinstance(self.screen, ZoomScreen) else self._last_key
        others_every = FLUSH_SECONDS * max(1.0, len(self._dirty) / STREAMING_PANES)
        keys = {key for key in self._dirty
                if key in (looking_at, self._large) or clock - self._painted.get(key, 0.0) >= others_every
                or key not in self.driven or self.driven[key].state != getattr(self.sessions.get(key), "state", None)}
        self._dirty -= keys
        if self._dirty:
            self._flush_timer = self.set_timer(FLUSH_SECONDS, self._flush_when_due)
        self._paint_driven(keys, clock)

    def _paint_driven(self, keys: set[str], clock: float) -> None:
        """Show these sessions as they are now, wherever they're on screen."""
        for key in keys:
            self._painted[key] = clock
        now = datetime.now(timezone.utc)
        panes = {p.session_id: p for p in self._wall_panes()}
        for key in keys:
            driven = self.driven.get(key)
            if driven is None:
                continue
            live = self._driven_live(driven, now)
            self._remember(driven)
            self.coordinator.got_id(key, driven.session_id or "")
            self.coordinator.got_title(key, live.title)
            if driven.catalog is not None and driven.provider == providers.CLAUDE:
                self._take_catalog(driven.catalog)
            elif driven.catalog is not None and not driven.reads_only and self.catalogs.get(driven.provider) != driven.catalog:
                self.catalogs[driven.provider] = driven.catalog
                commands_mod.save_cached(driven.catalog, commands_mod.cache_path(driven.provider))
            if key in self.driven_space and driven.session_id:
                # Remember a hand-picked space once Claude Code has given the session its id.
                space = self.driven_space.pop(key)
                self.config.assign(driven.session_id, space)
                self._save_config()
            if key in panes:
                panes[key].show(live, now)
            self.sessions[key] = live
            self._notify_if_needed(live)
            if isinstance(self.screen, ZoomScreen) and self.screen.session_id == key:
                self.screen.show(live, now)
        self._goal_panes_changed(keys, panes)
        self._update_sidebar()
        self._watch_cards()
        self._batch_check()
        self._summary()
        self._rearrange()

    def _focused_driven(self, strict: bool = False) -> DrivenSession | None:
        session = self._focused_session(strict)
        return self.driven.get(session.session_id) if session else None

    def typeable(self, key: str) -> DrivenSession | RemoteDriven | NotHereYet | None:
        """The session at `key` if you can type into it: one agentlens runs here, one another machine's runs, or one
        it only reads so far, which what you send continues here."""
        driven = self.driven.get(key)
        if driven is not None:
            return driven
        machine = self.machine_of(key)
        if machine is not None:
            return machine.driven.get(key)
        provider = providers.of(key)
        if provider == providers.CLAUDE or not self.config.drives(provider) or (read := self._read_only(key)) is None \
                or read.kind == "background":  # o brings that one here first
            return None
        return self._not_here.setdefault(key, NotHereYet(key, provider))

    def _read_only(self, key: str) -> LiveSession | None:
        """Another provider's session as the wall reads it, whether or not agentlens runs it too."""
        source = self.sources.get(providers.of(key))
        return next((s for s in source.sessions if s.session_id == key), None) if source is not None else None

    def continue_here(self, key: str) -> DrivenSession | None:
        """Run a session here that the wall only reads so far, in the pane it has, paused until it's sent something.
        None if it can't be: you're told why."""
        session = self._read_only(key)
        if session is None:
            return None
        images = self._not_here[key].images if key in self._not_here else []
        driven = self.open_driven(session.cwd, resume=key, title=session.title, provider=session.provider, start=False,
                                  focus=False, on_wall=session)
        if driven is not None:
            driven.images = images
            self._not_here.pop(key, None)
        return driven

    def machine_of(self, key: str) -> remote_mod.RemoteMachine | None:
        """The machine a session is on, if it's another one."""
        return next((m for m in self.machines.values() if m.owns(key)), None)

    # A goal as the wall shows it: this machine's coordinator's, or another machine's, read from what that machine's
    # sessions say of it (remote.RemoteMachine.goal_role and the rest). Another machine's goal goes by a key of this
    # wall's own, as its sessions do, so machine_of finds a goal's machine as it finds a session's.

    def goal_role(self, key: str) -> tuple[coordinator_mod.Goal, coordinator_mod.Task | None] | None:
        """The goal the session at `key` is the lead (no task) or a task of, whichever machine's coordinator leads it."""
        machine = self.machine_of(key)
        return machine.goal_role(key) if machine is not None else self.coordinator.role(key)

    def goal_label(self, key: str) -> str:
        """For the pane's border: what the session is in its goal, as its own machine's wall says it."""
        machine = self.machine_of(key)
        return machine.goal_label(key) if machine is not None else self.coordinator.label(key)

    def goal_has_lead(self, goal: coordinator_mod.Goal) -> bool:
        """Whether a lead runs it: another machine's goal has, as that machine sends only those (_link_goal)."""
        return self.machine_of(goal.id) is not None or self.coordinator.has_lead(goal)

    def goal_lead_key(self, goal: coordinator_mod.Goal) -> str:
        machine = self.machine_of(goal.id)
        return machine.goal_lead(goal.id) if machine is not None else self.coordinator.lead_keys.get(goal.id, "")

    def goal_key_of(self, goal: coordinator_mod.Goal, task: coordinator_mod.Task) -> str:
        machine = self.machine_of(goal.id)
        return machine.goal_key_of(goal.id, task.id) if machine is not None else self.coordinator.key_of(goal, task)

    def all_goals(self) -> dict[str, coordinator_mod.Goal]:
        """This machine's coordinator's goals, then each other machine's that has a session on the wall (goal_views)."""
        goals = dict(self.coordinator.goals)
        for machine in self.machines.values():
            goals.update(machine.goals)
        return goals

    def driven_has_request(self, key: str) -> bool:
        driven = self.typeable(key)
        return driven is not None and driven.pending is not None

    def answer_request(self, key: str, number: int) -> None:
        driven = self.typeable(key)
        p = driven.pending if driven else None
        if p is None:
            return
        if isinstance(driven, RemoteDriven):
            if p.kind == "plan" and number == 3:
                self.action_compose()  # type what should change; Enter sends it
            elif not driven.tell("answer", number=number):
                self._unreachable(driven)
            return
        if self._answer(driven, number):
            self.action_compose()  # type what should change; Enter sends it
        self._show_now(key)

    @staticmethod
    def _answer(driven: DrivenSession, number: int) -> bool:
        """Answer what the session asks with a number, as 1, 2 and 3 do: True for a plan's 3, keep planning,
        which then takes what should change."""
        p = driven.pending
        if p is None:
            return False
        if p.kind == "permission":
            if number == 1:
                driven.allow()
            elif number == 2:
                driven.allow(always=True)
            elif number == 3:
                driven.deny()
        elif p.kind == "question":
            driven.choose(number)
        elif p.kind == "plan":
            if number == 1:
                driven.approve_plan()
            return number == 3
        return False

    def composer_submit(self, key: str, text: str) -> None:
        driven = self.typeable(key)
        if driven is None:
            return
        p = driven.pending
        local = commands_mod.local_command(text)
        if p is None and local is not None:
            # Commands that mean something else here than in a terminal: agentlens does them.
            if local.name == "usage":
                self.action_usage(driven.provider)
            elif local.name == "exit":
                if isinstance(driven, NotHereYet):
                    self.action_end_session()  # asks first: it only comes off the wall
                else:
                    self._close_driven(driven)
            return
        self._to_end(key)
        if isinstance(driven, RemoteDriven):
            images = [] if text.strip().startswith("/") or p is not None else list(driven.images)
            if p is None and not (text.strip() or images):
                return
            if driven.tell("send", text=text, images=[remote_mod.encode_image(i) for i in images]):
                if images:
                    driven.images = []
                    self._repaint_pane(key)
            else:
                self._unreachable(driven)
            return
        if isinstance(driven, NotHereYet):
            if not (text.strip() or driven.images):
                return
            driven = self.continue_here(key)
            if driven is None:
                self._give_back(key, text)
                return
        self._submit(driven, text)
        self._show_now(key)

    def _to_end(self, key: str) -> None:
        """The end of its conversation, where what you send shows, if you had scrolled up or selected text in it: a
        conversation keeps still under a selection."""
        for composer in self.screen.query(Composer):
            if composer.key == key:
                whole = self.screen if isinstance(self.screen, ZoomScreen) else composer.parent
                for feed in whole.query(Feed):
                    if any(text.text_selection is not None for text in feed.query(Selectable)):
                        self.screen.clear_selection()
                    feed.to_end()

    def _give_back(self, key: str, text: str) -> None:
        """What you typed, in its box again: it couldn't be sent."""
        for composer in self.screen.query(Composer):
            if composer.key == key:
                composer.query_one(ComposerInput).value = text

    def _submit(self, driven: DrivenSession, text: str, images: list[PastedImage] | None = None) -> None:
        """What you typed in a session's box, sent: your message, or your answer to what it asks.
        `images`: the ones to go with it, instead of those pasted into its box here."""
        p = driven.pending
        if p is None:
            if text.strip() or driven.images or images:
                mentioned = [] if text.strip().startswith("/") else mentions_in(text, self.mentionable(driven.key))
                asleep = [self.driven[m.key] for m in mentioned if m.key in self.driven]
                first = asyncio.ensure_future(self._wake(asleep, driven)) if asleep else None
                note = mention_note(mentioned, driven.engine.name,
                                    "" if driven.provider == providers.CLAUDE else peers_mod.MESSAGE)
                self.run_worker(driven.send(text, note, first, images=images), group="driven", exclusive=False)
        elif p.kind == "question":
            driven.answer(text)
        elif p.kind == "plan":
            driven.deny(text.strip() or "Keep planning.")
        else:
            driven.deny(text.strip())

    def _unreachable(self, driven: RemoteDriven) -> None:
        machine = driven.machine
        self.notify(f"{machine.name} isn't connected just now, so that didn't go. agentlens is trying again.",
                    title="Not sent", severity="warning", timeout=6)

    def _repaint_pane(self, key: str) -> None:
        for pane in self._wall_panes():
            if pane.session_id == key:
                pane.paint()
        for screen in self.screen_stack:
            if isinstance(screen, ZoomScreen) and screen.session_id == key and key in self.sessions:
                screen.show(self.sessions[key], datetime.now(timezone.utc))

    def paste_image(self, key: str, otherwise: Callable[[], None] | None = None) -> None:
        """Take the image on the clipboard into a session's box, for its next message. With
        nothing there, `otherwise` runs (Ctrl+V's text paste), or you're told why not."""
        driven = self.typeable(key)
        if isinstance(driven, (RemoteDriven, NotHereYet)):
            self.paste_image_onto(driven.images, otherwise, then=lambda: self._repaint_pane(key))
        elif driven is not None:
            self.paste_image_onto(driven.images, otherwise, then=lambda: self._mark_dirty(driven.key))

    def paste_image_onto(self, images: list, otherwise: Callable[[], None] | None = None,
                         then: Callable[[], None] = lambda: None) -> None:
        """Add the image on the clipboard to `images` and call `then`; as paste_image when there's none."""
        self.run_worker(self._paste_image(images, otherwise, then), group="paste", exclusive=True)

    async def _paste_image(self, images: list, otherwise: Callable[[], None] | None,
                           then: Callable[[], None]) -> None:
        try:
            image = await asyncio.to_thread(clipboard.paste_image)
        except clipboard.NoImage as e:
            if otherwise is not None:
                otherwise()
            else:
                self.notify(str(e), title="No image to paste", timeout=5)
            return
        images.append(image)
        then()

    def drop_image(self, key: str) -> bool:
        """Backspace in an empty box: take the last pasted image off. False if there was none."""
        driven = self.typeable(key)
        if driven is None or not driven.images:
            return False
        driven.images.pop()
        if isinstance(driven, (RemoteDriven, NotHereYet)):
            self._repaint_pane(key)
        else:
            self._mark_dirty(key)
        return True

    async def _wake(self, asleep: list[DrivenSession], by: DrivenSession) -> None:
        """Start the paused sessions a message names, under their names, before Claude reads it, so it
        can message them. They have nothing to do yet, so they don't count as needing you."""
        why = f"ready · started so {by.title} can message it" if by.title else "ready · started for another session"
        await asyncio.gather(*(d.wake(why) for d in asleep), return_exceptions=True)
        now = datetime.now(timezone.utc)
        for d in asleep:
            self.mark_read(as_live(d, now))

    def _paused_besides(self, key: str) -> list[DrivenSession]:
        """Your sessions paused here but the one at `key`, since you last quit agentlens or since Claude Code
        stopped under them: Claude Code doesn't list them, as they aren't running, so nothing can message one
        until it starts. Those with a name to start under (the one Claude Code has saved for it, or if none, its
        title, which it takes as it starts), and that you haven't hidden."""
        hidden = {*self.config.hidden_sessions, *self._closing_sessions}
        listed = {s.session_id for s in self._monitored}
        provider = self.driven[key].provider if key in self.driven else providers.of(key)
        return [d for d in self.driven.values()  # its own program's: no other's model reads what was said in them
                if d.key != key and d.parked and (d.known_as or d.title) and d.session_id not in hidden | listed
                and d.provider == provider]

    def _paused_for_claude(self, key: str) -> list[paused_mod.Paused]:
        """The paused sessions the session at `key` can find with its tools for them: those its own program runs."""
        return [paused_mod.Paused(d.key, d.known_as or d.title, d.title or d.known_as, d.cwd, d.worktree,
                                  d.events[-1].at if d.events else None) for d in self._paused_besides(key)]

    def _conversation_of(self, key: str) -> list[Event]:
        driven = self.driven.get(key)
        return list(driven.events) if driven is not None else []

    async def _start_for(self, by: DrivenSession, key: str) -> tuple[bool, str]:
        """Start a paused session for `by`, whose model asked to message it, as a message naming it does:
        whether it could, with the name it runs under, or why not."""
        driven = self.driven.get(key)
        if driven is None:
            return False, "it was closed"
        await self._wake([driven], by)
        if not driven.connected:
            return False, driven.detail or f"{driven.engine.name} didn't start for it"
        return True, driven.known_as or driven.title

    def mentionable(self, key: str) -> list[Mention]:
        """The sessions a session's box can name with @: your others that Claude Code lists, which are
        the ones it can message, and the ones paused here, which a message naming them starts. As the
        wall calls them and in its order. None for another machine's: these aren't its. Another program's has
        its own program's, those agentlens runs (_others_of_its)."""
        driven = self.driven.get(key)
        if self.machine_of(key) is not None:
            return []
        if (provider := driven.provider if driven is not None else providers.of(key)) != providers.CLAUDE:
            return self._others_of_its(key, provider) if self.can_mention(key) else []
        own = driven.listed_as if driven is not None else None
        ran_here = {d.listed_as: d for d in self.driven.values() if d.listed_as}
        hidden = {*self.config.hidden_sessions, *self._closing_sessions}
        now = datetime.now(timezone.utc)
        found = []
        for s in self._monitored:
            if s.session_id == own or s.session_id in hidden:
                continue
            d = ran_here.get(s.session_id)
            title = (d.title if d is not None else s.title) or s.name
            where = " · ".join(part for part in (s.project, s.worktree) if part)
            state = d.state if d is not None else s.state
            found.append((s.started or now, s.name, Mention(s.name, title, where, state)))
        for d in self._paused_besides(key):
            name = d.known_as or d.title
            where = " · ".join(part for part in (Path(d.cwd).name, d.worktree) if part)
            found.append((d.started, name, Mention(name, d.title or name, where, "paused · your message starts it",
                                                   d.key)))
        return [m for *_, m in sorted(found, key=lambda f: f[:2])]

    def can_mention(self, key: str) -> bool:
        """Whether @ in the box of another program's session here names its others: agentlens gives those it runs the
        tool that messages them, and can't where nothing of it listens (agentlens.link)."""
        driven = self.driven.get(key)
        provider = driven.provider if driven is not None else providers.of(key)
        return (self.machine_of(key) is None and not self.provider_of(provider).missing(providers.PEERS)
                and not (self._link_tried.is_set() and self.link is None))

    def _others_of_its(self, key: str, provider: str) -> list[Mention]:
        """For @ in another program's session: those its own tool can message, here or outside agentlens, and those paused
        here."""
        running = {p.key for p in self._talk(lambda: key, provider).running()}
        paused = {d.key for d in self._paused_besides(key)}
        found = [d for d in self.driven.values() if d.key in running | paused and d.title]
        outside = self._outside(provider)
        titles = Counter(s.title.casefold() for s in (*found, *outside))
        now = datetime.now(timezone.utc)

        def mention(s: DrivenSession | LiveSession, key: str, state: str, starts: bool = False) -> tuple[datetime, Mention]:
            where = " · ".join(part for part in (Path(s.cwd).name, s.worktree) if part)
            return s.started or now, Mention(s.title, s.title, where, state, key if starts else "",
                                             key if titles[s.title.casefold()] > 1 else "")

        listed = [mention(d, d.key, "paused · your message starts it" if d.key in paused else d.state, d.key in paused)
                  for d in found] + [mention(s, s.session_id, s.state) for s in outside if s.session_id != key]
        return [m for _, m in sorted(listed, key=lambda each: each[0])]

    def _take_catalog(self, catalog: commands_mod.Catalog) -> None:
        """A list of models and slash commands from a Claude Code: the app's, for the new-session dialog and boxes
        whose session hasn't started, if that Claude Code started after the one the app's list came from. One that
        started before Claude Code was updated still offers only the models from before it."""
        if catalog.read_at <= self.catalog.read_at:
            return
        self.catalog = catalog
        commands_mod.save_cached(catalog)
        for screen in self.screen_stack:
            if isinstance(screen, NewSessionScreen):
                screen.offer_models(catalog.models)

    @work(group="claude-version")
    async def _check_claude_code(self) -> None:
        """If the Claude Code agentlens starts sessions on isn't the one the app's list came from (it has updated
        itself, you've updated it or picked another in the settings), read the list from it: until a session
        starts on it, nothing else would tell agentlens about a model it offers now. Once a version a launch."""
        claude = self._claude()
        version = await asyncio.to_thread(commands_mod.installed_version, claude)
        if not version or version in (self.catalog.version, self._asked_claude):
            return
        self._asked_claude = version
        if (catalog := await read_catalog(claude, self.client_factory)) is not None:
            self._take_catalog(catalog)

    def command_catalog(self, key: str) -> commands_mod.Catalog:
        """The slash commands for a session's box: its own program's list once it has started, until then the one that
        program gave last."""
        driven = self.typeable(key)
        if driven is not None and getattr(driven, "provider", providers.CLAUDE) != providers.CLAUDE \
                and driven.catalog is None:
            if driven.provider not in self.catalogs:
                self.catalogs[driven.provider] = commands_mod.load_cached(commands_mod.cache_path(driven.provider))
            return self.catalogs[driven.provider].with_local()
        catalog = driven.catalog if driven is not None and driven.catalog is not None else self.catalog
        return catalog.with_local()

    def _focused_typeable(self, strict: bool = False) -> DrivenSession | RemoteDriven | NotHereYet | None:
        session = self._focused_session(strict)
        return self.typeable(session.session_id) if session else None

    def action_choose(self, number: int) -> None:
        driven = self._focused_typeable()
        if driven is not None:
            self.answer_request(driven.key, number)

    def action_compose(self) -> None:
        driven = self._focused_typeable()
        if driven is None:
            return
        if self._following is not None:
            self._follow()  # its box shows once the wall has caught up with you
        scope = self.screen if isinstance(self.screen, ZoomScreen) else self
        for composer in scope.query(Composer):
            if composer.key == driven.key:
                if scope is self and self.enlarge(driven.key):
                    self.call_after_refresh(composer.focus_input)  # its box shows once it's the large one
                else:
                    composer.focus_input()
                return

    def action_interrupt(self) -> None:
        driven = self._focused_typeable()
        if isinstance(driven, RemoteDriven):
            if not driven.tell("interrupt"):
                self._unreachable(driven)
        elif isinstance(driven, DrivenSession):
            self.run_worker(driven.interrupt(), group="driven", exclusive=False)

    # Ending, detaching, bringing back ------------------------------------------------------

    def _claude(self) -> str | None:
        return self.config.cli_path or shutil.which("claude")

    def action_end_session(self) -> None:
        """Close a session you're done with, like closing a chat in your editor. Conversations stay in
        History. A session agentlens runs ends; a background one stops; one open in a terminal or
        an editor is hidden from the wall (it stays open there). It always asks first: one stray
        key would do it."""
        session = self._focused_session()
        if session is None:
            return
        if session.machine:
            self._end_elsewhere(session)
            return
        driven = self.driven.get(session.session_id)
        if driven is not None and driven.provider != providers.CLAUDE:
            body = ((f"{driven.engine.speaker} is in the middle of a turn; closing stops it. "
                     if driven.state in BUSY else "")
                    + f"The conversation stays in History and in {driven.engine.name}: "
                      f"{keys_mod.name('bring-here')} in History continues it here.")
        elif driven is not None:
            body = (("Claude is in the middle of a turn; closing stops it. " if driven.state in BUSY else "")
                    + f"The conversation stays in History: {continue_keys()}.")
        elif session.kind == "background":
            body = (f"It stops working; the conversation is kept, and {keys_mod.name('bring-here')} brings it here "
                    f"or {keys_mod.name('attach')} opens it in {providers.get(session.provider).name}.")
        elif session.provider != providers.CLAUDE:
            body = (f"It stays in {providers.get(session.provider).name}; this only takes it off the wall. "
                    "Ctrl+P > Show hidden sessions brings it back.")
        else:
            body = ("It stays open in its terminal or editor; this only takes it off the wall. "
                    "Ctrl+P > Show hidden sessions brings it back.")

        def chosen(choice: str | None) -> None:
            if not choice:
                return
            if driven is not None:
                self.run_worker(self._end_driven(driven), group="driven", exclusive=False)
            elif session.kind == "background":
                self.run_worker(self._stop_background(session), group="driven", exclusive=False)
            else:
                self._hide_session(session)

        title = f"Close {session.label}?" if session.label else "Close this session?"
        self.push_screen(ChoiceScreen(title, body, {keys_mod.current("close"): "close it"}), chosen)

    def _hide_session(self, session: LiveSession, quiet: bool = False) -> None:
        self.config.hidden_sessions.append(session.session_id)
        self._save_config()
        self._apply(self._monitored, datetime.now(timezone.utc))
        if quiet:
            return
        where = ("open in its terminal or editor; close it there to end it" if session.provider == providers.CLAUDE
                 else f"in {providers.get(session.provider).name}")
        self.notify(f"It's still {where}. "
                    "Ctrl+P > Show hidden sessions brings it back here.", title="Hidden from the wall",
                    timeout=6)

    def _end_elsewhere(self, session: LiveSession) -> None:
        """Close another machine's session: one its agentlens runs ends there, as w ends one here; any other
        only comes off this wall, as it stays open there."""
        driven = self.typeable(session.session_id)
        if isinstance(driven, RemoteDriven):
            body = (("Claude is in the middle of a turn; closing stops it. " if driven.state in BUSY else "")
                    + f"It ends on {session.machine}, and the conversation stays in History there.")
        else:
            body = (f"It stays open on {session.machine}; this only takes it off this wall. "
                    "Ctrl+P > Show hidden sessions brings it back.")

        def chosen(choice: str | None) -> None:
            if not choice:
                return
            if isinstance(driven, RemoteDriven):
                if not driven.tell("close"):
                    self._unreachable(driven)
                return
            self.config.hidden_sessions.append(session.session_id)
            self._save_config()
            self._apply(self._monitored, datetime.now(timezone.utc))

        title = f"Close {session.label}?" if session.label else "Close this session?"
        self.push_screen(ChoiceScreen(title, body, {keys_mod.current("close"): "close it"}), chosen)

    def elsewhere(self, session: LiveSession, why: str) -> bool:
        """Whether the session is on another machine, where what you asked for can't reach: if so, you're
        told so, and why."""
        if not session.machine:
            return False
        self.notify(f"It's on {session.machine}: {why}", title=session.label or "Another machine's session",
                    timeout=5)
        return True

    def _close_driven(self, driven: DrivenSession | RemoteDriven) -> None:
        if isinstance(driven, RemoteDriven):
            session = self.sessions.get(driven.key)
            if session is not None:
                self._end_elsewhere(session)
            return
        if driven.state in BUSY:
            self.push_screen(
                ChoiceScreen("Close this session?", "Claude is in the middle of a turn; closing stops it. "
                             "The conversation stays in History.", {keys_mod.current("close"): "close it"}),
                lambda choice: choice and self.run_worker(self._end_driven(driven), group="driven",
                                                          exclusive=False))
        else:
            self.run_worker(self._end_driven(driven), group="driven", exclusive=False)

    def action_show_hidden(self) -> None:
        count = len(self.config.hidden_sessions)
        self.config.hidden_sessions = []
        self._save_config()
        self._apply(self._monitored, datetime.now(timezone.utc))
        self.notify(f"{count} hidden session{'s' if count != 1 else ''} back on the wall", timeout=3)

    async def _end_driven(self, driven: DrivenSession, quiet: bool = False, by_coordinator: bool = False) -> None:
        """`by_coordinator`: the coordinator closes it, its purpose served, which its lead's turn is under way for.
        Any other close (yours, or a detach) of one of a goal's sessions, it hears of."""
        if isinstance(self.screen, ZoomScreen) and self.screen.session_id == driven.key:
            self.pop_screen()
        # Off the wall right away: Claude Code can take a moment to shut down.
        listed = driven.listed_as
        if listed:
            self._closing_sessions[listed] = None
        self.driven.pop(driven.key, None)
        self._painted.pop(driven.key, None)
        if driven.provider != providers.CLAUDE:
            self.other_panes.forget(driven.session_id)
            # Its program still has it saved, and the wall reads what's saved there: without this it would come
            # straight back as a read-only pane, to be closed a second time.
            if driven.session_id and driven.session_id not in self.config.hidden_sessions:
                self.config.hidden_sessions.append(driven.session_id)
                self._save_config()
        else:
            self.config.forget_driven(driven.session_id)
            self._save_config()
        self.exchanges.left(driven.key, "was closed")
        if not by_coordinator:
            self.coordinator.left(driven.key, "was closed")
            self.coordinator.lead_closed(driven.key)
        self._apply(self._monitored, datetime.now(timezone.utc))
        if not quiet:
            self.notify(f"It's in History: {continue_keys()}.", title="Session closed", timeout=5)
        try:
            if driven.state in BUSY:
                await driven.interrupt()
            await driven.close()
        finally:
            if listed:
                self._closing_sessions[listed] = self._loads

    async def _stop_background(self, session: LiveSession) -> None:
        ok, output, *_ = await self._stop_its_run(session)
        if ok:
            if session.provider != providers.CLAUDE:
                self._hide_session(session, quiet=True)  # its program has it saved, and the wall reads what's saved there
            self.notify("The conversation is kept.", title=f"Stopped {session.label}", timeout=5)
        else:
            self.notify(output or "claude stop failed", title="Couldn't stop it", severity="error")
        self.action_refresh()

    async def _stop_its_run(self, session: LiveSession) -> tuple[bool, str, str, str]:
        """Stop a background session's run: whether it did, what was said, and the mode and model it ran with, where its
        program doesn't keep those itself."""
        if session.provider == providers.CLAUDE:
            return (*await asyncio.to_thread(stop_background, self._claude(), session.session_id, session.name,
                                             session.job_id), "", "")
        provider = self.provider_of(session.provider)
        try:
            return (True, "", *await asyncio.to_thread(provider.stop_background,
                                                       providers.native_id(session.provider, session.session_id)))
        except RuntimeError as e:
            return False, str(e), "", ""

    def action_detach(self) -> None:
        """Hand the session over to work on in the background, without agentlens (Claude Code's own service, or a Codex
        left running for it)."""
        driven = self._focused_driven()
        session = self._focused_session()
        if driven is None or session is not None and self._cant(session, providers.BACKGROUND):
            return
        if not driven.session_id:
            self.notify("This session hasn't started yet.", timeout=3)
            return
        if why := self._stays_here(driven):
            self.notify(why, title="It stays here", timeout=8)
            return
        working = driven.state in BUSY
        in_git = (Path(config_mod.repo_root(driven.cwd)) / ".git").exists()

        def chosen(result: dict | None) -> None:
            if not result:
                return
            if result["action"] == "trust":
                self.run_worker(self._trust_then_detach(driven, result["instruction"]), group="driven",
                                exclusive=False)
            else:
                self.run_worker(self._detach(driven, result["instruction"]), group="driven", exclusive=False)

        if driven.provider != providers.CLAUDE:
            self.push_screen(DetachScreen(driven.title, working, in_git, cwd=driven.cwd, program=driven.engine.name), chosen)
            return
        self.push_screen(DetachScreen(driven.title, working, in_git, cwd=driven.cwd,
                                      trust=folder_trust(driven.cwd), home=is_home(driven.cwd)), chosen)

    def _stays_here(self, driven: DrivenSession) -> str:
        """Why a session isn't to work on without agentlens; empty if it may. What holds one of another program's to asking
        you before each push, or a goal's lead to reading, is agentlens, which isn't there then."""
        if driven.provider == providers.CLAUDE:
            return ""
        if driven.reads_only:
            return "agentlens holds this goal's lead to reading, and can't once it's in the background."
        if driven.always_yours is not None:
            return "agentlens has each push in this task wait for your yes, and can't once it's in the background."
        return ""

    async def _trust_then_detach(self, driven: DrivenSession, instruction: str) -> None:
        """Open terminal Claude Code in the folder so you can accept its trust prompt, then detach."""
        self.notify("Accept the trust prompt, then type /exit to come back.", title="Trusting the folder",
                    timeout=6)
        self.handoff(None, driven.cwd)
        if folder_trust(driven.cwd):
            await self._detach(driven, instruction)
        else:
            self.notify("The folder still isn't trusted, so the session stays here.", title="Not detached",
                        severity="warning", timeout=8)

    async def _detach(self, driven: DrivenSession, instruction: str) -> bool:
        session_id, cwd, mode, title = driven.session_id, driven.cwd, driven.permission_mode, driven.title
        name = driven.known_as or title
        # Claude Code continues a session in place only if nothing else has it open.
        await self._end_driven(driven, quiet=True)
        if not instruction:
            self.notify(f"Continue it any time: History ({continue_keys(driven.provider)})"
                        + (" or your editor." if driven.provider == providers.CLAUDE else "."), title="Released", timeout=6)
            return True
        if driven.provider == providers.CLAUDE:
            ok, output = await asyncio.to_thread(background_resume, self._claude(), session_id, cwd, mode, instruction,
                                                 name=name)
        else:
            ok, output = await self._leave_working(driven, instruction)
        if ok:
            self.notify(output, title="Detached: it keeps working in the background", timeout=8)
        else:
            self.notify(output or f"{driven.engine.name} couldn't take it over.", title="Couldn't detach, so it stays here",
                        severity="error", timeout=15)
            self.open_driven(cwd, resume=session_id, title=title, mode=mode, model=driven.model, force=True,
                             own_autopilot=own_autopilot(driven), provider=driven.provider)
        self.action_refresh()
        return ok

    async def _leave_working(self, driven: DrivenSession, instruction: str) -> tuple[bool, str]:
        """Another program's session, closed here, works on in the background: whether it does, and what to tell you."""
        provider, key = self.provider_of(driven.provider), driven.session_id or ""
        try:
            await asyncio.to_thread(provider.to_background, self.config.program(driven.provider),
                                    providers.native_id(driven.provider, key), driven.cwd, instruction,
                                    driven.permission_mode, driven.model or "")
        except RuntimeError as e:
            return False, str(e)
        if key in self.config.hidden_sessions:  # closing it here took it off the wall: it's there as a background one
            self.config.hidden_sessions.remove(key)
            self._save_config()
        return True, (f"{keys_mod.name('attach')} opens it in {provider.name}, {keys_mod.name('bring-here')} brings it back.")

    def action_bring_here(self) -> None:
        """Take a background session back into agentlens so you can type into it here. Another program's that
        agentlens runs the sessions of, it continues here."""
        session = self._focused_session()
        if session is not None and self._continues_here(session):
            driven = self.continue_here(session.session_id)
            if driven is not None:  # what's typed in its box stays there
                self.run_worker(driven.wake(), group="driven", exclusive=False)
            return
        if session is None or session.kind != "background":
            return
        if self.elsewhere(session, "bring it into the agentlens there.") or self._cant(session, providers.BACKGROUND):
            return
        if session.state in UNDER_WAY:
            self.push_screen(
                ChoiceScreen("Bring it here?", "It's working in the background. Bringing it here stops it there, "
                             "and it carries on here where it left off.",
                             {keys_mod.current("bring-here"): "bring it here"}),
                lambda choice: choice and self.run_worker(self._bring_here(session), group="driven",
                                                          exclusive=False))
        else:
            self.run_worker(self._bring_here(session), group="driven", exclusive=False)

    async def _bring_here(self, session: LiveSession) -> None:
        # Stopping takes a few seconds and the new pane looks like the old one, so say what's happening.
        name = session.label
        # As it is now, not when you pressed the key: the dialog may have been open a while.
        working = self.sessions.get(session.session_id, session).state in UNDER_WAY
        self.notify("Stopping its background run, then opening it here…", title=f"Bringing {name} here", timeout=4)
        ok, output, mode, model = await self._stop_its_run(session)
        if not ok:
            self.notify(output or "claude stop failed", title=f"Couldn't bring {name} here", severity="error")
            return
        zoomed = isinstance(self.screen, ZoomScreen) and self.screen.session_id == session.session_id
        if zoomed:
            self.pop_screen()  # that pane is about to be replaced by the one agentlens runs
        # Stopped mid-turn, it would only wait here: what it was doing goes on instead.
        driven = self.open_driven(session.cwd, resume=session.session_id, title=session.title, force=True,
                                  prompt=CARRY_ON if working else "", provider=session.provider, mode=mode or None,
                                  model=model or None)
        if driven is None:
            return  # open_driven has said why
        carries_on = "It carries on where it left off. " if working else ""
        self.notify(f"{carries_on}Press {keys_mod.name('compose')} to type to it.", title=f"{name} is here now",
                    timeout=6)
        if zoomed:  # into this one by name, not into whichever pane has focus by then
            self.call_after_refresh(self._zoom_into, driven.key)

    def _zoom_into(self, key: str) -> None:
        if key in self.sessions and not isinstance(self.screen, ZoomScreen):
            self.push_screen(ZoomScreen(key))

    def action_new_session(self) -> None:
        if (name := self._viewed_machine()):
            self._new_remote_dialog(name)
        elif not self._needs_claude_code(or_others=True):
            self._new_dialog(goal=False)

    def _runs_others(self) -> list[str]:
        """The programs besides Claude Code whose sessions agentlens runs, as your settings have it."""
        return [p for p in self.config.others() if self.config.drives(p)]

    def _leads(self) -> list[str]:
        """The programs a goal's lead can run in, as your settings have it: Claude Code first, the one it is unless you
        pick another."""
        return [p for p in providers.PROVIDERS if self.config.drives(p) and not self.provider_of(p).missing(providers.LEAD)]

    def _viewed_machine(self) -> str:
        """The other machine whose space you're in, by name; empty in any other space, This PC's too."""
        return self.current_space.removeprefix(MACHINE_VIEW) if self.current_space.startswith(MACHINE_VIEW) else ""

    def _new_remote_dialog(self, name: str) -> None:
        """The dialog n opens in another machine's space: its agentlens starts the session, in a folder there."""
        machine = self.machines.get(name)
        why = machine.cannot_start() if machine is not None else f"{name} isn't among your machines any more."
        if machine is None or why:
            self.notify(why, title=f"Can't start a session on {name}", severity="warning", timeout=8)
            return

        def chosen(result: dict | None) -> None:
            if not result:
                return
            program = result.get("provider") or providers.CLAUDE
            self._keep_mode(program, result["mode"])
            self._save_config()
            had = set(machine.driven)
            if not machine.open_session(result["cwd"], result["prompt"], result["images"], result["mode"],
                                        result["model"], program):
                self.notify(f"agentlens lost {name} before it could ask. Try again once it's back.",
                            title=f"Can't start a session on {name}", severity="warning", timeout=8)
                return
            self._opening[name] = (had, time.monotonic())
            self.notify(f"It comes onto the wall here once it starts there, in {result['cwd']}.",
                        title=f"Starting a session on {name}", timeout=5)

        self.push_screen(NewSessionScreen(self._remote_session_folder(machine), self.config.default_mode,
                                          models=self.catalog.models, machine=name,
                                          runs=[p for p in machine.runs if p == providers.CLAUDE or self.config.shows(p)],
                                          modes={p: self.config.mode_for(p) for p in machine.runs if p != providers.CLAUDE},
                                          others={p: [commands_mod.Choice(m) for m in found]
                                                  for p, found in machine.models.items()}), chosen)
        self._check_claude_code()

    def _keep_mode(self, program: str, mode: str) -> None:
        """The mode you picked in the dialog is the one it begins with the next time, for that program."""
        if program == providers.CLAUDE:
            self.config.default_mode = mode
        elif providers.get(program).modes:
            self.config.default_modes = {**self.config.default_modes, program: mode}

    def _remote_session_folder(self, machine: remote_mod.RemoteMachine) -> str:
        """Where a session started on another machine works unless you change it: the folder of its session
        you're on, else of one of its sessions."""
        focused = self._focused_session()
        if focused is not None and focused.session_id in machine.sessions and focused.cwd:
            return focused.cwd
        return next((s.cwd for s in machine.sessions.values() if s.cwd), "")

    def _new_dialog(self, goal: bool) -> None:
        """The dialog n and G open, for a session or a goal. While the coordinator is on, it offers
        both (unless you've turned that off), on the one whose key you pressed."""
        made = self._made_space()

        def space(folder: str, prompt: str, for_goal: bool) -> str:
            if made or for_goal:
                return made  # a goal's lead goes in a space you made, and only then says so
            return self.config.space_for("", folder, prompt) if folder and Path(folder).is_dir() else ""

        def chosen(result: dict | None) -> None:
            if not result:
                return
            program = result.get("provider") or providers.CLAUDE
            self._keep_mode(program, result["mode"])
            if result["goal"]:
                self._keep_space_of(self.start_goal(result["cwd"], result["prompt"], result["mode"], made,
                                                    program=result.get("provider") or providers.CLAUDE))
            else:
                self._keep_space_of(self.open_driven(result["cwd"], prompt=result["prompt"], images=result["images"],
                                                     mode=result["mode"], model=result["model"],
                                                     provider=result.get("provider") or providers.CLAUDE))

        leads = self._leads()
        both = self.config.coordinator and bool(leads)
        runs = [*([providers.CLAUDE] if self.config.shows(providers.CLAUDE) else []), *self._runs_others()]
        self.push_screen(NewSessionScreen(self._new_session_folder(), self.config.default_mode, space, goal=goal,
                                          both=both, models=self.catalog.models, runs=runs, leads=leads,
                                          modes={p: self.config.mode_for(p) for p in runs if p != providers.CLAUDE},
                                          others={p: [commands_mod.Choice(m) for m in self._models_of(p)] for p in runs
                                                  if p != providers.CLAUDE}), chosen)
        self._ask_for_models([p for p in runs if p != providers.CLAUDE])
        self._check_claude_code()  # offered while the dialog is open, if it has a new model

    def _keep_space_of(self, driven: DrivenSession | None) -> None:
        """Keep the space a session you started is in, so it stays in the list, and n there still
        starts one in its folder, once you've closed all its sessions."""
        if driven is not None and self.config.keep(self.space_of.get(driven.key, "")):
            self._save_config()
            self._update_sidebar()

    # The coordinator (experimental) ----------------------------------------------------------

    def action_new_goal(self) -> None:
        if not self.config.coordinator:
            self.notify(f"Turn it on in settings ({keys_mod.name('settings')}), under Autopilot and goals.",
                        title="The coordinator is off")
            return
        if (name := self._viewed_machine()):
            self.notify("A goal's lead runs on this PC: pick This PC or a space, then start it.",
                        title=f"Not on {name}", timeout=6)
        elif self._leads() or not self._needs_claude_code():
            self._new_dialog(goal=True)

    def start_goal(self, cwd: str, text: str, mode: str, space: str, *, title: str = "", note: str = "",
                   by: str = "", focus: bool = True, program: str = providers.CLAUDE) -> DrivenSession | None:
        """Start a goal's lead in a pane of its own, with your goal as its first message. `mode`: the
        permission mode its sessions start in; it changes nothing itself. `title`: what names the goal,
        if not the text's first words. `note`, `by`: as send's, for a first message you didn't type. `program`: what
        the lead runs in, and its tasks unless you have one run in another."""
        goal = self.coordinator.new_goal(cwd, space, mode, title or text, program)
        return self.open_driven(cwd, prompt=text, mode="default", provider=program, in_space=space, first_note=note, first_by=by,
                                focus=focus, title=goal.title, prepare=lambda driven: self._coordinate(driven, goal))

    def _hand_over(self, driven: DrivenSession, goal: str, plan: str) -> tuple[bool, str]:
        """A session agentlens runs hands the work planned in it to the coordinator, as you asked it to:
        a goal, whose lead starts in a pane of its own as with G, in the same program, with the plan as its first message.
        The session stays as it is. Whether it could, and what to tell its Claude."""
        if not goal or not plan:
            return False, "Give the goal in a line, and the plan."
        if not self.config.coordinator:
            return False, ("agentlens's coordinator is off. Tell the user to turn it on in agentlens's settings (,), "
                           "under Autopilot and goals, and to ask again.")
        name = driven.title or "a session"
        space = self.space_of.get(driven.key, "")
        made = space in {s.name for s in self.config.spaces} and not self._named_after_a_repository(space)
        lead = self.start_goal(driven.cwd, coordinator_mod.handover(goal, plan, name, driven.engine.speaker), driven.permission_mode,
                               space if made else "", title=goal, note=coordinator_mod.handover_note(driven.provider),
                               by=coordinator_mod.HANDOVER, focus=False, program=driven.provider)
        if lead is None:
            return False, "agentlens couldn't start the coordinator's lead in this folder."
        called = coordinator_mod.short(goal)
        self.notify(f"Its lead plans the tasks from {name}'s plan. "
                    f"[@click=app.open_session('{lead.key}')] Open it [/]",
                    title=f"The coordinator took over: {called}", timeout=10)
        return True, (f"Handed over. agentlens's coordinator has a lead for it in a pane of its own, \"◆ {called}\". "
                      "It turns the plan into tasks, starts a session for each, and brings questions to the user. "
                      "This session isn't part of it. " + coordinator_mod.HANDED_OVER + " Tell the user it's there.")

    def _coordinate(self, driven: DrivenSession, goal: coordinator_mod.Goal | None = None,
                    task: coordinator_mod.Task | None = None) -> None:
        """Make a session the coordinator's: `goal`'s lead, or its session for `task` (none given: as
        linked already). The lead runs with its instructions and tools. For either, a turn ending goes to
        the coordinator instead of autopilot."""
        if goal is not None:
            self.coordinator.link(driven.key, goal, task)
        found = self.coordinator.role(driven.key)
        if found is None:
            return
        goal, task = found
        # Its title is its goal's or its task's, not one Claude Code makes up: what your other sessions find it by too.
        driven.titled = bool(driven.title)
        if task is None:
            self._learn_models()
            self._use_lead_tools(driven, goal)
        driven.on_turn_end = self._goal_turn_ended
        driven.on_stop = self._claude_code_stopped

    def _goal_turn_ended(self, driven: DrivenSession, yours: bool, reply: str, failed: str) -> tuple[bool, str] | None:
        """A turn of one of a goal's sessions ended. One that does a task handed over has no lead to read it: its
        record says how the task stands."""
        task_id = self._handed_over(driven.key)
        if task_id and self.handoffs is not None:
            return self._task_turn_ended(driven, task_id, yours, reply, failed)
        return self.coordinator.turn_ended(driven.key, yours, reply, failed, interrupted=driven.stopped_by_you)

    def _can_ask(self, key: str) -> list[str]:
        """The other programs the session at `key` can hand work to or talk with, when you ask it to: those agentlens
        runs, in a project you've listed. Not a goal's sessions, whose lead directs them, nor one another brought in."""
        driven = self.driven.get(key)
        if (driven is None or not self.config.exchanges or self.coordinator.role(key) is not None
                or self.exchanges.asker(key) or not exchange_mod.listed(driven.cwd, self.config.exchange_projects)):
            return []
        return [p for p in providers.PROVIDERS if p != driven.provider and self.config.drives(p)]

    def _exchange_instructions(self, driven: DrivenSession) -> list[str]:
        others = self._can_ask(driven.key)
        return [exchange_mod.instruction(others)] if others else []

    def _open_partner(self, key: str, provider: str, message: str, note: str, tell: Callable[[str], None]) -> bool:
        """Start another program's session beside the one at `key`, in its folder and space, on its message."""
        asker = self.driven[key]
        picked = next((s.name for s in self.config.spaces if s.picked(asker.session_id or "")), "")

        def prepare(partner: DrivenSession) -> None:
            tell(partner.key)
            partner.title = f"For {asker.engine.speaker}: {asker.title or Path(asker.cwd).name}"

        return self.open_driven(asker.cwd, prompt=message, provider=provider, focus=False, first_note=note,
                                first_by=exchange_mod.TAG, in_space=self.driven_space.get(key, picked),
                                prepare=prepare) is not None

    def _exchange_turn_ended(self, driven: DrivenSession, yours: bool, reply: str,
                             failed: str) -> tuple[bool, str] | None:
        said = self.exchanges.turn_ended(driven.key, reply, asked=yours or driven.asked_by_you, failed=failed,
                                         stopped=driven.stopped_by_you, working=bool(driven.work.outstanding()))
        if said is None:
            return None
        driven.card = None  # what it says is for the other session, not a question for you
        return said if said[1] else (True, ON_ITS_WORK)

    def _exchange_stopped(self, driven: DrivenSession, cut_off: bool, yours: bool, reply: str, why: str) -> None:
        self.exchanges.left(driven.key, "stopped", gone=False)

    def _claude_code_stopped(self, driven: DrivenSession, cut_off: bool, yours: bool, reply: str, why: str) -> None:
        """Its program stopped under one of a goal's sessions, which is paused now. A turn that cut off ends as a
        failed one: a task's goes to the lead, which can start it again, and the lead's calls you. A task stopped
        between turns isn't at work any more, which its lead hears of."""
        if not cut_off:
            self.coordinator.left(driven.key, f"is paused: its {driven.engine.name} stopped")
            return
        if task_id := self._handed_over(driven.key):
            self.notify(f"{why} Its session is paused, and Decisions ({keys_mod.name('decisions')}) can have it carry "
                        "on.", title=f"{task_id} stopped", severity="warning", timeout=10, markup=False)
            self.cards_changed()
            return
        said = self.coordinator.turn_ended(driven.key, yours, reply, why, cut_off=True)
        if said is not None and not said[0]:
            driven.call_you(said[1])

    def _call_you_if_quiet(self, key: str, why: str) -> None:
        """The coordinator's: the session at `key` calls you, saying why, if it waits quietly or is paused. One
        mid-turn is left as it is: what that turn's end says stands."""
        driven = self.driven.get(key)
        if driven is not None and driven.state in (BACKGROUND, PAUSED):
            driven.call_you(why)

    def _back_from_last_time(self, driven: DrivenSession) -> None:
        """A goal's lead, back paused at launch: one still waiting on your answer calls you with its question,
        as it did before you quit, and one whose goal has tasks running calls you too, as they're paused like it
        and none will report: they carry on as you tell it to."""
        found = self.coordinator.role(driven.key)
        if found is None or found[1] is not None:
            return
        goal = found[0]
        running = [t for t in goal.tasks if t.status == coordinator_mod.RUNNING]
        if goal.done:
            return
        if goal.asking:
            driven.call_you(goal.asking)
        elif running:
            driven.call_you(f"from last time, with {counted(len(running), 'task')} running · type to carry on")

    def _task_mode(self, goal: coordinator_mod.Goal, program: str) -> str:
        """The mode one of a goal's sessions starts in: the goal's, which is its lead's program's. In another program, the
        one you start that one's in."""
        return goal.mode if program == goal.program else self.config.mode_for(program)

    def _open_task(self, goal: coordinator_mod.Goal, task: coordinator_mod.Task, first: str,
                   model: str | None = None) -> str | None:
        """A session for one of a goal's tasks, beside its lead, with `first` as the lead's first message to it,
        in the task's program, on `model` (None: that program's default)."""
        def prepare(driven: DrivenSession) -> None:
            self._coordinate(driven, goal, task)
            if task.program != providers.CLAUDE:
                # Known before it gets its brief, so that what's said of one that stops right then is right.
                driven.before_first = lambda d: self.coordinator.got_id(d.key, d.listed_as or "")

        driven = self.open_driven(goal.cwd, prompt=first, mode=self._task_mode(goal, task.program), model=model,
                                  title=task.title, focus=False,
                                  in_space=goal.space, first_note=coordinator_mod.NOTE,
                                  first_by=coordinator_mod.COORDINATOR, prepare=prepare, provider=task.program)
        return driven.key if driven is not None else None

    def goal_programs(self) -> list[str]:
        """The programs a goal's tasks can run in besides its lead's (Coordinator.others): those you picked, of those
        agentlens runs."""
        return [p for p in self.config.goal_programs if self.config.drives(p)] if self.config.coordinator else []

    def _goal_task(self, key: str) -> bool:
        """Whether the session at `key` does one of a goal's tasks, for its lead: not one handed over."""
        found = self.coordinator.role(key)
        return found is not None and found[1] is not None and not self._handed_over(key)

    def _models_of(self, program: str) -> list[str]:
        """The models a program offers, as far as it has said."""
        if program == providers.CLAUDE:
            return [m.value for m in self.catalog.models]
        return self._program_models.get(program, [])

    def _learn_models(self) -> None:
        """Ask the programs a goal's tasks can run in for their models, for a lead to pick from."""
        led = [goal.program for goal_id, goal in self.coordinator.goals.items() if goal_id in self.coordinator.lead_keys]
        self._ask_for_models(dict.fromkeys(p for p in (*self.goal_programs(), *led)
                                           if p != providers.CLAUDE and self.config.drives(p)))

    def _ask_for_models(self, programs: Iterable[str]) -> None:
        for program in programs:
            self.run_worker(partial(self._read_models, program, self._reader(program)), thread=True, exclusive=True,
                            group=f"models-{program}")

    def _read_models(self, program: str, reader: Reader) -> None:
        try:
            models = reader.models()
        except RuntimeError:
            return  # as last known: a name is passed on as it's given until then
        if self.is_running and not get_current_worker().is_cancelled:
            self.call_from_thread(self._take_models, program, models)

    def _take_models(self, program: str, models: list[str]) -> None:
        self._program_models[program] = models
        for screen in self.screen_stack:
            if isinstance(screen, NewSessionScreen):
                screen.offer_models([commands_mod.Choice(m) for m in models], program)

    # Tasks handed over (experimental) -------------------------------------------------------

    def _handoffs_changed(self) -> None:
        """Tasks handed over are on or off, as the setting says. On, those from before are there again, each as it
        was, and none starts by itself. Off, the sessions that do them stay open, and are yours."""
        self.coordinator.handed.clear()
        if not self.config.handoffs:
            self.handoffs = None
            return
        self.handoffs = handoffs_mod.Handoffs(
            self.coordinator, launch=self._launch_handoff, send=self._send_to_task, stop=self._stop_turn,
            cannot=self._cannot_do_tasks, default=lambda: self.config.handoff_worker,
            project=lambda folder: tasks_mod.preferred(folder, self.config.handoff_workers),
            checkout=lambda brief: tasks_mod.wrong_checkout(brief, self.config.handoff_projects),
            mode=lambda: self.config.default_mode, waits=self._task_waits,
            turn_limit=lambda: self.config.handoff_turns, used=self._task_used,
            names_it=lambda runtime: runtime in self.task_drivers and self.task_drivers[runtime].names_it)
        try:
            self.handoffs.settle()
        except handoffs_mod.HandoffError as e:
            self.notify(str(e), title="Can't read the tasks handed over", severity="error", timeout=10)
        for driven in self.driven.values():  # those here already: from when their Claude Code next starts
            if self._handed_over(driven.key):
                self._use_tools(driven)

    def _handed_over(self, key: str) -> str:
        """The id of the task handed over that the session at `key` does; empty if it does none."""
        found = self.coordinator.role(key)
        return self.coordinator.handed.get(found[0].id, "") if found is not None and found[1] is not None else ""

    def _cannot_do_tasks(self, runtime: str) -> str:
        return workers_mod.cannot(runtime, self.task_drivers, self.config.drives)

    def _task_used(self, runtime: str, sessions: list[str]) -> list[metrics_mod.Used] | None:
        """What a task's sessions reported their replies used, by model, from what their program saved on this PC:
        unknown for a program agentlens can't read that of, or once a session's isn't here (not written yet, deleted, on
        another machine)."""
        if runtime not in self._reported:
            return None
        provider = providers.get(runtime)
        found = [provider.transcripts(self.root, providers.native_id(runtime, session)) for session in sessions]
        return None if not all(found) else self._reported[runtime].of(path for paths in found for path in paths)

    def _claude_code_ready(self) -> str:
        if not self.config.shows(providers.CLAUDE):
            return ("Claude Code's sessions are off in agentlens's settings, under Other programs, so it can't do a task "
                    "here.")
        return "" if self._claude() else (
            "Claude Code isn't on this computer's PATH. Where it is can be set in agentlens's settings.")

    def _other_ready(self, runtime: str) -> str:
        """Why another program than Claude Code can't start on a task just now. agentlens runs its sessions, if it's
        asked (workers.cannot)."""
        provider = providers.get(runtime)
        if why := provider.not_found(self.config.program(runtime)):
            return why
        if self._link_tried.is_set() and self.link is None:
            return (f"{provider.name} can't do a task now: it asks agentlens before each push through 127.0.0.1, and "
                    "agentlens couldn't listen there. Restart agentlens to try again.")
        return ""

    def _launch_handoff(self, goal: coordinator_mod.Goal, task: coordinator_mod.Task, session_id: str, more: str,
                        runtime: str, by: str) -> str:
        """Opens the session that does a task, in the program it's settled on: that program's driver does it."""
        driver = self.task_drivers.get(runtime)
        return driver.open(goal, task, session_id, more, by) if driver is not None else ""

    def _open_handoff(self, goal: coordinator_mod.Goal, task: coordinator_mod.Task, session_id: str, more: str,
                      by: str, runtime: str = providers.CLAUDE) -> str:
        """The session for a task handed over, under the id that's kept for it: started on its brief, or, if it has a
        conversation, going on with that, told `more`. So asking twice can't make two. A program that names its session
        itself has its name kept before the brief goes to it: until then there's no conversation."""
        if session_id in {s.session_id for s in self._monitored}:
            return ""  # open somewhere else: two mustn't write to one conversation
        names_it = self.task_drivers[runtime].names_it
        known = (not session_id.startswith(handoffs_mod.NOT_YET) if names_it
                 else next(iter(self.root.glob(f"*/{session_id}.jsonl")), None) is not None)

        def began(driven: DrivenSession) -> None:
            if self.handoffs is None:
                raise handoffs_mod.HandoffError("Tasks from other programs were turned off meanwhile.")
            try:
                self.handoffs.began(self.coordinator.handed[goal.id], session_id, driven.listed_as or "")
            except handoffs_mod.HandoffError:
                self.coordinator.keys.pop(driven.key, None)  # not the task's: nothing said to it goes here
                raise
            driven.before_first = None  # once: from here on it's the task's

        def prepare(driven: DrivenSession) -> None:
            if not known:
                driven.new_id = session_id
                driven.before_first = began if names_it else None
            self._coordinate(driven, goal, task)

        note, tag = self._from(by) if known else self._from(handoffs_mod.CALLER)
        driven = self.open_driven(
            goal.cwd, prompt=more if known else task.brief, resume=session_id if known else None,
            mode=self._task_mode(goal, runtime),
            title=task.title, focus=False, in_space=goal.space, first_note=note, first_by=tag, prepare=prepare, provider=runtime)
        return driven.key if driven is not None else ""

    @staticmethod
    def _from(by: str) -> tuple[str, str]:
        """The note under a message to a task's session, and what its pane marks it with. An answer of yours says it's
        yours, as only that can allow what's yours to allow."""
        if by == handoffs_mod.USER:
            return coordinator_mod.YOUR_ANSWER_NOTE, coordinator_mod.YOUR_ANSWER
        return coordinator_mod.HANDOFF_NOTE, coordinator_mod.HANDOFF

    def _send_to_task(self, key: str, text: str, by: str) -> bool:
        self._idle_tasks.discard(key)
        return self._send_from(key, text, *self._from(by))

    def _task_instructions(self, driven: DrivenSession) -> list[str]:
        if self._handed_over(driven.key):
            return [workers_mod.INSTRUCTIONS]
        found = self.coordinator.role(driven.key)
        if found is None or found[1] is None or not self.coordinator.apart(*found):
            return []
        return [coordinator_mod.task_instructions(self.coordinator.lead_program(found[0]))]

    def _task_waits(self, key: str) -> str:
        """What a task's session waits on you for, for the program that asks how the task stands: not the command or the
        question itself, which are between you and the session."""
        driven = self.driven.get(key)
        if driven is None:
            return ""
        p = driven.pending
        if p is not None:
            what = {"question": "to answer a question", "plan": "to approve its plan"}.get(p.kind) or (
                f"to allow {p.always_yours}" if p.always_yours else f"to allow it to use {p.tool_name}")
            return f"Its session waits for the user {what}, in agentlens."
        if driven.state == PAUSED:
            return "Its session is paused: the user can have it carry on, in agentlens."
        if driven.state == WAITING and key in self._idle_tasks:
            return "Its session ended a turn with no result, and waits for the user, in agentlens."
        return ""

    def _task_turn_ended(self, driven: DrivenSession, task_id: str, yours: bool, reply: str,
                         failed: str) -> tuple[bool, str] | None:
        """A turn of a task's session ended: what it asked or reported is in the task's record by now. With neither, it
        waits on work it left going, if it did, or it's yours. Never autopilot's, as any goal's session's."""
        self._idle_tasks.discard(driven.key)
        try:
            self.handoffs.turned(task_id, driven.listed_as or "", driven.result_id)  # first: what follows goes by it
            if yours and driven.last_yours is not None:
                self.handoffs.answered_there(task_id, driven.last_yours)  # what it had asked, you answered in its pane
            state = self.handoffs.get(task_id).state
            if state == handoffs_mod.CANCELLED:
                return None  # yours, as it was told
            if state != handoffs_mod.FAILED:
                said = self.coordinator.turn_ended(driven.key, yours, reply, failed, interrupted=driven.stopped_by_you)
                if said is not None:
                    return said  # accepted while it was at it: it closes
            if (said := self.handoffs.turn_ended(task_id)) is not None:
                return said
        except handoffs_mod.HandoffError as e:
            self.notify(str(e), title="Can't read the tasks handed over", severity="error", timeout=10)
            return None
        self._idle_tasks.add(driven.key)
        if failed:
            return False, f"its turn failed: {failed}"
        if yours or driven.stopped_by_you:
            return None
        return (True, ON_ITS_WORK) if driven.work.outstanding() else (False, "ended a turn with no result · type to go on")

    def _task_never_started(self, driven: DrivenSession) -> None:
        """Its program couldn't start for a task's session, so there's no conversation to go on with: the task failed,
        or hasn't begun, and can be tried again in a new one."""
        task_id = self._handed_over(driven.key)
        if not task_id or self.handoffs is None:
            return
        try:
            self.handoffs.fail(task_id, driven.listed_as or "", driven.error or f"{driven.engine.name} couldn't start")
        except handoffs_mod.HandoffError:
            return  # it has another session by now
        self.cards_changed()

    def _tick_tasks(self) -> None:
        """With each refresh of the wall: a task that waited for room starts once there is some, and the cards follow
        what another agentlens did."""
        if self.handoffs is None:
            return
        try:
            self.handoffs.tick()
        except handoffs_mod.HandoffError:
            pass  # another agentlens has the file: the next one
        before = self._cards_seen
        self._watch_cards()
        if self._cards_seen != before:
            self._summary()

    def _task_cards(self) -> list[decisions_mod.Card]:
        """A card for each task handed over that waits on you (agentlens.handoff_cards), for the decisions screen."""
        record, cards = self.handoffs, []
        for handoff in record.listed() if record is not None else []:
            if handoff.state in (handoffs_mod.DONE, handoffs_mod.CANCELLED):
                continue
            key = record.key(handoff)
            made = handoff_cards_mod.task_card(handoff, record, key=key, programs=self.task_drivers,
                                               paused=bool(key) and self.driven[key].state == PAUSED)
            if made is not None:
                made.card.answer = lambda number, said, made=made: self._task_answered(made, number, said)
                cards.append(made.card)
        return cards

    def _task_answered(self, made: handoff_cards_mod.TaskCard, number: int, said: str) -> None:
        """Your answer to a task's card: what the option does, or what you typed. Not if the task has moved on."""
        task_id = made.card.title
        if self.handoffs is None or made.card.id not in {card.id for card in self._task_cards()}:
            self.notify("The task has moved on from it, so nothing was done.", title=task_id, timeout=5)
            return
        try:
            if number:
                made.picks[number - 1].does(self.handoffs)
            elif made.typed is not None:
                made.typed(self.handoffs, said)
            else:
                self.notify("This one takes one of its options: pick a number.", title=task_id, timeout=5)
                return
            handoff = self.handoffs.get(task_id)
        except handoffs_mod.HandoffError as e:
            self.notify(str(e), title=task_id, severity="warning", timeout=10, markup=False)
            return
        self.notify(said + (f". It's {handoff.state}: {handoff.why}" if handoff.why and handoff.state in (
            handoffs_mod.BLOCKED, handoffs_mod.QUEUED) else ""), title=task_id, timeout=6, markup=False)

    def _stop_turn(self, key: str) -> None:
        driven = self.driven.get(key)
        if driven is not None and driven.state in BUSY:
            self.run_worker(driven.interrupt(), group="driven", exclusive=False)

    def _close_task(self, key: str, why: str, looked_again: bool = False) -> bool:
        """One of a goal's sessions has served its purpose (its task or its goal is done): closed, as w
        closes one, and its conversation kept in History. While it works, it waits for its turn to end
        (the coordinator closes it then). One you've written to yourself is yours: it stays, saying why
        once, and this says False, so its later turns are yours too."""
        why = why.rstrip(".")  # a report of the lead's often ends with one
        driven = self.driven.get(key)
        if driven is None:
            return True
        name = driven.title or "a task's session"
        if driven.last_yours is not None:
            driven.say_quietly(f"{why}; you've written to it, so it's yours to close")
            if key not in self._kept_yours:
                self._kept_yours.add(key)
                self.notify(f"You've written to it, so it stays open: {keys_mod.name('close')} closes it.",
                            title=f"{name}: {why}", timeout=6)
            return False
        if driven.state in BUSY or driven.state == STARTING:
            # Mid-turn, on a prompt for you too, it goes on: the coordinator asks again when the turn ends. Asked
            # from the end of its turn (where the coordinator hears of it), its state is still the turn's: it
            # looks again once that has settled. Still at work then, it's on another turn.
            if not looked_again:
                self.call_later(self._close_task, key, why, True)
            return True
        self.run_worker(self._end_driven(driven, quiet=True, by_coordinator=True), group="driven", exclusive=False)
        self.notify(f"{why[0].upper()}{why[1:]}. Its conversation is in History: {continue_keys()}.",
                    title=f"Closed {name}" if self._handed_over(key) else f"The coordinator closed {name}", timeout=6)
        return True

    def _send_from(self, key: str, text: str, note: str, by: str) -> bool:
        """The coordinator's message to the session at `key`, or agentlens's to a lead. Whether it's open and
        can take it: one whose Claude Code never started (failed) drops what it's sent."""
        driven = self.driven.get(key)
        if driven is None or driven.state in (FAILED, ENDED):
            return False
        self.run_worker(driven.send(text, note, by=by), group="driven", exclusive=False)
        return True

    def _yours_since(self, key: str, when: str) -> bool:
        """Whether you've sent the session at `key` a message since `when` (an ISO time; empty: ever)."""
        driven = self.driven.get(key)
        if driven is None or driven.last_yours is None:
            return False
        return not when or driven.last_yours > datetime.fromisoformat(when)

    def _five_hour_used(self, program: str = providers.CLAUDE) -> float | None:
        """How much of a program's own five-hour window is used; None if it isn't known."""
        window = self.usages[program].windows.get("five_hour")
        if window is None or program != providers.CLAUDE and window.expired(datetime.now(timezone.utc)):
            return None
        return window.used

    def _new_session_folder(self) -> str:
        """Where a new session works unless you change it: the folder of the session you're on, if
        it's in the space you're in, else the space's own folder or one of its sessions', open or
        closed."""
        # Not another machine's: its folders are there (n in its own space starts one there, _new_remote_dialog).
        here = [s for sid, s in self.sessions.items() if self._in_view(sid) and not s.machine]
        focused = self._focused_session()
        if focused is not None and focused.session_id not in {s.session_id for s in here}:
            focused = None  # the pane you were last in, in another space: its folder would point there
        folders = [focused.cwd if focused else ""]
        if self.current_space != ALL and not self.current_space.startswith(MACHINE_VIEW):
            made = next((s for s in self.config.spaces if s.name == self.current_space), None)
            folders += [p for p in made.paths if Path(p).is_dir()] if made else []
            folders += [s.cwd for s in here]
            if not any(folders):  # the last folder you started one in would be another space's
                folders.append(self._closed_space_folder(made))
        return next((f for f in folders if f), None) or self.config.last_folder or str(Path.home())

    def _closed_space_folder(self, made: config_mod.Space | None) -> str:
        """Where the space you're in worked, with none of its sessions open: in the repository it's
        named after, if it is, whatever sessions from other folders you moved into it. Else, as one
        you made in the app has no folder, only those sessions, where they last worked."""
        for folder in self._worked_in(name=self.current_space):
            if config_mod.repo_name(folder) == self.current_space:
                repo = config_mod.repo_root(folder)
                if Path(repo).is_dir():
                    return repo
        picked = self._worked_in(made.sessions) if made else iter(())
        return next((f for f in picked if Path(f).is_dir()), "")

    def _worked_in(self, sessions: Iterable[str] = (), name: str = "") -> Iterator[str]:
        """The folders past sessions worked in, each program's you show in turn: these sessions, by the ids a space keeps,
        or those in a folder called `name`."""
        given = list(sessions)
        for provider in self.config.providers:
            own = tuple(providers.native_id(provider, s) for s in given if s and providers.of(s) == provider)
            if own or name:
                yield from providers.get(provider).worked_in(self.root, own, name)

    def action_handoff_focused(self) -> None:
        """Open the selected session in its own program's full interface, in this terminal; quitting it comes back here."""
        session = self._focused_session()
        if session is None:
            return
        if self.elsewhere(session, f"open it in {providers.get(session.provider).name} there.") or self._cant(session, providers.TERMINAL):
            return
        driven = self.driven.get(session.session_id)
        if driven is not None:
            if not driven.session_id:
                self.notify("This session hasn't started yet.", timeout=3)
                return
            self.run_worker(self._handoff_driven(driven), group="driven", exclusive=False)
            return
        if session.kind == "background":
            self.action_attach()
            return
        if session.provider != providers.CLAUDE:
            self.handoff(session.session_id, session.cwd, provider=session.provider)
            return
        self.notify("This session is open in a terminal or an editor; switch to it there.", title=session.label)

    async def _handoff_driven(self, driven: DrivenSession) -> None:
        if isinstance(self.screen, ZoomScreen):
            self.pop_screen()
        await driven.close()  # one client at a time on a session
        self.driven.pop(driven.key, None)
        self.handoff(driven.session_id, driven.cwd, "" if driven.known_as else driven.title, driven.provider)
        self.open_driven(driven.cwd, resume=driven.session_id, title=driven.title, mode=driven.permission_mode,
                         model=driven.model, own_autopilot=own_autopilot(driven), provider=driven.provider)

    def handoff(self, session_id: str | None, cwd: str, unnamed: str = "", provider: str = providers.CLAUDE) -> None:
        """Continue a session in its program's full interface, in this terminal; `unnamed`, the title of one Claude Code
        has no name saved for, names it after that."""
        if provider != providers.CLAUDE:
            try:
                self._in_terminal(self.provider_of(provider).in_terminal(
                    self.config.program(provider), providers.native_id(provider, session_id or "")), cwd)
            except RuntimeError as e:
                self.notify(str(e), title=f"Can't open {providers.get(provider).name}", severity="error", timeout=10)
            return
        if session_id and session_id in {s.session_id for s in self._monitored}:
            self.notify("That session is open somewhere else; switch to it there.", severity="warning")
            return
        claude = self.config.cli_path or shutil.which("claude")
        if not claude:
            self.notify(NO_CLAUDE, title="Can't find Claude Code", severity="error", timeout=10)
            return
        cmd = [claude, "--resume", session_id, *named_after(unnamed)] if session_id else [claude]
        self._in_terminal(cmd, cwd)

    def _in_terminal(self, command: list[str], cwd: str, env: dict[str, str] | None = None) -> None:
        """A session's own program takes the terminal until you quit it."""
        try:
            with self.suspend():
                subprocess.run(command, cwd=cwd if cwd and Path(cwd).is_dir() else None,
                               **({"env": {**os.environ, **env}} if env else {}))
                terminal.set_title()  # it named the tab while you were in it
        except SuspendNotSupported:
            self.notify("agentlens can't step aside from this terminal here.", severity="warning")
        except OSError as e:
            self.notify(f"Couldn't start {command[0]}: {e}", severity="error")
        self.action_refresh()

    # Your editor ------------------------------------------------------------------------

    def action_open_folder(self) -> None:
        """Open the selected session's repository or worktree in your editor."""
        session = self._focused_session()
        if session is None:
            return
        if self.elsewhere(session, f"its folder, {session.cwd or 'unknown yet'}, is there."):
            return
        if not session.cwd:
            self.notify("This session hasn't said which folder it works in yet.", timeout=3)
            return
        self.open_in_code_editor(editor_mod.project_folder(session.cwd))

    def open_in_code_editor(self, path: str, line: int | None = None) -> None:
        """A file at a line, or a folder, in the editor picked on the settings screen. A windowed
        one opens it beside agentlens; one in the terminal takes over the screen until you quit it."""
        if not Path(path).exists():
            # Given a path that isn't there, VS Code starts a new file by that name and keeps it
            # as unsaved work, back in a window of its own every time it starts.
            self.notify(f"{path} isn't on disk any more: deleted or moved since.", title="Not opened",
                        severity="warning", timeout=6)
            return
        chosen = editor_mod.resolve(self.config.editor, self.config.editor_terminal)
        if chosen is None and not self.config.editor and not Path(path).is_dir():
            chosen = editor_mod.fallback()  # Notepad, or vi: a file can still be read
        if chosen is None:
            problem = (editor_mod.describe(self.config.editor, self.config.editor_terminal) if self.config.editor
                       else "No editor found to open a folder with.")
            self.notify(f"{problem} Press {keys_mod.name('settings')} to pick your editor.", title="No editor",
                        severity="warning", timeout=8)
            return
        self._run_editor(chosen, chosen.command(path, line))

    def edit_file(self, path: Path) -> None:
        """A settings file in your editor, waited on until you close it, so what you changed is
        read straight back. If your editor can't be found, Notepad or vi, to put that right."""
        chosen = editor_mod.resolve(self.config.editor, self.config.editor_terminal) or editor_mod.fallback()
        if chosen is None:
            self.notify(f"Nothing found to open {path} with. Press {keys_mod.name('settings')} to pick your editor.",
                        title="No editor", severity="warning")
            return
        self._run_editor(chosen, chosen.command(str(path), wait=True), wait=True)

    def _run_editor(self, chosen: editor_mod.Chosen, command: list[str], wait: bool = False) -> None:
        try:
            if chosen.terminal or wait:
                with self.suspend():
                    subprocess.run(command)
            else:
                self.launch_editor(command)
        except SuspendNotSupported:
            self.notify(f"{chosen.editor.label} needs this terminal, and agentlens can't step aside from it "
                        f"here. Press {keys_mod.name('settings')} to pick a windowed editor.", title="No editor",
                        severity="warning")
        except OSError as e:
            self.notify(f"Couldn't start {chosen.editor.label}: {e}", title="No editor", severity="error")

    async def action_quit(self) -> None:
        # Not one waiting on your answer (a question, a permission, a plan): it can't go on without
        # you, so detached it would only wait there. It closes as the others do, and comes back
        # paused with what it asked in its conversation.
        busy = [d for d in self.driven.values() if d.state == WORKING]
        if not busy:
            await self._close_all_and_exit()
            return

        def chosen(choice: str | None) -> None:
            if choice == "d":
                self.run_worker(self._detach_all_and_exit(busy), group="driven", exclusive=False)
            elif choice == "s":
                self.run_worker(self._close_all_and_exit(), group="driven", exclusive=False)

        count = f"{len(busy)} session{'s are' if len(busy) > 1 else ' is'}"
        held = [d for d in busy if self._stays_here(d)]
        others = any(d.provider != providers.CLAUDE for d in busy)
        where = "the background" if others else "Claude Code's background service"
        but = (f" {len(held)} of them can't: agentlens holds what it does, so its turn ends." if held else "")
        self.push_screen(ChoiceScreen(
            f"{count} still working", f"Detach hands them to {where} so they keep "
            f"working while agentlens is closed.{but} Stop ends their current turn; they come back here, paused, "
            "next time you open agentlens.",
            {"d": "detach and quit", "s": "stop and quit"}), chosen)

    async def _close_all_and_exit(self) -> None:
        # They stay remembered: the next launch brings them back, paused.
        sessions = list(self.driven.values())
        if any(d.connected for d in sessions):
            self.notify(f"Waiting for {' and '.join(sorted({d.engine.name for d in sessions if d.connected}))} to shut down…", title="Closing sessions", timeout=30)
        # Together: each one waits for its Claude Code to exit.
        await asyncio.gather(*(d.close() for d in sessions), return_exceptions=True)
        self.exit()

    async def _detach_all_and_exit(self, busy: list[DrivenSession]) -> None:
        results = [await self._detach(d, CARRY_ON) for d in busy if not self._stays_here(d)]
        if all(results):
            await self._close_all_and_exit()
        # Otherwise stay open: the failed ones were reopened here and the error is on screen.

    def _notify_if_needed(self, s: LiveSession) -> None:
        before = self._seen_states.get(s.session_id)
        self._seen_states[s.session_id] = s.state
        if s.state not in NEEDS_YOU or s.by_program:
            self._drop_alert(s.session_id)  # answered, here or wherever it's open; or its program answers it
            if s.by_program:
                return
        focused = self._focused_session()
        if focused is not None and focused.session_id == s.session_id:
            # You're already looking at it: no alert. Zoomed in, it's read too. On the wall, the pane with
            # focus isn't always the one you're reading, so it needs you until you open it.
            if isinstance(self.screen, ZoomScreen) and self.screen.session_id == s.session_id:
                self.mark_read(s)
            return
        # A session that has just connected (brought here, continued from History) is ready, not
        # waiting on an answer; its pane takes focus a moment later.
        if before is not None and before not in NEEDS_YOU and before != STARTING and s.state in NEEDS_YOU:
            card = self.card_for(s.session_id)
            if self.done(s):
                return  # quiet alerts: nothing in it waits on you, and its pane and the top line say it finished
            waits = (self.held_back(s.session_id) if self.quiet() else self.batch_schedule().batched)
            if s.session_id in self.driven and waits and not (card is not None and card.urgent):
                # Batched, or quiet while you're on another: no alert now. Its card is in the decisions screen, and the
                # next batch calls you for it, or your next pause. Batched with nothing of yours at work, that's once
                # this pass over the sessions is done (_batch_check), with the wall as it is now, and together with
                # any others that stopped with it.
                self._held[s.session_id] = s.since or datetime.now(timezone.utc)
                self.cards_changed()  # the decisions screen counts what's held
                return
            self._alert(s, card)

    def _alert(self, s: LiveSession, card: decisions_mod.Card | None, how: str = attention_mod.BELL) -> None:
        """A bell and a toast for a session that has started needing you while you're elsewhere."""
        space = self.space_of.get(s.session_id, "")
        # With a decision card, the alert names the decision, and the decisions screen answers it from there.
        decision = ""
        if card is not None:
            decision = f"[b]{'Urgent: ' if card.urgent else ''}{escape(shortened(card.question, 160))}[/b]\n"
        also = f" · {escape(keys_mod.name('decisions'))} lists your decisions" if card is not None else ""
        # A click anywhere on an alert dismisses it; one on its button also opens the session.
        toast = Notification(f"{decision}{escape(pane_place(s, space))}\n"
                             f"[@click=app.open_session({s.session_id!r})] Open it [/]  "
                             f"[dim]or press {escape(keys_mod.name('jump'))}{also}[/dim]",
                             title=f"{pane_title(s, space)} {waits_how(s)}", severity="warning", timeout=15,
                             markup=True)
        self._alerts[s.session_id] = toast  # kept, so following the alert takes it down (notify doesn't return it)
        self.post_message(Notify(toast))
        self.bell()
        if s.session_id in self.driven:  # an interruption, for the measures (M)
            attention_mod.ring([s.session_id], how=how)

    # Batched alerts -----------------------------------------------------------------------------

    def batch_schedule(self) -> batching.Schedule:
        """When the sessions agentlens runs call you, as the settings have it: batched only with decision cards on."""
        if not self.config.decision_cards or self.config.quiet_alerts:
            return batching.Schedule()
        return batching.schedule(self.config.batch_minutes, self.config.batch_times)

    def _schedule_batch(self, now: datetime | None = None) -> None:
        self._next_batch = self.batch_schedule().next_after(now or datetime.now(timezone.utc))

    def change_batch(self, minutes: int, times: list[str], quiet: bool = False) -> None:
        """Your pick on the settings screen: batched every `minutes` on the clock, or at `times` of day; or `quiet`;
        none of them, at once. Taken straight away: no longer batched or quiet, what was held rings now."""
        self.config.batch_minutes, self.config.batch_times = minutes, list(times)
        self.config.quiet_alerts = quiet
        self._save_config()
        self._batch_changed()

    def _batch_changed(self) -> None:
        for driven in self.driven.values():
            driven.quiet_alerts = self.quiet()
        if not self.quiet():
            self._leave_front()
        for pane in self._wall_panes():
            pane.paint()  # what counts as needing you has changed
        self._schedule_batch()
        self._batch_check()
        self.cards_changed()

    def _anything_at_work(self) -> bool:
        """Whether a session of yours is at work: on a turn, or waiting on its agents. Any on the wall, one in a
        terminal too; not one a program runs."""
        return any(s.state in AT_WORK and not s.by_program for s in self.sessions.values())

    def _batch_check(self, now: datetime | None = None) -> None:
        """Ring for the sessions held for the batch, once it's time: at the batch time, or straight away once
        nothing of yours is at work, or it's no longer batched. One whose card has become urgent rings on its own."""
        now = now or datetime.now(timezone.utc)
        held = len(self._held)
        if self._held:
            # Answered, here or wherever, or read: it doesn't need you any more.
            self._held = {key: since for key, since in self._held.items()
                          if key in self.sessions and self.needs_you(self.sessions[key])}
            for key, card in [(key, self.card_for(key)) for key in self._held]:
                if card is not None and card.urgent:
                    del self._held[key]
                    self._alert(self.sessions[key], card)
        changed = len(self._held) != held  # for the decisions screen's top line
        batched = self.batch_schedule().batched
        due = self._next_batch is not None and now >= self._next_batch
        if due or (self._next_batch is not None) != batched:
            self._schedule_batch(now)  # the next one; or the setting has changed
            changed = True
        if self.quiet():
            ready = [key for key in self._held if not self.held_back(key, now)]
        else:
            ready = list(self._held) if due or batching.rings_at_once(batched, False, self._anything_at_work()) else []
        if ready:
            self._ring_batch(attention_mod.BATCH if due else attention_mod.BELL, ready)
        elif changed:
            self.cards_changed()
        if self._batch_toast is not None and not any(
                key in self.sessions and self.needs_you(self.sessions[key]) for key in self._batch_rung):
            self._drop_batch_toast()  # all it called you for is answered

    def _ring_batch(self, how: str, ready: list[str]) -> None:
        """One ring and one toast for the held sessions that are `ready`, which aren't held after. At the batch time
        (`how` BATCH), the toast is the batch's, "3 decisions waiting", which opens the decisions screen; rung at
        once, one session has its own alert. Not one you're looking at: the one you're on, or its card on the
        decisions screen."""
        held = sorted(ready, key=lambda key: self._held[key])
        for key in held:
            del self._held[key]
        here = self._focused_session()
        listing = isinstance(self.screen, DecisionsScreen)
        cards = {key: self.card_for(key) for key in held}
        held = [key for key in held if not (here is not None and key == here.session_id)
                and not (listing and cards[key] is not None)]
        self.cards_changed()
        if not held:
            return
        if how != attention_mod.BATCH and len(held) == 1:
            self._alert(self.sessions[held[0]], cards[held[0]], how=how)
            return
        decided = [key for key in held if cards[key] is not None]
        others = len(held) - len(decided)
        if not others:
            title = f"{counted(len(decided), 'decision')} waiting"
        elif decided:
            title = f"{len(held)} waiting on you: {counted(len(decided), 'decision')} and {counted(others, 'session')}"
        else:
            title = f"{counted(others, 'session')} waiting on you"
        lines = []
        for key in held[:BATCH_LINES]:
            s, card = self.sessions[key], cards[key]
            name = pane_title(s, self.space_of.get(key, ""))
            if card is not None:
                lines.append(f"{escape(card.title or name)}: [b]{escape(shortened(card.question, 100))}[/b]")
            else:
                lines.append(f"{escape(name)} {waits_how(s)}")
        if len(held) > BATCH_LINES:
            lines.append(f"…and {len(held) - BATCH_LINES} more")
        jump, listed = escape(keys_mod.name("jump")), escape(keys_mod.name("decisions"))
        if decided:
            go = (f"[@click=app.open_decisions] Decide [/]  [dim]or press {listed}"
                  f"{f' · {jump} goes to each' if others else ''}[/dim]")
        else:
            go = f"[@click=app.jump] Go to {'them' if others > 1 else 'it'} [/]  [dim]or press {jump}[/dim]"
        toast = Notification("\n".join([*lines, go]), title=title, severity="warning", timeout=30, markup=True)
        self._drop_batch_toast()
        self._batch_toast, self._batch_rung = toast, set(held)
        self.post_message(Notify(toast))
        self.bell()
        attention_mod.ring(held, how=how)  # one interruption, for the measures (M)

    def _drop_batch_toast(self) -> None:
        toast, self._batch_toast, self._batch_rung = self._batch_toast, None, set()
        if toast is not None:
            self._unnotify(toast)

    def batch_line(self) -> str:
        """What the decisions screen's top line says while batched: what's held and when the next batch is, by
        the clock. With quiet alerts, how many wait for you to pause, or to be done with what's in front. Empty while
        it rings at once."""
        if self.quiet():
            until = f"until you're done with {self.front_name()}" if self.front else "until you pause"
            return f"{len(self._held)} held {until}" if self._held else ""
        at = self._next_batch
        if not self.batch_schedule().batched or at is None:
            return ""
        local = at.astimezone()
        today = datetime.now(timezone.utc).astimezone().date()
        when = f"at {local:%H:%M}" if local.date() == today else f"tomorrow at {local:%H:%M}"
        if self._held:
            return f"{len(self._held)} queued for the next batch, {when}"
        return f"nothing queued; the next batch is {when}"

    def action_open_decisions(self) -> None:
        """The decisions screen, from a batch's toast: opened, and not closed if it's open already."""
        self._drop_batch_toast()
        # As b opens it, though from a click while you type in a box too: there b would type.
        if self.decisions_on() and not isinstance(self.screen, (DecisionsScreen, ModalScreen)):
            self.push_screen(DecisionsScreen())

    # Quiet alerts -------------------------------------------------------------------------------

    def quiet(self) -> bool:
        """Whether the sessions agentlens runs call you only when needed, once you pause: as batching, only with
        decision cards on, which say what a session needs."""
        return self.config.decision_cards and self.config.quiet_alerts

    def wrote(self, key: str) -> None:
        """You're writing to this session: with quiet alerts, the others don't ring for a few minutes."""
        self._wrote = (key, datetime.now(timezone.utc))

    def held_back(self, key: str, now: datetime | None = None) -> bool:
        """Whether, with quiet alerts, a session that needs you waits: you're on another, by what you put in front or
        by what you've just written."""
        if self.front and not self.in_front(key):
            return True
        return batching.writing_elsewhere(self._wrote, key, now or datetime.now(timezone.utc))

    def done(self, s: LiveSession) -> bool:
        """Whether, with quiet alerts, its turn ended with nothing that waits on you."""
        driven = self.driven.get(s.session_id)
        return driven is not None and driven.finished and s.state == WAITING and self.quiet()

    def in_front(self, key: str) -> bool:
        """Whether a session is what you've put in front, or one of that goal's."""
        found = self.goal_role(key)
        return key == self.front or (found is not None and GOAL_VIEW + found[0].id == self.front)

    def front_name(self) -> str:
        """What's in front, as its pane is called: a goal by its name."""
        if self.front.startswith(GOAL_VIEW):
            return f"◆ {self._view_name(self.front)}"
        s = self.sessions.get(self.front)
        return shortened(pane_title(s, self.space_of.get(self.front, "")), 50) if s is not None else ""

    def front_note(self, key: str) -> Text:
        """After what's in front: how many of the others wait on you, and the key that lets them back."""
        others = sum(1 for sid in self._needing if not self.in_front(sid))
        return Text(f"{f'  ·  {others} waiting' if others else ''}  ·  {key} lets the rest back", style="dim")

    def _front_changed(self) -> None:
        """Show what's in front, or that nothing is any more: on the wall, and at the top of a zoomed session."""
        self._apply_visibility()
        self._show_zoomed()

    def _show_zoomed(self) -> None:
        if isinstance(self.screen, ZoomScreen) and self.screen.session_id in self.sessions:
            self.screen.show(self.sessions[self.screen.session_id], datetime.now(timezone.utc))

    def action_in_front_typing(self) -> None:
        self.action_in_front()

    def action_in_front(self) -> None:
        """Put the session you're on, or its goal, in front: the wall shows only that, and what the others need waits.
        Again, and they're back, and what waited calls you now, in one go."""
        if not self.quiet():
            self.notify(f"Pick quiet alerts first, in the settings ({keys_mod.name('settings')}) under Questions and alerts, "
                        "with decision cards on.", title="Nothing put in front", timeout=6)
            return
        if self.front:
            self._wrote = None  # you're done with it: no pause to wait for
            self._leave_front()
            return
        session = self._focused_session()
        if session is None:
            self.notify("Go to a session first.", timeout=3)
            return
        found = self.goal_role(session.session_id)
        self.front = GOAL_VIEW + found[0].id if found is not None else session.session_id
        self._front_changed()
        self.cards_changed()

    def _leave_front(self) -> None:
        if not self.front:
            return
        self.front = ""
        self._front_changed()
        self._batch_check()
        self.cards_changed()

    def needs_you(self, s: LiveSession) -> bool:
        """Whether it waits on you, and you haven't read it since it started to. Not one that's just done, with quiet
        alerts on."""
        return self.unread(s) and not self.done(s)

    def unread(self, s: LiveSession) -> bool:
        """Whether its turn ended, or it asks something, and you haven't read it since. One a program runs
        waits on that program, even for a question or a permission."""
        return s.state in NEEDS_YOU and not s.by_program and not self.read.has_read(s.session_id, s.since)

    def mark_read(self, s: LiveSession) -> None:
        """You've had this session in front of you while it needs you: it stops counting as needing
        you, and its pane dims, until it next starts to."""
        if not self.unread(s):
            return
        self.read.mark(s.session_id, s.since)
        for pane in self._wall_panes():  # the wall's, also from a zoom
            if pane.session_id == s.session_id:
                pane.paint()
        self.call_later(self._show_read)  # once a refresh under way has the wall's sessions in

    def _show_read(self) -> None:
        # Not _apply_visibility: from a zoom, its focus fallback would move the wall's focus. With
        # only sessions that need you showing, this one goes at the next refresh.
        self._update_sidebar()
        self._summary()
        self._rearrange()

    def _drop_alert(self, session_id: str) -> None:
        """Forget a session's alert, and take its toast off the screen if it's still up."""
        toast = self._alerts.pop(session_id, None)
        if toast is not None:
            self._unnotify(toast)

    def visited(self, session_id: str) -> None:
        """You're in this session now: commands act on it, and its alert has been followed."""
        self._last_key = session_id
        self._drop_alert(session_id)
        if self._following is None:  # else it's about to, for the last of several steps
            self._follow()

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.InputEvent):
            self._busy_at = time.monotonic()
        if isinstance(event, events.Key):
            # Read, then sent on to the pane you're on, from where it comes back here to do what it's for.
            if event.is_forwarded:
                self._keys_coming.discard(event)
            elif isinstance(self.focused, SessionPane):
                self._keys_coming.add(event)
        await super().on_event(event)

    def _step_to(self, pane: SessionPane, left: SessionPane) -> None:
        """Go from one pane to another with an arrow key. Where you are, and the wall laid out for it, show in the same
        frame: with the key held down, one that came between them had you on a line while the session you'd left was
        still open. With more keys waiting, those go first: when agentlens is slower than the key repeats, several
        steps share a frame, and it stops where you let go."""
        wall: WallScreen = self.screen  # type: ignore[assignment]
        wall.hold_frames()
        # At once, not with focus(), which waits its turn: with much going on, the next key came before it had, set out
        # from the same session, and two presses made one step. The panes know of it at once too, for their looks.
        left.set_reactive(SessionPane.has_focus, False)
        pane.set_reactive(SessionPane.has_focus, True)
        wall.set_focus(pane)
        self._stepped |= {left, pane}
        if self._following is not None:
            self._following.cancel()
        # The time is for a key that turns out to go elsewhere: one waiting is here in far less.
        self._following = asyncio.get_running_loop().call_later(KEY_COMES, self._follow_step)
        self.visited(pane.session_id)
        if not self._keys_coming:
            self._follow()
        elif self.config.wall != config_mod.WALL_FULL:
            self._plan_wall()  # the next step goes by where the panes are once you're here

    def _follow_step(self) -> None:
        try:
            self._follow()
        except Exception as error:  # noqa: BLE001 - as Textual reports one from a key
            self._handle_exception(error)

    def _follow(self) -> None:
        """Lay a quieter wall out for the session you're on, and paint it if you came with an arrow key."""
        if self._following is not None:
            self._following.cancel()
            self._following = None
        self._rearrange()
        if self._stepped and self._batch_count:
            # Textual is putting something else on the screen, like the footer's other keys, and paints nothing meanwhile.
            self._following = asyncio.get_running_loop().call_later(KEY_COMES, self._follow_step)
        elif self._stepped:
            stepped, self._stepped = [pane for pane in self._stepped if pane.is_attached], set()
            wall: WallScreen = self.screen_stack[0]  # type: ignore[assignment]
            wall.paint_now(self.query_one("#grid", Grid), stepped)

    def action_jump(self) -> None:
        """Go to a session that needs you: the newest alert you haven't followed, else the next
        session that needs you after the one you're in, in wall order. With one in front, going to another
        lets the rest back."""
        current = self._focused_session(strict=True)
        here = current.session_id if current else None
        waiting = [sid for sid, s in self.sessions.items() if self.needs_you(s) and sid != here]
        # With quiet alerts, those that have just finished come after all that wait on you.
        waiting = waiting or [sid for sid, s in self.sessions.items() if self.unread(s) and sid != here]
        if not waiting:
            self.notify("Nothing else needs you right now.", timeout=3)
            return
        unfollowed = [sid for sid in waiting if sid in self._alerts]
        if unfollowed:
            target = max(unfollowed, key=lambda sid: self._alerts[sid].raised_at)
        else:
            order = list(self.sessions)
            start = order.index(here) if here in order else -1
            target = min(waiting, key=lambda sid: (order.index(sid) - start - 1) % len(order))
        self.action_open_session(target)

    def action_open_finished(self) -> None:
        """Go to the first session that has finished, from the count at the top of the wall."""
        if sid := next((sid for sid in self.sessions if sid in self._finished), None):
            self.action_open_session(sid)

    def action_open_session(self, session_id: str) -> None:
        """Open a session full size from wherever you are; Esc then goes back to its pane."""
        session = self.sessions.get(session_id)
        if session is None:
            self.notify("That session isn't open any more.", timeout=3)
            return
        self.visited(session_id)
        if self.front and not self.in_front(session_id):
            self._leave_front()  # you've gone to another
        if isinstance(self.screen, ZoomScreen) and self.screen.session_id == session_id:
            return
        while len(self.screen_stack) > 1:
            self.pop_screen()
        if not self.front and not self._in_view(session_id):
            self._set_space(self.space_of.get(session_id, ALL))
        if self.only_needs_you and not self.needs_you(session):
            self.action_toggle_filter()
        if self.only_working and session.state not in AT_WORK:  # j, to one that needs you
            self.action_toggle_working()
        self._focus_key(session_id)
        screen = ZoomScreen(session_id)
        self.push_screen(screen)
        self.call_after_refresh(screen.show, session, datetime.now(timezone.utc))

    # Spaces and visibility ----------------------------------------------------------------

    def space_names(self) -> list[str]:
        configured = [s.name for s in self.config.spaces]
        automatic = sorted({name for name in self.space_of.values() if name not in configured})
        return [ALL, *configured, *automatic]

    def goal_views(self) -> list[str]:
        """The coordinators in the spaces list: one for each goal with a session on the wall, its lead or one of
        its tasks': this machine's coordinator's in the order they started, then each other machine's in the order
        their sessions came onto this wall."""
        on_wall = {found[0].id for sid in self.sessions if (found := self.goal_role(sid)) is not None
                   and self.goal_has_lead(found[0])}  # one handed over has no coordinator here, on or off
        return [GOAL_VIEW + goal_id for goal_id in self.all_goals() if goal_id in on_wall]

    def machine_views(self) -> list[str]:
        """Your machines in the spaces list, once the settings list another: this one, then the others, as listed."""
        return [MACHINE_VIEW, *(MACHINE_VIEW + name for name in self.machines)] if self.machines else []

    def view_names(self) -> list[str]:
        """What the spaces list has, in its order, which [ ] and ↑ ↓ step through: the spaces, the machines, then
        the coordinators."""
        return [*self.space_names(), *self.machine_views(), *self.goal_views()]

    def _in_view(self, session_id: str, view: str | None = None) -> bool:
        """Whether a session shows in a space, a machine's or a coordinator's view (by default, the one you're in)."""
        view = self.current_space if view is None else view
        if view == ALL:
            return True
        if view.startswith(GOAL_VIEW):
            found = self.goal_role(session_id)
            return found is not None and found[0].id == view.removeprefix(GOAL_VIEW)
        if view.startswith(MACHINE_VIEW):
            s = self.sessions.get(session_id)
            return s is not None and s.machine == view.removeprefix(MACHINE_VIEW)
        return self.space_of.get(session_id) == view

    def _view_name(self, view: str) -> str:
        """What a space, a machine or a coordinator is called: a coordinator by its goal's name."""
        if view == MACHINE_VIEW:
            return "This PC"
        if view.startswith(MACHINE_VIEW):
            return view.removeprefix(MACHINE_VIEW)
        if not view.startswith(GOAL_VIEW):
            return view
        goal = self.all_goals().get(view.removeprefix(GOAL_VIEW))
        return (goal.title if goal is not None else "") or "a goal"

    def _made_space(self) -> str | None:
        """The space you're in, if you made it rather than it being named after a repository:
        sessions you start there go in it, whatever folder they work in. Moving a session into a
        repository's space saves that space in your settings, but it's still the repository's."""
        name = self.current_space
        if name == ALL or name not in {s.name for s in self.config.spaces} or self._named_after_a_repository(name):
            return None
        return name

    def _named_after_a_repository(self, name: str) -> bool:
        """Whether a space has a repository's name: one an open session works in, or else one a past
        session did, from the start of its transcript."""
        if any(config_mod.repo_name(s.cwd) == name for s in self.sessions.values() if s.cwd):
            return True
        return any(config_mod.repo_name(folder) == name for folder in self._worked_in(name=name))

    def _update_sidebar(self) -> None:
        try:
            tree = self.query_one(SpacesTree)
        except NoMatches:
            return
        spaces, machines, goals = self.space_names(), self.machine_views(), self.goal_views()
        names = [*spaces, *machines, *goals]
        if self.current_space not in names:
            self.current_space = ALL
        # The machines and then the coordinators come after the spaces, each under a heading of its own, a line
        # apart.
        rows: list[str | None] = [*spaces]
        headings: dict[int, str] = {}
        for heading, views in (("MACHINES", machines), ("COORDINATORS", goals)):
            if views:
                headings[len(rows) + 1] = heading
                rows += [None, None, *views]
        if rows != self._sidebar_rows:  # rebuilt in order, so the list matches what [ ] and ↑ ↓ step through
            tree.clear()
            self._sidebar_rows = rows
            self._space_nodes = {}
            for i, name in enumerate(rows):
                if name is None:  # the gap, then the heading: nothing to select. The gap's a space: with
                    # NO_COLOR, Textual's tree fails to draw an empty line.
                    tree.root.add_leaf(Text(headings[i], style="bold dim") if i in headings else " ")
                else:
                    self._space_nodes[name] = tree.root.add_leaf(name, data=name)
        width = tree.label_width()
        for name in names:
            members = [s for sid, s in self.sessions.items() if self._in_view(sid, name) and self.on_wall(sid, name)]
            label = Text()
            label.append("▶ " if name == self.current_space else "  ", style="bold")
            if name.startswith(GOAL_VIEW):
                label.append("◆ ", style=self.coordinator_color)
            counts = Text(f"  {len(members)}", style="dim")
            waiting = sum(1 for s in members if self.needs_you(s))
            if waiting:
                # A space after the dot: a font without ●, like Ubuntu's, borrows a wider one that runs over the next cell.
                counts.append(f"  ● {waiting}", style="bold yellow")
            remote = self.machines.get(name.removeprefix(MACHINE_VIEW)) if name.startswith(MACHINE_VIEW) else None
            if remote is not None and remote.status == remote_mod.FAILED:  # its sessions aren't here, not none
                counts = Text("  can't reach", style=self.palette.error)
            elif remote is not None and remote.status == remote_mod.CONNECTING:
                counts = Text("  connecting…", style="dim")
            called = Text(self._view_name(name), style="bold" if name == self.current_space else "")
            if width:  # a long name is cut short, so the list doesn't scroll sideways and its counts show
                called.truncate(max(4, width - label.cell_len - counts.cell_len), overflow="ellipsis")
            label.append_text(called)
            label.append_text(counts)
            node = self._space_nodes[name]
            if node.label != label:  # type: ignore[attr-defined]
                node.set_label(label)  # type: ignore[attr-defined]
        line = rows.index(self.current_space)
        if tree.cursor_line != line:
            tree.scroll_to_line(line, animate=False)
        tree.cursor_line = line

    @on(Tree.NodeSelected, "#spaces")
    def _space_selected(self, event: Tree.NodeSelected) -> None:
        if event.node.data is None:  # the coordinators' heading, or the gap above it
            self._update_sidebar()  # the cursor goes back to where you are
            return
        self._set_space(event.node.data)

    def _set_space(self, name: str | None) -> None:
        if name:
            self._leave_front()  # you're looking at others
        if not name or name == self.current_space:
            return
        self.current_space = name
        self.config.last_space = name
        self._save_space_soon()
        self._update_sidebar()
        self._apply_visibility()

    def action_space(self, delta: int, wrap: bool = True) -> None:
        names = self.view_names()
        index = (names.index(self.current_space) if self.current_space in names else 0) + delta
        self._set_space(names[index % len(names) if wrap else max(0, min(len(names) - 1, index))])

    def _shows(self, session_id: str) -> bool:
        """Whether a session's pane shows on the wall: in the view you're in, past the filters, and as goals, not
        sessions has it (on_wall)."""
        s = self.sessions.get(session_id)
        if self.front:  # only that, whichever space it's in; a goal, as much of it as showed before
            return s is not None and self.in_front(session_id) and self.on_wall(session_id)
        return (s is not None and self._in_view(session_id) and (not self.only_needs_you or self.needs_you(s))
                and (not self.only_working or s.state in AT_WORK) and self.on_wall(session_id))

    def _apply_visibility(self) -> None:
        for pane in self._wall_panes():
            pane.display = self._shows(pane.session_id)
        self._layout()
        self._summary()
        if self.focused is None or (isinstance(self.focused, SessionPane) and not self.focused.display):
            first = next(iter(self._visible_panes()), None)
            if first:
                first.focus()

    def _summary(self) -> None:
        sessions = list(self.sessions.values())
        needing = frozenset(sid for sid, s in self.sessions.items() if self.needs_you(s))
        needs = len(needing)
        finished = frozenset(sid for sid, s in self.sessions.items() if self.done(s) and self.unread(s))
        working = sum(1 for s in sessions if s.state == WORKING)
        background = sum(1 for s in sessions if s.state == BACKGROUND)
        read_only = Counter(s.provider for s in sessions
                            if s.provider != providers.CLAUDE and s.session_id not in self.driven)
        if (needing, finished) != (self._needing, self._finished):
            self._needing, self._finished = needing, finished
            self.refresh_bindings()  # show or hide j in the footer
            if self.front:
                self._show_zoomed()  # its top line counts those waiting
        text = Text()
        # Clickable while it counts something, like j.
        text.append(f"{needs} need you", style=Style(bold=True, meta={"@click": "app.jump"}) if needs else "dim")
        if finished:  # quiet alerts: done, with nothing for you to decide or do
            text.append("  ·  ")
            text.append(f"✓ {len(finished)} finished", style=Style(color=self.palette.claude, bold=True,
                                                                   meta={"@click": "app.open_finished"}))
        if self.config.wall == config_mod.WALL_FULL:
            text.append(f"  ·  {working} working  ·  {background} waiting on agents  ·  {len(sessions) - read_only.total()} open")
        else:  # only what there is; the spaces list has how many are open
            text.append("".join(f"  ·  {n} {what}" for n, what in ((working, "working"), (background, "waiting on agents")) if n))
            if not needs:
                text = text[len("0 need you"):]
                text = text[5:] if text.plain.startswith("  ·  ") else text
        for provider in self.config.others():
            if read_only[provider]:  # recent: whether they're open isn't known
                text.append(f"  ·  {read_only[provider]} from {providers.get(provider).name}")
            if self.sources[provider].error:  # with the ones it read before, if it did
                text.append("  ·  ")
                text.append(f"can't read {providers.get(provider).name}", style=self.palette.error)
        if answered := self.pilot_new():  # clickable, like the count of those that need you
            text.append("  ·  ")
            text.append(f"autopilot answered {answered}",
                        style=Style(color=self.palette.notice, bold=True, meta={"@click": "app.autopilot_log"}))
        # Likewise: the decisions screen, for what's to decide and the goals' summaries that it lists too.
        ended = sum(1 for card_id, _ in self._cards_seen if card_id.startswith(f"{goal_wall_mod.KIND}:"))
        if cards := len(self._cards_seen) - ended:
            text.append("  ·  ")
            text.append(f"{cards} to decide", style=Style(color=self.palette.you, bold=True,
                                                          meta={"@click": "app.decisions"}))
        if ended:  # goals, not sessions: their summaries, to read
            text.append("  ·  ")
            text.append(f"{counted(ended, 'goal')} done", style=Style(color=self.coordinator_color, bold=True,
                                                                       meta={"@click": "app.decisions"}))
        for machine in self.machines.values():  # one that isn't connected: its sessions aren't on the wall
            if machine.status == remote_mod.FAILED:
                text.append("  ·  ")
                text.append(f"can't reach {machine.name}",  # Claude Code's usage lists the machines, and why
                            style=Style(color=self.palette.error, meta={"@click": "app.usage('claude')"}))
            elif machine.status == remote_mod.CONNECTING:
                text.append(f"  ·  connecting to {machine.name}…", style="dim")
        where = Text()
        if self.front:
            where.append(f"in front: {self.front_name()}", style="bold")
            where.append(self.front_note(keys_mod.name("in-front")))
        elif self.current_space.startswith(GOAL_VIEW):
            where.append(f"coordinator: ◆ {self._view_name(self.current_space)}", style="bold")
        elif self.current_space.startswith(MACHINE_VIEW):
            where.append(f"machine: {self._view_name(self.current_space)}", style="bold")
        elif self.current_space != ALL:
            where.append(f"space: {self.current_space}", style="bold")
        if (self.only_needs_you or self.only_working) and not self.front:
            hidden = (f"need you ({keys_mod.name('toggle-filter')})" if self.only_needs_you
                      else f"are working ({keys_mod.name('toggle-working')})")
            where.append(f"{'   ' if where else ''}showing only sessions that {hidden}", style="italic")
        if text != self._summary_text:  # this runs on every streamed word
            self._summary_text = text
            self.query_one("#summary", Static).update(text, layout=False)  # one line, always
        if where != self._where_text:
            self._where_text = where
            label = self.query_one("#where", Static)
            label.update(where)  # its width follows it
            label.display = bool(where)
        grid = self.query_one("#grid", Grid)
        empty = [child for child in grid.children if child.id == "empty"]
        visible = self._visible_panes()
        if not visible:
            spaces = f"{keys_mod.name('space-prev')} and {keys_mod.name('space-next')} switch spaces"
            if (self.current_space != ALL and not self.current_space.startswith((GOAL_VIEW, MACHINE_VIEW))
                    and self.current_space not in self.space_of.values()):
                message = f"No sessions in {self.current_space}. {keys_mod.name('new-session')} starts one here; {spaces}."
            elif not sessions:
                message = self._nothing_open()
            else:
                filter_key = keys_mod.name("toggle-working" if self.only_working else "toggle-filter")
                message = f"Nothing to show in this view. {spaces}, {filter_key} shows everything again."
            # As Text: as markup, "[ and ]" is a tag and vanishes.
            if not empty:
                grid.mount(Static(Text(message), id="empty"))
            elif message != self._empty_text:  # from one empty space to another
                empty[0].update(Text(message))
            self._empty_text = message
        else:
            for widget in empty:
                widget.remove()

    def _nothing_open(self) -> str:
        others = self.config.others()
        if not others:
            return (f"No open Claude Code sessions.\n\n{keys_mod.name('new-session')} starts one here, to type into. One you "
                    "start in a terminal or an editor appears here too, to follow.\n"
                    f"{keys_mod.name('settings')} sets what happens when a session needs you: you answer, or agentlens helps.\n"
                    f"{keys_mod.name('show-keys')} lists every key.")
        if any(not self.sources[p].current and not self.sources[p].error for p in others):
            return f"Looking for your {self._whose()} sessions…"
        found = ["No open Claude Code sessions."] if self.config.shows(providers.CLAUDE) else []
        for provider in others:
            name, error = providers.get(provider).name, self.sources[provider].error
            found.append(f"{name}'s couldn't be read: {error}" if error else
                         f"No session was active in {name} in the past day. Start one there and it appears here.")
        return " ".join(found)

    # Layout and navigation ----------------------------------------------------------------

    def _wall_panes(self) -> list[SessionPane]:
        """Every pane on the wall, in its order, those that don't show too, and also while a zoom or a dialog is on top.
        They're the grid's own children: a query goes through all that's in them as well, by the rules for CSS, and
        this runs several times for each redraw. None once agentlens is closing and the wall is gone."""
        try:
            grid = self.query_one("#grid", Grid)  # the app's own: the wall's screen, whichever is on top
        except NoMatches:
            return []
        return [child for child in grid.children if isinstance(child, SessionPane)]

    def _visible_panes(self) -> list[SessionPane]:
        return [p for p in self._wall_panes() if p.display]

    def usual_model(self) -> str | None:
        """The model most sessions here run on, which a quieter wall leaves unsaid."""
        models = Counter(s.model for s in self.sessions.values() if s.model)
        return max(models, key=lambda m: models[m]) if len(self.sessions) > 1 and models else None

    def _at_rest(self, pane: SessionPane) -> bool:
        """Whether a session is done with for now: not at work, and you've opened it since it stopped."""
        s = self.sessions.get(pane.session_id)
        return s is not None and s.state in wall_layout.AT_REST and not self.unread(s) and not pane.has_draft()

    def _wall_keys(self, panes: list[SessionPane]) -> list[str]:
        """The sessions showing, in wall order, wherever their panes are just now."""
        keys = [p.session_id for p in panes]
        if self.config.wall == self._wall_shown == config_mod.WALL_FULL:
            return keys  # as they came
        order = {sid: i for i, sid in enumerate(self.sessions)}
        return sorted(keys, key=lambda sid: order.get(sid, len(order)))

    def _plan_wall(self) -> bool:
        """Work out where the panes go, without moving them. Whether they can: not while you're clicking."""
        if self._wait_for_mouse():
            return False
        panes, wall = self._visible_panes(), self.config.wall
        grid = self.query_one("#grid", Grid)
        showing = {p.session_id for p in panes}
        on = self._last_key if self._last_key in showing else None
        resting = set() if wall == config_mod.WALL_FULL else {p.session_id for p in panes if self._at_rest(p)}
        plan = wall_layout.plan(wall, self._wall_keys(panes), resting, on,
                                self._wall_plan.lines if self._wall_plan is not None else frozenset(),
                                self.config.columns, grid.size.height, self._large,
                                {k: s.since for k in showing if (s := self.sessions.get(k)) is not None and s.since})
        if plan.large is None:
            self._large = None
        elif on is not None:  # not while the wall fills up, before you're on any
            self._large = plan.large
        self._wall_plan = plan
        return True

    def _layout(self) -> None:
        if not self._plan_wall() or self._wall_plan is None:
            return
        panes, wall = self._visible_panes(), self.config.wall
        on = self._last_key if self._last_key in self._wall_plan.order else None
        wall_layout.arrange(self.query_one("#grid", Grid), panes, self._wall_plan, wall, on)
        if wall != config_mod.WALL_FULL or self._wall_shown != wall:  # their sizes change as you go
            self.call_after_refresh(lambda: [p.catch_up() for p in panes if p.is_attached])
        self._wall_shown = wall

    def _rearrange(self) -> None:
        """After something a quieter wall goes by has changed: the session you're on, or what one is doing."""
        if self.config.wall != config_mod.WALL_FULL:
            self._layout()

    def enlarge(self, key: str) -> bool:
        """Make a session the large one, on a wall that has one. Whether it wasn't yet."""
        if self.config.wall != config_mod.WALL_LARGE or self._large == key or len(self._visible_panes()) < 2:
            return False
        self._large = key
        self._rearrange()
        return True

    def hold_wall(self, down: bool) -> None:
        """You're clicking: a quieter wall's panes stay where they are until you've had time for a second click."""
        self._wall_held = time.monotonic() + (HOLD_DRAG if down else HOLD_CLICK)

    def _wait_for_mouse(self) -> bool:
        left = self._wall_held - time.monotonic()
        if self.config.wall == config_mod.WALL_FULL or self._wall_shown != self.config.wall or left <= 0:
            return False
        if self._wall_timer is not None:
            self._wall_timer.stop()
        self._wall_timer = self.set_timer(min(left, HOLD_CLICK) + 0.01, self._rearrange)
        return True

    def _current_columns(self) -> int:
        return self.query_one("#grid", Grid).styles.grid_size_columns or 1

    def action_columns(self, delta: int) -> None:
        if self.config.wall == config_mod.WALL_LARGE:
            self.notify(f"The wall is “{wall_layout.NAMES['large'][0]}”, which has one column beside the large session. "
                        f"Settings ({keys_mod.name('settings')}), Look and keys, has the others.", timeout=6)
            return
        self.config.columns = max(1, min(6, self._current_columns() + delta))
        self._save_config()
        self._layout()

    def action_move(self, dx: int, dy: int) -> None:
        if self.screen is not self.screen_stack[0] or isinstance(self.focused, SpacesTree):
            return
        panes = self._visible_panes()
        by_key = {p.session_id: p for p in panes}
        plan = self._wall_plan
        if plan is None or set(plan.order) != set(by_key):
            self._layout()
            plan = self._wall_plan
        here = self.focused if self.focused in panes else panes[0] if panes else None
        if here is None or plan is None or here.session_id not in plan.order:
            if dx < 0 and self.config.sidebar:
                self.query_one(SpacesTree).focus()
            return
        to = wall_layout.step(plan, here.session_id, dx, dy)
        if to is None and self.config.sidebar:
            self.query_one(SpacesTree).focus()  # off the left edge of the grid, into the spaces list
            return
        if to is None:
            to = plan.order[max(0, plan.order.index(here.session_id) - 1)]
        if by_key[to] is not self.focused:
            self._step_to(by_key[to], here)

    def action_focus_sessions(self) -> None:
        """Back to the grid, on the pane you were last in if it's still showing."""
        panes = self._visible_panes()
        pane = next((p for p in panes if p.session_id == self._last_key), panes[0] if panes else None)
        if pane is not None:
            pane.focus()

    def action_toggle_filter(self) -> None:
        self.only_needs_you = not self.only_needs_you
        self.only_working = False  # one filter or the other: nothing both needs you and is working
        self._apply_visibility()

    def action_toggle_working(self) -> None:
        self.only_working = not self.only_working
        self.only_needs_you = False
        self._apply_visibility()

    def action_toggle_sidebar(self) -> None:
        self.config.sidebar = not self.config.sidebar
        self._save_config()
        self._show_sidebar()

    def _show_sidebar(self) -> None:
        self.query_one(Sidebar).set_class(not self.config.sidebar, "hidden")
        if not self.config.sidebar and isinstance(self.focused, SpacesTree):
            self.action_focus_sessions()

    def action_toggle_view(self) -> None:
        self.view_mode = "activity" if self.view_mode == "conversation" else "conversation"
        self.notify(f"{self.view_mode.capitalize()} view", timeout=2)
        self._repaint()

    def action_toggle_tools(self) -> None:
        self.config.show_tools = not self.config.show_tools
        self._save_config()
        self.notify("Tool calls " + ("shown" if self.config.show_tools else "hidden"), timeout=2)
        self._repaint()

    def action_toggle_times(self) -> None:
        self.config.show_times = not self.config.show_times
        self._save_config()
        self._repaint()

    def _focused_session(self, strict: bool = False) -> LiveSession | None:
        """The session you're in: the zoomed one, or the pane that has focus (also while you
        type in its box). Unless strict, falls back to the pane you were last in, so commands
        from the palette (which takes focus while open) act on it."""
        if isinstance(self.screen, ZoomScreen):
            return self.sessions.get(self.screen.session_id)
        node = self.focused
        while node is not None:
            if isinstance(node, SessionPane):
                return self.sessions.get(node.session_id)
            node = node.parent
        if not strict and self.screen is self.screen_stack[0]:
            return self.sessions.get(self._last_key or "")
        return None

    def action_show_keys(self) -> None:
        self.push_screen(KeysScreen())

    def action_zoom(self) -> None:
        session = self._focused_session()
        if session is None or isinstance(self.screen, ZoomScreen):
            return
        if self.enlarge(session.session_id):  # one beside the large one takes its place first
            return
        self.push_screen(ZoomScreen(session.session_id))  # it shows the session as it mounts

    def action_move_to_space(self) -> None:
        session = self._focused_session()
        if session is None:
            return
        options = [n for n in self.space_names() if n != ALL]

        def chosen(name: str | None) -> None:
            if not name:
                return
            key = session.session_id
            driven = self.driven.get(key)
            if driven is not None and not driven.session_id:
                self.driven_space[key] = name  # saved once Claude Code gives it an id (see _flush_driven)
            else:
                # A session run here is saved under Claude Code's id: its pane's key is new every launch.
                self.driven_space.pop(key, None)
                self.config.assign(driven.session_id if driven else key, name)
                self._save_config()
            self.space_of[key] = name
            self.notify(f"Moved to {name}", timeout=3)
            self.action_refresh()

        self.push_screen(MoveToSpaceScreen(session.title, options), chosen)

    def action_autopilot(self) -> None:
        """The next autopilot level for the session you're on: off, balanced, autonomous, then off. Its
        own, until it comes round to your setting's, when it follows your setting again. Not on a
        goal's panes: the coordinator answers there, instead of autopilot."""
        session = self._focused_session()
        if session is None:
            return
        if self.elsewhere(session, "its autopilot is set in the agentlens there.") or self._cant(
                session, providers.MESSAGE):
            return
        driven = self.driven.get(session.session_id)
        if driven is None:
            self.notify(f"Autopilot answers for you in the sessions agentlens runs. {self._how_to_type(session)}",
                        title="Not one agentlens runs", timeout=8)
            return
        if self._handed_over(driven.key):
            self.notify("It does a task another program handed over: what it asks is for that program, or for you.",
                        title="No autopilot on this pane", timeout=6)
            return
        if driven.on_turn_end is not None:
            self.notify(f"The coordinator answers for this goal's sessions. How much it decides on its own "
                        f"follows your autopilot setting, {self.config.autopilot}.",
                        title="No autopilot on this pane", timeout=6)
            return
        levels = list(autopilot_mod.LEVELS)
        level = levels[(levels.index(driven.autopilot) + 1) % len(levels)] if driven.autopilot in levels else levels[1]
        setting = self.config.autopilot
        driven.own_autopilot = level != setting
        driven.set_autopilot(level)
        if driven.remembered:
            self._remember_entry(driven)
            self._save_config()
        what = {"off": "Every turn that ends is yours again.",
                "balanced": "When a turn ends, Sonnet reads the reply and gives the go-aheads for you. "
                            "Anything else it leaves for you, saying what it needs.",
                "autonomous": "When a turn ends, Sonnet reads the reply and answers it for you, through "
                              "checking and pushing the work. Big design decisions, releases and deletes you "
                              "can't get back it leaves for you."}
        if driven.own_autopilot:
            title, which = f"Autopilot for this pane: {level}", f"The others follow your setting, {setting}."
        else:
            title, which = f"Autopilot: {level}, your setting", "This pane follows your setting again."
        self.notify(f"{what[level]} {which} {keys_mod.name('autopilot')} again changes it.", title=title, timeout=6)

    def action_attach(self) -> None:
        session = self._focused_session()
        if session is None or self.elsewhere(session, "attach to it there.") or self._cant(
                session, providers.BACKGROUND):
            return
        if session.kind != "background":
            self.notify(
                "This is an interactive session; switch to it in its terminal or editor. "
                "Run /bg in it to make it attachable from here.",
                title=session.label,
            )
            return
        if session.provider != providers.CLAUDE:
            try:
                command, env = self.provider_of(session.provider).attach(
                    self.config.program(session.provider), providers.native_id(session.provider, session.session_id))
            except RuntimeError as e:
                self.notify(str(e), title=session.label, severity="warning", timeout=8)
                return
            self._in_terminal(command, session.cwd, env)
            return
        claude = shutil.which("claude")
        if not claude:
            self.notify(NO_CLAUDE, title="Can't find Claude Code", severity="error", timeout=10)
            return
        with self.suspend():
            subprocess.run([claude, "attach", session.job_id or session.session_id])
            terminal.set_title()  # Claude Code named the tab while you were in it
        self.action_refresh()

    # Copying and links ----------------------------------------------------------------------

    def copy_to_clipboard(self, text: str, what: str = "") -> None:
        if not text:
            return
        if self._copy(text):
            self.notify(describe_copy(text), title=f"Copied {what}".strip(), timeout=2)
        else:
            self.notify(COPY_FAILED, title="Couldn't copy", severity="warning", timeout=10)

    def _copy(self, text: str) -> bool:
        """Copy, and say whether it can have worked."""
        super().copy_to_clipboard(text)  # through the terminal (OSC 52), which also works over SSH
        # and straight to the system clipboard, for terminals that ignore OSC 52
        return clipboard.copy(text) or terminal.takes_copies()

    def action_copy_reply(self) -> None:
        session = self._focused_session()
        reply = next((e.detail or e.text for e in reversed(session.feed) if e.kind == "claude"), "") if session else ""
        speaker = providers.get(session.provider if session else providers.CLAUDE).speaker
        if not reply:
            self.notify(f"Nothing from {speaker} to copy yet.", timeout=3)
            return
        self.copy_to_clipboard(reply, f"{speaker}'s last reply")

    def open_link(self, href: str, widget: Widget | None = None) -> None:
        """A link you clicked: web pages open in your browser, files in your editor. Anything
        else is copied rather than handed to the system to open."""
        if re.match(r"https?://", href, re.IGNORECASE):
            self.notify(href, title="Opening in your browser", timeout=3)
            self.open_url(href)
            return
        session = self._session_of(widget)
        if session is not None and session.machine:
            copied = " The link is copied instead." if self._copy(href) else ""
            self.notify(f"That file is on {session.machine}, not on this machine.{copied}", title="Can't open that link",
                        timeout=6)
            return
        found = file_link(href, session.cwd if session else "")
        if found is not None and found[0].is_file():
            self.open_in_code_editor(str(found[0]), found[1])
            return
        copied = " The link is copied instead." if self._copy(href) else ""
        reason = f"{found[0]} isn't a file." if found else "agentlens only opens web pages and files."
        self.notify(reason + copied, title="Can't open that link", severity="warning", timeout=6)

    def _session_of(self, widget: Widget | None) -> LiveSession | None:
        node = widget
        while node is not None:
            if isinstance(node, SessionPane):
                return self.sessions.get(node.session_id)
            if isinstance(node, ZoomScreen):
                return self.sessions.get(node.session_id)
            node = node.parent
        return self._focused_session()

    # Your other machines ---------------------------------------------------------------------

    def _sync_machines(self) -> None:
        """Connected to the machines the settings list, as they list them now: one taken off them, or reached
        another way, is let go of first, and its sessions leave the wall with it."""
        listed = {machine.name: machine for machine in self.config.machines}
        dropped = [remote for name, remote in self.machines.items() if listed.get(name) != remote.machine]
        for remote in dropped:
            del self.machines[remote.name]
            self._told_unreachable.discard(remote.name)
            self.run_worker(remote.stop(), group="machines", exclusive=False)
        for machine in self.config.machines:
            if machine.name in self.machines:
                continue
            self.machines[machine.name] = remote = remote_mod.RemoteMachine(
                machine, on_change=self._remote_changed, on_status=self._remote_status, on_usage=self._remote_usage,
                on_budget=self._remote_budget, on_notice=self._remote_notice, connect=self.remote_connect,
                shows=lambda: self.config.others())
            remote.start()
        if dropped:
            now = datetime.now(timezone.utc)
            self._apply(self._monitored, now)
            self._show_budget(now)  # without its share
            self._paint_usage()

    def _remote_changed(self, machine: remote_mod.RemoteMachine, keys: set[str], panes: bool) -> None:
        """What another machine's wall changed: its panes here, all of them if some came or went, else the
        ones that changed, as a session run here repaints."""
        if not self.is_running:
            return
        now = datetime.now(timezone.utc)
        if panes:
            self._apply(self._monitored, now)
            self._focus_opened(machine)
            return
        hidden = set(self.config.hidden_sessions)
        shown = {p.session_id: p for p in self._wall_panes()}
        for key in keys:
            live = machine.sessions.get(key)
            if live is None or key in hidden or key not in self.sessions:
                continue
            self.sessions[key] = live
            self.space_of[key] = self._space_for(live)
            if key in shown:
                shown[key].space = self.space_of[key]
                shown[key].show(live, now)
            self._notify_if_needed(live)
            if isinstance(self.screen, ZoomScreen) and self.screen.session_id == key:
                self.screen.show(live, now)
        self._goal_panes_changed(keys, shown)
        self._update_sidebar()
        self._summary()

    def _focus_opened(self, machine: remote_mod.RemoteMachine) -> None:
        """The session you asked another machine to start, once it's on the wall: the pane you're in, as one
        started here is."""
        opening = self._opening.get(machine.name)
        if opening is None:
            return
        had, asked = opening
        if time.monotonic() - asked > OPENING_SECONDS:
            del self._opening[machine.name]  # one that comes on now is that machine's own doing
            return
        new = [key for key in machine.driven if key not in had]
        if new:
            del self._opening[machine.name]
            self.call_after_refresh(self._focus_key, new[0])

    def _remote_status(self, machine: remote_mod.RemoteMachine) -> None:
        """A machine connected, or couldn't be reached: said once, and again once it's back."""
        if machine.status != remote_mod.CONNECTED:
            self._opening.pop(machine.name, None)  # back, all its sessions would be new
        if not self.is_running:
            return
        if machine.status == remote_mod.CONNECTED:
            if machine.name in self._told_unreachable:
                self._told_unreachable.discard(machine.name)
                self.notify("Its sessions are on the wall again.", title=f"{machine.name} is connected", timeout=4)
            self._ask_budgets()
        elif machine.status == remote_mod.FAILED and machine.name not in self._told_unreachable:
            self._told_unreachable.add(machine.name)
            self.notify(f"{machine.error}. agentlens tries again, and says when it's back.",
                        title=f"Can't reach {machine.name}", severity="warning", timeout=10)
        self._summary()
        self._update_sidebar()  # its entry under Machines says so too
        self._paint_usage()

    def _remote_usage(self, machine: remote_mod.RemoteMachine, message: dict) -> None:
        if self.is_running and self.usage_on():
            self._adopt_usage(message, machine.name)

    def _remote_budget(self, machine: remote_mod.RemoteMachine) -> None:
        if self.is_running and self._show_budget(datetime.now(timezone.utc)) is not None:
            self._paint_usage()

    def _remote_notice(self, machine: remote_mod.RemoteMachine, text: str) -> None:
        self._opening.pop(machine.name, None)  # what it says while one starts there is why it didn't
        if self.is_running and text:
            self.notify(text, title=machine.name, timeout=6)

    async def _serve_link(self) -> None:
        """This machine's end of a link, for your other machines' agentlens to show its sessions and type into
        those it runs (agentlens.link)."""
        server = link_mod.LinkServer(link_mod.Host(wall=self._link_wall, usage=self._link_usage,
                                                   command=self._link_command, tasks=self._link_tasks,
                                                   session_tools=self._tools_for, may_run=self._may_run,
                                                   offers=self._link_offers))
        try:
            await server.start()
        except OSError as e:  # no other machine can see this one's sessions, but this one works as ever
            crash.write(e, "couldn't listen for links from your other machines")
            return
        else:
            self.link = server
        finally:
            self._link_tried.set()

    def _link_wall(self) -> tuple[dict[str, LiveSession], dict[str, dict]]:
        """This machine's own sessions on the wall, not other machines' shown here: what a link shows of it."""
        own = {key: s for key, s in self.sessions.items() if not s.machine}
        # One of another program's that your first message would continue here has a box there too, which does the same.
        extras = {key: link_mod.encode_driven(there) for key, s in own.items() if self._continues_here(s)
                  and isinstance(there := self.typeable(key), NotHereYet)}
        for key, d in self.driven.items():
            if key in own:
                extras[key] = link_mod.encode_driven(d)
                if (part := self._link_goal(key, d)) is not None:
                    extras[key]["goal"] = part
        return own, extras

    def _link_goal(self, key: str, driven: DrivenSession) -> dict | None:
        """The session's part in a goal this machine's coordinator leads, for another machine's wall to show the goal
        as this one does; None if it's in none, or in one handed over, which has no lead."""
        found = self.coordinator.role(key)
        if found is None or not self.coordinator.has_lead(found[0]):
            return None
        goal, task = found
        yours = task is not None and (driven.last_yours is not None or self.coordinator.yours(goal, task))
        task_keys = {t.id: self.coordinator.key_of(goal, t) for t in goal.tasks} if task is None else {}
        return link_mod.encode_goal(goal, task, label=self.coordinator.label(key), yours=yours, task_keys=task_keys)

    def _link_offers(self) -> dict:
        """What a session another machine asks for can start in here, and the models of those that list any."""
        others = self._runs_others()
        self._ask_for_models([p for p in others if p not in self._models_asked])
        self._models_asked.update(others)
        return {"runs": [*([providers.CLAUDE] if self.config.shows(providers.CLAUDE) else []), *others],
                "models": {p: list(self._program_models[p]) for p in others if p in self._program_models}}

    def _link_usage(self) -> dict | None:
        if not self.usage_on():
            return None  # the meter is off here: nothing to share, and nothing taken from the other machine
        return link_mod.encode_usage(self.usage, self._usage_at, self.usage_from)

    def _link_command(self, message: dict) -> list[dict]:
        """What another machine sent through a link: your message or answer for a session this one runs, a
        session to start here, or its usage reading."""
        kind = message.get("type")
        if kind == "usage":
            if self.usage_on():
                self._adopt_usage(message, str(message.get("from") or "another machine"))
            return []
        if kind == "open":
            return self._open_for_link(message)
        key = str(message.get("key") or "")
        if kind == "close" and key not in self.driven and (read := self._read_only(key)) is not None:
            self._hide_session(read, quiet=True)  # it only comes off the wall, as w here has it
            return []
        if kind == "send" and key not in self.driven and self._read_only(key) is not None and self.typeable(key) is not None:
            if self.continue_here(key) is None:  # said here why
                return [{"type": "notice", "text": "That session couldn't be continued there."}]
        driven = self.driven.get(key)
        if driven is None:
            return [{"type": "notice", "text": "That session isn't open there any more."}] if kind in (
                "send", "answer", "interrupt", "close") else []
        if kind == "send":
            images = [image for image in map(remote_mod.decode_image, message.get("images") or []) if image]
            self._submit(driven, str(message.get("text") or ""), images or None)
        elif kind == "answer":
            self._answer(driven, int(message.get("number") or 0))
        elif kind == "interrupt":
            self.run_worker(driven.interrupt(), group="driven", exclusive=False)
        elif kind == "close":
            self.run_worker(self._end_driven(driven, quiet=True), group="driven", exclusive=False)
        else:
            return []
        self._mark_dirty(driven.key)
        return []

    def _link_tasks(self, message: dict) -> dict:
        """A program on this machine hands a task over, or asks after one (agentlens.tasks): what to tell it. With the
        setting off, only that."""
        said = tasks_mod.answer(message, self.handoffs, self.config.handoff_projects)
        if (told := tasks_mod.told(message, said)) is not None:
            title, text = told
            self.notify(text, title=title, timeout=8, markup=False)  # it's that program's text, not ours
        if self.handoffs is not None:
            self.cards_changed()
        return said

    def _open_for_link(self, message: dict) -> list[dict]:
        """A session another machine asked to start here, from this machine's space on its wall: in the space of
        its folder, without moving you from the pane you're in. What stops it is said back."""
        here, provider = link_mod.machine_name(), str(message.get("provider") or providers.CLAUDE)
        if provider not in providers.PROVIDERS or not (self.config.shows(provider) if provider == providers.CLAUDE
                                                       else self.config.drives(provider)):
            name = providers.get(provider).name if provider in providers.PROVIDERS else provider
            return [{"type": "notice", "text": f"{name}'s sessions are off in agentlens on {here}."}]
        typed = str(message.get("cwd") or "").strip()
        try:  # ~someone with no such user raises here on Linux; a relative path would be agentlens's own folder's
            folder = Path(typed).expanduser() if typed else None
            found = folder is not None and folder.is_absolute() and folder.is_dir()
        except (OSError, RuntimeError, ValueError):
            folder, found = None, False
        if folder is None or not found:
            return [{"type": "notice", "text": f"No such folder on {here}: {typed or '(none given)'}. "
                                               "Give its full path."}]
        mode = str(message.get("mode") or "")
        images = [image for image in map(remote_mod.decode_image, message.get("images") or []) if image]
        self.open_driven(str(folder), prompt=str(message.get("prompt") or ""), images=images or None,
                         mode=mode if mode in (PERMISSION_MODES if provider == providers.CLAUDE else providers.get(provider).modes)
                         else None, model=str(message.get("model") or "") or None, focus=False, in_space="",
                         provider=provider)
        return []

    # Background jobs -------------------------------------------------------------------------

    def start_job(self, key: str, what: str, paced: bool = False) -> None:
        self.jobs.start(key, what, paced=paced)
        for widget in self.screen_stack[0].query(Activity) if self.screen_stack else []:
            widget.wake()

    def job_step(self, key: str, step: str) -> None:
        if (job := self.jobs.get(key)) is not None:
            job.steps.append(step)

    def finish_job(self, key: str) -> None:
        self.jobs.finish(key)

    # Plan usage ------------------------------------------------------------------------------

    @property
    def usage(self) -> usage_mod.Usage:
        """Claude Code's, which your other machines' readings are of too."""
        return self.usages[providers.CLAUDE]

    @usage.setter
    def usage(self, usage: usage_mod.Usage) -> None:
        self.usages[providers.CLAUDE] = usage

    @property
    def usage_checking(self) -> bool:
        return providers.CLAUDE in self.usage_asking

    def usage_on(self, provider: str = providers.CLAUDE) -> bool:
        """Whether a provider's usage is checked: not while its sessions aren't picked."""
        return (self.config.usage_minutes > 0 and self.config.shows(provider)
                and not providers.get(provider).missing(providers.USAGE))

    def usage_name(self, provider: str) -> str:
        """Whose plan a meter says it's of: nothing with Claude Code alone, as there's no other."""
        return "" if self.config.providers == [providers.CLAUDE] == [provider] else providers.get(provider).name

    def _schedule_usage(self) -> None:
        if self._usage_timer is not None:
            self._usage_timer.stop()
        self._usage_timer = None
        if self.config.usage_minutes > 0 and (self.config.budget_dollars > 0 or any(
                self.usage_on(provider) for provider in self.config.providers)):
            self._usage_timer = self.set_interval(self.config.usage_minutes * 60, self._usage_due)

    def _usage_due(self) -> None:
        """The timed checks, each provider's by itself. Only asking Claude Code starts a session: the others are asked each time."""
        self._count_spending()
        for provider in self.config.providers:
            if provider == providers.CLAUDE:
                self._usage_tick()
            elif self.usage_on(provider):
                self.refresh_usage(provider)

    @work(thread=True, exclusive=True, group="usage-tick")
    def _usage_tick(self) -> None:
        """The timed check: asks /usage only when it's due, as each ask is a Claude Code session. Not while
        another machine's reading is about as fresh as this one's next would be: that machine asked for both."""
        if self.usage_checking:
            return
        now = datetime.now(timezone.utc)
        if (self._remote_checked is not None
                and now - self._remote_checked < timedelta(minutes=self.config.usage_minutes * FRESH_ELSEWHERE)):
            return

        def written(since: datetime) -> bool:
            return bool(budget_mod.transcripts(self.root, since))

        if usage_mod.due(self.usage, now, written):
            self.call_from_thread(self.refresh_usage)

    def refresh_usage(self, provider: str = providers.CLAUDE) -> None:
        """Ask a provider for its plan's usage now: only one whose sessions you picked, and once at a time."""
        if (provider in self.usage_asking or not self.config.shows(provider)
                or providers.get(provider).missing(providers.USAGE)):
            return
        self._count_spending()
        self.usage_asking.add(provider)
        self.usages[provider].asked = datetime.now(timezone.utc)
        if provider == providers.CLAUDE:
            self._check_claude()
        else:
            self._check_plan(provider)

    def _usage_asked(self, provider: str) -> None:
        """A check is over: answered, failed, or not wanted any more."""
        self.usage_asking.discard(provider)
        self.finish_job("usage" if provider == providers.CLAUDE else f"usage-{provider}")

    def _check_claude(self) -> None:
        self.start_job("usage", "checking your plan usage", paced=True)
        self._check_usage()

    def _check_plan(self, provider: str) -> None:
        self.start_job(f"usage-{provider}", f"checking your {providers.get(provider).name} plan usage", paced=True)
        self.run_worker(partial(self._read_plan, provider, self._reader(provider), self.usages[provider]), thread=True,
                        exclusive=True, group=f"usage-{provider}")

    def _read_plan(self, provider: str, reader: Reader, usage: usage_mod.Usage) -> None:
        windows, notes, error = None, [], ""
        try:
            windows, notes = reader.limits()
        except RuntimeError as e:
            error = str(e)
        if self.is_running and not get_current_worker().is_cancelled:
            self.call_from_thread(self._plan_read, provider, usage, windows, notes, error)

    def _plan_read(self, provider: str, usage: usage_mod.Usage, windows: list[usage_mod.Window] | None,
                   notes: list[str], error: str) -> None:
        if usage is not self.usages[provider]:
            return  # turned off, or its program changed, since: this was the old one's
        self._usage_asked(provider)
        usage.error = error  # what it said before stays, and is dimmed once it's been failing for a while
        if windows is not None:
            usage.windows = {**{k: w for k, w in usage.windows.items() if k == budget_mod.KEY},
                             **{w.key: w for w in windows}}
            usage.checked, usage.notes, usage.last_run = datetime.now(timezone.utc), notes, False
            usage_mod.save_cached(usage, usage_mod.cache_path(provider))
        self._paint_usage()

    @work(thread=True, exclusive=True, group="usage")
    def _check_usage(self) -> None:
        now = datetime.now(timezone.utc)
        started = time.perf_counter()
        try:
            text = usage_mod.run_probe(self._claude())
        except RuntimeError as e:
            self.call_from_thread(self._usage_ready, None, [], str(e), now)
            return
        finally:
            if not self._usage_timed:
                self._usage_timed = True
                timings.mark(f"usage check answered, after {time.perf_counter() - started:.2f}s")
        windows, notes = usage_mod.parse_usage_text(text, now)
        self.call_from_thread(self._usage_ready, windows, notes, "", now)

    def _usage_ready(self, windows: list[usage_mod.Window] | None, notes: list[str], error: str,
                     now: datetime) -> None:
        self._usage_asked(providers.CLAUDE)
        if not self.config.shows(providers.CLAUDE):
            return  # turned off since it was asked
        self.usage.error = error
        if windows is not None:
            self.usage.checked, self.usage.notes, self.usage.last_run = now, notes, False
            self.usage_from, self._usage_at = "", now
            self._set_plan_windows(windows)
            usage_mod.save_cached(self.usage)
        self._paint_usage()

    def _set_plan_windows(self, windows: list[usage_mod.Window]) -> None:
        # /usage lists every window it knows; one it no longer prints has gone away.
        self.usage.windows = {k: w for k, w in self.usage.windows.items()
                              if k == budget_mod.KEY or k in {x.key for x in windows}}
        self.usage.merge(windows)

    def _rate_limit_seen(self, windows: list[usage_mod.Window], provider: str = providers.CLAUDE) -> None:
        """A session agentlens runs heard from its provider how much of a limit is used: that provider's alone."""
        if provider != providers.CLAUDE:
            # Kept with the meter off too: a goal's limit goes by it.
            if self.config.shows(provider) and self.usages[provider].merge(windows) and self.usage_on(provider):
                self._paint_usage()
        elif self.usage.merge(windows):
            self._usage_at = datetime.now(timezone.utc)
            self._paint_usage()

    def _adopt_usage(self, message: dict, machine: str) -> None:
        """Another machine's plan usage reading, if it's newer than this one's: your plan's limits are the same
        wherever you ask. A /usage there newer than the last here replaces this one's reading, as a check here
        would; a session's rate-limit event there updates its window."""
        at = link_mod._at(message.get("at"))
        checked = link_mod._at(message.get("checked"))
        windows = link_mod.decode_windows(message)
        if at is None or checked is None or not windows or (self._usage_at is not None and at <= self._usage_at):
            return
        now = datetime.now(timezone.utc)
        windows = [w for w in windows if w.resets_at is None or w.resets_at > now]
        if self.usage.checked is None or self.usage.last_run or checked > self.usage.checked:
            self.usage.checked, self.usage.last_run, self.usage.error = checked, False, ""
            self.usage.notes = [str(n) for n in message.get("notes") or []]
            self.usage_from = str(message.get("from") or machine)
            self.usage.asked = max(self.usage.asked or checked, checked)  # this one's next check counts from it
            self._set_plan_windows(windows)
        else:
            self.usage.merge(windows)
        if self.usage_from:
            self._remote_checked = self.usage.checked
        self._usage_at = at
        usage_mod.save_cached(self.usage)
        self._paint_usage()

    def _count_spending(self) -> None:
        """Count what your sessions cost this month, for the budget, if you have one: here, and on your other machines. Only
        the programs' whose sessions you picked."""
        if self.config.budget_dollars <= 0:
            self._show_budget(datetime.now(timezone.utc))  # gone from the meter
            return
        if self._counting:
            self._count_again = True  # what you've changed meanwhile isn't in that one
            return
        self._counting, self._count_again = True, False
        self._ask_budgets()
        self.run_worker(partial(self._read_spending, tuple(self.config.providers), self.config.budget_since), thread=True,
                        group="budget")

    def _read_spending(self, programs: tuple[str, ...], since: str) -> None:
        now = datetime.now(timezone.utc)
        found: dict[str, float] | None = None
        try:
            found = self._spend.by_program(self.root, now, since, programs)
        finally:
            if self.is_running:
                self.call_from_thread(self._spending_read, found, programs, now)

    def _spending_read(self, found: dict[str, float] | None, programs: tuple[str, ...], now: datetime) -> None:
        self._counting = False
        if self._count_again or programs != tuple(self.config.providers):
            self._count_spending()
            return
        if found is not None:
            self._spent_in, self._local_spent = found, sum(found.values())
            if self._show_budget(now) is not None:
                for provider in self.config.providers:
                    usage_mod.save_cached(self.usages[provider], usage_mod.cache_path(provider))
            self._paint_usage()

    def spending(self) -> tuple[dict[str, float], dict[str, str]] | None:
        """What each program's sessions here cost this month, and why one isn't counted; None with no budget, or before
        it's been counted."""
        if self.config.budget_dollars <= 0 or self._local_spent is None:
            return None
        return self._spent_in, self._spend.cant

    def _ask_budgets(self) -> None:
        """Ask your other machines what their sessions cost this month: the budget is for all of them."""
        if self.config.budget_dollars > 0:
            for machine in self.machines.values():
                machine.send({"type": "budget?", "since": self.config.budget_since, "programs": self.config.providers})

    def _show_budget(self, now: datetime) -> usage_mod.Window | None:
        """The budget's window, from this machine's spending and what your other machines last said of theirs,
        in the meter; None with no budget set. It's one for all the programs you show: beside each one's limits."""
        limit = self.config.budget_dollars
        if limit <= 0 or self._local_spent is None:
            if limit <= 0:
                for usage in self.usages.values():
                    usage.windows.pop(budget_mod.KEY, None)
            return None
        start = budget_mod.month_start(now, self.config.budget_since)
        shares = [(m.name, float(m.budget.get("spent") or 0.0)) for m in self.machines.values()
                  if m.budget and m.budget.get("since") == self.config.budget_since
                  and (s := link_mod._at(m.budget.get("start"))) is not None and abs(s - start) < timedelta(hours=36)]
        label = "Budget (" + " + ".join(["this PC", *(name for name, _ in shares)]) + ")"
        window = budget_mod.window(self._local_spent + sum(spent for _, spent in shares), limit, now, label=label)
        for provider in self.config.providers:
            self.usages[provider].merge([window])
        return window

    def _paint_usage(self) -> None:
        for screen in self.screen_stack:  # the wall's meter, and a zoom's
            for meter in screen.query(UsageMeter):
                meter.paint()
            if isinstance(screen, UsageScreen):
                screen.paint()

    def action_usage(self, provider: str | None = None) -> None:
        """A provider's usage in full: the one given, else the one whose meter shows where you are."""
        if not isinstance(self.screen, UsageScreen):
            zoom = next((s for s in reversed(self.screen_stack) if isinstance(s, ZoomScreen)), None)
            self.push_screen(UsageScreen(provider or (zoom.provider if zoom is not None
                                                      else self.config.meter_provider())))

    # What autopilot answered ----------------------------------------------------------------

    def _autopilot_decided(self, entry: autopilot_mod.Entry) -> None:
        autopilot_mod.record(entry)
        self.pilot_log = (self.pilot_log + [entry])[-autopilot_mod.KEPT:]
        if isinstance(self.screen, AutopilotScreen):
            self.saw_autopilot()
            self.screen.paint()
        self._summary()

    def pilot_new(self) -> int:
        """Its answers since you last had their list open."""
        return sum(1 for e in self.pilot_log if e.said and (self.pilot_seen is None or e.at > self.pilot_seen))

    def saw_autopilot(self) -> None:
        self.pilot_seen = datetime.now(timezone.utc)
        autopilot_mod.save_seen(self.pilot_seen)
        self._summary()

    def action_autopilot_log(self) -> None:
        if not isinstance(self.screen, AutopilotScreen):
            self.push_screen(AutopilotScreen())

    def action_measures(self) -> None:
        if not isinstance(self.screen, AttentionScreen):
            self.push_screen(AttentionScreen())

    def action_autopilot_rules(self) -> None:
        if not isinstance(self.screen, LearnedScreen):
            self.push_screen(LearnedScreen())

    def learn_from(self, entry: autopilot_mod.Entry, why: str) -> None:
        """An answer of autopilot's you marked wrong, with your line on what made it yours: the program its session
        runs in turns it into a rule, merged with the others (agentlens.learned)."""
        self._learnings += 1
        key = f"learn-{self._learnings}"
        self.start_job(key, "autopilot is learning a rule", paced=True)
        case = learned_mod.Case(entry.asked, entry.said, why, entry.title, learned_mod.repo_of_where(entry.where),
                                entry.provider)
        self._learn(key, case)

    @work(thread=True, group="learn")
    def _learn(self, key: str, case: learned_mod.Case) -> None:
        try:
            done, failed = learned_mod.learn(case, self.config.program(case.provider)), ""
        except (RuntimeError, OSError, ValueError) as e:
            done, failed = None, str(e) or type(e).__name__
        self.call_from_thread(self._learned, key, done, failed)

    def _learned(self, key: str, done: learned_mod.Learned | None, failed: str) -> None:
        self.finish_job(key)
        for screen in self.screen_stack:
            if isinstance(screen, LearnedScreen):
                screen.paint()
        rules = keys_mod.name("autopilot-rules")
        if done is None:
            self.notify(f"Couldn't turn your line into a rule ({failed[:200]}). The answer is still marked wrong; "
                        f"{rules} in its list lets you write the rule yourself.", title="Autopilot learned nothing",
                        severity="warning", timeout=10)
            return
        more = []
        if done.replaced:
            more.append(f"It takes the place of {counted(len(done.replaced), 'rule')} it merged.")
        if done.dropped:
            more.append(f"The oldest {counted(len(done.dropped), 'rule')} went, to keep it to {learned_mod.MOST}.")
        self.notify(" ".join([done.rule.line, *more, f"{rules} in its list changes or deletes it."]),
                    title="Autopilot learned a rule", timeout=10)

    def open_pilot_entry(self, entry: autopilot_mod.Entry) -> None:
        """The session one of its answers was in, zoomed in, if it's still open here."""
        key = next((d.key for d in self.driven.values() if d.session_id == entry.session_id), None)
        if key is None and entry.session_id in self.sessions:
            key = entry.session_id  # back in a terminal, or Claude Code's background service
        self.open_listed(key, entry.title)

    def open_listed(self, key: str | None, title: str) -> None:
        """A session a list names (D, M), by its pane's key, zoomed in, if it's still open here."""
        if key is None or key not in self.sessions:
            self.notify(f"It isn't open here now. History ({keys_mod.name('history')}) has it.",
                        title=title or "That session", timeout=6)
            return
        self.pop_screen()
        if isinstance(self.screen, ZoomScreen):
            self.pop_screen()  # zoomed into another one when you opened the list
        self.call_after_refresh(self._zoom_into, key)

    # Decision cards ---------------------------------------------------------------------------

    def _card_instructions(self, driven: DrivenSession) -> list[str]:
        """What a session agentlens runs is told on top of Claude Code's system prompt with decision cards on, as its
        Claude Code starts: the card's shape, or for a goal's lead, to fill in ask_you's card fields. With goals, not
        sessions on, a lead is told that with decision cards off too. One that does a task handed over asks with a tool
        of its own, so it isn't told."""
        if self._handed_over(driven.key) or self.exchanges.asker(driven.key):
            return []
        found = self.coordinator.role(driven.key)
        if found is not None and found[1] is not None and self.coordinator.apart(*found):
            return []  # its lead reads what it writes with its tool, not a card
        lead = found is not None and found[1] is None
        if not (self.config.decision_cards or lead and self.goal_mode()):
            return []
        if lead:
            return [coordinator_mod.CARD_INSTRUCTIONS]
        return [decisions_mod.INSTRUCTION, *([decisions_mod.QUIET] if self.quiet() else [])]

    def _use_cards(self, driven: DrivenSession) -> None:
        """A session takes your decision-cards setting: it reads a card at the end of each reply, and has autopilot
        fill one in. What Claude Code is told comes as it next starts (_card_instructions)."""
        driven.decision_cards, driven.quiet_alerts = self.config.decision_cards, self.quiet()
        if not self.config.decision_cards:
            driven.card = None

    def card_for(self, key: str) -> decisions_mod.Card | None:
        """The decision the session at `key` waits on you for, as a card; None if it waits on none, or with
        decision cards off. A question, plan or permission prompt, from what it carries; else, while it waits
        on you after a turn, the card its lead asked you with, or its reply's (or autopilot's for it). With goals, not
        sessions on, a goal's lead's too, with decision cards off."""
        driven = self.driven.get(key)
        found = self.coordinator.role(key)
        if driven is None or not (self.config.decision_cards or found and found[1] is None and self.goal_mode()):
            return None
        goal = found[0] if found is not None else None
        if driven.pending is not None:
            card = decisions_mod.from_request(driven.pending, decisions_mod.last_said(driven.said_this_turn()))
            at = driven.since
        elif driven.state != WAITING:
            return None
        elif goal is not None and found[1] is None and goal.asking and goal.card:
            card, at = decisions_mod.from_fields(goal.card, decisions_mod.COORDINATOR), None
        else:
            card, at = driven.card, None
        if card is None:
            return None
        listed = self.sessions.get(key)
        title = pane_title(listed, self.space_of.get(key, "")) if listed is not None else driven.title
        # A goal's: its name first, as its panes have it. The lead goes by the goal's name.
        named = (goal.title or "a goal") if goal is not None else ""
        if named:
            title = f"◆ {named}" if found[1] is None or self._handed_over(key) else f"◆ {named} · {title}"
        return replace(card, key=key, title=title, at=card.at or at, goal=card.goal or named,
                       asked=first_asked(driven))

    def open_cards(self) -> list[decisions_mod.Card]:
        """Every open card, oldest first: the sessions' decisions, with decision cards on, and what card_sources
        give, each with its own setting (goals, not sessions' summaries)."""
        cards = [card for key in list(self.driven) if (card := self.card_for(key)) is not None]
        for source in self.card_sources:
            cards += list(source())
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        return sorted(cards, key=lambda c: c.at or oldest)

    def card_place(self, key: str) -> str:
        """Where the session a card is about works, as its pane's border says it."""
        listed = self.sessions.get(key)
        return pane_place(listed, self.space_of.get(key, "")) if listed is not None else ""

    def answer_card(self, card: decisions_mod.Card, number: int = 0, text: str = "") -> bool:
        """Your answer to a card on the decisions screen: its option `number` (from 1), or `text` you typed. It goes
        to its session as yours, as if you'd answered in its pane: not autopilot's or the coordinator's. Whether it
        went: not if the session has moved on from that card meanwhile."""
        said = card.options[number - 1].label if 1 <= number <= len(card.options) else text.strip()
        if not said:
            return False
        if card.answer is not None:  # a kind of entry that does its own
            card.answer(number, said)
            self._decided(card, said)
            return True
        driven = self.driven.get(card.key)
        now = self.card_for(card.key)
        if driven is None or now is None or now.id != card.id or now.question != card.question:
            self.notify("Its session has moved on from it, so nothing was sent.", title=card.title or "That card",
                        timeout=5)
            self.cards_changed()
            return False
        p = driven.pending
        approving_plan = p is not None and p.kind == "plan" and number == 1  # counted as a plan you approved
        if number and not approving_plan:
            attention_mod.approved(driven, attention_mod.DECISION, what=said)  # a decision you picked
        if p is not None and number:
            if approving_plan:
                driven.approve_plan()
            elif p.kind == "plan":
                driven.deny()  # keep planning
            else:  # a permission (allow, allow always, deny) or a question's option, as the pane's numbers
                self.answer_request(driven.key, number)
        else:
            self.composer_submit(driven.key, said)  # typed in its box: an answer, or your message after its turn
        self._mark_dirty(driven.key)
        self._decided(card, said)
        return True

    def _decided(self, card: decisions_mod.Card, said: str) -> None:
        """You answered a card from the decisions screen. A kind with an answer of its own says what it did."""
        if card.answer is None:
            self.notify(said, title=f"Sent to {card.title or 'its session'}", timeout=4)
        self.cards_changed()

    def cards_changed(self) -> None:
        """Show the open cards as they are now: on the decisions screen, and counted at the top of the wall."""
        self._watch_cards(force=True)
        self._summary()

    def _watch_cards(self, force: bool = False) -> None:
        """Draw the decisions screen again if the open cards have changed since it was drawn: not on every word a
        reply streams in."""
        seen = tuple((card.id, card.question) for card in self.open_cards())
        if seen == self._cards_seen and not force:
            return
        self._cards_seen = seen
        for screen in self.screen_stack:
            if isinstance(screen, DecisionsScreen) and screen.is_mounted:  # one that's opening draws them as it does
                screen.paint()

    def action_decisions(self) -> None:
        if isinstance(self.screen, DecisionsScreen):
            self.pop_screen()
        else:
            self._drop_batch_toast()  # you've followed it
            self.push_screen(DecisionsScreen())

    # A session's journey (experimental) ----------------------------------------------------------

    def _journey_instructions(self, driven: DrivenSession) -> list[str]:
        """What a session agentlens runs is told with the journey on, as its Claude Code starts. Not a goal's lead or its
        sessions, nor one that does a task handed over: those report to the lead, or with a tool of their own. Nor one
        another session brought in, which it answers."""
        if (not self.config.journey or self._handed_over(driven.key) or self.coordinator.role(driven.key) is not None
                or self.exchanges.asker(driven.key)):
            return []
        return [journey_mod.INSTRUCTION]

    def _adaptation_instructions(self, driven: DrivenSession) -> list[str]:
        """What you've had it told because of how you work (agentlens.adaptations), last, since it goes before the rest.
        A goal's lead is told, as it's the one that talks to you. Not the sessions doing its tasks, nor one that does a
        task handed over, nor one another session brought in."""
        role = self.coordinator.role(driven.key)
        if self._handed_over(driven.key) or self.exchanges.asker(driven.key) or role is not None and role[1] is not None:
            return []
        told = adaptations_mod.instruction()
        return [told] if told else []

    @work(group="notice", exit_on_error=False)
    async def _notice(self) -> None:
        """Look for ways you could work with your agents better, when it's time (agentlens.noticing): one provider's
        conversations after another, each in a program of its own. One under way as agentlens closes finishes by itself."""
        if self._noticing:
            return
        found, self._noticing = 0, True
        try:
            for provider in providers.PROVIDERS:
                if not (self.config.notice and self.config.shows(provider)):
                    continue
                program = self.config.program(provider)
                if noticing.due(provider, datetime.now(timezone.utc)):
                    found += await self._look(noticing.command(provider, self.root, program))
                if provider not in self._named and noticing.unnamed(provider):
                    self._named.add(provider)  # tried once a launch: until it works, the list makes do without
                    await self._look(noticing.command(provider, self.root, program, names=True))
                if isinstance(self.screen, AdaptationsScreen) and not self.screen.editing:
                    self.screen.paint()
        finally:
            self._noticing = False
        if found:
            self.notify("Your adaptations, in the settings, have what led to it.", timeout=10,
                        title=f"{found} suggestion{'s' if found > 1 else ''} on how you work with agents")

    async def _look(self, command: list[str]) -> int:
        """How many suggestions a look found. What went wrong with one shows under Adaptations."""
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        looking = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, **flags)
        printed = (await looking.communicate())[0].strip()
        return int(printed) if printed.isdigit() else 0

    def transcript_id(self, session: LiveSession) -> str:
        """What the session goes by where its program has it saved here; "" for one that has none here."""
        if session.machine or session.provider != providers.CLAUDE and not self.config.shows(session.provider):
            return ""
        driven = self.driven.get(session.session_id)
        return (driven.session_id or "") if driven is not None else session.session_id

    def action_journey(self) -> None:
        if isinstance(self.screen, JourneyScreen):
            self.pop_screen()
            return
        session = self._focused_session()
        if session is not None and self.config.journey:
            self.push_screen(JourneyScreen(session.session_id))

    def ask_journey_summary(self, key: str) -> bool:
        """Ask a session where you left off, as a message of yours. Not while it asks for permission or has a question
        open, which this would be taken for an answer to; a decision card it's told to give again. What's typed or
        pasted in its box stays there."""
        driven = self.typeable(key)
        if driven is None:
            return False
        if driven.pending is not None:
            self.notify("It has a question open. Answer it first, then ask where you left off.", timeout=6)
            return False
        if isinstance(driven, RemoteDriven):
            if not driven.tell("send", text=journey_mod.SUM_UP, images=[]):
                self._unreachable(driven)
                return False
            return True
        if isinstance(driven, NotHereYet) and (driven := self.continue_here(key)) is None:
            return False
        self._submit(driven, journey_mod.SUM_UP, images=[])
        self._mark_dirty(key)
        return True

    # Goals, not sessions (experimental) --------------------------------------------------------

    def goal_mode(self) -> bool:
        """Whether goals, not sessions is on: with the coordinator, whose goals it's about (agentlens.goal_wall)."""
        return self.config.coordinator and self.config.goals_not_sessions

    def _goal_instructions(self, driven: DrivenSession) -> list[str]:
        """What a goal's lead is told on top of Claude Code's system prompt and its own instructions, as its Claude
        Code starts, with goals, not sessions on: to handle the details itself, to ask only for real decisions, and to
        end with a summary in parts (coordinator.lead_instructions). And how its tasks go in another program, where you
        let them run in one. Nothing for any other session."""
        found = self.coordinator.role(driven.key)
        if found is None or found[1] is not None:
            return []
        goal = found[0]
        return [*([coordinator_mod.instructions(goal.program)] if goal.runtime else []),
                *coordinator_mod.lead_instructions(self.goal_mode(), self.coordinator.others(goal), goal.program)]

    def decisions_on(self) -> bool:
        """Whether the decisions screen (b) is on: a setting that gives it cards is."""
        return self.config.decision_cards or self.goal_mode() or self.handoffs is not None

    def _goal_mode_changed(self) -> None:
        """It was turned on or off, or the coordinator was. The leads here ask you and end their goals as it says
        from when their Claude Code next starts; the wall, their tasks' lines and the decisions screen follow it now."""
        for driven in self.driven.values():
            found = self.coordinator.role(driven.key)
            if found is not None and found[1] is None:
                self._use_lead_tools(driven, found[0])
        if any(found is not None and found[1] is None for found in map(self.coordinator.role, self.driven)):
            self._learn_models()
        self._update_sidebar()
        self._apply_visibility()
        for pane in self._wall_panes():
            if isinstance(pane, DrivenPane):
                pane.paint_tasks()
        self.cards_changed()

    def _task_needs_you(self, key: str) -> bool:
        """Whether one of a goal's sessions needs you, so its pane shows with goals, not sessions on: it waits on you
        (a question, a plan, a permission prompt, or a turn that came to you, read or not), you've written to it, or
        it's yours (you stopped it, or its lead was closed), which another machine's goal's session is as that machine
        says. Any other session does, as far as this goes."""
        found = self.goal_role(key)
        driven, s = self.typeable(key), self.sessions.get(key)
        if found is None or found[1] is None or driven is None or s is None:
            return True
        if s.state in NEEDS_YOU:
            return True
        if (machine := self.machine_of(key)) is not None:
            return machine.goal_yours(key)
        return self.driven[key].last_yours is not None or self.coordinator.yours(*found)

    def on_wall(self, session_id: str, view: str | None = None) -> bool:
        """Whether a session can show in a view (by default, the one you're in) as goals, not sessions has it: one of
        a goal's sessions only while it needs you, but in its goal's own entry under Coordinators, which shows all of
        the goal. Any other session can, and every one with the setting off."""
        if not self.goal_mode():
            return True
        found = self.goal_role(session_id)
        if found is None or found[1] is None or not self.goal_has_lead(found[0]):
            return True  # no lead's pane would say how one handed over is going, with tasks on or off
        view = self.current_space if view is None else view
        return view == GOAL_VIEW + found[0].id or self._task_needs_you(session_id)

    def goal_lines(self, key: str) -> goal_wall_mod.TaskLines | None:
        """Under a goal's lead's conversation, with goals, not sessions on: a line for each of its tasks and what it's
        doing, in the needs-you colour while its pane is on the wall for you, laid out for the pane's width as it's
        shown. Clicking one that's open opens it. None for any other pane, or a goal with no tasks yet."""
        if not self.goal_mode():
            return None
        found = self.goal_role(key)
        if found is None or found[1] is not None or not found[0].tasks:
            return None
        goal = found[0]
        styles = {"you": Style(color=self.waiting_color, bold=True), "running": Style(color=self.palette.claude),
                  "done": Style(dim=True), "planned": Style(dim=True)}
        rows = []
        for task in goal.tasks:
            task_key = self.goal_key_of(goal, task)
            s = self.sessions.get(task_key) if task_key and self.typeable(task_key) is not None else None
            view = (goal_wall_mod.TaskView(s.state, s.detail, self._task_needs_you(task_key), s.state in NEEDS_YOU)
                    if s is not None else None)
            glyph, says, how = goal_wall_mod.task_line(goal, task, view)
            opens = Style(meta={"@click": f"app.open_session({task_key!r})"}) if s is not None else Style()
            rows.append(goal_wall_mod.Row(glyph, task.id, task.title, says, how, opens))
        return goal_wall_mod.TaskLines(rows, styles)

    def _goal_panes_changed(self, keys: Iterable[str], panes: dict[str, SessionPane]) -> None:
        """Some of the goals' sessions changed: their leads' task lines say so, and with goals, not sessions on, a
        pane that starts or stops needing you shows or goes at once, not at the next listing."""
        if not self.goal_mode():
            return  # off, the wall is as without it: the lines aren't there, and the filters go by the listing
        leads, stale = set(), False
        for key in keys:
            found = self.goal_role(key)
            if found is None or found[1] is None:
                continue
            leads.add(self.goal_lead_key(found[0]))
            pane = panes.get(key)
            stale = stale or (pane is not None and pane.display != self._shows(key))
        for lead in leads:
            if isinstance(lead_pane := panes.get(lead), DrivenPane):
                lead_pane.paint_tasks()
        if stale:
            self._apply_visibility()

    def _goal_summary_cards(self) -> list[decisions_mod.Card]:
        """With goals, not sessions on, each done goal's summary, as a card for the decisions screen (b) until you mark
        it reviewed: 1 does, 2 does and closes its lead's pane, and an answer you type goes to the lead as your
        message, which can give it more to do. Enter opens the lead while it's open here."""
        if not self.goal_mode():
            return []
        cards = []
        for goal in self.coordinator.goals.values():
            if not goal.done or not goal.summary or goal.reviewed:
                continue
            lead = self._lead_of(goal)
            card = goal_wall_mod.summary_card(goal, key=lead.key if lead is not None else "",
                                              title=f"◆ {goal.title or 'a goal'}")
            card.answer = lambda number, said, goal_id=goal.id: self._summary_answered(goal_id, number, said)
            cards.append(card)
        return cards

    def _lead_of(self, goal: coordinator_mod.Goal) -> DrivenSession | None:
        """A goal's lead, if its pane is open here, paused or not."""
        driven = self.driven.get(self.coordinator.lead_keys.get(goal.id, ""))
        return driven if driven is not None and driven.state not in (FAILED, ENDED) else None

    def _summary_answered(self, goal_id: str, number: int, said: str) -> None:
        """Your answer to a goal's summary card: 1 reviewed, 2 reviewed and its lead closed, or what you typed, your
        message to the lead: to its pane if it's open here, else continued here from History."""
        goal = self.coordinator.goals.get(goal_id)
        if goal is None:
            return
        goal.reviewed = True
        self.coordinator.save()
        lead = self._lead_of(goal)
        if number == 2 and lead is not None:
            self._close_driven(lead)
        elif not number:
            if lead is not None:
                self.run_worker(lead.send(said), group="driven", exclusive=False)
            elif goal.lead_session_id:
                lead = self.open_driven(goal.cwd, resume=goal.lead_session_id, prompt=said, focus=False, provider=goal.program)
            if lead is None:
                self.notify(f"Its lead isn't open here, and couldn't be continued: History ({keys_mod.name('history')}) "
                            "has it.", title="Couldn't send that", timeout=6)
            else:
                self.notify(said, title=f"Sent to the coordinator of {goal.title or 'a goal'}", timeout=4)

    # Analysis screens -----------------------------------------------------------------------

    def request_analysis(self, callback: Callable[[Analysis], None], force: bool = False) -> None:
        if self.analysis is not None and not force:
            callback(self.analysis)
            if datetime.now(timezone.utc) - self.analysis.loaded_at > HISTORY_FRESH:
                # Shown at once as it was read; read again quietly, and shown again if it changed.
                self._stale_waiters.append(callback)
                self._read_history()
            return
        self._analysis_waiters.append(callback)
        self._read_history(force)

    def preload_history(self) -> None:
        """Read history before a report screen asks for it, so it opens at once."""
        if self.analysis is None:
            self._read_history()

    def _read_history(self, force: bool = False) -> None:
        if self.jobs.get("history") is not None and not force:
            return  # it's being read: whoever waits gets this one
        self.start_job("history", "reading your history")
        self._build_analysis()

    def reevaluate_analysis(self, callback: Callable[[Analysis], None]) -> None:
        if self.analysis is None:
            self.request_analysis(callback)
            return
        self.analysis = analysis_mod.reevaluate(self.analysis)
        callback(self.analysis)

    @work(thread=True, exclusive=True, group="analysis")
    def _build_analysis(self) -> None:
        store = self.session_cache.store
        outdated = store.outdated if store is not None else 0
        posted = float("-inf")

        def progress(done: int, total: int) -> None:
            nonlocal posted
            if done == total or time.perf_counter() - posted > 0.1:  # a few times a second
                posted = time.perf_counter()
                again = store.outdated - outdated if store is not None else 0
                self.call_from_thread(self._history_progress, done, total, again)

        try:
            data = analysis_mod.build(self.root, cache=self.session_cache, progress=progress)
        except Exception as e:  # noqa: BLE001 - surfaced to the user, never fatal to the app
            self.call_from_thread(self.finish_job, "history")
            self.call_from_thread(self.notify, str(e), title="Couldn't read history", severity="error")
            return
        self.call_from_thread(self._analysis_ready, data)

    def _history_progress(self, done: int, total: int, read_again: int) -> None:
        job = self.jobs.get("history")
        if job is None:
            return
        job.done, job.total = done, total
        if read_again and not job.note:
            job.note = ("This agentlens reads transcripts differently from the one that kept your history, "
                        "so it reads them all again, this once.")

    @work(thread=True, exclusive=True, group="store")
    def _forget_old_sessions(self) -> None:
        """Forget what agentlens kept of sessions Claude Code deleted, past how long the settings keep them."""
        if self.session_cache.store is not None:
            self.session_cache.store.forget(self.root, self.config.history_keep_days)

    def _analysis_ready(self, data: Analysis) -> None:
        self.finish_job("history")
        previous, self.analysis = self.analysis, data
        changed = previous is None or _sessions_in(previous) != _sessions_in(data)
        waiters, self._analysis_waiters = self._analysis_waiters, []
        stale, self._stale_waiters = self._stale_waiters, []
        for callback in waiters + (stale if changed else []):  # unchanged: the screen stays as you left it
            callback(data)

    def action_report(self) -> None:
        self.push_screen(ReportScreen())

    def action_advise(self) -> None:
        self.push_screen(AdviseScreen())

    def action_profile(self) -> None:
        self.push_screen(ProfileScreen())

    def action_rules(self) -> None:
        self.push_screen(RulesScreen())

    def action_history(self) -> None:
        self.push_screen(HistoryScreen())

    def action_settings(self) -> None:
        if isinstance(self.screen, SettingsScreen):
            self.screen.dismiss()
        else:
            self.push_screen(SettingsScreen())

    def action_edit_settings(self) -> None:
        self._save_config_path()
        self.edit_file(self._settings_path())
        self._take_hand_edits(tell=False)  # you know what you changed

    def action_edit_preferences(self) -> None:
        self.edit_file(preferences.ensure_file())
        self.preferences_changed()

    def import_settings(self, path: Path) -> list[str]:
        """Take the settings in a file exported on another PC in place of yours, each as if you'd picked
        it, so it shows straight away. What changed; SettingsFileError for a file that can't be taken."""
        exported = settings_file.read(path)
        changes = exported.changes(self.config)
        if "theme" in changes and changes["theme"] not in self.available_themes:
            del changes["theme"]  # not one this agentlens has, so left as it is, as at launch
        for name, value in changes.items():
            self.change_setting(name, value)
        taken = preferences.take(exported.preferences)
        if taken:
            self.preferences_changed()
        self._warn_bad_colors()
        self._warn_key_clashes()
        return [*changes, *taken]

    def preferences_changed(self) -> None:
        """Your goals or style changed: rank the findings again, if they've been worked out yet."""
        if self.analysis is not None:
            self.analysis = analysis_mod.reevaluate(self.analysis)

    def _save_config_path(self) -> Path:
        self._save_config()
        return self._settings_path()

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        commands = [
            ("Report", "Where your time went, your working style, findings", self.action_report),
            ("Advise", "Personalized recommendations from Claude, checked against current practice", self.action_advise),
            ("History", "Browse past sessions", self.action_history),
            ("Usage", "Your plan's session and weekly limits, and what's using them", self.action_usage),
            ("What autopilot answered", "In every session: what Claude asked, and what it said for you "
             f"({keys_mod.name('autopilot-log')})", self.action_autopilot_log),
            ("Measures", "How often your sessions call on you, how fast you answer, autopilot's answers you "
             f"corrected, approvals reverted ({keys_mod.name('measures')})", self.action_measures),
            ("Autopilot's rules", "What it learned from the answers you marked wrong, to change or delete "
             "(experimental, in settings)", self.action_autopilot_rules),
            ("Your adaptations", "What sessions are told because of how you work, and why, to switch or change "
             "(experimental)", lambda: self.push_screen(AdaptationsScreen())),
            ("Decisions", "What your sessions wait on you to decide, as cards to answer from the list "
             f"({keys_mod.name('decisions')})", self.action_decisions),
            ("Journey", "How this session's work changed the project, and what its discussions came to "
             f"({keys_mod.name('journey')})", self.action_journey),
            ("Profile", "Your derived working style and stated preferences", self.action_profile),
            ("Rules", "Active rules; mute the ones that don't fit you", self.action_rules),
            ("Go to a session that needs you", f"The newest alert first, then each in turn ({keys_mod.name('jump')})",
             self.action_jump),
            ("New session", "Start a session agentlens runs, in a folder you pick", self.action_new_session),
            ("New goal", "A lead Claude plans it and runs it across sessions (experimental, "
             f"{keys_mod.name('new-goal')})", self.action_new_goal),
            ("Detach this session", "Hand it to the background so it keeps working with agentlens closed",
             self.action_detach),
            ("Close this session", "Done with it, like closing a chat in your editor; it stays in History",
             self.action_end_session),
            ("Show hidden sessions", "Bring back sessions you closed here that are still open or saved elsewhere",
             self.action_show_hidden),
            ("Stop the current turn", "Interrupt what Claude is doing right now", self.action_interrupt),
            ("Bring this session here", "Take a background session back into agentlens", self.action_bring_here),
            ("Open this session in Claude Code", "Or in Codex, if it's Codex's: in full, in this terminal; quit it to come back",
             self.action_handoff_focused),
            ("Open this session's folder in your editor", "Its repository or worktree, in the editor picked in "
             f"settings ({keys_mod.name('settings')})", self.action_open_folder),
            ("Move session to space", "Group the selected session with others", self.action_move_to_space),
            ("Autopilot for this pane", "Off, balanced (it gives the go-aheads) or autonomous (routine "
             f"questions too), in turn ({keys_mod.name('autopilot')}); the others follow your setting",
             self.action_autopilot),
            ("Toggle sidebar", "Show or hide the spaces sidebar", self.action_toggle_sidebar),
            ("Toggle conversation / activity view", "Readable conversation or one line per event",
             self.action_toggle_view),
            ("Toggle tool calls", "Show or hide tool calls in feeds", self.action_toggle_tools),
            ("Toggle timestamps", "Show or hide times in feeds", self.action_toggle_times),
            ("More columns", "Fit more panes side by side", lambda: self.action_columns(1)),
            ("Fewer columns", "Bigger panes", lambda: self.action_columns(-1)),
            ("Only sessions that need you", "Toggle the needs-you filter", self.action_toggle_filter),
            ("Only sessions that are working", "Toggle the working filter: hides the idle and those waiting on you",
             self.action_toggle_working),
            ("Settings", "Theme, colours, columns, keys, your editor, defaults, autopilot; the files "
             f"open from there too ({keys_mod.name('settings')})",
             self.action_settings),
            ("Keys", f"Every key, and changing them: Enter on one, then the new key ({keys_mod.name('show-keys')})",
             self.action_show_keys),
        ]
        hidden = () if self.config.findings_and_advice else ("Report", "Advise", "Profile", "Rules")
        hidden += () if self.config.coordinator else ("New goal",)
        hidden += () if self.decisions_on() else ("Decisions",)
        hidden += () if self.config.journey else ("Journey",)
        for title, help_text, callback in commands:
            if title not in hidden:
                yield SystemCommand(title, help_text, callback)


def run(interval: float | None = None, project: str | None = None, root: Path = DEFAULT_ROOT,
        provider: Callable[[], list[dict]] = open_sessions) -> None:
    timings.mark("app loaded")
    # Everything loaded so far (the modules: Textual, Rich, the SDK) stays until the app quits. Out
    # of the collector's sight, its full sweeps go over less: they held up keys while sessions streamed.
    gc.freeze()
    sys.setswitchinterval(THREAD_TURN)
    with crash.logged(), terminal.titled(), terminal.iconed():
        app = AgentlensApp(provider=provider, root=root, interval=interval, project=project)
        app.run()
    if app.return_code and crash.written:
        print(f"\nThis error is kept in {crash.written}", file=sys.stderr)
    if timings.ENABLED:
        print(timings.report())
