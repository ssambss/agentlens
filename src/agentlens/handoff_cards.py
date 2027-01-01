"""Experimental: tasks handed over (agentlens.handoffs), as the cards of them the decisions screen lists (b).

A card for each task that waits on you: one that can't start or hasn't, with who would do it and who else could; a
question of its session's; its result, to accept or send back; one that stopped, to carry on; one that has had its turns
without you, to let go on, which with its result's says what it used, as its program reported it. One at work, over,
or waiting for room has none. This is where you pick, accept and answer, and whoever handed the task over can't do
that for you. A permission it waits on is its pane's, and a card of its own with decision cards on.

Each option comes with what it does (`Pick`), which the app runs (tui.AgentlensApp._task_answered).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from agentlens import decisions, providers, workers
from agentlens.config import repo_name
from agentlens.decisions import Card, Option
from agentlens.handoffs import BLOCKED, FAILED, QUEUED, REVIEW, USER, Handoff, Handoffs, Result
from agentlens.report import counted

KIND = "handoff"
decisions.KINDS[KIND] = "Task handed over"
FILES = 20  # changed files a result's card names, before it counts the rest


@dataclass
class Pick:
    """An option of a task's card, and what picking it does."""

    label: str
    leads_to: str
    does: Callable[[Handoffs], object]


@dataclass
class TaskCard:
    card: Card
    picks: list[Pick]
    typed: Callable[[Handoffs, str], object] | None = None  # what an answer you type does; None: it takes none


@dataclass
class _Made:
    """A card as it's put together."""

    question: str
    happened: str = ""
    picks: list[Pick] = field(default_factory=list)
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    typed: Callable[[Handoffs, str], object] | None = None
    recommended: int = 0


def name(program: str) -> str:
    return providers.get(program).name


def chosen(choice: workers.Choice) -> str:
    """'Claude Code, your default'."""
    why = workers.YOURS.get(choice.by)
    return name(choice.runtime) + (f", {why}" if why else "")


def task_card(handoff: Handoff, record: Handoffs, *, key: str = "", paused: bool = False,
              programs: Iterable[str] = ()) -> TaskCard | None:
    """The card of a task that waits on you, or None. `key`: its session's pane, if it's open here. `paused`: that
    isn't running. `programs`: the ones agentlens could have do it."""
    task_id = handoff.brief.task_id
    question = handoff.open_question
    if handoff.state == REVIEW and handoff.result is not None:
        made = _result(handoff.result, task_id)
        made.sections.append(_used(handoff, record))
    elif handoff.state == BLOCKED and question is not None:
        whom = "" if question.for_user else (
            f"It asked {handoff.caller or 'whoever handed the task over'}, who hears of it only once asked how the task "
            "is going. You can answer it here too.")
        if record.paused(handoff):
            spent = counted(handoff.turns - handoff.go_ahead, "turn")
            whom += f" It has had {spent} without you, so their answer is kept until you let it go on. Yours lets it."
        picks = [Pick(option, "", _replies(task_id, question.number, option)) for option in question.options]
        made = _Made(question.text, whom, picks,
                     typed=lambda r, text: _reply(r, task_id, question.number, text))
    elif handoff.state in (BLOCKED, QUEUED, FAILED):
        made = _not_started(handoff, record, list(programs))
        if made is None:
            return None
    elif record.not_open(handoff) or paused and record.on_you(handoff):
        there = (f"Its session is paused: agentlens was closed, or {name(handoff.runtime)} stopped, while it was at it." if paused
                 else "Its session isn't open here. If it's open in another agentlens or a terminal, it goes on there.")
        made = _Made(f"Have {task_id} carry on?", there, [
            Pick("Carry on", "its session goes on from where it was", lambda r: r.retry(task_id)), _cancel(task_id)])
    elif record.paused(handoff):
        made = _limit(handoff, record)
    else:
        return None
    brief = handoff.brief
    by = f"handed over by {handoff.caller}" if handoff.caller else ""
    goal = " · ".join(filter(None, [brief.objective.splitlines()[0], brief.linear, repo_name(brief.repository), by]))
    at = handoff.changed or handoff.submitted
    return TaskCard(Card(made.question, goal=goal, happened=made.happened, kind=KIND, by=decisions.REQUEST, key=key,
                         options=[Option(p.label, p.leads_to) for p in made.picks], recommended=made.recommended,
                         sections=made.sections, title=task_id, at=datetime.fromisoformat(at) if at else None),
                    made.picks, made.typed)


def _cancel(task_id: str) -> Pick:
    return Pick("Cancel the task", "it's not wanted any more; a session it has stays open, yours",
                lambda r: r.cancel(task_id, "The user cancelled it in agentlens"))


def _reply(record: Handoffs, task_id: str, number: int, text: str) -> None:
    record.reply(task_id, number, text, by=USER)
    record.hear(task_id)


def _replies(task_id: str, number: int, text: str) -> Callable[[Handoffs], object]:
    return lambda r: _reply(r, task_id, number, text)


def _starts_with(task_id: str, program: str) -> Callable[[Handoffs], object]:
    def does(record: Handoffs) -> None:
        record.pick(task_id, program)
        record.retry(task_id)
    return does


def _not_started(handoff: Handoff, record: Handoffs, programs: list[str]) -> _Made | None:
    """One with no session at it: blocked, failed, or handed over before agentlens was last closed. The program it'd
    have is there before it starts, with the others that could do it."""
    task_id = handoff.brief.task_id
    if handoff.state == QUEUED and not record.waiting_on(handoff):
        return None  # it starts by itself once there's room
    choice = record.choice(handoff.brief, handoff)
    if handoff.state == FAILED:
        question, happened = f"Try {task_id} again?", f"Its session couldn't do it: {handoff.why}"
        again = Pick("Try again", f"a new session starts on it in {chosen(choice)}", lambda r: r.retry(task_id))
    elif handoff.state == BLOCKED:
        question, happened = f"{task_id} can't start. What should it do?", handoff.why
        again = Pick("Try again", f"it starts in {chosen(choice)}, if what's in the way is gone",
                     lambda r: r.retry(task_id))
    else:
        question, happened = f"Start {task_id}?", handoff.why or "It was handed over, and nothing has started on it."
        again = Pick("Start it", f"a session starts on it in {chosen(choice)}", lambda r: r.retry(task_id))
    others = [Pick(f"Have {name(p)} do it", "your pick for this task only; a session starts on it there",
                   _starts_with(task_id, p)) for p in programs if p != choice.runtime and not record.cannot(p)]
    if handoff.picked:
        others.append(Pick("Take back your pick", "it starts in the program its brief asks for, or your settings say",
                           _starts_with(task_id, "")))
    return _Made(question, happened, [again, *others, _cancel(task_id)], [("Done by", [chosen(choice)])])


def _limit(handoff: Handoff, record: Handoffs) -> _Made:
    """One that has had its turns without you: nothing more starts for it by itself until you say."""
    task_id, limit = handoff.brief.task_id, record.limit()
    whom = handoff.caller or "whoever handed it over"
    kept = any(q.replied and not q.delivered for q in handoff.questions)
    happened = (f"It has had {counted(handoff.turns - handoff.go_ahead, 'turn')} since you last had it go on, the most "
                "your settings give a task (Without you, under Other programs). Nothing more starts for it by itself: "
                f"{f'an answer from {whom} is kept for it' if kept else f'an answer from {whom} would be kept'}.")
    goes = f"what {whom} answered reaches it now" if kept else f"what {whom} answers next reaches it as before"
    return _Made(f"Let {task_id} go on?", happened, [
        Pick("Let it go on", f"it has {counted(limit, 'more turn')} without you; {goes}", lambda r: r.go_on(task_id)),
        _cancel(task_id)], [_used(handoff, record)])


def _used(handoff: Handoff, record: Handoffs) -> tuple[str, list[str]]:
    """What it used, as its program reported it: its turns, and its replies by model. Not a share of your plan."""
    turns = f"{counted(handoff.turns, 'turn')}, as agentlens counted them"
    used = record.usage(handoff)
    if used is None:
        return "Used, as reported", [turns, "what its replies used isn't known: agentlens can't read that here"]
    return "Used, as reported", [turns, *(u.in_words() for u in used)]


def _result(result: Result, task_id: str) -> _Made:
    """What its session reports, all of it: agentlens checks none of it, and the card says so."""
    files = result.changed_files[:FILES]
    if len(result.changed_files) > FILES:
        files.append(f"and {len(result.changed_files) - FILES} more")
    sections = [(label, items) for label, items in (
        ("Pull request", [result.pull_request] if result.pull_request else []),
        ("The change", [line for line in result.diff.splitlines() if line.strip()]),
        ("Files changed", files),
        ("Checks, as it reports them", [f"{c.name}: {c.outcome}" for c in result.checks] or ["none"]),
        ("Left open", result.open_questions)) if items]
    return _Made(f"Accept what came of {task_id}? Or type what's still to do.", result.summary, [
        Pick("Accept", "it's done, and its session closes, unless you've written in it; nothing is merged, and the "
                       "Linear issue stays as it is",
             lambda r: r.accept(task_id)),
        _cancel(task_id)], sections, typed=lambda r, text: r.send_back(task_id, text))

