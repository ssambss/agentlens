"""App settings and spaces, stored in ~/.agentlens/config.yaml (AGENTLENS_HOME overrides).

A space groups sessions that belong together. Every session lands in one:
- the space you moved it to, if you did,
- otherwise the first user-defined space that matches it by folder or title words,
- otherwise an automatic space for its repository, so worktrees of one repo stay together.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import asdict, dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from agentlens import batching, keys as keys_mod, providers
from agentlens.autopilot import LEVELS as AUTOPILOT_LEVELS
from agentlens.preferences import home, write_whole

PANE_KEY = re.compile(r"d-[0-9a-f]{10}")  # DrivenSession.key: a pane's own id, not Claude Code's

WALL_FULL, WALL_QUIETER, WALL_LINES, WALL_LARGE = WALLS = ("full", "quieter", "lines", "large")

HEADER = """\
# agentlens settings. Most of these change from inside the app (press , for settings), but
# you can edit them here too. Spaces group sessions that belong together; a session stays in
# the space you moved it to (its id under `sessions`), else joins the first space whose paths
# or title words match it, otherwise it lands in an automatic space named after its repository.
#
# colors: any CSS colour (#ff8800, orange) or a theme variable ($accent, $success...).
#   Pick them one by one in the app too: Change a colour… on the settings screen.
#   selected: the border of the session you're on
#   question, waiting, background, working, failed, other: pane borders by state
#   coordinator: a goal's lead, unless it needs you, and the goal's name on its sessions' borders
#   you, claude, tool, error, notice: the conversation; card: behind your messages
# wall: how the wall lays your sessions out: full, quieter (each thing said once), lines (quieter, and those you've
#   read take a line each) or large (quieter, and the one you're on fills most of it).
# usage_minutes: how often the usage meter (top right) asks your Claude Code's /usage how much
#   of your plan's limits is used, while Claude Code is at work on this PC: each ask counts as a
#   Claude Code session of yours. No model call; 0 turns the meter off. With Codex among `providers`, how often
#   it's asked for its plan's limits too, which starts no session.
# usage_provider: whose plan the wall's meter shows, with more than one of `providers` picked: claude, codex. It's
#   claude unless you pick another, and in a settings file from before there was a choice, so nothing changes. One that
#   isn't picked gives way to Claude Code, or to the one that is. Zoomed in, the meter is always the session's own
#   program's. This PC's alone: it isn't in an export.
# budget_dollars: a monthly spending limit, shown in the meter beside the plan's. What your sessions
#   cost is estimated from what each program you show saved of them on this PC, at list prices; 0 shows no budget.
# budget_since: the budget counts from this date (YYYY-MM-DD) if it falls in the month; empty counts the whole month.
# history_days: how far back History (H) goes, by when a session was last active; 0 is all of it.
# history_keep_days: how long agentlens keeps what it found in a session after Claude Code has
#   deleted its transcript (30 days after it was last active, by default); 0 keeps it always.
# keys: the keys you changed, by what they do (? lists them; Enter on one changes it), in
#   Textual's names: r, R, ctrl+w, f5, question_mark. A comma between two gives an action both.
# findings_and_advice: the Report (R), Profile (P), Rules (L) and Advice (A) screens and their
#   commands. Early versions, off unless you turn them on: Ctrl+D on the settings screen shows the switch.
# autopilot: for the sessions agentlens runs, off, balanced or autonomous (p gives one its own).
#   When a turn ends, Sonnet reads the reply and answers it for you, or leaves it to you. Experimental.
# autopilot_learns: an answer of autopilot's you mark wrong (D, x) with a line on what made it yours becomes
#   a short rule in ~/.agentlens/autopilot-rules.txt, which every autopilot check gets. Rules only ever leave
#   more to you. Experimental.
# goals_not_sessions: with the coordinator on, a goal is its lead's pane on the wall, a line for each task, and a
#   task's own pane shows only while it needs you; the lead asks only for real decisions, as cards, and ends the
#   goal with a summary card in b. Experimental.
# handoffs: another program on this PC, such as Codex, can hand agentlens a task as a brief, and ask after it
#   (`agentlens task`). A session starts on it, and you accept what comes of it in b. What's kept of each is in
#   ~/.agentlens/handoffs.json. Experimental. handoff_projects: the folders it takes them for, each with what's in it;
#   none, and it takes none. handoff_worker: the program that does them (claude), unless the task's brief or your pick
#   for it says another. handoff_workers: another one for a project, by its folder. One that can't do a task is never
#   swapped for another. handoff_turns: the turns a task has without you; once it has had them, nothing more starts for
#   it by itself until you let it go on, in b. 0, as it is unless you set it: no limit. All of these are this PC's
#   alone: they aren't in an export, and nothing in a project sets them.
# exchanges: a session agentlens runs can hand work to another program agentlens runs, or talk something through with it,
#   when you ask it to (agentlens.exchange). Experimental. exchange_projects: the folders it's allowed in, each with
#   what's in it; none, and it's allowed nowhere. This PC's alone, as handoffs are.
# goal_programs: with the coordinator on, the programs a goal's tasks can run in besides Claude Code, for those you want
#   there: [codex], with Codex in `drive`. claude in it: a goal that Codex leads can have tasks in Claude Code too, which
#   it can't otherwise. None unless you pick one. This PC's alone, as handoffs are. Experimental.
# decision_cards: the sessions agentlens runs put each question to you as a card, which b lists to
#   answer without opening the session. Experimental.
# journey: the sessions agentlens runs say how their work changes the project, in blocks that J gathers for a session:
#   a few lines on how before bigger work, and the full picture at the end. Experimental.
# notice: about once a week, what you typed to your sessions is read for ways to work with agents better, and what's
#   found is suggested under Adaptations: Claude Code's by your claude, Codex's by your codex, on your plans.
#   Experimental. This PC's alone: it isn't in an export.
# batch_minutes, batch_times: with decision cards on, a session agentlens runs that starts needing you
#   rings at once (0 and no times), or batched: every batch_minutes on the clock (30: at :00 and :30), or
#   at batch_times of day ["9:00", "12:30"], which go first. Urgent cards, and any while nothing of yours
#   is at work, ring at once anyway. Experimental.
# quiet_alerts: with decision cards on, a session agentlens runs calls you only when something waits on you, and only
#   once you haven't written to another for a few minutes; one that's just done gets a mark. z puts a session or
#   a goal in front, and the rest wait until you're done with it. An urgent card rings at once anyway. It goes
#   before batch_minutes and batch_times. Experimental.
# providers: whose sessions show: claude (Claude Code), codex, or both. agentlens only reads Codex's, through
#   Codex's own app-server; one that isn't listed is never looked for. Experimental. This PC's alone: it isn't
#   in an export. codex_path: the codex to run, if it isn't on your PATH or the desktop app's.
#   program_paths: the same for any other provider, by its name.
# drive: whose sessions agentlens runs besides Claude Code's, so you can type into them, answer them, start them
#   with n and continue them here: [codex], with Codex among `providers`. Experimental. This PC's alone: it isn't in
#   an export. The ones it runs are kept in other-panes.json beside this file, not in driven_sessions.
# default_modes: what a new session of one of those may do without asking you, by the program: codex: codex-read-only,
#   codex-ask, codex-reviewed, codex-plan, or codex-own, as your Codex is set up, which it is unless you pick another.
#   default_mode is Claude Code's. This PC's alone, as drive is.
# machines: your other machines, whose sessions show on this wall too. Each has a name, how ssh reaches
#   it (user@host, or a Host from your ssh config), and optionally the command that runs agentlens's
#   link there, if `agentlens link` isn't on its PATH:
#     - name: mursu
#       ssh: me@mursu.example.com
#       command: cd ~/src/agentlens && uv run agentlens link
#   ssh has to sign in without asking (a key), and agentlens has to be installed there. While agentlens
#   runs there, you can type into the sessions it runs and start new ones there from its space;
#   otherwise they can only be read.
"""

# How far back History goes, as the settings screen offers it: days, and what that is.
HISTORY_WINDOWS = {1: "Past day", 7: "Past week", 30: "Past month", 90: "Past 3 months", 0: "Everything"}
# How long a session stays in History once Claude Code has deleted it, counted from when it was last active.
HISTORY_KEEP = {30: "30 days, as long as Claude Code keeps it", 90: "3 months", 365: "A year", 0: "Always"}

# Theme variables by default, so the colours follow the theme until you pick your own.
DEFAULT_COLORS = {
    "selected": "$foreground",
    "question": "$warning",
    "waiting": "$warning",
    "background": "$accent",
    "working": "$success",
    "failed": "$error",
    "other": "$panel-lighten-2",
    "coordinator": "$primary",
    "you": "$warning",
    "claude": "$primary",
    "tool": "$foreground-darken-2",
    "error": "$error",
    "notice": "$accent",
    "card": "$panel",
}

# What each colour is for, as the colours list (Change a colour… in the settings) shows them,
# in the groups it shows them in.
COLOR_GROUPS = {
    "Pane borders": {
        "selected": "The session you're on",
        "question": "A question or a plan for you",
        "waiting": "Waiting on you",
        "working": "Working",
        "background": "Waiting on its own agents",
        "failed": "Failed",
        "other": "Idle, paused or ended",
        "coordinator": "The coordinator: a goal's lead, and the goal's name on its sessions",
    },
    "The conversation": {
        "you": "Your messages",
        "claude": "Claude's replies",
        "tool": "Tool calls",
        "notice": "Notices, and autopilot's level",
        "error": "Errors",
        "card": "Behind your messages",
    },
}
COLOR_ABOUT = {name: about for group in COLOR_GROUPS.values() for name, about in group.items()}


@dataclass(frozen=True)
class Look:
    """Deep colours on near-black, which come as a theme and as a colour preset of the same name.
    A pane's state shows in how strong its colour is: brightest when it needs you, then working,
    then in the background, and dim when idle. Failures and errors take a contrasting colour."""

    name: str
    about: str
    colors: dict[str, str]
    background: str  # the theme's: behind everything
    surface: str  # behind dialogs and lists
    panel: str  # bars and cards

    @property
    def label(self) -> str:
        return f"{self.name}: {self.about}"


# Each one's borders reach 3:1 against both its own background and textual-dark's, and its text 4.5:1.
LOOKS = {
    "violet": Look("Violet", "violet in strengths", {
        "selected": "#F3EEFF", "question": "#F07BE0", "waiting": "#F07BE0", "background": "#7B5CE0",
        "working": "#A98BFF", "failed": "#FF6B81", "other": "#4A3D68", "coordinator": "#6FC3FF", "you": "#F07BE0", "claude": "#C4AEFF",
        "tool": "#9C91B8", "error": "#FF6B81", "notice": "#D9A8FF", "card": "#261C3A",
    }, background="#0E0B15", surface="#161122", panel="#2A2040"),
    "oxblood": Look("Oxblood", "dark reds", {
        "selected": "#FFE6E6", "question": "#FF6B7F", "waiting": "#FF6B7F", "background": "#B03A4C",
        "working": "#D24A45", "failed": "#FFB347", "other": "#55303A", "coordinator": "#D79BE8", "you": "#FF8A80", "claude": "#EE8A92",
        "tool": "#B09597", "error": "#FFB347", "notice": "#F4A9B5", "card": "#2E1419",
    }, background="#120A0C", surface="#1B0F12", panel="#33171D"),
    "plum-night": Look("Plum night", "plum, purple and navy", {
        "selected": "#F1F1F1", "question": "#EE86B8", "waiting": "#EE86B8", "background": "#7290D6",
        "working": "#AF81E4", "failed": "#FF8A80", "other": "#45344F", "coordinator": "#7FD6C2", "you": "#EE86B8", "claude": "#C3A2EE",
        "tool": "#AAAAAA", "error": "#FF8A80", "notice": "#8FAAE6", "card": "#2C1A30",
    }, background="#0F0F0F", surface="#171419", panel="#2B1D33"),
    "ember": Look("Ember", "copper and wine", {
        "selected": "#FFEDE2", "question": "#FFB768", "waiting": "#FFB768", "background": "#B94E66",
        "working": "#E5814F", "failed": "#FF5F5F", "other": "#553238", "coordinator": "#8FC1D6", "you": "#FFB768", "claude": "#F0A285",
        "tool": "#ACA09A", "error": "#FF5F5F", "notice": "#D59AC6", "card": "#31191A",
    }, background="#110C0B", surface="#1A1210", panel="#351D1B"),
    "deep-sea": Look("Deep sea", "teal and navy", {
        "selected": "#E2F7FA", "question": "#6BE9F7", "waiting": "#6BE9F7", "background": "#5476D6",
        "working": "#3FA6CC", "failed": "#FF7B7B", "other": "#28404F", "coordinator": "#F2C66D", "you": "#6BE9F7", "claude": "#8DC2EA",
        "tool": "#90A6B0", "error": "#FF7B7B", "notice": "#97A8FF", "card": "#112A33",
    }, background="#0A0F12", surface="#10181C", panel="#1B2E38"),
    "aurora": Look("Aurora", "green, blue and orchid", {
        "selected": "#E9FFF6", "question": "#F5A3FF", "waiting": "#F5A3FF", "background": "#6E8DFF",
        "working": "#3BB980", "failed": "#FF6F6F", "other": "#2D3F45", "coordinator": "#F2D16B", "you": "#F5A3FF", "claude": "#67E6D3",
        "tool": "#95AAA2", "error": "#FF6F6F", "notice": "#B09AFC", "card": "#162D28",
    }, background="#0A100F", surface="#101917", panel="#1C2F2B"),
    "forest": Look("Forest", "greens and gold", {
        "selected": "#EDFDF2", "question": "#E9C75F", "waiting": "#E9C75F", "background": "#4FA5A7",
        "working": "#62C27D", "failed": "#FF6E5E", "other": "#2E3E34", "coordinator": "#C49BEA", "you": "#E9C75F", "claude": "#86D19D",
        "tool": "#97A59C", "error": "#FF6E5E", "notice": "#78ADDE", "card": "#17281D",
    }, background="#0B100C", surface="#121A14", panel="#1E3024"),
}

# The colour presets the settings screen offers: an id, what it's called, and its colours.
# Theme variables follow light and dark themes; fixed colours are picked to read on dark ones.
COLOR_PRESETS = {
    "theme": ("The theme's colours", DEFAULT_COLORS),
    **{key: (look.label, look.colors) for key, look in LOOKS.items()},
    "calm": ("Calm: only sessions that need you are coloured", {
        **DEFAULT_COLORS, "background": "$panel-lighten-2", "working": "$panel-lighten-2",
    }),
    "colorblind": ("Colour-blind safe (Okabe-Ito)", {
        **DEFAULT_COLORS, "question": "#E69F00", "waiting": "#E69F00", "background": "#009E73",
        "working": "#56B4E9", "failed": "#D55E00", "coordinator": "#F0E442", "you": "#E69F00",
        "claude": "#56B4E9", "error": "#D55E00", "notice": "#CC79A7",
    }),
    "vivid": ("Vivid, for dark themes", {
        **DEFAULT_COLORS, "selected": "#FFFFFF", "question": "#FFB000", "waiting": "#FFB000",
        "background": "#00B7FF", "working": "#00E676", "failed": "#FF5252", "coordinator": "#E040FB",
        "you": "#FFB000", "claude": "#40C4FF", "error": "#FF5252", "notice": "#E040FB",
    }),
}


def color_preset(colors: dict[str, str]) -> str | None:
    """The preset these colours are, or None for colours of your own."""
    return next((key for key, (_, preset) in COLOR_PRESETS.items() if preset == colors), None)


def with_all_colors(saved: dict[str, str]) -> dict[str, str]:
    """Saved colours with the ones they lack, like a colour added since they were saved: the preset's
    if the rest are a preset's, so it stays that preset, else the theme's."""
    missing = DEFAULT_COLORS.keys() - saved.keys()
    base = next((preset for _, preset in COLOR_PRESETS.values()
                 if missing and all(preset.get(name) == value for name, value in saved.items())), DEFAULT_COLORS)
    return {name: saved.get(name, base[name]) for name in DEFAULT_COLORS}


# The settings that go to another PC (settings_file): how agentlens looks and behaves, and your editor.
# Not this PC's spaces (its folders), its Claude Code, or its sessions. Nor whose sessions show (`providers`):
# a file from somebody else mustn't have agentlens read another program's sessions here.
PORTABLE = ("theme", "colors", "wall", "columns", "sidebar", "show_tools", "show_times", "refresh_seconds", "usage_minutes",
            "goals_not_sessions",
            "budget_dollars", "budget_since", "history_days", "history_keep_days", "default_mode", "editor", "editor_terminal", "keys",
            "findings_and_advice", "autopilot", "autopilot_learns", "coordinator", "decision_cards",
            "batch_minutes", "batch_times", "quiet_alerts", "journey")
# `notice` isn't among them either: it has your conversations read, so it's turned on where they are.


@dataclass
class Space:
    name: str
    paths: list[str] = field(default_factory=list)  # sessions working under these folders
    titles: list[str] = field(default_factory=list)  # or whose title contains one of these words
    sessions: list[str] = field(default_factory=list)  # or these session ids (picked in the app)

    def picked(self, session_id: str) -> bool:
        return any(session_id.startswith(s) for s in self.sessions if s)

    def matches(self, session_id: str, cwd: str, title: str) -> bool:
        if self.picked(session_id):
            return True
        folder = _norm(cwd)
        if any(folder == _norm(p) or folder.startswith(_norm(p) + "/") for p in self.paths if p):
            return True
        lowered = title.lower()
        return any(word.lower() in lowered for word in self.titles if word)


@dataclass
class Machine:
    """Another of your machines, whose sessions show on this wall (agentlens.remote)."""

    name: str
    ssh: str  # what ssh connects to: user@host, or a Host from your ssh config
    command: str = "agentlens link"  # what runs there: `link`, through whatever starts agentlens there


@dataclass
class Config:
    theme: str = "textual-dark"
    colors: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COLORS))
    wall: str = WALL_FULL  # how the wall lays the sessions out: one of WALLS (agentlens.wall_layout)
    columns: int | None = None  # None: chosen from the number of panes
    sidebar: bool = True
    show_tools: bool = True
    show_times: bool = True
    refresh_seconds: float = 2.0
    usage_minutes: float = 5.0  # how often the usage meter asks your Claude Code (/usage); 0 turns it off
    usage_provider: str = providers.CLAUDE  # whose plan the wall's meter shows, of those picked: see meter_provider
    budget_dollars: float = 0.0  # the month's spending limit shown in the meter; 0: none, as it is unless you set one
    budget_since: str = "2026-11-22"  # counted from this day, as the old usage model ran until before it
    # How far back History goes, in days: reading every transcript whole took long. 0: all of it.
    history_days: int = 7
    history_keep_days: int = 365  # after Claude Code deletes a session's transcript; 0: always
    last_space: str | None = None
    last_folder: str | None = None  # where the last new session was started
    default_mode: str = "default"  # permission mode for new sessions
    # The same for another program's new sessions, by its id: one of its modes (Provider.modes), else its first.
    default_modes: dict[str, str] = field(default_factory=dict)
    cli_path: str | None = None  # Claude Code to run; empty uses `claude` on PATH
    # Where files and folders open: one of editor.EDITORS (code, zed, jetbrains, nvim...), or your own
    # command with {file} and {line} in it. Empty: $VISUAL or $EDITOR, else the first one installed.
    editor: str | None = None
    editor_terminal: bool = False  # your own command runs in this terminal, like vim
    keys: dict[str, str] = field(default_factory=dict)  # the keys you changed, by keys.ACTIONS id
    findings_and_advice: bool = False  # experimental: Report, Profile, Rules and Advice
    autopilot: str = "off"  # experimental: one of autopilot.LEVELS, for sessions without their own
    autopilot_learns: bool = False  # experimental: rules from the answers you mark wrong (agentlens.learned)
    coordinator: bool = False  # experimental: G starts a goal that a lead runs across sessions
    # Experimental: tasks handed over as briefs (agentlens.handoffs). Not in PORTABLE: taking tasks from other programs
    # is for you to turn on here, not for a file from somebody else.
    handoffs: bool = False
    handoff_projects: list[str] = field(default_factory=list)  # the folders it takes tasks for; none: it takes none
    handoff_worker: str = providers.CLAUDE  # the program that does them, unless the task or its project says another
    handoff_workers: dict[str, str] = field(default_factory=dict)  # a project's folder -> the program for its tasks
    handoff_turns: int = 0  # the turns a task has without you, before it waits for you to let it go on; 0: no limit
    # Experimental: sessions of different programs talking when you ask (agentlens.exchange). Not in PORTABLE: what one
    # program's session tells another goes to that one's company, so it's for you to turn on here.
    exchanges: bool = False
    exchange_projects: list[str] = field(default_factory=list)  # the folders it's allowed in; none: nowhere
    # Experimental, with the coordinator on: the programs a goal's tasks can run in besides Claude Code. Not in PORTABLE:
    # what the lead writes for one goes to that one's company, so it's for you to turn on here.
    goal_programs: list[str] = field(default_factory=list)
    # Experimental, with the coordinator on: a goal's tasks show as lines on its lead's pane, a task's own pane only
    # while it needs you, and the goal ends with a summary card (agentlens.goal_wall).
    goals_not_sessions: bool = False
    decision_cards: bool = False  # experimental: questions to you as cards, which b lists (agentlens.decisions)
    journey: bool = False  # experimental: how each session's work changed the project, on a screen (agentlens.journey)
    # Experimental: agentlens looks for ways you could work with your agents better, about weekly, in what you typed to
    # them, and suggests adaptations (agentlens.noticing). It has your claude and codex read it, on your plans.
    notice: bool = False
    # Experimental, with decision cards on: alerts batched every so many minutes on the clock, or at times of day
    # ("9:00"), which go first. 0 and none: at once (agentlens.batching).
    batch_minutes: int = 0
    batch_times: list[str] = field(default_factory=list)
    # Experimental, with decision cards on: called only when something waits on you, once you pause
    # (agentlens.batching).
    quiet_alerts: bool = False
    spaces: list[Space] = field(default_factory=list)
    # Sessions agentlens runs, restored (paused) on the next launch until you end or detach them.
    driven_sessions: list[dict] = field(default_factory=list)
    hidden_sessions: list[str] = field(default_factory=list)  # closed here, but still open or saved elsewhere
    machines: list[Machine] = field(default_factory=list)  # your other machines, whose sessions show here too
    # Experimental: whose sessions show (providers.PROVIDERS), read only for any but Claude Code unless `drive` has it.
    providers: list[str] = field(default_factory=lambda: [providers.CLAUDE])
    codex_path: str | None = None  # the codex to run; empty finds it (adapters.codex.find_codex)
    # The program to run for any other provider, by its id. Claude Code's and Codex's have settings of their own.
    program_paths: dict[str, str] = field(default_factory=dict)
    # Experimental: whose sessions agentlens runs besides Claude Code's (providers.drivable()), of those that show.
    drive: list[str] = field(default_factory=list)
    path: Path | None = None

    def shows(self, provider: str) -> bool:
        return provider in self.providers

    def others(self) -> list[str]:
        """The providers whose sessions show besides Claude Code."""
        return [p for p in self.providers if p != providers.CLAUDE]

    def program(self, provider: str) -> str | None:
        """The program to run for a provider, if you've set one; else it's found."""
        setting = providers.get(provider).setting
        return getattr(self, setting) if setting else self.program_paths.get(provider)

    def with_program(self, provider: str, path: str | None) -> tuple[str, Any]:
        """The setting that has it run this one, and what that setting is then."""
        if setting := providers.get(provider).setting:
            return setting, path
        others = {p: at for p, at in self.program_paths.items() if p != provider}
        return "program_paths", {**others, **({provider: path} if path else {})}

    def meter_provider(self) -> str:
        """Whose plan the wall's usage meter shows: your pick while its sessions show, else Claude Code's while
        they do, else that of the first that does."""
        wanted = (self.usage_provider, providers.CLAUDE, *self.providers)
        return next((p for p in wanted if p in self.providers), providers.CLAUDE)

    def drives(self, provider: str) -> bool:
        """Whether agentlens runs the provider's sessions: Claude Code's, while they show, and the others you've had
        it run, while they show."""
        return self.shows(provider) and (provider == providers.CLAUDE or provider in self.drive)

    def mode_for(self, provider: str) -> str:
        """The mode a new session of the provider's starts in, unless you pick another for it."""
        if provider == providers.CLAUDE:
            return self.default_mode
        modes, picked = providers.get(provider).modes, self.default_modes.get(provider, "")
        return picked if picked in modes else next(iter(modes), "")

    def space_for(self, session_id: str, cwd: str, title: str, repo: str = "") -> str:
        """`repo`: the space's name where its folder doesn't give one here: the repository's name another machine
        found (its folders aren't here), or the one Codex's chats share."""
        # A session you moved stays where you put it, whatever another space's folders or words say.
        picked = next((space.name for space in self.spaces if space.picked(session_id)), None)
        if picked:
            return picked
        for space in self.spaces:
            if space.matches(session_id, cwd, title):
                return space.name
        return repo or repo_name(cwd)

    def remember_driven(self, session_id: str, cwd: str, title: str, mode: str, own_autopilot: str = "",
                        model: str = "") -> None:
        """`own_autopilot`: its own level, set with p; empty, it follows your setting. `model`: the one you
        started it on; empty, Claude Code's default. Claude Code's alone: other programs' are kept apart
        (agentlens.other_panes)."""
        entry = {"session_id": session_id, "cwd": cwd, "title": title, "mode": mode, "own_autopilot": own_autopilot,
                 "model": model}
        for i, saved in enumerate(self.driven_sessions):
            if saved.get("session_id") == session_id:
                self.driven_sessions[i] = entry  # in place: panes come back in this order
                return
        self.driven_sessions.append(entry)

    def retitle_driven(self, session_id: str, title: str) -> bool:
        """Give a saved session its new title. False if it isn't saved, or already has that title."""
        saved = next((d for d in self.driven_sessions if d.get("session_id") == session_id), None)
        if saved is None or saved.get("title") == title:
            return False
        saved["title"] = title
        return True

    def forget_driven(self, session_id: str | None) -> None:
        self.driven_sessions = [d for d in self.driven_sessions if d.get("session_id") != session_id]

    def assign(self, session_id: str, space_name: str) -> None:
        """Put one session in a space by hand, taking it out of any other space's picks."""
        self.unassign(session_id)
        target = next((s for s in self.spaces if s.name == space_name), None)
        if target is None:
            target = Space(space_name)
            self.spaces.append(target)
        target.sessions.append(session_id)

    def keep(self, space_name: str) -> bool:
        """Keep a space in the list once its sessions are closed: a repository's, which otherwise
        shows only while one of its sessions is open. False if it's kept already."""
        if not space_name or any(s.name == space_name for s in self.spaces):
            return False
        self.spaces.append(Space(space_name))
        return True

    def unassign(self, session_id: str) -> str | None:
        """Take a session out of the space it was put in by hand. The space it was in, if any."""
        picked = next((s.name for s in self.spaces if session_id in s.sessions), None)
        for space in self.spaces:
            space.sessions = [s for s in space.sessions if s != session_id]
        return picked


def config_path() -> Path:
    return home() / "config.yaml"


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config(path=path)
    return parse(_from_yaml(path.read_text(encoding="utf-8")) or {}, path)


def parse(data: dict, path: Path | None = None) -> Config:
    """Settings as the settings file has them, checked. What's left out, or isn't an option, is the default."""
    defaults = Config()
    spaces = [
        Space(
            name=str(s.get("name", "space")),
            paths=[str(p) for p in s.get("paths") or []],
            titles=[str(t) for t in s.get("titles") or []],
            # Moving a session run here once saved its pane's key, new every launch, not its id.
            sessions=[str(i) for i in s.get("sessions") or [] if not PANE_KEY.fullmatch(str(i))],
        )
        for s in data.get("spaces") or []
        if isinstance(s, dict)
    ]
    columns = data.get("columns")
    colors = data.get("colors") if isinstance(data.get("colors"), dict) else {}
    keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
    return Config(
        theme=str(data.get("theme", defaults.theme)),
        colors=with_all_colors({k: str(v) for k, v in colors.items() if k in DEFAULT_COLORS and v}),
        wall=data["wall"] if data.get("wall") in WALLS else defaults.wall,
        columns=int(columns) if isinstance(columns, int) and columns > 0 else None,
        sidebar=bool(data.get("sidebar", defaults.sidebar)),
        show_tools=bool(data.get("show_tools", defaults.show_tools)),
        show_times=bool(data.get("show_times", defaults.show_times)),
        refresh_seconds=float(data.get("refresh_seconds", defaults.refresh_seconds)),
        usage_minutes=_minutes(data.get("usage_minutes"), defaults.usage_minutes),
        usage_provider=_program(data.get("usage_provider")) or defaults.usage_provider,
        budget_dollars=_dollars(data.get("budget_dollars"), defaults.budget_dollars),
        budget_since=str(data["budget_since"]) if "budget_since" in data else defaults.budget_since,
        history_days=_days(data.get("history_days"), defaults.history_days),
        history_keep_days=_days(data.get("history_keep_days"), defaults.history_keep_days),
        last_space=data.get("last_space"),
        last_folder=data.get("last_folder"),
        default_mode=str(data.get("default_mode", defaults.default_mode)),
        default_modes={str(p): str(mode) for p, mode in data["default_modes"].items() if mode}
        if isinstance(data.get("default_modes"), dict) else {},
        cli_path=data.get("cli_path") or None,
        editor=str(data["editor"]) if data.get("editor") else None,
        editor_terminal=bool(data.get("editor_terminal", defaults.editor_terminal)),
        keys=keys_mod.changed({}, {str(k): keys_mod.normalize(str(v)) for k, v in keys.items() if v}),
        findings_and_advice=bool(data.get("findings_and_advice", defaults.findings_and_advice)),
        autopilot=data["autopilot"] if data.get("autopilot") in AUTOPILOT_LEVELS else defaults.autopilot,
        autopilot_learns=bool(data.get("autopilot_learns", defaults.autopilot_learns)),
        coordinator=bool(data.get("coordinator", defaults.coordinator)),
        handoffs=bool(data.get("handoffs", defaults.handoffs)),
        handoff_projects=folders(data.get("handoff_projects")),
        # As written, though agentlens may not know it: a task says so then, rather than going to another program.
        handoff_worker=_program(data.get("handoff_worker")) or defaults.handoff_worker,
        handoff_workers=_programs(data.get("handoff_workers")),
        handoff_turns=_days(data.get("handoff_turns"), defaults.handoff_turns),
        exchanges=bool(data.get("exchanges", defaults.exchanges)),
        exchange_projects=folders(data.get("exchange_projects")),
        goal_programs=providers.listed(data.get("goal_programs")),
        goals_not_sessions=bool(data.get("goals_not_sessions", defaults.goals_not_sessions)),
        decision_cards=bool(data.get("decision_cards", defaults.decision_cards)),
        journey=bool(data.get("journey", defaults.journey)),
        notice=bool(data.get("notice", defaults.notice)),
        batch_minutes=_days(data.get("batch_minutes"), defaults.batch_minutes),
        batch_times=[t for v in (data.get("batch_times") or []) if (t := batching.from_yaml(v)) is not None]
        if isinstance(data.get("batch_times"), list) else [],
        quiet_alerts=bool(data.get("quiet_alerts", defaults.quiet_alerts)),
        spaces=spaces,
        driven_sessions=[
            # Not "autopilot": saved before the setting was for every session, that was the setting's.
            {k: str(d.get(k) or "") for k in ("session_id", "cwd", "title", "mode", "own_autopilot", "model")}
            for d in data.get("driven_sessions") or []
            if isinstance(d, dict) and d.get("session_id") and d.get("cwd")
        ],
        hidden_sessions=[str(s) for s in data.get("hidden_sessions") or []],
        machines=_machines(data.get("machines")),
        providers=providers.picked(data.get("providers")),
        codex_path=str(data["codex_path"]) if data.get("codex_path") else None,
        program_paths={str(p): str(at) for p, at in data["program_paths"].items() if at}
        if isinstance(data.get("program_paths"), dict) else {},
        drive=providers.drives(data.get("drive")),
        path=path,
    )


def of_providers() -> set[str]:
    """The settings that say whose sessions show besides Claude Code's, and how they're reached."""
    return {"providers", "drive", "program_paths",
            *(p.setting for name, p in providers.PROVIDERS.items() if name != providers.CLAUDE and p.setting)}


def whole(path: str) -> Path | None:
    """Where a path leads, through any link or .. in it. None if it isn't a whole one, which would depend on where
    agentlens was started."""
    try:
        folder = Path(path).expanduser()
        return folder.resolve() if folder.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        return None


def folders(value) -> list[str]:
    """The folders a setting lists, each once: one by itself, or separated by semicolons, is a list too."""
    listed = value.split(";") if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(text for v in listed if isinstance(v, str) and (text := v.strip().strip('"').strip())))


def _program(value) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _programs(value) -> dict[str, str]:
    """The program for each project's tasks, by its folder, as the settings file has them: leaves out what isn't one."""
    listed = value.items() if isinstance(value, dict) else ()
    return {str(folder): program for folder, name in listed if folder and (program := _program(name))}


def _machines(value) -> list[Machine]:
    """The machines the settings file lists: each with a name and how ssh reaches it, the names their own."""
    found: list[Machine] = []
    for m in value or [] if isinstance(value, list) else []:
        if not isinstance(m, dict) or not str(m.get("ssh") or "").strip():
            continue
        ssh = str(m["ssh"]).strip()
        name = str(m.get("name") or "").strip() or ssh.split("@")[-1].split(".")[0]
        if any(other.name == name for other in found):
            continue
        command = str(m.get("command") or "").strip() or Machine.command
        found.append(Machine(name, ssh, command))
    return found


def _minutes(value, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return 0.0 if value <= 0 else max(1.0, float(value))  # at most once a minute


def _dollars(value, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(0.0, float(value))


def _days(value, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(0, int(value))


# PyYAML's C loader and dumper, several times as quick as its Python ones, where it was built with them.
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
_ESCAPED = re.compile(r"\\U[0-9A-F]{8}")  # how the C dumper writes an emoji, which the Python one writes as it is


def _from_yaml(text: str) -> Any:
    try:
        return yaml.load(text, Loader=_LOADER)
    except yaml.YAMLError:
        return yaml.safe_load(text)  # which words what's wrong with it, for you to read, as it always has


def _to_yaml(data: dict) -> str:
    text = yaml.dump(data, Dumper=_DUMPER, sort_keys=False, allow_unicode=True)
    if _ESCAPED.search(text):  # you read this file too
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return text


@dataclass(frozen=True)
class Saved:
    """The settings file as just written, without reading it again."""
    path: Path
    stamp: str  # as stamp() gives for it
    config: Config  # as reread() gives for it


def write(config: Config) -> Saved:
    path = config.path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(config)
    data.pop("path")
    text = HEADER + _to_yaml(data)
    write_whole(path, text)
    written = text.replace("\n", os.linesep).encode("utf-8")  # as a text file is written here
    return Saved(path, hashlib.sha256(written).hexdigest(), parse(data, path))


def save(config: Config) -> Path:
    return write(config).path


class Unreadable(Exception):
    """The settings file isn't settings as it is now, as with a mistake in it: what's wrong, in a line."""


def reread(path: Path) -> Config:
    """The settings file as it is now, changed while agentlens ran; Unreadable if it can't be read as settings."""
    try:
        data = _from_yaml(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise Unreadable("it isn't a list of settings")
        return parse(data, path)
    except yaml.MarkedYAMLError as e:
        mark = e.problem_mark
        raise Unreadable(f"{e.problem or e}" + (f" on line {mark.line + 1}" if mark else "")) from e
    except (OSError, UnicodeError, yaml.YAMLError, ValueError, TypeError, AttributeError) as e:
        raise Unreadable(str(e) or type(e).__name__) from e


def stamp(path: Path) -> str | None:
    """What the settings file holds, in short, to tell another writer's change from agentlens's own: None while
    there's no file. Its contents, not its time, which can stay the same for two saves close together."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def edits(before: Config, after: Config) -> dict[str, Any]:
    """The settings two readings of the file differ in, as the later one has them: what you changed in it by
    hand, or `agentlens import` did, while agentlens ran."""
    old, new = asdict(before), asdict(after)
    return {f.name: getattr(after, f.name) for f in fields(Config) if f.name != "path" and new[f.name] != old[f.name]}


@lru_cache(maxsize=512)
def repo_root(cwd: str) -> str:
    """The repository a folder belongs to. Claude Code worktrees live under
    <repo>/.claude/worktrees/<name>, so they map back to <repo>."""
    path = Path(cwd.replace("\\", "/"))
    parts = path.parts
    for i in range(len(parts) - 1):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            return str(Path(*parts[:i]))
    for candidate in (path, *path.parents):
        try:
            if (candidate / ".git").exists():
                return str(candidate)
        except OSError:
            break
    return str(path)


def repo_name(cwd: str) -> str:
    if not cwd:
        return "other"
    return Path(repo_root(cwd)).name or cwd


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").lower()
