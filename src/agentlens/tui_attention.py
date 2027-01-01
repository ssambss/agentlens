"""The measures screen (M): whether agentlens is taking work off you. It leads with a line a measure, the last 7
days next to the 7 before, from the attention log (agentlens.attention): how often it called you, how fast you
answered, how many of autopilot's answers you corrected, how many approvals were reverted since. A line with too
little to go on says so rather than show a number. The approvals reverted are listed under them.

T shows every measure instead, with what each counts beside it, and every approval of the two weeks, each saying
who gave it, in which session and what it let through. In either list, Enter opens the approval's session and x
marks it reverted, or takes that back. Opening the screen looks for reverts of the approvals' commits in their
repos, in a thread, and shows what it finds.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from agentlens import attention, keys as keys_mod
from agentlens.header import Header
from agentlens.attention import Measures
from agentlens.coordinator import BOARD, COORDINATOR, DEBATE, HANDOFF, HANDOVER, YOUR_ANSWER
from agentlens.exchange import TAG as EXCHANGE
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.model import AUTOPILOT
from agentlens.peers import TAG as PEER

TOPIC = 14  # the width of the summary's topics
LABEL = 26  # the width of the measures' names, in the table
COLUMN = 15  # and of each period's column
ENOUGH_OPEN = 3600.0  # seconds agentlens was open in a week before it says how often it called you
ENOUGH_ANSWERS = 3  # your answers in a week before it says how fast you answer
SAME = 0.2  # within a fifth of the week before reads as about the same
BEFORE = "the 7 days before"
# Who gave an approval: you, or the sender of the message that started the turn that delivered.
WHO = {"you": "You", AUTOPILOT: "Autopilot", COORDINATOR: "The coordinator",
       BOARD: "A session's report to its goal's lead", HANDOVER: "A goal's handover", DEBATE: "A debate",
       HANDOFF: "Whoever handed the task over", YOUR_ANSWER: "You",
       EXCHANGE: "Another program's session", PEER: "Another of your sessions"}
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


def weeks(events: list[dict], now: datetime) -> tuple[Measures, Measures]:
    """The last 7 days' measures, and the 7 before's."""
    (_, s0, e0), (_, s1, e1) = attention.periods(now)
    return attention.measure(events, s0, e0, now), attention.measure(events, s1, e1, now)


def _than(now: float, before: float, same: str, more: str, less: str) -> str:
    """How a week's figure reads next to the week before's."""
    if abs(now - before) <= SAME * max(now, before):
        return same
    return more if now > before else less


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _calls(m: Measures, b: Measures | None) -> str:
    if m.open_seconds < ENOUGH_OPEN:
        return (f"agentlens was open {hours(m.open_seconds)} in the last 7 days: too little to say how often it "
                "calls you")
    rate = lambda x: x.rings * 3600 / x.open_seconds  # noqa: E731
    said = f"agentlens called you {rate(m):.1f} times an hour it was open ({m.rings} in {hours(m.open_seconds)})"
    if b is None:
        return said
    verdict = _than(rate(m), rate(b), "about as often as", "more often than", "less often than")
    return f"{said}, {verdict} {BEFORE} ({rate(b):.1f})"


def _answers(m: Measures, b: Measures | None) -> str:
    if not m.asked and not m.waits:
        return "no session needed you in the last 7 days"
    if len(m.waits) < ENOUGH_ANSWERS:
        return (f"a session needed you {_plural(m.asked, 'time')} and you answered {len(m.waits)}: too few to say how "
                "fast you answer")
    said = f"you answered sessions that needed you in {duration(m.median_wait)}, the median of {len(m.waits)}"
    if b is None:
        return said
    if len(b.waits) < ENOUGH_ANSWERS:
        return f"{said}; too few {BEFORE} to compare"
    verdict = _than(m.median_wait or 0.0, b.median_wait or 0.0, "about as fast as", "slower than", "faster than")
    return f"{said}, {verdict} {BEFORE} ({duration(b.median_wait)})"


def _autopilot(m: Measures, b: Measures | None) -> str:
    before = b.piloted if b else 0
    if not m.piloted:
        return "it didn't answer for you in the last 7 days" + (f"; it answered {before} {BEFORE}" if before else "")
    said = f"it answered {_plural(m.piloted, 'turn')} for you, and you corrected {m.corrected or 'none'}"
    return said + (f"; {BEFORE}, {b.corrected} of {before}" if b and before else "")


def _approvals(m: Measures, b: Measures | None) -> str:
    before = b.approvals if b else 0
    if not m.approvals:
        return "none in the last 7 days" + (f"; {before} {BEFORE}" if before else "")
    said = (f"{m.approvals} {'plan, option or push' if m.approvals == 1 else 'plans, options or pushes'} approved, "
            f"{m.reverted or 'none'} reverted since")
    return said + (f"; {BEFORE}, {b.reverted} of {before}" if b and before else "")


def summary(events: list[dict], now: datetime, checking: bool = False) -> Group:
    """A line a measure, each the last 7 days next to the 7 before, or saying there's too little to go on.
    With agentlens open too little in the 7 days before, it says so once, and the lines don't compare."""
    m, before = weeks(events, now)
    b = before if before.open_seconds >= ENOUGH_OPEN else None
    grid = Table.grid(padding=(0, 0, 1, 0))  # a blank line under each
    grid.add_column(width=TOPIC, no_wrap=True)
    grid.add_column(ratio=1)

    def line(topic: str, said: str, *after: tuple[str, str]) -> None:
        grid.add_row(Text(topic, style="bold"), Text.assemble(said, *after))

    line("Calls", _calls(m, b))
    line("Your answers", _answers(m, b))
    autopilot_list = keys_mod.name("autopilot-log")
    line("Autopilot", _autopilot(m, b), *([(f"   {autopilot_list} lists its answers", "dim")] if m.piloted else []))
    line("Approvals", _approvals(m, b), *([("   looking for reverts in your repos…", "dim")] if checking else []))
    if b is not None:
        return Group(grid)
    note = Text(f"agentlens was open {hours(before.open_seconds)} {BEFORE}: too little to compare with yet.\n",
                style="dim")
    return Group(note, grid)


def table(events: list[dict], now: datetime) -> Table:
    """Every measure, a column for each week, and what each counts beside it, wrapping under itself."""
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
    """Whether agentlens is taking work off you, and the approvals reverted; T, every measure and approval."""

    TITLE = "Measures"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), bind("measures-table", "table", "Details"),
                bind("mark", "mark", "Mark reverted")]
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
        self.details = False  # every measure and approval (T), not the summary
        self.paint()
        self.query_one("#attention-approvals", OptionList).focus()
        self._look_for_reverts()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action == "mark":
            return bool(getattr(self, "shown", None))  # an approval to mark
        return True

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

    def _intro(self) -> Text:
        table_key = keys_mod.name("measures-table")
        text = Text()
        if self.details:
            text.append("Every measure\n", style="bold")
            text.append("The sessions agentlens runs, goals' too; not those in a terminal or an editor. Kept on this "
                        f"PC only, in ~/.agentlens/attention.jsonl. {table_key} goes back to the summary.\n",
                        style="dim")
            return text
        text.append("Is agentlens taking work off you?\n", style="bold")
        text.append("The last 7 days of the sessions agentlens runs, next to the 7 before. "
                    f"{table_key} shows every measure and every approval.\n", style="dim")
        return text

    def _about_approvals(self) -> Text:
        """What the list below is, whose approvals they are, and what you can do there."""
        mark, autopilot_list = keys_mod.name("mark"), keys_mod.name("autopilot-log")
        text = Text()
        if not self.details:
            if self.shown:
                text.append(f"Below, the approvals reverted since. Enter opens one's session; {mark} marks it not "
                            "reverted, if it wasn't.", style="dim")
            return text
        text.append("Approvals", style="bold")
        text.append(" of the last 14 days: the times a session went on with a yes from you, autopilot or the "
                    "coordinator, each saying whose.", style="dim")
        text.append("\nA yes is a plan approved, an option picked on a decision card, or a go-ahead after which Claude "
                    f"pushed or merged. Autopilot's other answers are in {autopilot_list}.", style="dim")
        if not self.shown:
            text.append("\nNone in the last 14 days.", style="dim")
            return text
        text.append(f"\n✗: a later commit reverted what it let in. Enter opens its session; {mark} marks the one "
                    "you're on reverted, or not, for one undone some other way.", style="dim")
        return text

    def paint(self) -> None:
        now = datetime.now(timezone.utc)
        by_hand, found = self.reverted()
        every = list(reversed(attention.approvals(self.events, now - attention.WEEK * 2)))
        self.shown = every if self.details else [a for a in every if by_hand.get(a.id, a.id in found)]
        if self.details:
            head = Group(self._intro(), table(self.events, now), Text(), self._about_approvals())
        else:
            head = Group(self._intro(), summary(self.events, now, self.checking), self._about_approvals())
        try:
            self.query_one("#attention-head", Static).update(head)
            listing = self.query_one("#attention-approvals", OptionList)
        except NoMatches:
            return
        was = listing.highlighted
        listing.clear_options()
        listing.add_options([Option(self._approval(a, by_hand, found, now), id=str(i))
                             for i, a in enumerate(self.shown)])
        listing.display = bool(self.shown)
        listing.border_title = "Approvals, newest first" if self.details else "Reverted approvals, newest first"
        listing.border_subtitle = "Looking for reverts in your repos…" if self.checking and self.details else ""
        if self.shown:
            listing.highlighted = min(was or 0, len(self.shown) - 1)
        self.refresh_bindings()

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

    def action_table(self) -> None:
        """Every measure and approval, or back to the summary."""
        self.details = not self.details
        listing = self.query_one("#attention-approvals", OptionList)
        listing.highlighted = None
        self.paint()
        listing.focus()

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

    @on(OptionList.OptionSelected, "#attention-approvals")
    def _open(self, event: OptionList.OptionSelected) -> None:
        e = self.shown[int(event.option.id or 0)].event
        key = str(e.get("session") or "") or None  # its pane's key
        self.app.open_listed(key, str(e.get("title") or ""))  # type: ignore[attr-defined]
