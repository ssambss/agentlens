"""The settings screen (,): the look and the defaults, picked in the app instead of the file.

Every change shows on the wall behind it straight away and is saved as you make it, to
~/.agentlens/config.yaml, and your goals and style to ~/.agentlens/profile.yaml. Colours
come as presets, and the colours list (tui_colors) changes any one of them. Spaces stay in the
file; the screen has buttons that open it. Export and Import take the settings to another PC
(settings_file).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.console import Group
from rich.padding import Padding
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from agentlens import batching, budget as budget_mod, config as config_mod, editor as editor_mod, keys as keys_mod, preferences, providers, settings_file, setups
from agentlens.frames import PacedScreen
from agentlens.textbox import TextInput
from agentlens import coordinator as coordinator_mod, exchange, noticing, tasks as tasks_mod, workers as workers_mod
from agentlens.autopilot import LEVELS as AUTOPILOT_LEVELS
from agentlens.tui_colors import ColorsScreen
from agentlens.tui_driven import MODE_LABELS, FolderPickerScreen
from agentlens.tui_keys import KeysScreen

OWN_COLORS = "own"  # the colours option for colours you picked one by one, or set in the file
OWN_SETUP = "own"  # the setup option for a mix of your own, from the switches under Advanced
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
              "set-coordinator": "coordinator", "set-new-goal": "new_offers_goal",
              "set-decision-cards": "decision_cards", "set-autopilot-learns": "autopilot_learns",
              "set-goal-wall": "goals_not_sessions", "set-handoffs": "handoffs", "set-journey": "journey",
              "set-exchanges": "exchanges",
              "set-notice": "notice"}
INPUTS = {"set-editor": "editor", "set-cli": "cli_path"}
# A sample of the colours, as the panes and the conversation use them.
BORDER_SAMPLE = [("selected", "selected"), ("question", "needs you"), ("working", "working"),
                 ("background", "background"), ("failed", "failed")]
CHAT_SAMPLE = [("claude", "Claude"), ("tool", "tool calls"), ("notice", "notices"), ("error", "errors")]
TRANSFER_NOTE = ("Export saves your look, keys, History and usage meter settings, the mode for new sessions, "
                 "autopilot and your editor, with your goals and style, in this file; Browse… picks the folder it "
                 "goes in. Import on another PC puts them in place of its own. Not your spaces, Claude Code or "
                 "sessions: those are this PC's.")


def row(label: str, *widgets: Widget, id: str | None = None) -> Horizontal:
    return Horizontal(Label(label), *widgets, classes="settings-row", id=id)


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
                Binding("ctrl+d", "show_findings", "Findings and advice", show=False)]
    AUTO_FOCUS = ""  # on_mount's, which keeps the heading in view: the setups are taller than a low window

    def __init__(self) -> None:
        super().__init__()
        # The file to export to or import from, and what the last of those did: kept as the screen redraws.
        self._transfer_path = tilde(settings_file.default_path())
        self._transfer_note = TRANSFER_NOTE
        self._replacing: Path | None = None  # a file that isn't an export, to replace if you press Export again
        self._own_setup: dict[str, Any] | None = None  # your own mix, to go back to after trying a setup
        self._advanced: bool | None = None  # whether the switches show, once you've said; kept as the screen redraws
        self._listed: list[str] = []  # the projects there are to pick from for who does their tasks

    @property
    def _app(self) -> Any:
        """The agentlens app, untyped: tui imports this module, so this one can't import it."""
        return self.app

    def compose(self) -> ComposeResult:
        app = self._app
        cfg = app.config
        prefs = preferences.load()
        preset = config_mod.color_preset(cfg.colors)
        self._own_colors = None if preset else dict(cfg.colors)  # to go back to after trying a preset
        self._own_keys = None if keys_mod.preset_of(cfg.keys) else dict(cfg.keys)  # likewise
        usage = list(USAGE_CHOICES)
        if cfg.usage_minutes not in [minutes for _, minutes in usage]:
            usage.append((f"Every {cfg.usage_minutes:g} minutes", cfg.usage_minutes))
        budgets = [("No budget", 0.0)] + [(f"${d:,.0f} a month", d) for d in budget_mod.CHOICES]
        if cfg.budget_dollars not in [d for _, d in budgets]:
            budgets.append((f"${cfg.budget_dollars:,.0f} a month", cfg.budget_dollars))
        turns = list(TURN_CHOICES)
        if cfg.handoff_turns not in [n for _, n in turns]:
            turns.append((f"{cfg.handoff_turns} turns", cfg.handoff_turns))
        history = [(label, days) for days, label in config_mod.HISTORY_WINDOWS.items()]
        if cfg.history_days not in config_mod.HISTORY_WINDOWS:
            history.append((f"Past {cfg.history_days} days", cfg.history_days))
        keep = [(label, days) for days, label in config_mod.HISTORY_KEEP.items()]
        if cfg.history_keep_days not in config_mod.HISTORY_KEEP:
            keep.append((f"{cfg.history_keep_days} days", cfg.history_keep_days))
        columns = [("Fit to the number of sessions", 0)] + [(f"{n} column{'s' * (n > 1)}", n) for n in range(1, 7)]
        # agentlens's looks first, then Textual's themes.
        themes = [(look.label, key) for key, look in config_mod.LOOKS.items()]
        themes += [(t, t) for t in sorted(app.available_themes) if t not in config_mod.LOOKS]

        with VerticalScroll(id="settings-dialog"):
            yield Label(Text("Settings", style="bold"))
            yield Static(Text(f"Saved as you change them, in {tilde(cfg.path or config_mod.config_path())}",
                              style="dim"))

            yield Label("When your sessions need you", classes="settings-section")
            yield Static(Text("Click one, or use the arrows and Enter. You can change it any time.", style="dim"))
            if setups.of(cfg) is None:
                self._own_setup = setups.current(cfg)
            yield SetupList(compact=True, id="set-setup")

            yield Label("Look", classes="settings-section")
            yield row("Theme", Select(themes, value=app.theme, allow_blank=False, compact=True, id="set-theme"))
            yield row("Colours", Select(self._color_choices(), value=preset or OWN_COLORS, allow_blank=False,
                                        compact=True, id="set-colors"),
                      Button("Change a colour…", compact=True, id="set-colors-list"))
            yield Static(id="set-sample", classes="settings-note")
            looks = list(config_mod.LOOKS.values())
            yield Static(f"{looks[0].name} to {looks[-1].name} are themes too, for the background and panels. "
                         "Pick one as the theme and keep the theme's colours to have it everywhere.",
                         classes="settings-note")
            yield row("Columns", Select(columns, value=cfg.columns or 0, allow_blank=False, compact=True,
                                        id="set-columns"))
            yield row("Show",
                      Checkbox("Spaces sidebar", cfg.sidebar, compact=True, id="set-sidebar"),
                      Checkbox("Tool calls", cfg.show_tools, compact=True, id="set-tools"),
                      Checkbox("Timestamps", cfg.show_times, compact=True, id="set-times"))

            yield Label("Sessions", classes="settings-section")
            mode = cfg.default_mode if cfg.default_mode in MODE_LABELS else "default"
            yield row("New sessions", Select([(label, m) for m, label in MODE_LABELS.items()], value=mode,
                                             allow_blank=False, compact=True, id="set-mode"))
            editors = [("Automatic", AUTO_EDITOR)]
            editors += [(e.label + (", in this terminal" if e.terminal else ""), key)
                        for key, e in editor_mod.EDITORS.items()]
            editors.append(("Your own command", OWN_EDITOR))
            picked = cfg.editor if cfg.editor in editor_mod.EDITORS else OWN_EDITOR if cfg.editor else AUTO_EDITOR
            yield row("Editor", Select(editors, value=picked, allow_blank=False, compact=True, id="set-editor-pick"))
            own = row("", TextInput((cfg.editor or "") if picked == OWN_EDITOR else "",
                                    placeholder="kate --line {line} {file}", compact=True, id="set-editor"),
                      Checkbox("In this terminal", cfg.editor_terminal, compact=True, id="set-editor-terminal"),
                      id="set-editor-own")
            own.display = picked == OWN_EDITOR
            yield own
            yield Static(id="set-editor-note", classes="settings-note")
            yield row("Claude Code", TextInput(cfg.cli_path or "", placeholder="empty: claude on your PATH",
                                               compact=True, id="set-cli"))
            yield row("Usage meter", Select(usage, value=cfg.usage_minutes, allow_blank=False, compact=True,
                                            id="set-usage"))
            whose = row("Meter shows", Select(self._meter_choices(), value=cfg.meter_provider(), allow_blank=False,
                                              compact=True, id="set-usage-provider"), id="set-usage-provider-row")
            whose.display = len(cfg.providers) > 1
            yield whose
            yield row("Budget", Select(budgets, value=cfg.budget_dollars, allow_blank=False, compact=True,
                                       id="set-budget"))
            yield Static("A monthly spending limit, shown in the usage meter. What this PC's sessions cost is "
                         "estimated from their transcripts at list prices; other machines aren't counted.", classes="settings-note")
            yield row("History", Select(history, value=cfg.history_days, allow_blank=False, compact=True,
                                        id="set-history"))
            yield Static(f"How far back History ({keys_mod.name('history')}) goes, by when a session was last "
                         f"active. {keys_mod.name('history-older')} there shows older ones.", classes="settings-note")
            yield row("Keep sessions", Select(keep, value=cfg.history_keep_days, allow_blank=False, compact=True,
                                              id="set-keep"))
            yield Static("How long History keeps a session once Claude Code has deleted its transcript, which it "
                         "does 30 days after it was last active. agentlens keeps times, counts, titles and file "
                         "paths, never the conversation.", classes="settings-note")

            yield Label("Keys", classes="settings-section")
            yield row("Preset", Select(self._key_choices(), value=self._key_value(), allow_blank=False, compact=True,
                                       id="set-keys"),
                      Button("Change a key…", compact=True, id="set-keys-list"))
            yield Static(id="set-keys-note", classes="settings-note")

            yield Label("Advanced", classes="settings-section")
            yield row("Switches", Button("", compact=True, id="set-advanced-toggle"))
            yield Static("Each part of the choices at the top, by itself, and what none of them turns on: Codex's "
                         "sessions, tasks from other programs, and suggestions from how you work. Most are experimental.",
                         classes="settings-note")
            # Closed while a setup says it all. Open on a mix of your own, or as you left it here.
            with Vertical(id="set-advanced"):
                switch = [
                    row("Screens", Checkbox("Findings and advice", cfg.findings_and_advice, compact=True,
                                            id="set-findings")),
                    Static(f"Report ({keys_mod.name('report')}), Profile ({keys_mod.name('profile')}), Rules "
                           f"({keys_mod.name('rules')}) and Advice ({keys_mod.name('advise')}): what your history "
                           "says about how you work, and advice from Claude on it. Early versions.",
                           classes="settings-note"),
                ]
                for widget in switch:
                    widget.add_class("findings-switch")
                    widget.display = cfg.findings_and_advice
                    yield widget
                yield row("Sessions from", Select([(label, picked) for picked, label in providers.choices().items()],
                                                  value=tuple(cfg.providers), allow_blank=False, compact=True,
                                                  id="set-providers"))
                for p in self._others():
                    own = row(p.name, TextInput(cfg.program(p.id) or "", placeholder=f"empty: {p.found}", compact=True,
                                                id=f"set-{p.id}-path", classes="set-program"), id=f"set-{p.id}-own")
                    own.display = cfg.shows(p.id)
                    yield own
                    if p.id in providers.drivable():
                        drive = row(f"{p.name}'s sessions", Select([
                            (f"Read only: you type to them in {p.name}", "read"),
                            ("Run here too: type, answer, start, continue", "run")],
                            value="run" if p.id in cfg.drive else "read", allow_blank=False, compact=True,
                            id=f"set-{p.id}-drive", classes="set-drive"), id=f"set-{p.id}-drive-row")
                        drive.display = cfg.shows(p.id)
                        yield drive
                yield Static(" ".join(["Whose sessions are on the wall and in History.",
                                       *(p.about for p in self._others() if p.about),
                                       "Run here, you type into any of them on the wall, and your first message continues it "
                                       f"here; {keys_mod.name('new-session')} starts one, and {keys_mod.name('bring-here')} "
                                       "in History continues an older one. Their approvals and questions are then in the "
                                       "pane, as Claude Code's are."]), classes="settings-note")
                pilot = cfg.autopilot if cfg.autopilot in AUTOPILOT_LEVELS else "off"
                yield row("Autopilot", Select([(label, level) for level, label in AUTOPILOT_LEVELS.items()], value=pilot,
                                              allow_blank=False, compact=True, id="set-autopilot"))
                yield Static("For every session agentlens runs, from its next turn. When a turn ends, a model reads "
                             "the reply with the session before it and answers it the way you would, or leaves it "
                             "for you, saying what it needs. Questions, permission prompts and plans are always yours. "
                             f"{keys_mod.name('autopilot')} gives the session you're on its own, and its border says so. "
                             "Each check sends that reply and the session to the program the session runs in: your own "
                             "claude, on Sonnet, or your own codex.",
                             classes="settings-note")
                yield row("", Checkbox("Learn from answers you mark wrong", cfg.autopilot_learns, compact=True,
                                       id="set-autopilot-learns"))
                yield Static(f"In what autopilot answered ({keys_mod.name('autopilot-log')}), {keys_mod.name('mark')} on "
                             "an answer asks for a line on what made it yours. The session's program turns it into a short "
                             "rule that keeps that condition, merged with the others, for that repository or every session, and each "
                             "check gets them. They only ever leave more to you, and when a check can't tell whether one "
                             "holds, the turn is yours. "
                             f"{keys_mod.name('autopilot-rules')} there lists them, to change or delete; they're in "
                             "~/.agentlens/autopilot-rules.txt too. The answer and your line go to your own claude, or "
                             "your codex for a Codex session. The rules go with every check they're for, in both, so a "
                             "mark in one session shapes answers in others.",
                             classes="settings-note")
                new_key, goal_key = keys_mod.name("new-session"), keys_mod.name("new-goal")
                yield row("Goals", Checkbox("Coordinator", cfg.coordinator, compact=True, id="set-coordinator"),
                          Checkbox(f"{new_key} starts them too", cfg.new_offers_goal, compact=True, id="set-new-goal",
                                   disabled=not cfg.coordinator))
                yield Static(f"{goal_key} starts a goal: a lead Claude plans it, starts a session for "
                             f"each part, and keeps them going, in the space you're in. It reads the repository but changes "
                             f"nothing itself. How much it decides follows your autopilot level: on autonomous it starts "
                             f"the sessions itself, else it shows you the plan first. At most {coordinator_mod.AT_ONCE} "
                             f"run at once and {coordinator_mod.PER_GOAL} per goal, and none start past "
                             f"{coordinator_mod.USAGE_STOP:.0%} of your five-hour window. With {new_key} starts them too, "
                             f"{new_key}'s dialog has a session or a goal to pick at the top (Ctrl+G switches); without it, "
                             f"{new_key} is for sessions and {goal_key} for goals.", classes="settings-note")
                yield row("Questions", Checkbox("Decision cards", cfg.decision_cards, compact=True,
                                                id="set-decision-cards"))
                yield Static(f"Each question a session agentlens runs puts to you comes as a card: what the session is "
                             "for, what happened, the options and what each leads to, a recommendation, and whether it "
                             f"can be undone. {keys_mod.name('decisions')} lists them, oldest first, to answer without "
                             "opening the session. Sessions are told the card's shape in their system prompt, from when "
                             "Claude Code next starts for them; a goal's lead fills it in when it asks you. With "
                             "autopilot on, a turn it leaves you whose reply has no card gets one from the same check.",
                             classes="settings-note")
                batches = [("At once", 0)] + [(f"Batched, {label}", minutes)
                                              for minutes, label in batching.INTERVALS.items()]
                if cfg.batch_minutes and cfg.batch_minutes not in batching.INTERVALS:
                    batches.append((f"Batched, every {cfg.batch_minutes} minutes", cfg.batch_minutes))
                batches.append(("Batched, at times you pick", AT_TIMES))
                batches.insert(1, ("Quiet: only when you're needed, once you pause", QUIET))
                picked = QUIET if cfg.quiet_alerts else AT_TIMES if cfg.batch_times else cfg.batch_minutes
                yield row("Alerts", Select(batches, value=picked, allow_blank=False, compact=True, id="set-batch",
                                           disabled=not cfg.decision_cards))
                times = row("", TextInput(" ".join(cfg.batch_times), placeholder="9:00 12:00 15:30", compact=True,
                                          id="set-batch-times"), id="set-batch-own")
                times.display = picked == AT_TIMES
                yield times
                yield Static(id="set-batch-note", classes="settings-note")
                yield row("Changes", Checkbox("Journey", cfg.journey, compact=True, id="set-journey"))
                yield Static("Each session agentlens runs asks what's yours to decide before it starts, says in a few "
                             "lines how it will build bigger work, works without reporting on the way, and gives you "
                             "one overview at the end: the result, and for work that changes the code's parts or what "
                             "happens in what order, a full picture of them. "
                             f"{keys_mod.name('journey')} gathers the selected session's on one "
                             "screen. It never asks what you remember. Sessions are told the blocks' shape in their system "
                             "prompt, from when Claude Code next starts for them, but not a goal's sessions or one doing a "
                             "task handed over.",
                             classes="settings-note")
                waiting = len(noticing.waiting())
                yield row("Adaptations", Button(f"Yours… ({waiting} suggested)" if waiting else "Yours…",
                                                id="set-adaptations", compact=True),
                          Checkbox("Notice how I could work better", cfg.notice, compact=True, id="set-notice"))
                yield Static("What the sessions agentlens runs are told because of how you work, each with why it's there, to "
                             "switch, change or delete. They're yours alone, on this PC, and none is there until you add or accept it. "
                             "With noticing on, about once a week what you typed in the last month is read for ways to "
                             "work with agents better, and what's found is suggested there with the messages that show "
                             "it: habits that cost you time, and how you frame a question, with your first wording "
                             "beside the one that got it moving. Your Claude Code sessions are read by your claude, your Codex ones by your codex, never the "
                             "other way round. It counts towards your plans.",
                             classes="settings-note")
                yield row("Goal wall", Checkbox("Goals, not sessions", cfg.goals_not_sessions, compact=True,
                                                id="set-goal-wall", disabled=not cfg.coordinator))
                yield Static("With the coordinator on, a goal shows on the wall as its lead's pane, with a line for each "
                             "task; a task's own pane shows only while it needs you, or once you've written to it, and the "
                             "goal's entry under Coordinators shows them all. On balanced and autonomous the lead answers "
                             "what can easily be undone itself, as autopilot would, and asks you only for real decisions, "
                             f"as cards in Decisions ({keys_mod.name('decisions')}). When the goal is done, its summary is "
                             "a card there too: what was done, what was delivered where, and what's left for you to check. "
                             "What the lead is told comes from when its Claude Code next starts.",
                             classes="settings-note")
                yield row("Tasks", Checkbox("From other programs", cfg.handoffs, compact=True, id="set-handoffs"))
                projects = row("For projects", TextInput("; ".join(cfg.handoff_projects), compact=True,
                                                         placeholder="none: pick a folder, or type them with ; between",
                                                         id="set-handoff-projects"),
                               Button("Add a folder…", compact=True, id="set-handoff-add"), id="set-handoff-own")
                projects.display = cfg.handoffs
                yield projects
                # Who does them: for any, then another for one project, which you pick beside it.
                worker = row("Done by", Select(self._programs(cfg.handoff_worker), value=cfg.handoff_worker,
                                               allow_blank=False, compact=True, id="set-handoff-worker"),
                             id="set-handoff-by")
                worker.display = cfg.handoffs
                yield worker
                self._listed = listed = list(cfg.handoff_projects)
                mine = self._worker_of(listed[0]) if listed else AS_ANY
                own = row("In a project",
                          Select(_projects(listed), allow_blank=False, compact=True, id="set-handoff-project"),
                          Select([(AS_ANY_LABEL, AS_ANY), *self._programs(mine)], value=mine, allow_blank=False,
                                 compact=True, id="set-handoff-project-worker"), id="set-handoff-by-project")
                own.display = cfg.handoffs and bool(listed)
                yield own
                limit = row("Without you", Select(turns, value=cfg.handoff_turns, allow_blank=False, compact=True,
                                                  id="set-handoff-turns"), id="set-handoff-limit")
                limit.display = cfg.handoffs
                yield limit
                yield Static(id="set-handoff-note", classes="settings-note")
                yield row("Between programs", Checkbox("Sessions can ask each other", cfg.exchanges, compact=True,
                                                       id="set-exchanges"))
                allowed = row("For projects", TextInput("; ".join(cfg.exchange_projects), compact=True,
                                                        placeholder="none: pick a folder, or type them with ; between",
                                                        id="set-exchange-projects"),
                              Button("Add a folder…", compact=True, id="set-exchange-add"), id="set-exchange-own")
                allowed.display = cfg.exchanges
                yield allowed
                yield Static(id="set-exchange-note", classes="settings-note")

            # Only the experimental screens use these, so they show while those are on.
            aims = [
                Label("What you're aiming for", classes="settings-section"),
                row("Goals", *[Checkbox(goal, goal in prefs.goals, compact=True, id=f"goal-{goal}")
                               for goal in preferences.GOALS]),
            ]
            for key, options in preferences.STYLE_OPTIONS.items():
                choices = [("Judge from my sessions", JUDGE)] + [(option, option) for option in options]
                aims.append(row(key.capitalize(), Select(choices, value=prefs.style.get(key, JUDGE),
                                                         allow_blank=False, compact=True, id=f"style-{key}",
                                                         classes="style")))
            aims.append(Static("These change what agentlens points out to you, not how Claude works. Goals put "
                               "the findings about them first. A style you choose on purpose mutes rules that "
                               "would nag you about it (today, steering: close does), and your profile shows "
                               "where your sessions look different.", classes="settings-note"))
            for widget in aims:
                widget.add_class("aims")
                widget.display = cfg.findings_and_advice
                yield widget

            yield Label("Another PC", classes="settings-section")
            yield row("File", TextInput(self._transfer_path, compact=True, id="set-transfer"),
                      Button("Browse…", compact=True, id="set-browse"),
                      Button("Export", compact=True, id="set-export"),
                      Button("Import", compact=True, id="set-import"))
            yield Static(self._transfer_note, id="set-transfer-note", classes="settings-note")

            with Horizontal(id="settings-buttons"):
                yield Button("Open the settings file", compact=True, id="set-file")
                prefs_file = Button("Open the preferences file", compact=True, id="set-prefs-file", classes="aims")
                prefs_file.display = cfg.findings_and_advice
                yield prefs_file
            yield Static(Text("Spaces and rule thresholds are in the files. Esc closes.", style="dim"))

    def on_mount(self) -> None:
        self._show_setup()
        self.query_one(SetupList).focus(scroll_visible=False)
        self._paint_sample()
        self._show_editor()
        self._show_keys_note()
        self._show_batch()
        self._show_handoffs()
        self._show_exchanges()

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
                "What you turned on yourself, under Advanced. Picking another replaces it; this brings it back until you "
                "close the settings."]))
        return choices

    def _show_setup(self) -> None:
        """The setup your settings are now, as after a switch under Advanced, and whether those show."""
        cfg = self._app.config
        now = setups.of(cfg)
        if now is None:
            self._own_setup = setups.current(cfg)
        self.query_one(SetupList).show(self._setup_choices(), now or OWN_SETUP)
        if self._advanced is None:
            self._advanced = now is None
        self.query_one("#set-advanced").display = self._advanced
        self.query_one("#set-advanced-toggle", Button).label = "Hide them" if self._advanced else "Show each one"

    @on(OptionList.OptionSelected, "#set-setup")
    def _setup(self, event: OptionList.OptionSelected) -> None:
        settings = self._own_setup if event.option_id == OWN_SETUP else setups.SETUPS[str(event.option_id)].settings
        if settings is None or settings == setups.current(self._app.config):
            return
        self._app.change_setup(settings)
        self._show_switches()

    def _show_switches(self) -> None:
        """What a setup sets, on its own switches under Advanced. In place, not redrawn as after the file's edits:
        you may close the screen straight after your pick."""
        cfg = self._app.config
        with self.prevent(Checkbox.Changed, Select.Changed):  # showing them changes nothing
            for id, name in CHECKBOXES.items():
                if name in setups.WATCHING:
                    self.query_one(f"#{id}", Checkbox).value = getattr(cfg, name)
            self.query_one("#set-autopilot", Select).value = cfg.autopilot
            self.query_one("#set-batch", Select).value = (
                QUIET if cfg.quiet_alerts else AT_TIMES if cfg.batch_times else cfg.batch_minutes)
        for id in ("#set-new-goal", "#set-goal-wall"):
            self.query_one(id, Checkbox).disabled = not cfg.coordinator
        self.query_one("#set-batch-own").display = bool(cfg.batch_times)
        self._show_batch()

    @on(Button.Pressed, "#set-advanced-toggle")
    def _toggle_advanced(self) -> None:
        self._advanced = not self._advanced
        self._show_setup()

    def _paint_sample(self) -> None:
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

    # Select posts Changed when it first shows its value too, so each of these checks it's a change.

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

    @on(Input.Submitted, ".set-program")
    @on(Input.Blurred, ".set-program")
    def _program_paths(self) -> None:
        """Once you've typed it all, not at each letter: it starts the program there."""
        for p in self._others():
            path = self.query_one(f"#set-{p.id}-path", Input).value.strip().strip('"') or None
            if path != self._app.config.program(p.id):
                self._set(*self._app.config.with_program(p.id, path))

    @on(Input.Submitted, "#set-handoff-projects")
    @on(Input.Blurred, "#set-handoff-projects")
    def _handoff_projects(self) -> None:
        """Once you've typed it all, not at each letter: half a path can be another folder."""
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
        cfg = self._app.config
        self.query_one("#set-exchange-own").display = cfg.exchanges
        note = ("Ask a session to hand work to another program agentlens runs, or to talk something through with it: "
                "\"talk this through with Codex\". It opens a session of that program beside it, they write to each other, "
                f"up to {exchange.ROUNDS} messages from the one you asked, and that one gives you the result, or the "
                "decision if they disagree. Only when you ask, and only in the projects you list: each folder, and "
                "what's in it. What one writes to the other goes to that program's company, never the conversation. "
                "Sessions are told how when their program next starts. Export leaves this out.")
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
        return workers_mod.cannot(program, self._app.task_drivers)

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
        cfg = self._app.config
        for row_id in ("#set-handoff-own", "#set-handoff-by", "#set-handoff-limit"):
            self.query_one(row_id).display = cfg.handoffs
        self.query_one("#set-handoff-by-project").display = cfg.handoffs and bool(cfg.handoff_projects)
        if self._listed != cfg.handoff_projects:
            self._listed = list(cfg.handoff_projects)
            self.query_one("#set-handoff-project", Select).set_options(_projects(self._listed))
            self._show_worker()
        note = ("Another program on this PC, such as Codex, can hand agentlens a task as a brief, ask how it stands, "
                "read its result, answer its questions and cancel it, with agentlens task or as tools of its own "
                "(docs/handoffs.md). Only for the projects you list: each folder, and what's in it. A session starts on "
                "a task as it comes in. A push, a merge, a pull request and anything beyond the brief wait for you, "
                f"and you accept the result in Decisions ({keys_mod.name('decisions')}). One whose program can't do it "
                "waits too, and never goes to another. Export leaves this out, and nothing in a project can turn it on.")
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
        if self.query_one("#set-batch", Select).value != AT_TIMES:
            return
        typed = batching.parse_times(event.value)
        if typed and typed != self._app.config.batch_times:  # kept as it was while what you type isn't times
            self._app.change_batch(0, typed)
        self._show_batch()

    def _show_batch(self) -> None:
        self._show_setup()  # how you're called is part of a setup
        cfg = self._app.config
        select = self.query_one("#set-batch", Select)
        select.disabled = not cfg.decision_cards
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

    def action_show_findings(self) -> None:
        self._advanced = True
        self._show_setup()
        for widget in self.query(".findings-switch"):
            widget.display = True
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
                self.query_one("#set-new-goal", Checkbox).disabled = not self._app.config.coordinator
                self._show_batch()  # batched only with decision cards on
                self.query_one("#set-goal-wall", Checkbox).disabled = not self._app.config.coordinator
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
        await self.recompose()  # with what you changed in the file
        self._paint_sample()
        self._show_batch()
        self._show_handoffs()
        self._show_exchanges()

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
