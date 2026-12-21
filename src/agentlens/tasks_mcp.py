"""Experimental: `agentlens task mcp`, which gives a program such as Codex the five things of agentlens.tasks as tools.

It's an MCP server on stdin and stdout, started by that program and ended with it. Between calls it does nothing: it
listens nowhere, asks agentlens nothing, and runs no model. While taking tasks is off in your settings it has no
tools, and a call is turned down.

It speaks the protocol itself, as it needs four of its messages (https://modelcontextprotocol.io/specification):
the `mcp` package comes with the Claude Agent SDK in versions whose server sides differ.
"""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from agentlens import tasks, version
from agentlens.handoffs import BRIEF_VERSION

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # the newest first: what's said if it's another
INSTRUCTIONS = (
    "agentlens, open on this computer, takes tasks for another session to do. Hand one over with submit_task and "
    "remember its task_id: that's all you need to come back to it, from this conversation or another. Nothing comes "
    "back by itself. When the user asks how it's going, or you need to know to go on, ask task_status once; don't ask "
    "over and over, start another agent to watch it, or wait in a loop: say it's under way and end your turn. A "
    "blocked task says who it waits on. With a question for you, put to the user what's theirs to decide, then answer "
    "with reply_to_task. What it needs the user for, such as a permission, a push or more than the brief asks for, only "
    "they can give, in agentlens: tell them. Once it's awaiting_review, task_result has its report, and the user "
    "accepts it in agentlens. agentlens never reads or writes Linear: the brief is what "
    "you make of the issue, and what you write there is between you and the user. The report reads as it is in the "
    "issue, if they want it there. Don't merge the work, or close the issue or mark it done, until task_result says the "
    "user accepted it, and then only as they ask.")

TASK_ID = {"type": "string", "description": "The task's id, as its brief gave it"}


def _texts(about: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": about}


def _tool(name: str, title: str, about: str, properties: dict, optional: tuple[str, ...] = (), **hints: bool) -> dict:
    return {"name": name, "title": title, "description": about,
            "inputSchema": {"type": "object", "properties": properties, "additionalProperties": False,
                            "required": [p for p in properties if p not in optional]},
            "annotations": {"title": title, "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                            "openWorldHint": False, **hints}}


TOOLS = [
    _tool("submit_task", "Hand agentlens a task",
          "Hand agentlens a task, as a brief whole enough to start on without this conversation. The same brief again "
          "gives back the task that's there, so after an error it's safe to send again. A session starts on it, if "
          "nothing is in the way. It says how the task stands, and doesn't wait for it.",
          {"task_id": {"type": "string", "description": "A name for the task, yours to pick: letters, digits, '.', '_' "
                                                        "and '-'. The same id is the same task"},
           "linear": {"type": "string", "description": "The Linear issue it's for: its id, as ABC-12, or its address"},
           "repository": {"type": "string", "description": "The whole path of the folder it's in on this computer"},
           "objective": {"type": "string", "description": "What's wanted"},
           "criteria": _texts("How it's judged done, one each"),
           "constraints": _texts("What's out of scope and what was decided, one each. None: an empty list"),
           "role": {"type": "string", "description": "What you are to this task, such as coordinator. Not which "
                                                     "program you are, nor which one does it"},
           "runtime": {"type": "string", "description": "The program that should do it, such as claude, only if the "
                                                        "user minds. Left out, it's the one their settings say"},
           "check": {"type": "boolean", "description": "True to only hear which program would do it and what's in the "
                                                       "way: nothing is handed over"}},
          optional=("runtime", "check")),
    _tool("task_status", "How a task stands",
          "How a task stands now: its state, what it's blocked on, its questions with their numbers, whether its "
          "result is in, and what it has used: its turns, and its replies' tokens by model, as its program reported "
          "them. Asking takes no turn of it.", {"task_id": TASK_ID}, readOnlyHint=True),
    _tool("task_result", "A task's result",
          "What came of a task: a summary, the files changed, the checks, the pull request and what's open.",
          {"task_id": TASK_ID}, readOnlyHint=True),
    _tool("reply_to_task", "Answer a task's question",
          "Answer a question a task is blocked on, by its number. What's the user's to decide, ask them first. One "
          "that's for the user is turned down: they answer it in agentlens.",
          {"task_id": TASK_ID, "number": {"type": "integer", "minimum": 1, "description": "The question's number, from "
                                                                                          "the task's status"},
           "text": {"type": "string", "description": "The answer"}}),
    _tool("cancel_task", "Cancel a task",
          "Cancel a task that's not wanted any more. Its work stops, and it can't be picked up again under that id.",
          {"task_id": TASK_ID, "why": {"type": "string", "description": "Why, in a line"}}, optional=("why",),
          destructiveHint=True),
]
OPS = {"submit_task": "submit", "task_status": "status", "task_result": "result", "reply_to_task": "reply",
       "cancel_task": "cancel"}

GIVEN = ("task_id", "number", "text", "why")  # what those but submit_task take


class Server:
    """One program's, for as long as it runs. `caller`: what that program is called, if its setup says so; else it's
    what it calls itself. It isn't a tool's argument, so what asks for a tool can't take it for the task's role."""

    def __init__(self, caller: str = "") -> None:
        self.caller = caller

    def handle(self, message: Any) -> dict | None:
        """The answer to a message; None for one that takes none."""
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            if isinstance(message, dict) and "method" not in message and "id" in message:
                return None  # an answer, and this asks nothing
            return _error(None, -32600, "That isn't a request.")
        if "id" not in message:
            return None  # a notification
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        method, number = message["method"], message["id"]
        if method == "initialize":
            return _result(number, self._initialize(params))
        if method == "ping":
            return _result(number, {})
        if method == "tools/list":
            return _result(number, {"tools": TOOLS if tasks.turned_on() else []})
        if method == "tools/call":
            given = params.get("arguments")
            return _result(number, self._call(params.get("name"), given if isinstance(given, dict) else {}))
        return _error(number, -32601, f"There's no {method} here.")

    def _initialize(self, params: dict) -> dict:
        client = params.get("clientInfo")
        self.caller = self.caller or str((client if isinstance(client, dict) else {}).get("name") or "")
        wanted = params.get("protocolVersion")
        return {"protocolVersion": wanted if wanted in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                "serverInfo": {"name": "agentlens", "title": "agentlens", "version": version.number()},
                **({"instructions": INSTRUCTIONS} if tasks.turned_on() else {})}

    def _call(self, tool: Any, given: dict) -> dict:
        try:
            op = OPS.get(str(tool))
            if op is None:
                raise tasks.TaskError(tasks.UNSUPPORTED, f"agentlens has no tool {tool!r}, only {', '.join(OPS)}.")
            if op == "submit":  # whole: what a brief hasn't got a place for is said, not dropped
                check = {"check": True} if given.pop("check", False) is True else {}
                said = tasks.ask(op, self.caller, brief={"version": BRIEF_VERSION, **given}, **check)
            else:
                said = tasks.ask(op, self.caller, **{name: given[name] for name in GIVEN if name in given})
            return {"content": [{"type": "text", "text": tasks.describe(said)}], "isError": False}
        except tasks.TaskError as e:
            return {"content": [{"type": "text", "text": f"{e} ({e.code})"}], "isError": True}


def _result(number: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": number, "result": result}


def _error(number: Any, code: int, why: str) -> dict:
    return {"jsonrpc": "2.0", "id": number, "error": {"code": code, "message": why}}


def serve(caller: str = "", stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Answers a message a line, until the program that started it closes its end. In bytes: Windows' own encoding
    isn't UTF-8."""
    stdin, stdout = stdin or sys.stdin.buffer, stdout or sys.stdout.buffer
    server = Server(caller)
    for raw in stdin:
        if not raw.strip():
            continue
        try:
            said = server.handle(json.loads(raw))
        except ValueError:
            said = _error(None, -32700, "That isn't JSON.")
        if said is None:
            continue
        try:
            stdout.write((json.dumps(said, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()
        except OSError:
            break  # it's gone
    return 0
