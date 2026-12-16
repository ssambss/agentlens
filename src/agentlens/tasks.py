"""Experimental: how another program on this computer hands agentlens a task, and asks after it.

Five things can be asked: submit a brief, a task's status, its result, a reply to a question it's blocked on, and
cancel. `agentlens task` asks them from a terminal or a script, and agentlens.tasks_mcp gives them to a program as
tools. Both ask the agentlens that's open here, through the connection it has for links (agentlens.link, on
127.0.0.1 with its token), so nothing more listens. Their role there is tasks only: they're never sent the wall.

`answer` is the app's end. It's the app's own settings that say whether it takes tasks, and for which folders: not
the program that asks, nor anything in a project. `ask` is the other end: a connection for each question, closed
with its answer, so nothing waits or looks again in between, and no session starts to watch a task.

Who asks (`caller`) says only who. What they are to the task is their brief's `role`, and who does it is settled by
agentlens from the brief's `runtime`: none of the three is read from another.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from agentlens import config as config_mod, link
from agentlens.handoffs import (BLOCKED, CANCELLED, QUEUED, REVIEW, Brief, BriefError, Handoff, HandoffError, Handoffs,
                                UnknownTask)

OPS = ("submit", "status", "result", "reply", "cancel")
ANSWER_SECONDS = 15.0  # longer than agentlens waits for its turn with the file (handoffs.LOCK_SECONDS)
CALLER = "command-line"  # what `agentlens task` calls itself, unless told otherwise
NAMED = 10  # tasks an unknown one's error names

# Why it couldn't be done, for a program to tell apart. The message says what to do about it.
OFF = "off"
UNAVAILABLE = "unavailable"
BAD_BRIEF = "bad_brief"
NOT_A_PROJECT = "not_a_project"
UNKNOWN = "unknown_task"
UNSUPPORTED = "unsupported"
NO_RESULT = "no_result"
REFUSED = "refused"

TURN_ON = ("agentlens doesn't take tasks from other programs: that's off. It's the user's to turn on, in agentlens's "
           "settings (,), under Experimental, with the projects it's for.")
NOT_OPEN = ("agentlens isn't open on this computer, or isn't answering. It has to be open for this: once the user has "
            "started it, try again. Asking the same again is safe.")
OLDER = ("The agentlens that's open is an older version, which takes no tasks. Once the user has quit it and started "
         "it again, try again.")
WAITS = "Nothing has started on it: agentlens keeps the task, and doesn't start a session for one by itself yet."


class TaskError(Exception):
    """It couldn't be done: which kind of why (`code`), and what to do about it, in a sentence or two."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# The app's end ------------------------------------------------------------------------------------


def answer(message: dict, handoffs: Handoffs | None, projects: list[str]) -> dict:
    """What to say to a program's request. `handoffs`: None with the setting off. `projects`: the folders it's for."""
    try:
        return {"type": "task", "ok": True, **_done(message, handoffs, projects)}
    except TaskError as e:
        code, why = e.code, str(e)
    except UnknownTask as e:
        code, why = UNKNOWN, str(e)
    except BriefError as e:
        code, why = BAD_BRIEF, str(e)
    except HandoffError as e:
        code, why = REFUSED, str(e)
    except Exception as e:  # noqa: BLE001 - kept in the crash log: one request mustn't end agentlens, or go unanswered
        from agentlens import crash

        crash.write(e, "couldn't answer a program that hands tasks over")
        code, why = REFUSED, f"agentlens hit an error ({type(e).__name__}): its crash log has it. Try again."
    return {"type": "task", "ok": False, "error": {"code": code, "message": why}}


def _done(message: dict, handoffs: Handoffs | None, projects: list[str]) -> dict:
    if handoffs is None:
        raise TaskError(OFF, TURN_ON)
    op = message.get("op")
    if op == "submit":
        return _submit(message, handoffs, projects)
    if op not in OPS:
        raise TaskError(UNSUPPORTED, f"This agentlens can't do {op!r} with a task, only {', '.join(OPS)}.")
    task_id = message.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise TaskError(REFUSED, "Say which task: the task_id its brief has.")
    handoff = _of(handoffs, task_id.strip(), projects)
    task_id = handoff.brief.task_id
    if op == "reply":
        number = message.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            raise TaskError(REFUSED, "Say which question the reply answers, by its number: the task's status has it.")
        return {"task": view(handoffs.reply(task_id, number, message.get("text")))}
    if op == "cancel":
        return {"task": view(handoffs.cancel(task_id, str(message.get("why") or ""))), "was": handoff.state}
    if op == "result":
        return _result(handoff)
    return {"task": view(handoff)}


def _submit(message: dict, handoffs: Handoffs, projects: list[str]) -> dict:
    brief = Brief.parse(message.get("brief"))
    folder = whole(brief.repository)
    if folder is None:
        raise TaskError(BAD_BRIEF, f"repository is the whole path of a folder on this computer, and {brief.repository} "
                                   "isn't one.")
    _in_projects(brief, projects)
    if all(h.brief.task_id != brief.task_id for h in handoffs.all()):  # one that's there is as it is
        if not folder.is_dir():
            raise TaskError(BAD_BRIEF, f"There's no folder {brief.repository} on this computer.")
        if why := handoffs.cannot(brief.runtime or handoffs.default()):
            others = brief.runtime and not handoffs.cannot(handoffs.default())
            raise TaskError(UNSUPPORTED, why + (" Leave runtime out to have agentlens pick." if others else ""))
    handoff, new = handoffs.submit(message["brief"], caller=_caller(message))
    return {"task": view(handoff), "new": new}


def _caller(message: dict) -> str:
    """Who asks, by its own account: it's shown and kept, and nothing is decided by it."""
    return " ".join(str(message.get("caller") or "").split())[:64]


def _of(handoffs: Handoffs, task_id: str, projects: list[str]) -> Handoff:
    try:
        handoff = handoffs.get(task_id)
    except UnknownTask as e:
        here = [h.brief.task_id for h in handoffs.all() if _listed(h.brief, projects)][-NAMED:]
        raise TaskError(UNKNOWN, f"{e} " + (f"Those that have: {', '.join(reversed(here))}." if here else
                                            "Submit its brief first.")) from e
    _in_projects(handoff.brief, projects)
    return handoff


def whole(path: str) -> Path | None:
    """Where a path leads, through any link or .. in it. None if it isn't a whole one, which would depend on where
    agentlens was started."""
    try:
        folder = Path(path).expanduser()
        return folder.resolve() if folder.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _listed(brief: Brief, projects: list[str]) -> bool:
    """Whether its folder is one you've listed, or in one."""
    folder = whole(brief.repository)
    return folder is not None and any(folder.is_relative_to(p) for p in map(whole, projects) if p is not None)


def _in_projects(brief: Brief, projects: list[str]) -> None:
    if not _listed(brief, projects):
        raise TaskError(NOT_A_PROJECT, f"{brief.repository} isn't in a project agentlens takes tasks for. The user can "
                                       "add it in agentlens's settings (,), under Experimental.")


def _result(handoff: Handoff) -> dict:
    result = handoff.result or handoff.late
    if result is None:
        question = handoff.open_question
        then = (f"Reply to question {question.number} first: {question.text}" if question is not None and
                handoff.state == BLOCKED else handoff.why)
        raise TaskError(NO_RESULT, f"{handoff.brief.task_id} is {handoff.state}, and has no result. {then}".rstrip())
    return {"task": view(handoff), "result": {
        "summary": result.summary, "changed_files": result.changed_files,
        "checks": [{"name": c.name, "outcome": c.outcome} for c in result.checks],
        "pull_request": result.pull_request, "open_questions": result.open_questions, "at": result.at,
        "after_cancelled": handoff.result is None}}


def view(handoff: Handoff) -> dict:
    """A task as it stands, for whoever asks. Not its session's id: a program has no use for that here."""
    brief = handoff.brief
    return {
        "task_id": brief.task_id, "linear": brief.linear, "repository": brief.repository, "state": handoff.state,
        "why": handoff.why,
        "caller": handoff.caller, "role": brief.role,  # who handed it over, and what they are to it
        "asked_for": brief.runtime, "worker": handoff.runtime,  # the program the brief named, and the one that does it
        "questions": [{"number": q.number, "text": q.text, "reply": q.reply, "asked": q.asked, "replied": q.replied}
                      for q in handoff.questions],
        "has_result": handoff.result is not None or handoff.late is not None,
        "submitted": handoff.submitted, "changed": handoff.changed,
    }


def told(message: dict, said: dict) -> tuple[str, str] | None:
    """What you're told in agentlens of a program's request: its title, and a line. Only of a task that's new or
    cancelled, as asking and answering show nowhere or in the session itself."""
    task, op, by = said.get("task"), message.get("op"), _caller(message) or "A program"
    if op == "submit" and task is not None and said["new"]:
        return "A task was handed over", f"{by} handed over {task['task_id']}, for {task['linear']}. {WAITS}"
    if op == "cancel" and task is not None and said["was"] != CANCELLED:
        return "A task was cancelled", f"{by} cancelled {task['task_id']}, which was {said['was']}."
    return None


# The other end --------------------------------------------------------------------------------------


def turned_on() -> bool:
    """Whether you've turned this on, in your own settings file. One that isn't there, or can't be read, is off."""
    try:
        return config_mod.reread(config_mod.config_path()).handoffs
    except config_mod.Unreadable:
        return False


def ask(op: str, caller: str, path: Path | None = None, timeout: float = ANSWER_SECONDS, **given: Any) -> dict:
    """Asks the agentlens that's open here, once, and gives its answer. While it's off, it isn't even asked."""
    if not turned_on():
        raise TaskError(OFF, TURN_ON)
    found = link.connect_app(path, role=link.TASKS)
    if found is None:
        raise TaskError(UNAVAILABLE, NOT_OPEN)
    sock, said, hello = found
    try:
        with sock, said:
            if json.loads(hello).get("role") != link.TASKS:
                raise TaskError(UNAVAILABLE, OLDER)
            sock.settimeout(timeout)
            sock.sendall(link.line({"type": "task", "op": op, "caller": caller, **given}))
            reply = json.loads(said.readline())
    except (OSError, ValueError) as e:  # it quit, or took too long
        raise TaskError(UNAVAILABLE, NOT_OPEN) from e
    if not reply.get("ok"):
        error = reply.get("error") or {}
        raise TaskError(str(error.get("code") or REFUSED), str(error.get("message") or "agentlens didn't say why."))
    return {name: value for name, value in reply.items() if name not in ("type", "ok")}


# As text: for a terminal, and for the model behind a tool -------------------------------------------


def describe(said: dict) -> str:
    """An answer from `ask`, to read."""
    task = said["task"]
    if "result" in said:
        return _described_result(task, said["result"])
    lines = [f"{task['task_id']} is {task['state']}."]
    if "new" in said:
        lines.insert(0, f"agentlens has taken {task['task_id']}." if said["new"] else
                     f"{task['task_id']} was handed over before. This is that task: nothing was added or started.")
    waiting = [q for q in task["questions"] if not q["replied"]]
    if task["state"] == QUEUED:
        lines.append(task["why"] or WAITS)
    elif task["why"] and not (task["state"] == BLOCKED and waiting):
        lines.append(f"Why: {task['why']}")
    for question in waiting:
        lines.append(f"Question {question['number']}, waiting for a reply: {question['text']}")
    if task["state"] == BLOCKED and waiting:
        lines.append("It goes on once each is replied to, by its number.")
    for question in task["questions"]:
        if question["replied"]:
            lines.append(f"Question {question['number']}, replied to: {question['text']}")
            lines.append(f"Reply: {question['reply']}")
    if task["has_result"]:
        lines.append("Its result is in, for you to review." if task["state"] == REVIEW else "It has a result.")
    by = f"Handed over by {task['caller'] or 'a program that gave no name'}, as {task['role']}"
    worker = task["worker"] or "not settled" + (f" ({task['asked_for']} asked for)" if task["asked_for"] else "")
    lines.append(f"{by}, for {task['linear']} in {task['repository']}. Done by: {worker}.")
    return "\n".join(lines)


def _described_result(task: dict, result: dict) -> str:
    came = ", and this came after that" if result["after_cancelled"] else ""
    lines = [f"{task['task_id']} is {task['state']}{came}. Its result:", result["summary"]]
    for name, items in (("Files changed", result["changed_files"]),
                        ("Checks", [f"{c['name']}: {c['outcome']}" for c in result["checks"]]),
                        ("Open questions", result["open_questions"])):
        if items:
            lines.append(f"{name}:\n" + "\n".join(f"- {item}" for item in items))
    if result["pull_request"]:
        lines.append(f"Pull request: {result['pull_request']}")
    return "\n".join(lines)


# `agentlens task` -------------------------------------------------------------------------------------


def read_brief(file: str) -> Any:
    """A brief in a file, or with `-`, from stdin."""
    try:
        # utf-8-sig: Notepad and PowerShell can save it with a byte order mark.
        text = (sys.stdin.buffer.read() if file == "-" else Path(file).read_bytes()).decode("utf-8-sig")
        return json.loads(text)
    except OSError as e:
        raise TaskError(BAD_BRIEF, f"Couldn't read {file}: {e.strerror or e}.") from e
    except ValueError as e:  # not JSON, or not UTF-8
        raise TaskError(BAD_BRIEF, f"{'What came in' if file == '-' else file} isn't JSON: {e}.") from e


def run(args: Any) -> int:
    """`agentlens task <op>`: prints the answer, or with --json, all of it for a script. 1 if it couldn't be done."""
    caller = args.caller or CALLER
    try:
        if args.op == "submit":
            said = ask("submit", caller, brief=read_brief(args.brief))
        elif args.op == "reply":
            said = ask("reply", caller, task_id=args.task_id, number=args.number, text=args.text)
        elif args.op == "cancel":
            said = ask("cancel", caller, task_id=args.task_id, why=args.why)
        else:
            said = ask(args.op, caller, task_id=args.task_id)
    except TaskError as e:
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": e.code, "message": str(e)}}, indent=2))
        else:
            print(e, file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **said}, indent=2, ensure_ascii=False) if args.json else describe(said))
    return 0
