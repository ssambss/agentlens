"""The measures screen (M): how much the sessions agentlens runs call on you, today and this week
next to last week, from the attention log (agentlens.attention), each measure with what it counts beside
it. Below the measures, the approvals of this week and last, each saying who gave it, in which session,
and what it let through: x marks the one you're on reverted, or takes that back. Opening the screen looks
for reverts of their commits in their repos, in a thread, and shows what it finds.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widgets import Header, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import attention, keys as keys_mod
from agentlens.coordinator import BOARD, COORDINATOR, DEBATE, HANDOVER
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.model import AUTOPILOT

LABEL = 26  # the width of the measures' names
COLUMN = 12  # and of each period's column
# Who gave an approval: you, or the sender of the message that started the turn that delivered.
WHO = {"you": "You", AUTOPILOT: "Autopilot", COORDINATOR: "The coordinator",
       BOARD: "A session's report to its goal's lead", HANDOVER: "A goal's handover", DEBATE: "A debate"}
# What they did, after who: "You approved a plan".
DID = {attention.PLAN: "approved a plan", attention.DECISION: "picked an option on a decision card",
       attention.DELIVER: "gave the go-ahead to deliver"}
# What the line under an approval shows, by what was approved: the option picked, the command that delivered.
WHAT = {attention.DECISION: "picked", attention.DELIVER: "ran"}
PARTS = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")  # a shell command's steps
REDIRECT = re.compile(r"\s+\d?>&?\d*(?:\s*\S+)?$")  # "2>&1", "> out.txt" at a step's end


def duration(seconds: float | None) -> str:
    """45s, 3m 20s, 1h 05m; "-" for none."""
    if seconds is None:
        return "-"
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def hours(seconds: float) -> str:
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def table(events: list[dict], now: datetime) -> Table:
    """The measures, a column for each period, and what each counts beside it, wrapping under itself."""
    columns = [(name, attention.measure(events, start, end, now)) for name, start, end in attention.periods(now)]
    grid = Table.grid()
    grid.add_column(width=LABEL, no_wrap=True)
    for _ in columns:
        grid.add_column(width=COLUMN, no_wrap=True)
    grid.add_column(ratio=1)
    grid.add_row("", *(Text(name, style="bold") for name, _ in columns), Text("What it counts", style="bold"))
    autopilot_list, mark = keys_mod.name("autopilot-log"), keys_mod.name("mark")

    def row(label: str, value, what: str, style: str = "") -> None:
        grid.add_row(Text(label, style=style or "bold"), *(str(value(m)) for _, m in columns), Text(what, style="dim"))

    row("Open", lambda m: hours(m.open_seconds), "time agentlens was open; not while your PC slept")
    row("Interruptions", lambda m: m.rings, "times agentlens called you (bell, toast); a batch is one")
    row("  an hour", lambda m: "-" if m.per_hour is None else f"{m.per_hour:.1f}", "those calls per hour open", "dim")
    row("Response time, median", lambda m: duration(m.median_wait), "from a session needing you to your first answer")
    row("  slowest", lambda m: duration(m.slowest_wait), "the longest of those waits", "dim")
    row("  answered", lambda m: f"{len(m.waits)} of {m.asked}",
        "you answered; the rest still wait or went on without you", "dim")
    row("Autopilot answered", lambda m: m.piloted, f"turns it answered for you (see {autopilot_list}); corrections below")
    row("  you stopped its turn", lambda m: m.stopped, "you stopped the turn its answer started", "dim")
    row("  you wrote while it ran", lambda m: m.wrote, "you wrote to the session while that turn ran", "dim")
    row("  you marked it wrong", lambda m: m.wrong, f"you marked its answer wrong in {autopilot_list}, with {mark}",
        "dim")
    row("Approvals", lambda m: m.approvals, "plans approved, options picked, go-aheads: listed below")
    row("  reverted", lambda m: m.reverted, "of those, ones a later commit reverted, or you marked", "dim")
    return grid


def delivering(command: str) -> str:
    """The steps of a command that delivered (its pushes and merges), without the rest around them: what a
    go-ahead let through. The whole command where none is found (cut short when recorded)."""
    steps = [REDIRECT.sub("", step).strip() for step in PARTS.split(command)]
    found = [step for step in steps if attention.DELIVERS.search(step)]
    return "; ".join(found) or command


class AttentionScreen(PacedScreen):
    """The measures, and the approvals you can mark reverted."""

    TITLE = "Measures"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), bind("mark", "mark", "Mark reverted")]
    DEFAULT_CSS = """
    #attention-head { padding: 0 1; }
    /* An approval is a line or two each, cut at the edge rather than wrapped; where you are is a tint, so ✗ shows. */
    #attention-approvals { height: 1fr; min-height: 8; text-wrap: nowrap; text-overflow: ellipsis; }
    #attention-approvals > .option-list--option-highlighted,
    #attention-approvals:focus > .option-list--option-highlighted {
        color: $foreground; background: $primary 20%; text-style: none; }
    """

    def compose(self) -> ComposeResult:
        from agentlens.tui import KeyFooter  # the app's own footer: tui imports this module

        yield Header(show_clock=True)
        yield Static(id="attention-head")
        yield OptionList(id="attention-approvals")
        yield KeyFooter()

    def on_mount(self) -> None:
        self.events = attention.load()
        self.shown: list[attention.Approval] = []
        self.checking = True
        self.paint()
        self.query_one("#attention-approvals", OptionList).focus()
        self._look_for_reverts()

    @work(thread=True, exclusive=True, group="reverts")
    def _look_for_reverts(self) -> None:
        app = self.app
        try:
            attention.find_reverts(attention.load(), datetime.now(timezone.utc))
        finally:
            app.call_from_thread(self._looked)

    def _looked(self) -> None:
        if not self.is_attached:
            return  # you went back meanwhile: what it found is in the log for next time
        self.checking = False
        self.events = attention.load()
        self.paint()

    def reverted(self) -> tuple[dict[str, bool], dict[str, str]]:
        """Your marks, by approval; and the reverts found, by approval: the commit that reverted it."""
        found = {str(e.get("ref")): str(e.get("by") or "") for e in self.events if e["kind"] == attention.REVERTED}
        return attention.marks(self.events, attention.REVERTED), found

    def _about_approvals(self) -> Text:
        """What the list below is, whose approvals they are, and what you can do there."""
        mark, autopilot_list = keys_mod.name("mark"), keys_mod.name("autopilot-log")
        text = Text()
        text.append("Approvals", style="bold")
        text.append(" this week and last: the times a session went on with a yes from you, autopilot or the "
                    "coordinator, each saying whose.", style="dim")
        text.append("\nA yes is a plan approved, an option picked on a decision card, or a go-ahead after which Claude "
                    f"pushed or merged. Autopilot's other answers are in {autopilot_list}.", style="dim")
        if not self.shown:
            text.append("\nNone this week or last.", style="dim")
            return text
        text.append(f"\n✗: a later commit reverted what it let in. {mark} marks the one you're on reverted, or not, "
                    "for one undone some other way.", style="dim")
        return text

    def paint(self) -> None:
        now = datetime.now(timezone.utc)
        last_week = attention.periods(now)[2][1]
        self.shown = list(reversed(attention.approvals(self.events, last_week)))
        intro = Text()
        intro.append("How much your sessions call on you\n", style="bold")
        intro.append("The sessions agentlens runs, goals' too; not those in a terminal or an editor. "
                     "Kept on this PC only, in ~/.agentlens/attention.jsonl.\n", style="dim")
        head = Group(intro, table(self.events, now), Text(), self._about_approvals())
        try:
            self.query_one("#attention-head", Static).update(head)
            listing = self.query_one("#attention-approvals", OptionList)
        except NoMatches:
            return
        by_hand, found = self.reverted()
        was = listing.highlighted
        listing.clear_options()
        listing.add_options([Option(self._approval(a, by_hand, found, now), id=str(i))
                             for i, a in enumerate(self.shown)])
        listing.display = bool(self.shown)
        listing.border_title = "Approvals, newest first"
        listing.border_subtitle = "Looking for reverts in your repos…" if self.checking else ""
        if self.shown:
            listing.highlighted = min(was or 0, len(self.shown) - 1)

    def _approval(self, a: attention.Approval, by_hand: dict[str, bool], found: dict[str, str],
                  now: datetime) -> Text:
        """An approval: when, who gave it and what to, in which session; what was picked or run; what followed."""
        e = a.event
        local, today = e["at"].astimezone(), now.astimezone().date()
        reverted = by_hand.get(a.id, a.id in found)
        how, by = str(e.get("how")), str(e.get("by") or "you")
        text = Text()
        text.append("✗ " if reverted else "  ", style=self.app.palette.error)  # type: ignore[attr-defined]
        when = f"{local:%H:%M}" if local.date() == today else f"{local:%a %H:%M}"
        under = "\n" + " " * (len(when) + 4)  # the lines under it start where who gave it does
        text.append(when, style="dim")
        text.append(f"  {WHO.get(by, by)} {DID.get(how, how)}")
        text.append("  in ", style="dim")
        text.append(str(e.get("title") or "(untitled session)"), style="bold")
        if e.get("where"):
            text.append(f"  {e['where']}", style="dim")
        what = str(e.get("what") or "")
        if what:
            text.append(f"{under}{WHAT.get(how, 'said')}: ", style="dim")
            text.append(delivering(what) if how == attention.DELIVER else what)
        commits = len(a.commits)
        after = [f"{commits} commit{'s' if commits != 1 else ''} followed"] if commits else []
        after += ["delivered"] if a.ranges else []
        if a.id in by_hand:
            after.append("you marked it reverted" if by_hand[a.id] else "you marked it not reverted")
        elif a.id in found:
            after.append(f"reverted by {found[a.id][:7]}")
        if after:
            text.append(under + " · ".join(after), style="dim")
        return text

    def action_mark(self) -> None:
        listing = self.query_one("#attention-approvals", OptionList)
        option = listing.highlighted_option
        if option is None or not self.shown:
            return
        a = self.shown[int(option.id or 0)]
        by_hand, found = self.reverted()
        attention.mark(a.id, attention.REVERTED, not by_hand.get(a.id, a.id in found))
        self.events = attention.load()
        self.paint()
