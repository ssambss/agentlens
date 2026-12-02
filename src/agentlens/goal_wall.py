"""Experimental: goals, not sessions, for the coordinator's goals.

With it on (the goals_not_sessions setting, while the coordinator is), you follow a goal rather than its sessions:

- On the wall, a goal is its lead's pane, with a line for each of its tasks under the conversation (task_line). A
  task's own pane shows only while it needs you: it waits on you (a question, a plan, a permission prompt, or a turn
  that came to you), you've written to it, or it's yours (you stopped it, or its lead was closed). The goal's entry
  under Coordinators in the spaces list still shows all of them.
- The lead handles the details itself, as assume and flag has it do (coordinator.LEAD_ASSUMES), and asks you only
  for real decisions, each as a decision card (coordinator.CARD_INSTRUCTIONS), whatever those two settings say.
- goal_done takes an end-of-goal summary in parts (FIELDS): what was done, what was delivered where, the
  assumptions made across its tasks, and what's left for you to check. It's kept whole in goals.json, and the
  decisions screen (b) shows it as a card (summary_card) until you mark it reviewed.

Off, all of this is as without it. Only the sessions agentlens runs are a goal's; nothing more leaves your machine.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from agentlens import decisions

if TYPE_CHECKING:
    from agentlens.assumptions import Assumption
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
    "assumptions": {"type": "array", "items": {"type": "string"},
                    "description": "Every assumption made across the goal's tasks, yours and those its sessions "
                                   "listed, one each, starting with its task (\"Task 2: ...\") if it was one's"},
    "to_check": {"type": "array", "items": {"type": "string"},
                 "description": "What's left for the user to check or decide, one each"},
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
    return {"done": _text(summary), "delivered": delivered, "assumptions": _items(parts.get("assumptions")),
            "to_check": _items(parts.get("to_check")), "at": at.isoformat()}


def delivered_line(item: dict) -> str:
    what, where = str(item.get("what") or ""), str(item.get("where") or "")
    return f"{what} → {where}" if what and where else what or where


def summary_card(goal: Goal, *, key: str, title: str, book: list[Assumption]) -> decisions.Card:
    """A goal's end-of-goal summary as the decisions screen lists it, all of it. Its assumptions are the lead's
    list; with none there, the ones agentlens kept for the goal (`book`), each by its task."""
    s = goal.summary
    assumed = list(s.get("assumptions") or []) or [f"Task {a.task}: {a.text}" if a.task else a.text for a in book]
    sections = [(label, items) for label, items in (
        ("Delivered", [delivered_line(d) for d in s.get("delivered") or [] if isinstance(d, dict)]),
        ("Assumed", assumed), ("For you to check", list(s.get("to_check") or []))) if items]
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


def task_line(goal: Goal, task: Task, view: TaskView | None) -> tuple[str, str, str]:
    """A task's line under its lead's conversation: its glyph, what it's doing, and how that shows ("you" while it
    needs you, else its status). `view`: its session, if it's open. One that waits on you says so and why; one whose
    pane is on the wall otherwise (you've written to it) says it's yours."""
    from agentlens import coordinator

    if task.status == coordinator.DONE:
        return DONE, f"done: {task.report}" if task.report else "done", "done"
    if task.status == coordinator.PLANNED:
        waiting = [str(a) for a in task.after if (goal.task(a) or task).status != coordinator.DONE]
        return PLANNED, f"planned, after {coordinator._listed(waiting)}" if waiting else "planned", "planned"
    if view is None:
        return RUNNING, "closed", "planned"
    if view.waiting:
        return RUNNING, f"waits on you: {view.detail or view.state}", "you"
    words = f"{view.state}: {view.detail}" if view.detail else view.state
    return RUNNING, f"{words} · yours" if view.needs_you else words, "you" if view.needs_you else "running"
