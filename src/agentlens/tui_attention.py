"""The measures screen (M): how much the sessions agentlens runs call on you, today and this week
next to last week, from the attention log (agentlens.attention). Below the measures, the approvals
of this week and last: x marks the one you're on reverted, or takes that back. Opening the screen
looks for reverts of their commits in their repos, in a thread, and shows what it finds.
"""

from __future__ import annotations

from datetime import datetime, timezone

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widgets import Header, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import attention, keys as keys_mod
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind

LABEL = 26  # the width of the measures' names
COLUMN = 12  # and of each period's column
HOW = {attention.PLAN: "plan approved", attention.DECISION: "decision picked",
       attention.DELIVER: "go-ahead to deliver"}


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


def table(events: list[dict], now: datetime) -> Text:
    """The measures, a column for each period."""
    columns = [(name, attention.measure(events, start, end, now)) for name, start, end in attention.periods(now)]
    text = Text()
    text.append(" " * LABEL + "".join(name.ljust(COLUMN) for name, _ in columns) + "\n", style="bold")

    def row(label: str, value, style: str = "") -> None:
        text.append(label.ljust(LABEL), style=style or "bold")
        text.append("".join(str(value(m)).ljust(COLUMN) for _, m in columns) + "\n")

    row("Open", lambda m: hours(m.open_seconds))
    row("Interruptions", lambda m: m.rings)
    row("  an hour", lambda m: "-" if m.per_hour is None else f"{m.per_hour:.1f}", "dim")
    row("Response time, median", lambda m: duration(m.median_wait))
    row("  slowest", lambda m: duration(m.slowest_wait), "dim")
    row("  answered", lambda m: f"{len(m.waits)} of {m.asked}", "dim")
    row("Autopilot answered", lambda m: m.piloted)
    row("  you stopped its turn", lambda m: m.stopped, "dim")
    row("  you wrote while it ran", lambda m: m.wrote, "dim")
    row("  you marked it wrong", lambda m: m.wrong, "dim")
    row("Approvals", lambda m: m.approvals)
    row("  reverted", lambda m: m.reverted, "dim")
    if any(m.assumed or m.assumptions_changed for _, m in columns):
        row("Assumptions made", lambda m: m.assumed)
        row("  you changed", lambda m: m.assumptions_changed, "dim")
    return text


class AttentionScreen(PacedScreen):
    """The measures, and the approvals you can mark reverted."""

    TITLE = "Measures"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), bind("mark", "mark", "Mark reverted")]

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

    def paint(self) -> None:
        now = datetime.now(timezone.utc)
        head = Text()
        head.append("How much your sessions call on you\n", style="bold")
        head.append("The sessions agentlens runs, goals' too; not those in a terminal or an editor.\n\n",
                    style="dim")
        head.append_text(table(self.events, now))
        head.append("\nKept on this PC only, in ~/.agentlens/attention.jsonl. ", style="dim")
        head.append("Looking for reverts in your repos…" if self.checking else "", style="italic dim")
        last_week = attention.periods(now)[2][1]
        self.shown = list(reversed(attention.approvals(self.events, last_week)))
        mark = keys_mod.name("mark")
        head.append(f"\n\nApprovals this week and last, newest first. {mark} marks the one you're on reverted, "
                    "or not." if self.shown else
                    "\n\nNo approvals this week or last. They're the plans you approve, the decisions you pick and "
                    "the go-aheads to deliver, in the sessions agentlens runs.", style="dim")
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
        if self.shown:
            listing.highlighted = min(was or 0, len(self.shown) - 1)

    def _approval(self, a: attention.Approval, by_hand: dict[str, bool], found: dict[str, str],
                  now: datetime) -> Text:
        e = a.event
        local, today = e["at"].astimezone(), now.astimezone().date()
        reverted = by_hand.get(a.id, a.id in found)
        text = Text()
        text.append("✗ " if reverted else "  ", style=self.app.palette.error)  # type: ignore[attr-defined]
        text.append(f"{local:%H:%M}" if local.date() == today else f"{local:%a %H:%M}", style="dim")
        by = str(e.get("by") or "you")
        text.append(f"  {HOW.get(str(e.get('how')), str(e.get('how')))}" + (f" ({by})" if by != "you" else ""))
        text.append(f"  {e.get('title') or '(untitled)'}", style="bold")
        if e.get("where"):
            text.append(f"  {e['where']}", style="dim")
        commits = len(a.commits)
        after = [f"{commits} commit{'s' if commits != 1 else ''}"] if commits else []
        after += ["delivered"] if a.ranges else []
        if a.id in by_hand:
            after.append("you marked it reverted" if by_hand[a.id] else "you marked it not reverted")
        elif a.id in found:
            after.append(f"reverted by {found[a.id][:7]}")
        if e.get("what"):
            text.append(f"\n    {e['what']}", style="dim")
        if after:
            text.append(f"\n    {' · '.join(after)}", style="dim")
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
