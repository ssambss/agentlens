"""Experimental: how another program on this computer hands agentlens a task, and asks after it.

Five things can be asked: submit a brief, a task's status, its result, a reply to a question it's blocked on, and
cancel. `agentlens task` asks them from a terminal or a script, and agentlens.tasks_mcp gives them to a program as
tools. Both ask the agentlens that's open here, through the connection it has for links (agentlens.link, on
127.0.0.1 with its token), so nothing more listens. Their role there is tasks only: they're never sent the wall.

`answer` is the app's end. It's the app's own settings that say whether it takes tasks, for which folders and who does
them: not the program that asks, nor anything in a project. A new task starts as it's taken, with the program that
agentlens.workers settles on, or waits, saying for what. `ask` is the other end: a connection for each question, closed
with its answer, so nothing waits or looks again in between, and no session starts to watch a task.

Who asks (`caller`) says only who. What they are to the task is their brief's `role`, and who does it is settled by
agentlens from the brief's `runtime`: none of the three is read from another.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from agentlens import config as config_mod, link, providers, workers
from agentlens.handoffs import (BLOCKED, CALLER as WHO_ASKED, CANCELLED, DONE, QUEUED, REVIEW, RUNNING, USER, Brief,
                                BriefError, Handoff, HandoffError, Handoffs, UnknownTask, UsersToAnswer)
from agentlens.metrics import Used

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
FOR_USER = "for_user"
REFUSED = "refused"

TURN_ON = ("agentlens doesn't take tasks from other programs: that's off. It's the user's to turn on, in agentlens's "
           "settings (,), under Experimental, with the projects it's for.")
NOT_OPEN = ("agentlens isn't open on this computer, or isn't answering. It has to be open for this: once the user has "
            "started it, try again. Asking the same again is safe.")
OLDER = ("The agentlens that's open is an older version, which takes no tasks. Once the user has quit it and started "
         "it again, try again.")
NOT_STARTED = "Nothing has started on it: the user can start it in agentlens, under Decisions."
HAS_ROOM = "It starts by itself once there's room."
NOT_OPEN_HERE = ("Its session isn't open in the agentlens that answers. If it isn't in another one either, the user can "
                 "have it carry on, in agentlens, under Decisions.")
# Under a result, for whoever reviews it or writes of it in the issue: whose account it is, and the user's sign-off.
OWN_ACCOUNT = "That's its session's own account: agentlens didn't run the checks again or compare the files."
NOT_SIGNED_OFF = ("Sign-off: the user hasn't accepted this yet. They accept it or send it back in agentlens. Until they "
                  "do, it isn't to be merged, and the issue isn't to be closed or marked done.")
SIGNED_OFF = ("Sign-off: the user accepted this result in agentlens. agentlens merges nothing and doesn't change Linear: "
              "merging it and closing the issue are still the user's to do, or to ask for.")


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
    except UsersToAnswer as e:
        code, why = FOR_USER, str(e)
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
        return {"task": view(handoffs.reply(task_id, number, message.get("text")), handoffs)}
    if op == "cancel":
        return {"task": view(handoffs.cancel(task_id, str(message.get("why") or "")), handoffs), "was": handoff.state}
    if op == "result":
        return _result(handoff, handoffs)
    return {"task": view(handoff, handoffs)}


def _submit(message: dict, handoffs: Handoffs, projects: list[str]) -> dict:
    """Takes a brief, and has the task started. With `check`, only says who would do it and what's in the way: nothing
    is taken or kept."""
    brief = Brief.parse(message.get("brief"))
    folder = whole(brief.repository)
    if folder is None:
        raise TaskError(BAD_BRIEF, f"repository is the whole path of a folder on this computer, and {brief.repository} "
                                   "isn't one.")
    _in_projects(brief, projects)
    known = next((h for h in handoffs.all() if h.brief.task_id == brief.task_id), None)
    if known is None and not folder.is_dir():  # one that's there is as it is
        raise TaskError(BAD_BRIEF, f"There's no folder {brief.repository} on this computer.")
    if message.get("check"):
        return {"check": {"task_id": brief.task_id, "repository": brief.repository,
                          "selection": _selection(handoffs, brief, known), "handed_over": known is not None}}
    handoff, new = handoffs.submit(message["brief"], caller=_caller(message))
    if new:
        handoff = handoffs.dispatch(brief.task_id)
    return {"task": view(handoff, handoffs), "new": new}


def _selection(handoffs: Handoffs, brief: Brief, handoff: Handoff | None) -> dict:
    """The program that does a task, or would if it started now, what that came from, and what's in its way."""
    choice = handoffs.choice(brief, handoff)
    return {"program": choice.runtime, "from": choice.by, "in_the_way": choice.in_the_way}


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


def wrong_checkout(brief: Brief, projects: list[str]) -> str:
    """What's wrong with the folder a task is to be done in, as it starts: things can have changed since it was handed
    over. Empty if nothing is."""
    if not _listed(brief, projects):
        return (f"{brief.repository} isn't in a project agentlens takes tasks for any more. Add it back in agentlens's "
                "settings, under Experimental, or cancel the task.")
    folder = whole(brief.repository)
    if folder is not None and not any((f / ".git").exists() for f in (folder, *folder.parents)):
        return (f"{brief.repository} isn't in a git repository, so it isn't the checkout the task is for. Put that "
                "there, or cancel the task and hand it over again with its folder.")
    return ""


def preferred(folder: Path, programs: dict[str, str]) -> str:
    """The program you picked for the project a folder is in, by your settings: for the nearest, if one is in another."""
    here = whole(str(folder))
    found = [(len(project.parts), program) for path, program in programs.items()
             if (project := whole(path)) is not None and here is not None and here.is_relative_to(project)]
    return max(found, default=(0, ""), key=lambda each: each[0])[1]


def _in_projects(brief: Brief, projects: list[str]) -> None:
    if not _listed(brief, projects):
        raise TaskError(NOT_A_PROJECT, f"{brief.repository} isn't in a project agentlens takes tasks for. The user can "
                                       "add it in agentlens's settings (,), under Experimental.")


def _result(handoff: Handoff, handoffs: Handoffs) -> dict:
    result = handoff.result or handoff.late
    if result is None:
        question = handoff.open_question
        then = ((f"The user has to answer question {question.number} first, in agentlens: {question.text}"
                 if question.for_user else f"Reply to question {question.number} first: {question.text}")
                if question is not None and handoff.state == BLOCKED else handoff.why)
        raise TaskError(NO_RESULT, f"{handoff.brief.task_id} is {handoff.state}, and has no result. {then}".rstrip())
    return {"task": view(handoff, handoffs), "result": {
        "summary": result.summary, "diff": result.diff, "changed_files": result.changed_files,
        "checks": [{"name": c.name, "outcome": c.outcome} for c in result.checks],
        "pull_request": result.pull_request, "open_questions": result.open_questions, "at": result.at,
        "after_cancelled": handoff.result is None,
        "criteria": list(handoff.brief.criteria),  # what it was to meet, to review it by from any conversation
        "accepted": handoff.state == DONE}}  # the user's sign-off: only they accept a result, in agentlens


def view(handoff: Handoff, handoffs: Handoffs) -> dict:
    """A task as it stands, for whoever asks. Not its session's id: a program has no use for that here. One whose
    session waits on you for something its record doesn't have, as a permission, or that has had its turns without you,
    is blocked for whoever asks. Reading it starts nothing, and no model is asked: what it used is what its sessions
    reported, read from their transcripts."""
    brief, on_you, paused = handoff.brief, handoffs.on_you(handoff), handoffs.paused(handoff)
    return {
        "task_id": brief.task_id, "linear": brief.linear, "repository": brief.repository,
        "state": BLOCKED if on_you or paused else handoff.state,
        "why": on_you or (NOT_OPEN_HERE if handoffs.not_open(handoff) else "") or (
            paused if handoff.state != BLOCKED else "") or handoff.why,
        "paused": paused,  # it has had its turns without the user: nothing more starts for it until they say
        "waiting_on": handoffs.waiting_on(handoff),  # who has to do something for it to go on: the user, or the caller
        "caller": handoff.caller, "role": brief.role,  # who handed it over, and what they are to it
        "asked_for": brief.runtime, "worker": handoff.runtime,  # the program the brief named, and the one that does it
        "selection": _selection(handoffs, brief, handoff),
        "questions": [{"number": q.number, "text": q.text, "reply": q.reply, "asked": q.asked, "replied": q.replied,
                       "for_user": q.for_user, "options": q.options, "replied_by": q.replied_by}
                      for q in handoff.questions],
        "has_result": handoff.result is not None or handoff.late is not None,
        "submitted": handoff.submitted, "changed": handoff.changed,
        "usage": usage(handoff, handoffs),
    }


def usage(handoff: Handoff, handoffs: Handoffs) -> dict:
    """What it has used, as its program reported it: its turns, counted by agentlens, and its replies' tokens by
    model, None where that isn't known. Never a share of the user's plan, which is that program's, across all they
    run, and never a cost."""
    used = handoffs.usage(handoff)
    return {"runtime": handoff.runtime, "sessions": len(handoff.earlier_sessions) + bool(handoff.session_id),
            "turns": handoff.turns, "turns_without_user": handoff.turns - handoff.go_ahead,
            "turn_limit": handoffs.limit() or None, "models": None if used is None else [u.row() for u in used]}


def told(message: dict, said: dict) -> tuple[str, str] | None:
    """What you're told in agentlens of a program's request: its title, and a line. Only of a task that's new or
    cancelled, as asking and answering show nowhere or in the session itself."""
    task, op, by = said.get("task"), message.get("op"), _caller(message) or "A program"
    if op == "submit" and task is not None and said["new"]:
        program = providers.get(task["selection"]["program"]).name
        then = (f"{program} is on it, {workers.YOURS[task['selection']['from']]}." if task["state"] == RUNNING else
                f"{task['why']} {HAS_ROOM}" if task["state"] == QUEUED else f"It can't start: {task['why']}")
        return "A task was handed over", f"{by} handed over {task['task_id']}, for {task['linear']}. {then}"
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
    if "check" in said:
        return _described_check(said["check"])
    task = said["task"]
    if "result" in said:
        return _described_result(task, said["result"])
    lines = [f"{task['task_id']} is {task['state']}."]
    if "new" in said:
        lines.insert(0, f"agentlens has taken {task['task_id']}." if said["new"] else
                     f"{task['task_id']} was handed over before. This is that task: nothing was added or started.")
    waiting = [q for q in task["questions"] if not q["replied"]]
    waiting_on = task.get("waiting_on")  # an agentlens from before this, open still, doesn't say it
    if task["state"] == QUEUED:
        lines.append(f"{task['why']} {HAS_ROOM}" if not waiting_on else NOT_STARTED)
    elif task["why"] and not (task["state"] == BLOCKED and waiting):
        lines.append(f"Why: {task['why']}")
        if task["state"] == BLOCKED:
            lines.append("It waits for the user, who can see to it in agentlens.")
    for question in waiting:
        whom = "for the user to answer in agentlens" if question.get("for_user") else "waiting for a reply"
        lines.append(f"Question {question['number']}, {whom}: {question['text']}")
        if question.get("options"):
            lines.append(f"It offers: {'; '.join(question['options'])}.")
    if waiting_on == WHO_ASKED:
        lines.append("It goes on once each is replied to, by its number." if not task.get("paused") else
                     "A reply to each, by its number, is kept, and reaches it once the user lets it go on.")
    elif task["state"] == BLOCKED and waiting:
        lines.append("Only they can answer that one: tell them it waits.")
    for question in task["questions"]:
        if question["replied"]:
            lines.append(f"Question {question['number']}, replied to: {question['text']}")
            lines.append(f"{'The user said' if question.get('replied_by') == USER else 'Reply'}: {question['reply']}")
    if task.get("paused") and task["why"] != task["paused"]:
        lines.append(f"Paused: {task['paused']}")
    if task["has_result"]:
        lines.append("Its result is in. The user accepts it in agentlens, or sends it back." if task["state"] == REVIEW
                     else "It has a result.")
    if task.get("usage"):  # an agentlens from before this, open still, doesn't say it
        lines.append(used_in_words(task["usage"]))
    by = f"Handed over by {task['caller'] or 'a program that gave no name'}, as {task['role']}"
    # An agentlens from before this, open still, says only which program, once there is one.
    selection = task.get("selection") or {"program": task["worker"] or "not settled", "from": ""}
    lines.append(f"{by}, for {task['linear']} in {task['repository']}. "
                 f"{'Done by' if task['worker'] else 'To be done by'}: {_chosen(selection)}.")
    return "\n".join(lines)


def used_in_words(said: dict) -> str:
    """'Used: 12 turns, 3 of 10 since the user last had it go on.' and each model's replies, as its program reported
    them."""
    turns = f"{said['turns']} {'turn' if said['turns'] == 1 else 'turns'}"
    if said.get("turn_limit"):
        turns += f", {said['turns_without_user']} of {said['turn_limit']} since the user last had it go on"
    if said["models"] is None:
        return f"Used: {turns}. What its replies used isn't known: agentlens can't read that of its sessions here."
    if not said["models"]:
        return f"Used: {turns}, and no model replies yet."
    return f"Used: {turns}. As its program reported it, each reply once:\n" + "\n".join(
        f"- {Used.from_row(row).in_words()}" for row in said["models"])


def _chosen(selection: dict) -> str:
    """'claude (the user's default)'."""
    by = workers.FROM.get(selection["from"])
    return selection["program"] + (f" ({by})" if by else "")


def _described_check(check: dict) -> str:
    selection = check["selection"]
    lines = [f"Nothing was handed over. {check['task_id']} would be done by: {_chosen(selection)}."]
    if check["handed_over"]:
        lines = [f"{check['task_id']} has been handed over already: ask for its status. Done by: {_chosen(selection)}."]
    if selection["in_the_way"]:
        lines.append(f"In the way: {selection['in_the_way']}")
    elif not check["handed_over"]:
        lines.append("Nothing is in the way.")
    return "\n".join(lines)


def _described_result(task: dict, result: dict) -> str:
    came = ", and this came after that" if result["after_cancelled"] else ""
    lines = [f"{task['task_id']} is {task['state']}{came}. Its result:", result["summary"]]
    if result.get("diff"):
        lines.append(f"The change:\n{result['diff']}")
    for name, items in (("Files changed", result["changed_files"]),
                        ("Checks", [f"{c['name']}: {c['outcome']}" for c in result["checks"]]),
                        ("Open questions", result["open_questions"])):
        if items:
            lines.append(f"{name}:\n" + "\n".join(f"- {item}" for item in items))
    if result["pull_request"]:
        lines.append(f"Pull request: {result['pull_request']}")
    if "accepted" not in result:  # an agentlens from before this, open still, says no more
        return "\n".join(lines)
    if result["criteria"]:
        lines.append("It was to meet:\n" + "\n".join(f"- {item}" for item in result["criteria"]))
    lines.append(OWN_ACCOUNT)
    if result["accepted"] or task["state"] == REVIEW:
        lines.append(SIGNED_OFF if result["accepted"] else NOT_SIGNED_OFF)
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
            said = ask("submit", caller, brief=read_brief(args.brief), **({"check": True} if args.check else {}))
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
