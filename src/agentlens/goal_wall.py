"""Experimental: goals, not sessions, for the coordinator's goals.

With it on (the goals_not_sessions setting, while the coordinator is), you follow a goal rather than its sessions:

- On the wall, a goal is its lead's pane, with a line for each of its tasks under the conversation (task_line). A
  task's own pane shows only while it needs you: it waits on you (a question, a plan, a permission prompt, or a turn
  that came to you), you've written to it, or it's yours (you stopped it, or its lead was closed). The goal's entry
  under Coordinators in the spaces list still shows all of them.
- The lines fit the pane, however wide (TaskLines): the lead keeps task titles and reports to a few words
  (coordinator.SHORT_TITLE and SHORT_REPORT), and where a line still doesn't fit, what it says beside the title gives
  way in steps that each read whole, never cut mid-word. One that waits on you says so under its title instead.
- The lead handles the details itself: on balanced and autonomous it answers its sessions' questions that can easily
  be undone, as autopilot would (coordinator.LEAD_DECIDES), and asks you only for real decisions, each as a decision
  card (coordinator.CARD_INSTRUCTIONS), whatever the decision cards setting says.
- goal_done takes an end-of-goal summary in parts (FIELDS): what was done, what was delivered where, and what's left
  for you to check, which has any answer or choice of the lead's that really matters to you. It's kept whole in
  goals.json, and the decisions screen (b) shows it as a card (summary_card) until you mark it reviewed.

Off, all of this is as without it. Only the sessions agentlens runs are a goal's; nothing more leaves your machine.

A goal another machine's coordinator leads shows on this wall as one of this machine's does, its lead's pane with its
task lines and its sessions' panes only while they need you, when that machine is one of your machines this wall shows
(agentlens.link sends each session's part in its goal; agentlens.remote reads it). Its lead's decision cards and its
summary card stay on that machine's decisions screen; here you answer its lead in its pane.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from rich.console import Console, ConsoleOptions, RenderResult
from rich.style import Style
from rich.text import Text

from agentlens import decisions

if TYPE_CHECKING:
    from agentlens.coordinator import Goal, Task

# Its cards on the decisions screen: the kind, and the two options. Typed there, an answer is your message to the lead.
KIND = "goal-done"
decisions.KINDS[KIND] = "Goal done"
REVIEWED_LABEL, CLOSE_LABEL = "Reviewed", "Close its lead"

# What goal_done takes besides its summary while the setting is on: the summary's other parts.
FIELDS = {
    "delivered": {"type": "array", "description": "Each thing delivered and where: a branch merged, a change sent "
                  "for review, a file written. None if nothing was", "items": {
                      "type": "object", "required": ["what", "where"],
                      "properties": {"what": {"type": "string", "description": "What was delivered"},
                                     "where": {"type": "string", "description": "Where it is now"}}}},
    "to_check": {"type": "array", "items": {"type": "string"},
                 "description": "What's left for the user to check or decide, one each: an answer or a choice you "
                                "made yourself goes here only if it really matters to them"},
}
SUMMARY_ABOUT = "What was done, for a user who hasn't followed the sessions: a few lines"

# The task lines' glyphs, as the subagent map has them: under way, finished, not started.
RUNNING, DONE, PLANNED = "●", "✓", "○"


def _text(value: object) -> str:
    """A part of the summary as the lead wrote it, whole: its own line breaks, without the spaces around them."""
    return "\n".join(line.strip() for line in str(value or "").strip().splitlines() if line.strip())


def _items(value: object) -> list[str]:
    """A list of the summary's: one item each, whole. A string the lead gave instead is one item a line."""
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        return []
    found = []
    for item in value:
        text = _text(item if isinstance(item, str) else "")
        text = text.lstrip("-*• ").strip() if text else ""
        if text:
            found.append(text)
    return found


def summary_from(summary: object, parts: dict, at: datetime) -> dict:
    """goal_done's summary and its parts, as goals.json keeps them: whole, empty ones left out."""
    delivered = []
    raw = parts.get("delivered")
    for item in (raw.splitlines() if isinstance(raw, str) else raw if isinstance(raw, list) else []):
        what, where = ((_text(item.get("what")), _text(item.get("where"))) if isinstance(item, dict) else
                       (_text(item).lstrip("-*• ").strip(), "") if isinstance(item, str) else ("", ""))
        if what or where:
            delivered.append({"what": what, "where": where})
    return {"done": _text(summary), "delivered": delivered, "to_check": _items(parts.get("to_check")),
            "at": at.isoformat()}


def delivered_line(item: dict) -> str:
    what, where = str(item.get("what") or ""), str(item.get("where") or "")
    return f"{what} → {where}" if what and where else what or where


def summary_card(goal: Goal, *, key: str, title: str) -> decisions.Card:
    """A goal's end-of-goal summary as the decisions screen lists it, all of it. A summary kept before it lost its
    assumptions part shows without them, as the rest does."""
    s = goal.summary
    sections = [(label, items) for label, items in (
        ("Delivered", [delivered_line(d) for d in s.get("delivered") or [] if isinstance(d, dict)]),
        ("For you to check", list(s.get("to_check") or []))) if items]
    try:
        at = datetime.fromisoformat(str(s.get("at") or "")) if s.get("at") else None
    except ValueError:
        at = None
    options = [decisions.Option(REVIEWED_LABEL, "it leaves the list; the lead's pane stays until you close it"),
               decisions.Option(CLOSE_LABEL, "it leaves the list, and the lead's pane closes as w closes one; "
                                             "History keeps its conversation")]
    return decisions.Card(str(s.get("done") or "") or "Every task is done.", sections=sections, options=options,
                          kind=KIND, key=key, title=title, at=at)


@dataclass
class TaskView:
    """What the wall knows of a task's open session."""

    state: str
    detail: str = ""
    needs_you: bool = False  # its pane is on the wall: it waits on you, you've written to it, or it's yours
    waiting: bool = False  # it waits on you now: a question, a plan, a permission prompt, or a turn that came to you


def short_report(report: str) -> str:
    """A done task's report as its line says it: its first clause, without what's in brackets or which commit. A lead
    asked for a few words gives about that; a longer one, as leads wrote before, loses its paths, hashes and clean-up."""
    text = re.sub(r"\s+\([^()]*\)", "", " ".join(str(report or "").split()))
    text = re.sub(r"\s+(?:at|in|as)\s+(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b", "", text)
    return re.split(r";\s|(?<=[.!?])\s", text, maxsplit=1)[0].strip().rstrip(".;,: ")


def task_line(goal: Goal, task: Task, view: TaskView | None) -> tuple[str, tuple[str, ...], str]:
    """A task's line under its lead's conversation: its glyph, what it says beside its title, and how that shows ("you"
    while it needs you, else its status). `view`: its session, if it's open. One that waits on you says so and why;
    one whose pane is on the wall otherwise (you've written to it) says it's yours.

    What it says comes in steps, the most first, and the line takes the first that fits whole beside the title
    (TaskLines): the details go first (`running Bash: make docs`, then `running Bash`), then the words, as the glyph
    says how the task stands. One that needs you never goes quiet: it says so under its title instead."""
    from agentlens import coordinator
    from agentlens.driver import BACKGROUND, STARTING, WORKING

    if task.status == coordinator.DONE:
        return DONE, _steps(short_report(task.report), ""), "done"
    if task.status == coordinator.PLANNED:
        waiting = [str(a) for a in task.after if (goal.task(a) or task).status != coordinator.DONE]
        return PLANNED, _steps(f"planned, after {coordinator._listed(waiting)}" if waiting else "planned", ""), "planned"
    if view is None:
        return RUNNING, _steps("closed", ""), "planned"
    if view.waiting:
        return RUNNING, _steps(f"waits on you: {view.detail or view.state}", "waits on you"), "you"
    at_work = view.state in (WORKING, BACKGROUND, STARTING)  # its glyph says it's under way: the words say at what
    doing = (view.detail or view.state) if at_work else f"{view.state}: {view.detail}" if view.detail else view.state
    if view.needs_you:
        return RUNNING, _steps(f"{doing} · yours", "yours"), "you"
    return RUNNING, _steps(doing, doing.split(": ", 1)[0], ""), "running"


def _steps(*said: str) -> tuple[str, ...]:
    """What a line can say, the most first, each once: an empty one, last, says nothing."""
    found: list[str] = []
    for text in said:
        if text not in found:
            found.append(text)
    return tuple(found)


def _cut(text: str, room: int) -> str:
    """`text` in `room` characters: whole if it fits, else cut at a word, with an ellipsis."""
    if len(text) <= room:
        return text
    if room <= 1:
        return "…"[:max(room, 0)]
    head = text[:room - 1]
    if text[room - 1] != " " and " " in head.strip():
        head = head[:head.rstrip().rfind(" ")]
    return head.rstrip(" ,.;:·-") + "…"


@dataclass
class Row:
    """A task's line, before it's laid out for a pane's width."""

    glyph: str
    number: int
    title: str
    says: tuple[str, ...]  # task_line's steps, the most first
    how: str  # task_line's: "you", "running", "done" or "planned"
    opens: Style = field(default_factory=Style)  # its title and words, clicked: its session, while it's open


GAP = 2  # between a title and what its line says


@dataclass
class TaskLines:
    """A Rich renderable: a goal's task lines, laid out for the width they're shown at.

    Beside its title, a line says the first of its steps that fits there whole. What they say lines up in a column
    after the longest title, unless that would leave one of them saying less than two spaces after its own title
    would. One that needs you and doesn't fit beside its title says so on a line of its own under it. In a pane too
    narrow for a title, the title is cut at a word."""

    rows: list[Row]
    styles: dict[str, Style]  # the glyph's for each `how`, and the words' of one that needs you

    def lines(self, width: int) -> list[list[tuple[str, str, Row]]]:
        """Each line as its parts: (text, what it is: "glyph", "title", "gap", "says" or "", its row)."""
        width = max(1, width)
        digits = max((len(str(r.number)) for r in self.rows), default=1)
        indent = len("● ") + digits + 1
        titles = [_cut(r.title, width - indent) for r in self.rows]

        def place(row: Row, col: int) -> tuple[int, str, bool]:
            """How far down its steps it goes with what it says at `col`, what that is, and whether it's under."""
            for step, said in enumerate(row.says):
                if not said or len(said) <= width - col:
                    return step, said, False
            under = next((s for s in row.says if len(s) <= width - indent), _cut(row.says[-1], width - indent))
            return len(row.says), under, True

        apart = [indent + len(t) + GAP for t in titles]
        column = indent + max((len(t) for t in titles), default=0) + GAP
        lined_up = [place(r, column) for r in self.rows]
        aligned = [p[0] for p in lined_up] == [place(r, col)[0] for r, col in zip(self.rows, apart)]
        lines = []
        for row, title, col in zip(self.rows, titles, apart):
            _, said, under = place(row, column if aligned else col)
            line = [(f"{row.glyph} {row.number:>{digits}} ", "glyph", row), (title, "title", row)]
            if said and not under:
                line += [(" " * ((column if aligned else col) - indent - len(title)), "gap", row), (said, "says", row)]
            lines.append(line)
            if said and under:
                lines.append([(" " * indent, "", row), (said, "says", row)])
        return lines

    def plain(self, width: int) -> list[str]:
        """The lines as they read at `width`."""
        return ["".join(text for text, _, _ in line) for line in self.lines(width)]

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        for line in self.lines(options.max_width):
            text = Text(no_wrap=True, overflow="ellipsis")
            for part, kind, row in line:
                how = self.styles.get(row.how, Style())
                text.append(part, style={
                    "glyph": how, "title": Style(bold=row.how != "done") + row.opens, "gap": row.opens,
                    "says": (how if row.how == "you" else Style(dim=True)) + row.opens}.get(kind, Style()))
            yield text
