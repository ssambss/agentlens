"""The settings screen (,): the look and the defaults, picked in the app instead of the file.

A page for each topic, whose names are the list on the left, and one explanation at the bottom: that of the row
you're on. So every setting can say what it does without all of them saying it at once. A row that does nothing
until another is on shows once it is.

Every change shows on the wall behind it straight away and is saved as you make it, to
~/.agentlens/config.yaml, and your goals and style to ~/.agentlens/profile.yaml. Colours
come as presets, and the colours list (tui_colors) changes any one of them. Spaces stay in the
file; the screen has buttons that open it. Export and Import take the settings to another PC
(settings_file).
"""

from __future__ import annotations

import asyncio
from itertools import combinations
from pathlib import Path
from typing import Any

from rich.console import Group
from rich.padding import Padding
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select as AnySelect, Static
from textual.widgets.option_list import Option
from textual.worker import Worker

from agentlens import batching, budget as budget_mod, config as config_mod, editor as editor_mod, keys as keys_mod, preferences, providers, settings_file, setups
from agentlens.frames import PacedScreen
from agentlens.textbox import TextInput
from agentlens import coordinator as coordinator_mod, exchange, noticing, tasks as tasks_mod, wall_layout
from agentlens import workers as workers_mod
from agentlens.autopilot import LEVELS as AUTOPILOT_LEVELS
from agentlens.tui_colors import ColorsScreen
from agentlens.tui_driven import MODE_LABELS, FolderPickerScreen
from agentlens.tui_keys import KeysScreen

OWN_COLORS = "own"  # the colours option for colours you picked one by one, or set in the file
OWN_SETUP = "own"  # the setup option for a mix of your own, from the other pages
OWN_KEYS = "own"  # the keys option for keys you changed one by one
AUTO_EDITOR = ""  # the editor option for $VISUAL, $EDITOR or the first one installed
OWN_EDITOR = "own"  # the editor option for a command of your own
JUDGE = ""  # the style option that leaves it to agentlens, from your sessions
AT_TIMES = "times"  # the alerts option for batches at times of day you type
QUIET = "quiet"  # the alerts option for quiet alerts, which go by you rather than the clock
AS_ANY, AS_ANY_LABEL = "", "As above"  # a project's tasks go to the program any task does
TURN_CHOICES = [("No limit", 0), ("5 turns", 5), ("10 turns", 10), ("20 turns", 20), ("50 turns", 50)]
USAGE_CHOICES = [("Off", 0.0), ("Every minute", 1.0), ("Every 2 minutes", 2.0), ("Every 5 minutes", 5.0),
                 ("Every 10 minutes", 10.0), ("Every 15 minutes", 15.0), ("Every 30 minutes", 30.0)]
CHECKBOXES = {"set-sidebar": "sidebar", "set-tools": "show_tools", "set-times": "show_times",
              "set-editor-terminal": "editor_terminal", "set-findings": "findings_and_advice",
              "set-decision-cards": "decision_cards", "set-autopilot-learns": "autopilot_learns",
              "set-handoffs": "handoffs", "set-journey": "journey",
              "set-exchanges": "exchanges",
              "set-notice": "notice"}
GOAL_CHOICES = [("Off", "off"), ("On, a pane for each session", "panes"), ("On, its tasks as lines under the goal", "lines")]
INPUTS = {"set-editor": "editor", "set-cli": "cli_path"}
# A sample of the colours, as the panes and the conversation use them.
BORDER_SAMPLE = [("selected", "selected"), ("question", "needs you"), ("working", "working"),
                 ("background", "background"), ("failed", "failed")]
CHAT_SAMPLE = [("claude", "Claude"), ("tool", "tool calls"), ("notice", "notices"), ("error", "errors")]
TRANSFER_NOTE = ("Export saves your look, keys, History and usage meter settings, the mode for new sessions, "
                 "autopilot and your editor, with your goals and style, in this file; Browse… picks the folder it "
                 "goes in. Import on another PC puts them in place of its own. Not your spaces, Claude Code or "
                 "sessions: those are this PC's.")


PAGES = ["setup", "look", "sessions", "autopilot", "questions", "programs", "pc", "findings"]


class Page(VerticalScroll, can_focus=False):
    """A topic's settings. Tab goes through them, and it scrolls to the one you're on."""


class About(VerticalScroll, can_focus=False):
    """The explanation of the row you're on. The keys reach it only when it's too long for its place."""

    def watch_max_scroll_y(self) -> None:
        self.can_focus = self.max_scroll_y > 0

    def on_resize(self) -> None:
        self.can_focus = self.max_scroll_y > 0


class Topics(OptionList):
    """The topics. The keys into one wait here for its page, if it isn't filled yet; those you press meanwhile go where
    they'd have gone had it been."""

    BINDINGS = [Binding("enter", "screen.into_topic", show=False),
                Binding("tab", "screen.tab_from_topics(1)", show=False),
                Binding("shift+tab", "screen.tab_from_topics(-1)", show=False)]

    async def _on_key(self, event: events.Key) -> None:
        focused = self.screen.focused
        if focused is not None and focused is not self:
            event.stop()
            event.prevent_default()
            focused._forward_event(events.Key(event.key, event.character))


class Select(AnySelect):
    """One whose page may still be being filled as you change a setting, or close them all."""

    def _on_mount(self, event: events.Mount) -> None:
        if self._pruning or not self.is_attached:
            event.prevent_default()  # Textual's looks for its label, which isn't there any more

    def post_message(self, message: Message) -> bool:
        # What it shows first is no change of yours: told late, it would undo one you made meanwhile. Not with prevent():
        # widgets mounted together share what it holds back, so it could hold back a change you do make.
        if isinstance(message, AnySelect.Changed) and not self.is_mounted:
            return False
        return super().post_message(message)


class Row(Horizontal):
    """A setting: its name, and what changes it."""

    about = ""  # the explanation that shows while you're on it, by its id


def row(label: str, *widgets: Widget, id: str | None = None, about: str = "", gap: bool = False) -> Row:
    """`gap`: a line above it, where something else begins."""
    made = Row(Label(label), *widgets, classes="settings-row" + (" gap" if gap else ""), id=id)
    made.about = about
    return made


def _projects(listed: list[str]) -> list[tuple[str, str]]:
    """The projects whose tasks are taken, to pick one from: a Select can't be without a choice."""
    return [(project, project) for project in listed] or [("None yet", "")]


def tilde(path: Path) -> str:
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


class SetupList(OptionList):
    """The setups, each with what it does under its name, so they can be compared before one is picked."""

    value: str | None = None  # the one that's on

    def show(self, choices: list[tuple[str, str, list[str]]], value: str) -> None:
        """Each choice's id, name and paragraphs, with `value` marked as the one that's on."""
        at = self.highlighted_option.id if self.highlighted_option else value
        self.value = value
        self.set_options([
            Option(Group(Text(f"{'●' if id == value else '○'} {name}", style="bold"),
                         *(Padding(Text(paragraph, style="dim"), (0, 0, 0, 2)) for paragraph in paragraphs)), id=id)
            for id, name, paragraphs in choices])
        ids = [id for id, _, _ in choices]
        self.highlighted = ids.index(at if at in ids else value)

    def action_cursor_up(self) -> None:
        super().action_cursor_up()
        self._follow()

    def action_cursor_down(self) -> None:
        super().action_cursor_down()
        self._follow()

    def _follow(self) -> None:
        """In a low window, scrolls the settings to the choice you're on: the list itself never scrolls."""
        if self.highlighted is None or not isinstance(self.parent, Widget):
            return
        top, height = self._index_to_line[self.highlighted], self._heights[self.highlighted]
        here = self.virtual_region
        self.parent.scroll_to_region(Region(here.x, here.y + top, here.width, height), animate=False)


class SettingsScreen(PacedScreen, ModalScreen[None]):
    """The look and the defaults. Esc, or the key that opened it, closes it."""

    # ctrl+d: the switch for findings and advice, early versions nobody is working on, so it's hidden
    # until you ask for it (and shows while they're on, to turn them off).
    BINDINGS = [Binding("escape", "close", "Close"), keys_mod.binding("settings", "close", "Close"),
                Binding("ctrl+d", "show_findings", "Findings and advice", show=False),
                Binding("right", "into_topic", show=False), Binding("left", "to_topics", show=False)]
    AUTO_FOCUS = ""  # on_mount's: the topics
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (96, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (36, "-tall")]

    def __init__(self) -> None:
        super().__init__()
        # The file to export to or import from, and what the last of those did: kept as the screen redraws.
        self._transfer_path = tilde(settings_file.default_path())
        self._transfer_note = TRANSFER_NOTE
        self._replacing: Path | None = None  # a file that isn't an export, to replace if you press Export again
        self._own_setup: dict[str, Any] | None = None  # your own mix, to go back to after trying a setup
        self._findings_asked = False  # ctrl+d was pressed: findings and advice are a topic too
        self._notes: list[Static] = []  # the explanations, for the bottom
        self._filled: set[str] = set()  # the pages whose rows are there to look up
        self._filler: Worker[None] | None = None  # fills the rest
        self._waiting: list[asyncio.Event] = []  # for a page to be filled
        self._listed: list[str] = []  # the projects there are to pick from for who does their tasks

    @property
    def _app(self) -> Any:
        """The agentlens app, untyped: tui imports this module, so this one can't import it."""
        return self.app

    def compose(self) -> ComposeResult:
        """All of it but the pages you aren't on: those are filled once this one has shown."""
        cfg = self._app.config
        self._filled = set()
        topics = self._topics()
        here = self._app.settings_topic
        if here not in PAGES or here == "findings" and not self._findings_on():
            here = self._app.settings_topic = "setup"
        rows, notes = self._build(here)
        for id, name, about in (*topics, ("findings", "Findings and advice", "What your history says about how you work. "
                                          "Early versions.")):
            self._note(f"topic-{id}", name, about)
        notes += self._notes

        with Vertical(id="settings-dialog"):
            yield Label(Text("Settings", style="bold"))
            yield Static(Text(f"Saved as you change them, in {tilde(cfg.path or config_mod.config_path())}",
                              style="dim"), id="settings-file")
            with Horizontal(id="settings-body"):
                yield Topics(*(Option(name, id=id) for id, name, _ in topics), id="settings-topics", compact=True)
                for id in PAGES:
                    page = Page(*(rows if id == here else ()), id=f"page-{id}")
                    page.display = id == here
                    yield page
            with About(id="settings-about"):
                yield from notes
            yield Static(Text("↑ ↓ topic   → or Tab into it   ← back to the topics   Esc closes", style="dim"),
                         id="settings-keys")

    # Filling the pages --------------------------------------------------------------------------------
    # The one you open on is in the first frame, and the others come after it. What's on a page that isn't filled yet
    # can't be looked up: each _show_* does nothing then, and _show_page does those of the page once it is.

    def _build(self, topic: str) -> tuple[list[Widget], list[Static]]:
        """A page's rows, and their explanations for the bottom."""
        self._notes = []
        rows = list(getattr(self, f"_{topic}_page")(self._app.config))
        notes, self._notes = self._notes, []
        return rows, notes

    def _fill_pages(self) -> None:
        """Fill the pages that aren't yet, if that isn't going on."""
        if self._filler is None or self._filler.is_finished:
            self._filler = self.run_worker(self._fill(), group="settings-pages")

    def _next_page(self) -> str | None:
        """The page to work on: the one you're on, else the next one down from it."""
        ids = [id for id, _, _ in self._topics()] + ["findings"] * self._findings_on()
        at = ids.index(self._app.settings_topic) if self._app.settings_topic in ids else 0
        return next((id for id in ids[at:] + ids[:at] if id not in self._filled), None)

    async def _fill(self) -> None:
        """A row at a time, so your keys get between, and a topic you go to meanwhile goes first, all its rows at once."""
        left: dict[str, list[Widget]] = {}  # the rows still to come of the pages begun
        try:
            while (topic := self._next_page()) is not None:
                pages, abouts = self.query(f"#page-{topic}"), self.query(About)
                if not pages or not abouts or self._going(pages.first()):
                    return
                if topic not in left:
                    left[topic], notes = self._build(topic)
                    await abouts.first().mount_all(notes)
                elif left[topic]:
                    n = len(left[topic]) if topic == self._app.settings_topic else 1
                    rows, left[topic] = left[topic][:n], left[topic][n:]
                    await pages.first().mount_all(rows)
                else:
                    self._page_filled(topic)
                    if topic == self._app.settings_topic:
                        await self.wait_for_refresh()  # you see it before the next is begun
        finally:
            self._tell_waiting()

    def _tell_waiting(self) -> None:
        waiting, self._waiting = self._waiting, []
        for event in waiting:
            event.set()

    async def _fill_now(self, topic: str) -> None:
        """Wait for a page's rows. If it's being taken away, they aren't there after either."""
        page = self.query_one(f"#page-{topic}")
        while topic not in self._filled and not self._going(page):
            self._fill_pages()
            self._waiting.append(told := asyncio.Event())
            await told.wait()

    @staticmethod
    def _going(widget: Widget) -> bool:
        """Whether it's being taken away: agentlens or the settings closing, or composed again."""
        return widget._pruning or not widget.is_attached

    def _page_filled(self, topic: str) -> None:
        self._filled.add(topic)
        self._show_page(topic)
        if topic == self._app.settings_topic:
            self._turn_to(topic)
        self._tell_waiting()

    def _show_page(self, topic: str) -> None:
        """What's on a page, as your settings are now."""
        if topic == "setup":
            self._show_setup()
        elif topic == "look":
            self._paint_sample()
            self._show_wall()
            self._show_keys_note()
        elif topic == "sessions":
            self._show_editor()
            self._show_switches(topic)
        elif topic == "autopilot":
            self._show_goal_programs()
            self._show_switches(topic)
        elif topic == "questions":
            self._show_switches(topic)
        elif topic == "programs":
            self._show_handoffs()
            self._show_exchanges()
        elif topic == "pc":
            self._show_meter()

    def _findings_on(self) -> bool:
        return self._findings_asked or self._app.config.findings_and_advice

    def _setup_page(self, cfg: config_mod.Config) -> ComposeResult:
        yield Label("When your sessions need you", classes="settings-section")
        yield Static(Text("Click one, or use the arrows and Enter. You can change it any time.", style="dim"))
        if setups.of(cfg) is None:
            self._own_setup = setups.current(cfg)
        yield SetupList(compact=True, id="set-setup")

    def _look_page(self, cfg: config_mod.Config) -> ComposeResult:
        note = self._note
        preset = config_mod.color_preset(cfg.colors)
        self._own_colors = None if preset else dict(cfg.colors)  # to go back to after trying a preset
        self._own_keys = None if keys_mod.preset_of(cfg.keys) else dict(cfg.keys)  # likewise
        columns = [("Fit to the number of sessions", 0)] + [(f"{n} column{'s' * (n > 1)}", n) for n in range(1, 7)]
        # agentlens's looks first, then Textual's themes.
        themes = [(look.label, key) for key, look in config_mod.LOOKS.items()]
        themes += [(t, t) for t in sorted(self.app.available_themes) if t not in config_mod.LOOKS]
        looks = list(config_mod.LOOKS.values())
        yield row("Theme", Select(themes, value=self.app.theme, allow_blank=False, compact=True, id="set-theme"),
                  about=note("about-theme", "Theme", "The background, panels and text. "
                             f"{looks[0].name} to {looks[-1].name} are agentlens's own; the rest are Textual's."))
        yield row("Colours", Select(self._color_choices(), value=preset or OWN_COLORS, allow_blank=False,
                                    compact=True, id="set-colors"),
                  Button("Change a colour…", compact=True, id="set-colors-list"),
                  about=note("about-colors", "Colours", "The borders and the conversation, on top of the theme. "
                             "A preset changes them all; Change a colour… changes one of them. "
                             f"{looks[0].name} to {looks[-1].name} are themes too: pick one as the theme and "
                             "keep the theme's colours to have it everywhere."))
        yield Static(id="set-sample", classes="settings-sample")
        walls = wall_layout.NAMES
        yield row("Wall", Select([(name, id) for id, (name, _) in walls.items()], value=cfg.wall,
                                 allow_blank=False, compact=True, id="set-wall"), gap=True,
                  about=note("about-wall", "Wall"))
        yield row("Columns", Select(columns, value=cfg.columns or 0, allow_blank=False, compact=True,
                                    id="set-columns"), id="set-columns-row",
                  about=note("about-columns", "Columns", "How many panes the wall has side by side. "
                             f"{keys_mod.name('columns-more')} and {keys_mod.name('columns-fewer')} on the wall "
                             "change it too."))
        yield row("Show",
                  Checkbox("Spaces sidebar", cfg.sidebar, compact=True, id="set-sidebar"),
                  Checkbox("Tool calls", cfg.show_tools, compact=True, id="set-tools"),
                  Checkbox("Timestamps", cfg.show_times, compact=True, id="set-times"),
                  about=note("about-show", "Show", "What the wall and the conversations have besides the messages. "
                             f"{keys_mod.name('toggle-sidebar')} and {keys_mod.name('toggle-tools')} on the wall "
                             "switch the sidebar and the tool calls too."))
        note("set-keys-note", "Keys")
        yield row("Keys", Select(self._key_choices(), value=self._key_value(), allow_blank=False, compact=True,
                                 id="set-keys"),
                  Button("Change a key…", compact=True, id="set-keys-list"), gap=True, about="set-keys-note")

    def _sessions_page(self, cfg: config_mod.Config) -> ComposeResult:
        note, waiting = self._note, len(noticing.waiting())
        new_key = keys_mod.name("new-session")
        history = [(label, days) for days, label in config_mod.HISTORY_WINDOWS.items()]
        if cfg.history_days not in config_mod.HISTORY_WINDOWS:
            history.append((f"Past {cfg.history_days} days", cfg.history_days))
        keep = [(label, days) for days, label in config_mod.HISTORY_KEEP.items()]
        if cfg.history_keep_days not in config_mod.HISTORY_KEEP:
            keep.append((f"{cfg.history_keep_days} days", cfg.history_keep_days))
        mode = cfg.default_mode if cfg.default_mode in MODE_LABELS else "default"
        yield row("New sessions", Select([(label, m) for m, label in MODE_LABELS.items()], value=mode,
                                         allow_blank=False, compact=True, id="set-mode"),
                  about=note("about-mode", "New sessions", "What a session you start here may do without asking "
                             f"you. {new_key}'s dialog has it too, for that one session."))
        editors = [("Automatic", AUTO_EDITOR)]
        editors += [(e.label + (", in this terminal" if e.terminal else ""), key)
                    for key, e in editor_mod.EDITORS.items()]
        editors.append(("Your own command", OWN_EDITOR))
        picked = (cfg.editor if cfg.editor in editor_mod.EDITORS else OWN_EDITOR if cfg.editor
                  else AUTO_EDITOR)
        note("set-editor-note", "Editor")
        yield row("Editor", Select(editors, value=picked, allow_blank=False, compact=True, id="set-editor-pick"),
                  about="set-editor-note")
        own = row("", TextInput((cfg.editor or "") if picked == OWN_EDITOR else "",
                                placeholder="kate --line {line} {file}", compact=True, id="set-editor"),
                  Checkbox("In this terminal", cfg.editor_terminal, compact=True, id="set-editor-terminal"),
                  id="set-editor-own", about="set-editor-note")
        own.display = picked == OWN_EDITOR
        yield own
        yield row("Claude Code", TextInput(cfg.cli_path or "", placeholder="empty: claude on your PATH",
                                           compact=True, id="set-cli"),
                  about=note("about-cli", "Claude Code", "The claude that runs the sessions you start here. Give "
                             "its path if it isn't on your PATH, or to use another one."))
        yield row("History", Select(history, value=cfg.history_days, allow_blank=False, compact=True,
                                    id="set-history"), gap=True,
                  about=note("about-history", "History", f"How far back History ({keys_mod.name('history')}) "
                             "goes, by when a session was last active. "
                             f"{keys_mod.name('history-older')} there shows older ones."))
        yield row("Keep sessions", Select(keep, value=cfg.history_keep_days, allow_blank=False, compact=True,
                                          id="set-keep"),
                  about=note("about-keep", "Keep sessions", "How long History keeps a session once Claude Code has "
                             "deleted its transcript, which it does 30 days after it was last active. agentlens "
                             "keeps times, counts, titles and file paths, never the conversation."))
        yield row("Changes", Checkbox("Journey", cfg.journey, compact=True, id="set-journey"), gap=True,
                  about=note("about-journey", "Journey", "A session you start here asks what's yours to decide "
                             "first, says briefly how it will build bigger work, works without reporting on the "
                             "way, and ends with one overview: the result, and how the code's parts changed. "
                             f"{keys_mod.name('journey')} gathers the selected session's on one screen. Sessions "
                             "are told how when Claude Code next starts for them; a goal's sessions and tasks "
                             "handed over aren't.", new=True))
        yield row("Adaptations", Button(f"Yours… ({waiting} suggested)" if waiting else "Yours…",
                                        id="set-adaptations", compact=True),
                  Checkbox("Notice how I could work better", cfg.notice, compact=True, id="set-notice"),
                  about=note("about-adaptations", "Adaptations", "What the sessions agentlens runs are told "
                             "because of how you work, to switch, change or delete. None is there until you add "
                             "or accept it, and they stay on this PC. With noticing on, about once a week your "
                             "own claude reads what you typed to Claude Code in the last month, and your codex "
                             "what you typed to Codex, to suggest better ways to work, with the messages that "
                             "show it. That counts towards your plans.", new=True))

    def _autopilot_page(self, cfg: config_mod.Config) -> ComposeResult:
        note = self._note
        new_key, goal_key = keys_mod.name("new-session"), keys_mod.name("new-goal")
        pilot = cfg.autopilot if cfg.autopilot in AUTOPILOT_LEVELS else "off"
        yield row("Autopilot", Select([(label, level) for level, label in AUTOPILOT_LEVELS.items()], value=pilot,
                                      allow_blank=False, compact=True, id="set-autopilot"),
                  about=note("about-autopilot", "Autopilot", "For every session agentlens runs, from its next "
                             "turn. When a turn ends, a model reads the reply and the session before it, and "
                             "answers as you would or leaves it for you. Questions with options, permission "
                             f"prompts and plans are always yours. {keys_mod.name('autopilot')} sets it for one "
                             "session. Each check goes to the program the session runs in, your own claude (on "
                             "Sonnet) or codex, and counts against your plan.", new=True))
        yield row("", Checkbox("Learn from answers you mark wrong", cfg.autopilot_learns, compact=True,
                               id="set-autopilot-learns"),
                  about=note("about-learns", "Learning", f"{keys_mod.name('mark')} on an answer in what autopilot "
                             f"answered ({keys_mod.name('autopilot-log')}) asks what made it yours. The session's "
                             "own claude or codex turns your line into a short rule, for that repository or "
                             "every session, and each check gets the rules, in both programs. They only ever "
                             f"leave more to you. {keys_mod.name('autopilot-rules')} there lists them, to change "
                             "or delete.", new=True))
        yield row("Goals", Select(GOAL_CHOICES, value=self._goals(), allow_blank=False, compact=True,
                                  id="set-goals"), gap=True,
                  about=note("about-goals", "Goals", f"{goal_key}, or {new_key}'s dialog, starts a goal: a lead "
                             "Claude plans it, starts a session for each part, at most "
                             f"{coordinator_mod.AT_ONCE} at once and {coordinator_mod.PER_GOAL} in all, and keeps "
                             "them going. On autonomous autopilot it starts them itself, else it shows you the "
                             f"plan first. None start past {coordinator_mod.USAGE_STOP:.0%} of your five-hour "
                             "window. With tasks as lines, a task has a pane only while it needs you, the lead "
                             f"asks you only for real decisions, and its summary comes in Decisions "
                             f"({keys_mod.name('decisions')}).", new=True))
        where = row("Goal tasks in", Select(self._goal_programs(), value=",".join(p for p in cfg.goal_programs if p != providers.CLAUDE),
                                            allow_blank=False, compact=True, id="set-goal-programs"),
                    id="set-goal-programs-row", about=note("set-goal-programs-note", "Goal tasks in", new=True))
        where.display = cfg.coordinator
        yield where
        led = row("Led by another", Select([("Tasks in the lead's program only", ""), (
            "Or in Claude Code, when you ask for it", providers.CLAUDE)],
            value=providers.CLAUDE if providers.CLAUDE in cfg.goal_programs else "", allow_blank=False,
            compact=True, id="set-goal-claude"), id="set-goal-claude-row",
            about=note("set-goal-claude-note", "Led by another", "A goal another program leads, Codex say, as "
                       f"{keys_mod.name('new-goal')} offers while agentlens runs that program's sessions, has its "
                       "tasks there. With Claude Code here too, tell the lead which you want in it: what the lead "
                       "writes for such a task goes to Anthropic then, and the lead gets only what the task's "
                       "session writes to it. Each push, merge or pull request there waits for you. Export leaves "
                       "this out.", new=True))
        led.display = self._leads_elsewhere()
        yield led

    def _questions_page(self, cfg: config_mod.Config) -> ComposeResult:
        note = self._note
        yield row("Questions", Checkbox("Decision cards", cfg.decision_cards, compact=True,
                                        id="set-decision-cards"),
                  about=note("about-cards", "Decision cards", "Each question from a session agentlens runs comes "
                             "as a card: what the session is for, what happened, the options and what each leads "
                             f"to, and what it recommends. {keys_mod.name('decisions')} lists them, oldest first, "
                             "to answer without opening the session. Sessions are told the card's shape when "
                             "Claude Code next starts for them.", new=True))
        batches = [("At once", 0)] + [(f"Batched, {label}", minutes)
                                      for minutes, label in batching.INTERVALS.items()]
        if cfg.batch_minutes and cfg.batch_minutes not in batching.INTERVALS:
            batches.append((f"Batched, every {cfg.batch_minutes} minutes", cfg.batch_minutes))
        batches.append(("Batched, at times you pick", AT_TIMES))
        batches.insert(1, ("Quiet: only when you're needed, once you pause", QUIET))
        picked = QUIET if cfg.quiet_alerts else AT_TIMES if cfg.batch_times else cfg.batch_minutes
        note("set-batch-note", "Alerts", new=True)
        yield row("Alerts", Select(batches, value=picked, allow_blank=False, compact=True, id="set-batch",
                                   disabled=not cfg.decision_cards), id="set-batch-row", about="set-batch-note")
        times = row("", TextInput(" ".join(cfg.batch_times), placeholder="9:00 12:00 15:30", compact=True,
                                  id="set-batch-times"), id="set-batch-own", about="set-batch-note")
        times.display = picked == AT_TIMES
        yield times

    def _programs_page(self, cfg: config_mod.Config) -> ComposeResult:
        note = self._note
        new_key = keys_mod.name("new-session")
        turns = list(TURN_CHOICES)
        if cfg.handoff_turns not in [n for _, n in turns]:
            turns.append((f"{cfg.handoff_turns} turns", cfg.handoff_turns))
        whose = note("about-providers", "Sessions from", " ".join([
            "Whose sessions are on the wall and in History.", *(p.about for p in self._others() if p.about),
            "Run here, you type into any of them on the wall, and your first message continues it here; "
            f"{new_key} starts one, and {keys_mod.name('bring-here')} in History continues an older one."]), new=True)
        yield row("Sessions from", Select([(label, picked) for picked, label in providers.choices().items()],
                                          value=tuple(cfg.providers), allow_blank=False, compact=True,
                                          id="set-providers"), about=whose)
        for p in self._others():
            own = row(p.name, TextInput(cfg.program(p.id) or "", placeholder=f"empty: {p.found}", compact=True,
                                        id=f"set-{p.id}-path", classes="set-program"), id=f"set-{p.id}-own",
                      about=whose)
            own.display = cfg.shows(p.id)
            yield own
            if p.id in providers.drivable():
                drive = row(f"{p.name}'s sessions", Select([
                    (f"Read only: you type to them in {p.name}", "read"),
                    ("Run here too: type, answer, start, continue", "run")],
                    value="run" if p.id in cfg.drive else "read", allow_blank=False, compact=True,
                    id=f"set-{p.id}-drive", classes="set-drive"), id=f"set-{p.id}-drive-row", about=whose)
                drive.display = cfg.shows(p.id)
                yield drive
                if p.modes:
                    mode = row(f"New in {p.name}", Select([(label, m) for m, label in p.modes.items()],
                                                         value=cfg.mode_for(p.id), allow_blank=False, compact=True,
                                                         id=f"set-{p.id}-mode", classes="set-program-mode"),
                               id=f"set-{p.id}-mode-row", about=note(
                                   f"about-{p.id}-mode", f"New in {p.name}", f"What a {p.name} session you start "
                                   f"here may do without asking you. {new_key}'s dialog has it too, for that one. "
                                   f"A session {p.name} already has keeps what it had there, and a goal's or a task's "
                                   "is as you've set that up. One handed over from another program starts in this too.", new=True))
                    mode.display = cfg.drives(p.id)
                    yield mode
        tasks = note("set-handoff-note", "Tasks from other programs", new=True)
        yield row("Tasks", Checkbox("From other programs", cfg.handoffs, compact=True, id="set-handoffs"),
                  gap=True, about=tasks)
        projects = row("For projects", TextInput("; ".join(cfg.handoff_projects), compact=True,
                                                 placeholder="none: pick a folder, or type them with ; between",
                                                 id="set-handoff-projects"),
                       Button("Add a folder…", compact=True, id="set-handoff-add"), id="set-handoff-own",
                       about=tasks)
        projects.display = cfg.handoffs
        yield projects
        # Who does them: for any, then another for one project, which you pick beside it.
        worker = row("Done by", Select(self._programs(cfg.handoff_worker), value=cfg.handoff_worker,
                                       allow_blank=False, compact=True, id="set-handoff-worker"),
                     id="set-handoff-by", about=tasks)
        worker.display = cfg.handoffs
        yield worker
        self._listed = listed = list(cfg.handoff_projects)
        mine = self._worker_of(listed[0]) if listed else AS_ANY
        own = row("In a project",
                  Select(_projects(listed), allow_blank=False, compact=True, id="set-handoff-project"),
                  Select([(AS_ANY_LABEL, AS_ANY), *self._programs(mine)], value=mine, allow_blank=False,
                         compact=True, id="set-handoff-project-worker"), id="set-handoff-by-project", about=tasks)
        own.display = cfg.handoffs and bool(listed)
        yield own
        limit = row("Without you", Select(turns, value=cfg.handoff_turns, allow_blank=False, compact=True,
                                          id="set-handoff-turns"), id="set-handoff-limit", about=tasks)
        limit.display = cfg.handoffs
        yield limit
        asking = note("set-exchange-note", "Between programs", new=True)
        yield row("Between programs", Checkbox("Sessions can ask each other", cfg.exchanges, compact=True,
                                               id="set-exchanges"), gap=True, about=asking)
        allowed = row("For projects", TextInput("; ".join(cfg.exchange_projects), compact=True,
                                                placeholder="none: pick a folder, or type them with ; between",
                                                id="set-exchange-projects"),
                      Button("Add a folder…", compact=True, id="set-exchange-add"), id="set-exchange-own",
                      about=asking)
        allowed.display = cfg.exchanges
        yield allowed

    def _pc_page(self, cfg: config_mod.Config) -> ComposeResult:
        note = self._note
        usage = list(USAGE_CHOICES)
        if cfg.usage_minutes not in [minutes for _, minutes in usage]:
            usage.append((f"Every {cfg.usage_minutes:g} minutes", cfg.usage_minutes))
        budgets = [("No budget", 0.0)] + [(f"${d:,.0f} a month", d) for d in budget_mod.CHOICES]
        if cfg.budget_dollars not in [d for _, d in budgets]:
            budgets.append((f"${cfg.budget_dollars:,.0f} a month", cfg.budget_dollars))
        yield row("Usage meter", Select(usage, value=cfg.usage_minutes, allow_blank=False, compact=True,
                                        id="set-usage"),
                  about=note("about-usage", "Usage meter", "How often the meter at the top right checks how much of "
                             "your plan's limits you've used. Each check is a short run of your own claude, and "
                             "it checks only while something runs."))
        whose = row("Meter shows", Select(self._meter_choices(), value=cfg.meter_provider(), allow_blank=False,
                                          compact=True, id="set-usage-provider"), id="set-usage-provider-row",
                    about=note("about-meter", "Meter shows", "Whose plan the meter on the wall is for. Zoomed in, "
                               "it's always the session's own."))
        whose.display = len(cfg.providers) > 1
        yield whose
        yield row("Budget", Select(budgets, value=cfg.budget_dollars, allow_blank=False, compact=True,
                                   id="set-budget"),
                  about=note("about-budget", "Budget", "A monthly spending limit, shown in the usage meter: one for "
                             "all the programs whose sessions you show. What they cost is estimated from what "
                             "they saved here, at list prices, with what your other machines say of theirs."))
        yield row("Another PC", TextInput(self._transfer_path, compact=True, id="set-transfer"),
                  Button("Browse…", compact=True, id="set-browse"), gap=True,
                  about=note("set-transfer-note", "Another PC", self._transfer_note))
        yield row("", Button("Export", compact=True, id="set-export"),
                  Button("Import", compact=True, id="set-import"), about="set-transfer-note")
        yield row("Settings file", Button("Open it", compact=True, id="set-file"),
                  about=note("about-file", "The settings file", "What you change in it is taken while agentlens is "
                             "open. Your spaces and other machines are set there."))

    def _findings_page(self, cfg: config_mod.Config) -> ComposeResult:
        """Early versions nobody is working on: a topic only once ctrl+d has asked for it, or while they're on."""
        note, prefs = self._note, preferences.load()
        findings = row("Screens", Checkbox("Findings and advice", cfg.findings_and_advice, compact=True,
                                           id="set-findings"),
                       about=note("about-findings", "Findings and advice", f"Report ({keys_mod.name('report')}), "
                                  f"Profile ({keys_mod.name('profile')}), Rules ({keys_mod.name('rules')}) and "
                                  f"Advice ({keys_mod.name('advise')}): what your history says about how you "
                                  "work, and advice from Claude on it. Early versions.", new=True))
        findings.add_class("findings-switch")
        findings.display = self._findings_on()
        yield findings
        aiming = note("about-aims", "What you're aiming for", "These change what agentlens points out to you, not "
                      "how Claude works. Goals put the findings about them first. A style you choose on purpose "
                      "mutes rules that would nag you about it (today, steering: close does), and your profile "
                      "shows where your sessions look different.")
        aims = [row("Goals", *[Checkbox(goal, goal in prefs.goals, compact=True, id=f"goal-{goal}")
                               for goal in preferences.GOALS], gap=True, about=aiming)]
        for key, options in preferences.STYLE_OPTIONS.items():
            choices = [("Judge from my sessions", JUDGE)] + [(option, option) for option in options]
            aims.append(row(key.capitalize(), Select(choices, value=prefs.style.get(key, JUDGE),
                                                     allow_blank=False, compact=True, id=f"style-{key}",
                                                     classes="style"), about=aiming))
        aims.append(row("Preferences", Button("Open the preferences file", compact=True, id="set-prefs-file"),
                        about=note("about-prefs", "The preferences file", "Rule thresholds are set there.")))
        for widget in aims:
            widget.add_class("aims")
            widget.display = cfg.findings_and_advice
            yield widget

    @staticmethod
    def _topics() -> list[tuple[str, str, str]]:
        """Each topic's id, name and what's on its page, for while you're on its name."""
        return [
            ("setup", "Setup", "How much agentlens does for you, in one pick. It sets autopilot, goals, decision cards, "
             "alerts and the journey, each of which you can then change by itself on the other pages."),
            ("look", "Look and keys", "The theme, the colours, what the wall shows, and which key does what."),
            ("sessions", "Sessions", "The sessions you start here: what they may do, your editor, how long they're kept, and "
             "how they work with you."),
            ("autopilot", "Autopilot and goals", "What agentlens does for you: answering your sessions, and running a goal "
             "across several."),
            ("questions", "Questions and alerts", "How your sessions ask you, and when they call you."),
            ("programs", "Other programs", "Codex's sessions beside Claude Code's, and programs handing each other work."),
            ("pc", "Usage and this PC", "The usage meter, taking your settings to another PC, and the settings file."),
        ]

    def _note(self, id: str, heading: str, text: str = "", new: bool = False) -> str:
        """An explanation, which shows at the bottom while you're on a row it's about; `new`: it may still change."""
        head = Text.assemble((heading, "bold"), ("  ·  new, and may still change" if new else "", "dim"))
        notes = [Static(head, classes=f"settings-note for-{id}"),
                 Static(Text(text), id=id, classes=f"settings-note for-{id}")]
        for note in notes:
            note.display = False
        self._notes += notes
        return id

    def on_mount(self) -> None:
        if self._going(self):  # closed in the instant it opened: some or all of what it shows was never mounted
            return
        self._refresh_all()
        self.query_one("#settings-topics").focus()

    def _refresh_all(self) -> None:
        self._page_filled(self._app.settings_topic)
        self._show_findings_topic()
        self.open_topic(self._app.settings_topic)
        self.call_after_refresh(self._fill_pages)

    # The topics, and the explanation at the bottom ----------------------------------------------------

    def open_topic(self, topic: str) -> None:
        """Show a topic's page, and its name as the one you're on in the list."""
        listing = self.query_one("#settings-topics", OptionList)
        ids = [option.id for option in listing.options]
        topic = topic if topic in ids else "setup"
        self._app.settings_topic = topic  # the settings open where you left them, until agentlens quits
        if listing.highlighted != ids.index(topic):
            listing.highlighted = ids.index(topic)
        if topic in self._filled:
            self._turn_to(topic)
        else:  # the page you were on stays until this one is there
            self._fill_pages()
        if self.focused is None or self.focused is listing:
            self._explain(f"topic-{topic}")

    def _turn_to(self, topic: str) -> None:
        for page in self.query(Page):
            page.display = page.id == f"page-{topic}"

    def _explain(self, id: str) -> None:
        for note in self.query(".settings-note"):
            note.display = note.has_class(f"for-{id}")
        self.query_one("#settings-about").scroll_home(animate=False)

    @on(OptionList.OptionHighlighted, "#settings-topics")
    def _topic_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        # Told a moment after: by then it may have been moved again, from here.
        if event.option_list.highlighted == event.option_index:
            self.open_topic(str(event.option_id))

    @on(OptionList.OptionSelected, "#settings-topics")
    def _topic_picked(self) -> None:
        self.run_worker(self.action_into_topic())  # by a click; it may wait for a frame

    async def _reach_topic(self) -> bool:
        """Have the topic you're on in the list there to go into: its name may not have been told yet, nor its page
        filled. Whether you're still in the list then."""
        listing = self.query_one("#settings-topics", OptionList)
        if self.focused is not listing:
            return False
        if (option := listing.highlighted_option) is not None and option.id != self._app.settings_topic:
            self.open_topic(str(option.id))
        topic = self._app.settings_topic
        await self._fill_now(topic)
        if topic not in self._filled or self._going(self):
            return False  # closed meanwhile
        # What's first on it, and next, goes by where its rows are: not known until it's been laid out.
        page = self.query_one(f"#page-{topic}")
        for _ in range(5):
            if page.is_on_screen or not await self.wait_for_refresh():
                break
        return self.focused is listing

    async def action_into_topic(self) -> None:
        if not await self._reach_topic():
            return
        page = self.query_one(f"#page-{self._app.settings_topic}")
        first = next((widget for widget in page.query("*") if widget.focusable and widget.is_on_screen), None)
        if first is not None:
            self.set_focus(first)

    async def action_tab_from_topics(self, direction: int) -> None:
        if await self._reach_topic():
            self.focus_next() if direction > 0 else self.focus_previous()

    def action_to_topics(self) -> None:
        self.query("#settings-topics").focus()  # gone already, if agentlens is quitting

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        if event.widget.id == "settings-topics":
            self._explain(f"topic-{self._app.settings_topic}")
        elif isinstance(event.widget, SetupList):
            self._explain("topic-setup")
        for widget in event.widget.ancestors:
            if isinstance(widget, Row) and widget.about:
                self._explain(widget.about)

    def _show_findings_topic(self) -> None:
        listing = self.query_one("#settings-topics", OptionList)
        there = any(option.id == "findings" for option in listing.options)
        if not there and self._findings_on():
            listing.add_option(Option("Findings and advice", id="findings"))

    # The goals' two settings, as one pick --------------------------------------------------------------

    def _goals(self) -> str:
        cfg = self._app.config
        return "off" if not cfg.coordinator else "lines" if cfg.goals_not_sessions else "panes"

    @on(Select.Changed, "#set-goals")
    def _goals_picked(self, event: Select.Changed) -> None:
        for name, value in (("coordinator", event.value != "off"), ("goals_not_sessions", event.value == "lines")):
            if value != getattr(self._app.config, name):
                self._set(name, value)
        self._show_goal_programs()

    def _goal_programs(self) -> list[tuple[str, str]]:
        """Where a goal's tasks can run: Claude Code alone, as it is unless you pick another, or others too."""
        drivable = providers.drivable()
        picks = [pick for n in range(len(drivable) + 1) for pick in combinations(drivable, n)]
        return [("Claude Code" + (f", or {' or '.join(providers.get(p).name for p in pick)} when you ask for it"
                                  if pick else " only"), ",".join(pick)) for pick in picks]

    @on(Select.Changed, "#set-goal-programs")
    def _goal_programs_picked(self, event: Select.Changed) -> None:
        picked = [p for p in providers.PROVIDERS if p in str(event.value).split(",")
                  or p == providers.CLAUDE and p in self._app.config.goal_programs]
        if picked != self._app.config.goal_programs:
            self._set("goal_programs", picked)
            self._show_goal_programs()

    @on(Select.Changed, "#set-goal-claude")
    def _goal_claude_picked(self, event: Select.Changed) -> None:
        listed = self._app.config.goal_programs
        picked = [p for p in providers.PROVIDERS if (event.value == p if p == providers.CLAUDE else p in listed)]
        if picked != listed:
            self._set("goal_programs", picked)

    def _leads_elsewhere(self) -> bool:
        """Whether a program besides Claude Code can lead a goal here, with the coordinator on."""
        return self._app.config.coordinator and any(p != providers.CLAUDE for p in self._app._leads())

    def _show_goal_programs(self) -> None:
        if "autopilot" not in self._filled:
            return
        cfg = self._app.config
        self.query_one("#set-goal-claude-row").display = self._leads_elsewhere()
        self.query_one("#set-goal-programs-row").display = cfg.coordinator
        note = ("Claude Code does a goal's tasks. With another program here too, tell the lead which tasks you want in it, and "
                "on which of its models if you mind. A task never moves to another by itself, and none start past "
                f"{coordinator_mod.USAGE_STOP:.0%} of the five-hour window of the program it's for. What the lead writes for "
                "such a task goes to that program's company, and the lead gets only what the task's session writes to it. Each "
                "push, merge or pull request there waits for you. Leads are told when Claude Code next starts for them. Export "
                "leaves this out.")
        if cfg.coordinator and (why := " ".join(filter(None, (
                self._cannot(p) for p in cfg.goal_programs if p != providers.CLAUDE)))):
            note = f"{why} " + note
        self.query_one("#set-goal-programs-note", Static).update(Text(note))

    def _set(self, name: str, value: object) -> None:
        self._app.change_setting(name, value)
        if name in setups.WATCHING:
            self._show_setup()

    def _setup_choices(self) -> list[tuple[str, str, list[str]]]:
        keys = {"decisions": keys_mod.name("decisions"), "goal": keys_mod.name("new-goal"),
                "journey": keys_mod.name("journey"), "autopilot": keys_mod.name("autopilot")}
        choices = [(id, setup.name, [text.format(**keys) for text in (setup.about, setup.also) if text])
                   for id, setup in setups.SETUPS.items()]
        if self._own_setup is not None:
            choices.append((OWN_SETUP, "Your own mix", [
                "What you turned on yourself, on the other pages. Picking another replaces it; this brings it back until you "
                "close the settings."]))
        return choices

    def _show_setup(self) -> None:
        """The setup your settings are now, as after a change on another page."""
        cfg = self._app.config
        now = setups.of(cfg)
        if now is None:
            self._own_setup = setups.current(cfg)
        if "setup" in self._filled:
            self.query_one(SetupList).show(self._setup_choices(), now or OWN_SETUP)

    @on(OptionList.OptionSelected, "#set-setup")
    def _setup(self, event: OptionList.OptionSelected) -> None:
        settings = self._own_setup if event.option_id == OWN_SETUP else setups.SETUPS[str(event.option_id)].settings
        if settings is None or settings == setups.current(self._app.config):
            return
        self._app.change_setup(settings)
        self._show_switches()

    def _show_switches(self, *topics: str) -> None:
        """What a setup sets, on its own rows, on the other pages, or on those named. In place, not redrawn as after the
        file's edits: you may close the screen straight after your pick."""
        cfg = self._app.config
        there = self._filled.intersection(topics or PAGES)
        with self.prevent(Checkbox.Changed, Select.Changed):  # showing them changes nothing
            for topic in there:
                for box in self.query(f"#page-{topic} Checkbox").results(Checkbox):
                    if (name := CHECKBOXES.get(box.id or "")) in setups.WATCHING:
                        box.value = getattr(cfg, name)
            if "autopilot" in there:
                self.query_one("#set-autopilot", Select).value = (
                    cfg.autopilot if cfg.autopilot in AUTOPILOT_LEVELS else "off")
                self.query_one("#set-goals", Select).value = self._goals()
            if "questions" in there:
                self.query_one("#set-batch", Select).value = (
                    QUIET if cfg.quiet_alerts else AT_TIMES if cfg.batch_times else cfg.batch_minutes)
                self.query_one("#set-batch-own").display = bool(cfg.batch_times)
        if "questions" in there:
            self._show_batch()

    def _paint_sample(self) -> None:
        if "look" not in self._filled:
            return
        variables = self._app.get_css_variables()
        text = Text()
        for i, (name, label) in enumerate(BORDER_SAMPLE):
            text.append("  " if i else "")
            text.append("■ " + label, style=variables.get(f"al-{name}", ""))
        text.append("\n")
        text.append(" you ", style=f"bold {variables.get('al-you', '')} on {variables.get('al-card', '')}")
        for name, label in CHAT_SAMPLE:
            text.append("  " + label, style=variables.get(f"al-{name}", ""))
        text.append("  ◆ coordinator", style=variables.get("al-coordinator", ""))  # on this line: there's room
        self.query_one("#set-sample", Static).update(text)

    # Changed is posted for a value set from here too, so each of these checks it's a change.

    @on(Select.Changed, "#set-theme")
    def _theme(self, event: Select.Changed) -> None:
        if event.value != self._app.theme:
            self._set("theme", event.value)
            self._paint_sample()

    @on(Select.Changed, "#set-colors")
    def _colors(self, event: Select.Changed) -> None:
        current = self._app.config.colors
        if event.value == OWN_COLORS:
            colors = self._own_colors
        else:
            colors = dict(config_mod.COLOR_PRESETS[str(event.value)][1])
        if colors is not None and colors != current:
            self._set("colors", colors)
            self._paint_sample()

    def _color_choices(self) -> list[tuple[str, str]]:
        choices = [(label, key) for key, (label, _) in config_mod.COLOR_PRESETS.items()]
        if self._own_colors is not None:
            choices.append(("Your own, from the colours list", OWN_COLORS))
        return choices

    @on(Button.Pressed, "#set-colors-list")
    def _open_colors_list(self) -> None:
        def closed(_: None) -> None:
            preset = config_mod.color_preset(self._app.config.colors)
            if preset is None:
                self._own_colors = dict(self._app.config.colors)  # what you picked there
            select = self.query_one("#set-colors", Select)
            with select.prevent(Select.Changed):  # showing them changes nothing
                select.set_options(self._color_choices())
                select.value = preset or OWN_COLORS
            self._paint_sample()

        self.app.push_screen(ColorsScreen(), closed)

    def _key_choices(self) -> list[tuple[str, str]]:
        choices = [(label, key) for key, (label, _) in keys_mod.KEY_PRESETS.items()]
        if self._own_keys is not None:
            choices.append(("Your own, from the keys list", OWN_KEYS))
        return choices

    def _key_value(self) -> str:
        return keys_mod.preset_of(self._app.config.keys) or OWN_KEYS

    def _show_keys_note(self) -> None:
        if "look" not in self._filled:
            return
        self.query_one("#set-keys-note", Static).update(
            f"Or change any key in the keys list ({keys_mod.name('show-keys')}): Enter on it, then press the new key.")

    @on(Select.Changed, "#set-keys")
    def _keys(self, event: Select.Changed) -> None:
        if event.value == OWN_KEYS:
            keys = self._own_keys
        else:
            keys = dict(keys_mod.KEY_PRESETS[str(event.value)][1])
        if keys is not None and keys != self._app.config.keys:
            self._set("keys", keys)
            self._show_keys_note()

    @on(Button.Pressed, "#set-adaptations")
    def _open_adaptations(self) -> None:
        from agentlens.tui_adaptations import AdaptationsScreen  # it takes tilde from here

        self.app.push_screen(AdaptationsScreen())

    @on(Button.Pressed, "#set-keys-list")
    def _open_keys_list(self) -> None:
        def closed(_: None) -> None:
            if keys_mod.preset_of(self._app.config.keys) is None:
                self._own_keys = dict(self._app.config.keys)  # what you changed there
            select = self.query_one("#set-keys", Select)
            with select.prevent(Select.Changed):  # showing them changes nothing
                select.set_options(self._key_choices())
                select.value = self._key_value()
            self._show_keys_note()

        self.app.push_screen(KeysScreen(), closed)

    @on(Select.Changed, "#set-wall")
    def _wall(self, event: Select.Changed) -> None:
        if event.value != self._app.config.wall:
            self._set("wall", event.value)
            self._show_wall()

    def _show_wall(self) -> None:
        """What the layout you've picked does, and Columns while it has any to pick."""
        if "look" not in self._filled:
            return
        name, what = wall_layout.NAMES[self._app.config.wall]
        self.query_one("#about-wall", Static).update(Text(
            f"How your sessions share the wall. {name}: {what[0].lower()}{what[1:]} "
            "Each shows behind the settings as you pick it."))
        self.query_one("#set-columns-row").display = self._app.config.wall != config_mod.WALL_LARGE  # it has its own

    @on(Select.Changed, "#set-columns")
    def _columns(self, event: Select.Changed) -> None:
        columns = int(event.value) or None
        if columns != self._app.config.columns:
            self._set("columns", columns)

    @on(Select.Changed, "#set-mode")
    def _mode(self, event: Select.Changed) -> None:
        if event.value != self._app.config.default_mode:
            self._set("default_mode", event.value)

    @on(Select.Changed, "#set-autopilot")
    def _autopilot(self, event: Select.Changed) -> None:
        if event.value != self._app.config.autopilot:
            self._set("autopilot", event.value)

    @on(Select.Changed, "#set-providers")
    def _providers(self, event: Select.Changed) -> None:
        if event.value != tuple(self._app.config.providers):
            self._set("providers", list(event.value))  # type: ignore[arg-type]
            for p in self._others():
                for its_row in self.query(f"#set-{p.id}-own, #set-{p.id}-drive-row"):
                    its_row.display = self._app.config.shows(p.id)
            self._show_modes()
            self._show_meter()
            self._show_who_can()

    def _show_meter(self) -> None:
        if "pc" not in self._filled:
            return
        self.query_one("#set-usage-provider-row").display = len(self._app.config.providers) > 1
        select = self.query_one("#set-usage-provider", Select)
        with select.prevent(Select.Changed):  # showing them changes nothing: your pick is kept for when it's back
            select.set_options(self._meter_choices())
            select.value = self._app.config.meter_provider()

    @staticmethod
    def _others() -> list[providers.Provider]:
        """The providers besides Claude Code, whose program has its row above."""
        return [p for name, p in providers.PROVIDERS.items() if name != providers.CLAUDE]

    def _meter_choices(self) -> list[tuple[str, str]]:
        """Whose plan the wall's meter can show: only of those whose sessions do."""
        return [(f"{providers.get(p).name}'s plan, on the wall", p) for p in self._app.config.providers]

    @on(Select.Changed, "#set-usage-provider")
    def _usage_provider(self, event: Select.Changed) -> None:
        if event.value in self._app.config.providers and event.value != self._app.config.meter_provider():
            self._set("usage_provider", str(event.value))

    @on(Select.Changed, ".set-drive")
    def _drive(self, event: Select.Changed) -> None:
        provider = str(event.select.id).removeprefix("set-").removesuffix("-drive")
        drive = [p for p in providers.drivable()
                 if (event.value == "run" if p == provider else p in self._app.config.drive)]
        if drive != self._app.config.drive:
            self._set("drive", drive)
            self._show_modes()
            self._show_who_can()

    def _show_modes(self) -> None:
        for p in self._others():
            for its_row in self.query(f"#set-{p.id}-mode-row"):
                its_row.display = self._app.config.drives(p.id)

    @on(Select.Changed, ".set-program-mode")
    def _program_mode(self, event: Select.Changed) -> None:
        provider = str(event.select.id).removeprefix("set-").removesuffix("-mode")
        if event.value != self._app.config.mode_for(provider):
            self._set("default_modes", {**self._app.config.default_modes, provider: str(event.value)})

    @on(Input.Submitted, ".set-program")
    @on(Input.Blurred, ".set-program")
    def _program_paths(self) -> None:
        """Once you've typed it all, not at each letter: it starts the program there."""
        if "programs" not in self._filled:
            return
        for p in self._others():
            path = self.query_one(f"#set-{p.id}-path", Input).value.strip().strip('"') or None
            if path != self._app.config.program(p.id):
                self._set(*self._app.config.with_program(p.id, path))

    @on(Input.Submitted, "#set-handoff-projects")
    @on(Input.Blurred, "#set-handoff-projects")
    def _handoff_projects(self) -> None:
        """Once you've typed it all, not at each letter: half a path can be another folder."""
        if "programs" not in self._filled:
            return
        projects = config_mod.folders(self.query_one("#set-handoff-projects", Input).value)
        if projects != self._app.config.handoff_projects:
            self._set("handoff_projects", projects)
        self._show_handoffs()

    @on(Button.Pressed, "#set-handoff-add")
    def _add_handoff_project(self) -> None:
        box = self.query_one("#set-handoff-projects", Input)

        def picked(folder: str | None) -> None:
            if folder:
                box.value = "; ".join(config_mod.folders([*config_mod.folders(box.value), folder]))
                self._handoff_projects()
            box.focus()

        self.app.push_screen(FolderPickerScreen(self._app.config.last_folder or str(Path.home())), picked)

    @on(Input.Submitted, "#set-exchange-projects")
    @on(Input.Blurred, "#set-exchange-projects")
    def _exchange_projects(self) -> None:
        projects = config_mod.folders(self.query_one("#set-exchange-projects", Input).value)
        if projects != self._app.config.exchange_projects:
            self._set("exchange_projects", projects)
        self._show_exchanges()

    @on(Button.Pressed, "#set-exchange-add")
    def _add_exchange_project(self) -> None:
        box = self.query_one("#set-exchange-projects", Input)

        def picked(folder: str | None) -> None:
            if folder:
                box.value = "; ".join(config_mod.folders([*config_mod.folders(box.value), folder]))
                self._exchange_projects()
            box.focus()

        self.app.push_screen(FolderPickerScreen(self._app.config.last_folder or str(Path.home())), picked)

    def _show_exchanges(self) -> None:
        if "programs" not in self._filled:
            return
        cfg = self._app.config
        self.query_one("#set-exchange-own").display = cfg.exchanges
        note = ("Ask a session to hand work to another program agentlens runs, or to talk something through with it: "
                "\"talk this through with Codex\". They write to each other, up to "
                f"{exchange.ROUNDS} messages from the one you asked, which gives you the result. Only when you ask, and only "
                "in the projects you list. What one writes to the other goes to that program's company, never the "
                "conversation. Sessions are told how when their program next starts. Export leaves this out.")
        lost = [p for p in cfg.exchange_projects if (folder := config_mod.whole(p)) is None or not folder.is_dir()]
        if cfg.exchanges and sum(map(cfg.drives, providers.PROVIDERS)) < 2:
            note = "agentlens runs only one program's sessions: have it run another's too, above. " + note
        elif cfg.exchanges and not cfg.exchange_projects:
            note = "No projects yet, so no session can: add one. " + note
        elif cfg.exchanges and lost:
            note = f"There's no folder {', '.join(lost)} on this PC. " + note
        self.query_one("#set-exchange-note", Static).update(Text(note))

    def _programs(self, now: str) -> list[tuple[str, str]]:
        """The programs to pick from for tasks, and whether each can do one: the one that's set too, if agentlens
        doesn't know it."""
        picks = list(dict.fromkeys([*providers.PROVIDERS, *([now] if now else [])]))
        return [(providers.get(p).name + (" (can't do tasks here)" if self._cannot(p) else ""), p) for p in picks]

    def _cannot(self, program: str) -> str:
        return workers_mod.cannot(program, self._app.task_drivers, self._app.config.drives)

    def _worker_of(self, project: str) -> str:
        """The program picked for the tasks of a project, as it's listed; empty for the one any task goes to."""
        return self._app.config.handoff_workers.get(project, AS_ANY)

    @on(Select.Changed, "#set-handoff-worker")
    def _handoff_worker(self, event: Select.Changed) -> None:
        if event.value != self._app.config.handoff_worker:
            self._set("handoff_worker", event.value)
            self._show_handoffs()

    @on(Select.Changed, "#set-handoff-project")
    def _handoff_project(self, event: Select.Changed) -> None:
        self._show_worker()

    def _show_who_can(self) -> None:
        """Which programs can do tasks goes by whose sessions agentlens runs."""
        select = self.query_one("#set-handoff-worker", Select)
        with select.prevent(Select.Changed):
            select.set_options(self._programs(self._app.config.handoff_worker))
            select.value = self._app.config.handoff_worker
        self._show_worker()
        self._show_handoffs()
        self._show_exchanges()
        self._show_goal_programs()

    def _show_worker(self) -> None:
        """The program of the project picked beside it."""
        mine = self._worker_of(str(self.query_one("#set-handoff-project", Select).value))
        select = self.query_one("#set-handoff-project-worker", Select)
        with select.prevent(Select.Changed):  # showing it changes nothing
            select.set_options([(AS_ANY_LABEL, AS_ANY), *self._programs(mine)])
            select.value = mine

    @on(Select.Changed, "#set-handoff-project-worker")
    def _handoff_project_worker(self, event: Select.Changed) -> None:
        project = self.query_one("#set-handoff-project", Select).value
        if project not in self._app.config.handoff_projects or event.value == self._worker_of(str(project)):
            return
        picked = {p: program for p, program in self._app.config.handoff_workers.items() if p != project}
        self._set("handoff_workers", {**picked, **({str(project): str(event.value)} if event.value else {})})
        self._show_handoffs()

    @on(Select.Changed, "#set-handoff-turns")
    def _handoff_turns(self, event: Select.Changed) -> None:
        if event.value != self._app.config.handoff_turns:
            self._set("handoff_turns", int(event.value))  # type: ignore[arg-type]
            self._show_handoffs()

    def _show_handoffs(self) -> None:
        if "programs" not in self._filled:
            return
        cfg = self._app.config
        for row_id in ("#set-handoff-own", "#set-handoff-by", "#set-handoff-limit"):
            self.query_one(row_id).display = cfg.handoffs
        self.query_one("#set-handoff-by-project").display = cfg.handoffs and bool(cfg.handoff_projects)
        if self._listed != cfg.handoff_projects:
            self._listed = list(cfg.handoff_projects)
            self.query_one("#set-handoff-project", Select).set_options(_projects(self._listed))
            self._show_worker()
        note = ("Another program on this PC, such as Codex, can hand agentlens a task as a brief, follow it and cancel it "
                "(docs/handoffs.md). Only for the projects you list: each folder, and what's in it. A session starts on a "
                "task as it comes in. A push, a merge, a pull request and anything beyond the brief wait for you, and you "
                f"accept the result in Decisions ({keys_mod.name('decisions')}). One whose program can't do it waits too. "
                "Export leaves this out.")
        if cfg.handoffs:
            note += (f" What each task used, as its program reported it, is under Usage ({keys_mod.name('usage')}), "
                     "apart from your plan's.")
        if cfg.handoffs and cfg.handoff_turns:
            note += (f" Once a task has had {cfg.handoff_turns} turns without you, nothing more starts for it by "
                     "itself, an answer from the program that handed it over included, until you let it go on, in "
                     "Decisions.")
        lost = [p for p in cfg.handoff_projects if (folder := tasks_mod.whole(p)) is None or not folder.is_dir()]
        used = dict.fromkeys([cfg.handoff_worker, *(cfg.handoff_workers.get(p) or cfg.handoff_worker
                                                    for p in cfg.handoff_projects)])
        if cfg.handoffs and not cfg.handoff_projects:
            note = "No projects yet, so every task is turned down: add one. " + note
        elif cfg.handoffs and lost:
            note = f"There's no folder {', '.join(lost)} on this PC. " + note
        elif cfg.handoffs and (why := " ".join(filter(None, map(self._cannot, used)))):
            note = f"{why} Its tasks wait for you. " + note
        self.query_one("#set-handoff-note", Static).update(Text(note))

    @on(Select.Changed, "#set-batch")
    def _batch(self, event: Select.Changed) -> None:
        at_times = event.value == AT_TIMES
        self.query_one("#set-batch-own").display = at_times
        cfg = self._app.config
        if event.value == QUIET:
            if not cfg.quiet_alerts:
                self._app.change_batch(0, [], quiet=True)
        elif at_times:
            typed = batching.parse_times(self.query_one("#set-batch-times", Input).value)
            if typed and (cfg.quiet_alerts or typed != cfg.batch_times):
                self._app.change_batch(0, typed)
            elif not typed:
                self.query_one("#set-batch-times", Input).focus()  # nothing to batch at until you type the times
        elif cfg.quiet_alerts or (event.value, []) != (cfg.batch_minutes, cfg.batch_times):
            self._app.change_batch(int(event.value), [])  # type: ignore[arg-type]
        self._show_batch()

    @on(Input.Changed, "#set-batch-times")
    def _batch_times(self, event: Input.Changed) -> None:
        if "questions" not in self._filled or self.query_one("#set-batch", Select).value != AT_TIMES:
            return
        typed = batching.parse_times(event.value)
        if typed and typed != self._app.config.batch_times:  # kept as it was while what you type isn't times
            self._app.change_batch(0, typed)
        self._show_batch()

    def _show_batch(self) -> None:
        self._show_setup()  # how you're called is part of a setup
        if "questions" not in self._filled:
            return
        cfg = self._app.config
        select = self.query_one("#set-batch", Select)
        select.disabled = not cfg.decision_cards
        self.query_one("#set-batch-row").display = cfg.decision_cards  # it does nothing without them
        self.query_one("#set-batch-own").display = cfg.decision_cards and select.value == AT_TIMES
        cards = keys_mod.name("decisions")
        note = ("With decision cards on, a session agentlens runs that starts needing you calls you at once, or "
                f"batched: its card joins Decisions ({cards}) quietly, and at each batch time with any waiting, one "
                "bell and one toast call you for them all. Batches go by the clock: every 30 minutes is at :00 and "
                ":30. A card marked urgent, and any while nothing of yours is at work, call you at once anyway, as "
                f"sessions in a terminal or an editor always do. {cards} opens the list any time.")
        if select.value == QUIET:
            front, jump = keys_mod.name("in-front"), keys_mod.name("jump")
            note = ("With decision cards on, a session agentlens runs calls you only when something waits on you, and "
                    f"once you haven't written to another for {int(batching.PAUSE.total_seconds() // 60)} minutes. "
                    "Until then its card waits in Decisions "
                    f"({cards}). One that has just finished doesn't call: it gets a ✓, and {jump} goes to it once "
                    f"nothing else needs you. {front} puts the session you're on, or its goal, in front: the wall "
                    "shows only that, and the rest wait until you press it again. A card marked urgent calls you at "
                    "once anyway, as sessions in a terminal or an editor always do.")
        # What's in effect first, and before that, why what you're typing isn't yet.
        schedule = self._app.batch_schedule()
        if schedule.batched:
            note = f"Batched {schedule.describe()}. " + note
        elif not cfg.decision_cards and (cfg.batch_minutes or cfg.batch_times or cfg.quiet_alerts):
            note = "Off while decision cards are: it calls you at once. " + note
        if select.value == AT_TIMES:
            typed = batching.parse_times(self.query_one("#set-batch-times", Input).value)
            if typed is None:
                note = "Times of day as 9:00 or 14:30, with spaces or commas between them. " + note
            elif not typed:
                note = "Type the times of day to call you at, as 9:00 12:00 15:30. " + note
        self.query_one("#set-batch-note", Static).update(note)

    @on(Select.Changed, "#set-editor-pick")
    def _editor(self, event: Select.Changed) -> None:
        own = event.value == OWN_EDITOR
        self.query_one("#set-editor-own").display = own
        typed = self.query_one("#set-editor", Input)
        cfg = self._app.config
        value = typed.value.strip() if own else str(event.value)
        if own and not value:
            # Start from the editor you had, to change the words after it; saved as it goes in.
            typed.value = editor_mod.own_command(cfg.editor, cfg.editor_terminal)
        elif (value or None) != cfg.editor:
            self._set("editor", value or None)
        self._show_editor()

    def _show_editor(self) -> None:
        if "sessions" not in self._filled:
            return
        cfg = self._app.config
        self.query_one("#set-editor-note", Static).update(editor_mod.describe(cfg.editor, cfg.editor_terminal))

    @on(Select.Changed, "#set-usage")
    def _usage(self, event: Select.Changed) -> None:
        if event.value != self._app.config.usage_minutes:
            self._set("usage_minutes", float(event.value))

    @on(Select.Changed, "#set-budget")
    def _budget(self, event: Select.Changed) -> None:
        if event.value != self._app.config.budget_dollars:
            self._set("budget_dollars", float(event.value))

    @on(Select.Changed, "#set-history")
    def _history(self, event: Select.Changed) -> None:
        if event.value != self._app.config.history_days:
            self._set("history_days", int(event.value))

    @on(Select.Changed, "#set-keep")
    def _keep(self, event: Select.Changed) -> None:
        if event.value != self._app.config.history_keep_days:
            self._set("history_keep_days", int(event.value))

    async def action_show_findings(self) -> None:
        self._findings_asked = True
        self._show_findings_topic()
        self.open_topic("findings")
        await self._fill_now("findings")
        if "findings" not in self._filled or self._going(self):
            return  # closed meanwhile
        box = self.query_one("#set-findings", Checkbox)
        box.focus()
        box.scroll_visible(animate=False)

    @on(Checkbox.Changed)
    def _checked(self, event: Checkbox.Changed) -> None:
        name = CHECKBOXES.get(event.checkbox.id or "")
        if name is not None:
            if event.value != getattr(self._app.config, name):
                self._set(name, event.value)
                self._show_editor()
                self._show_batch()  # batched only with decision cards on
                self._show_handoffs()
                self._show_exchanges()
                for widget in self.query(".aims"):
                    widget.display = self._app.config.findings_and_advice
            return
        ticked = {box.id for box in self.query(Checkbox) if box.value}
        goals = [goal for goal in preferences.GOALS if f"goal-{goal}" in ticked]
        if goals != [goal for goal in preferences.GOALS if goal in preferences.load().goals]:
            preferences.set_goals(goals)
            self._app.preferences_changed()

    @on(Select.Changed, ".style")
    def _style(self, event: Select.Changed) -> None:
        key = (event.select.id or "").removeprefix("style-")
        if event.value != preferences.load().style.get(key, JUDGE):
            preferences.set_style(key, str(event.value) or None)
            self._app.preferences_changed()

    @on(Input.Changed)
    def _typed(self, event: Input.Changed) -> None:
        name = INPUTS.get(event.input.id or "")
        if name is None:
            return  # not a setting, like the file to export to
        if name == "editor" and self.query_one("#set-editor-pick", Select).value != OWN_EDITOR:
            return  # it's only yours once you've picked Your own command
        value = event.value.strip() or None
        if value != getattr(self._app.config, name):
            self._set(name, value)
            if name == "editor":
                self._show_editor()

    @on(Button.Pressed, "#set-file")
    async def _open_file(self) -> None:
        self._app.action_edit_settings()
        await self._show_file_changes()

    @on(Button.Pressed, "#set-prefs-file")
    async def _open_prefs_file(self) -> None:
        self._app.action_edit_preferences()
        await self._show_file_changes()

    async def _show_file_changes(self) -> None:
        was = self.focused.id if self.focused is not None else None
        if self._filler is not None:
            self._filler.cancel()
            self._filler = None
        self._filled = set()  # nothing to look up till it's back, as when you close them meanwhile
        await self.recompose()  # with what you changed in the file
        if self._going(self):
            return  # closed meanwhile: what it shows wasn't all put back
        self._refresh_all()
        back = self.query(f"#{was}") if was else None  # to the button you pressed, whose explanation says how it went
        (back.first() if back else self.query_one("#settings-topics")).focus()

    def _transfer_file(self) -> Path:
        # Quoted, as Windows' Copy as path gives it.
        self._transfer_path = self.query_one("#set-transfer", Input).value.strip().strip('"') or tilde(
            settings_file.default_path())
        return settings_file.in_folder(Path(self._transfer_path).expanduser())

    def _show_transfer(self, note: str) -> None:
        self._transfer_note = note
        self.query_one("#set-transfer-note", Static).update(note)

    @on(Button.Pressed, "#set-browse")
    def _browse(self) -> None:
        box = self.query_one("#set-transfer", Input)
        typed = Path(box.value.strip().strip('"') or settings_file.default_path()).expanduser()
        name = typed.name if typed.name and not typed.is_dir() else settings_file.NAME  # the name you gave it stays

        def picked(folder: str | None) -> None:
            if folder:
                box.value = tilde(Path(folder) / name)
            box.focus()

        self.app.push_screen(FolderPickerScreen(str(typed)), picked)

    @on(Button.Pressed, "#set-export")
    def _export(self) -> None:
        path = self._transfer_file()
        if not settings_file.replaceable(path) and path != self._replacing:
            self._replacing = path
            self._show_transfer(f"{tilde(path)} is already there, and isn't agentlens settings. Export again to "
                                "replace it, or give another name.")
            return
        self._replacing = None
        try:
            settings_file.export(self._app.config, path)
        except OSError as e:
            self._show_transfer(f"Couldn't save {tilde(path)}: {e.strerror or e}")
            return
        self._show_transfer(f"Saved in {tilde(path)}. On the other PC, put where it is here (Browse… finds its "
                            "folder), and Import.")

    @on(Button.Pressed, "#set-import")
    async def _import(self) -> None:
        path = self._transfer_file()
        try:
            changed = self._app.import_settings(path)
        except settings_file.SettingsFileError as e:
            self._show_transfer(str(e))
            return
        if not changed:
            self._show_transfer(f"Your settings are already those in {tilde(path)}.")
            return
        self._transfer_note = f"Took the {settings_file.named(changed)} in {tilde(path)}."
        await self._show_file_changes()  # with what came in

    def action_close(self) -> None:
        self._program_paths()  # if you were still in it
        self._handoff_projects()
        self.dismiss(None)
