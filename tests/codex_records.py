"""Builders for synthetic Codex records, laid out as `codex app-server` 0.178 gives them, and a stand-in for
it. Every id, path and word in them is made up: tests never read real session data, nor start Codex."""

from __future__ import annotations

import json
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agentlens.adapters.codex import Refused

CWD = "D:\\work\\demo"


def seconds(at: datetime) -> int:
    return int(at.timestamp())


def thread(thread_id: str, created: datetime, updated: datetime | None = None, **more) -> dict:
    return {"id": thread_id, "preview": "fix the build", "name": None, "cwd": CWD, "source": "vscode",
            "cliVersion": "0.178.0", "modelProvider": "openai", "ephemeral": False, "gitInfo": None,
            "status": {"type": "notLoaded"}, "createdAt": seconds(created), "updatedAt": seconds(updated or created),
            **more}


def turn(turn_id: str, started: datetime, ended: datetime | None = None, status: str = "completed",
         items: list[dict] | None = None, **more) -> dict:
    return {"id": turn_id, "status": status, "error": None, "items": items or [],
            "itemsView": "full" if items else "notLoaded", "startedAt": seconds(started),
            "completedAt": seconds(ended) if ended else None, **more}


def entry(item: dict, turn_id: str, at: datetime | None = None) -> dict:
    ms = int(at.timestamp() * 1000) if at else None
    return {"item": item, "turnId": turn_id, "startedAtMs": ms, "completedAtMs": ms}


def you(text: str, *images: str) -> dict:
    return {"type": "userMessage", "id": "i-you", "content": [
        {"type": "text", "text": text, "text_elements": []}, *({"type": "localImage", "path": p} for p in images)]}


def said(text: str) -> dict:
    return {"type": "agentMessage", "id": "i-said", "text": text, "phase": None}


def ran(command: str, exit_code: int | None = 0, output: str = "", **more) -> dict:
    return {"type": "commandExecution", "id": "i-ran", "command": f"pwsh -Command '{command}'", "cwd": CWD,
            "status": "completed" if exit_code == 0 else "failed", "exitCode": exit_code, "aggregatedOutput": output,
            "commandActions": [{"type": "unknown", "command": command}], "durationMs": 1200, **more}


def changed(path: str, line: int = 3, kind: str = "update", status: str = "completed") -> dict:
    return {"type": "fileChange", "id": "i-changed", "status": status, "changes": [
        {"path": path, "kind": {"type": kind}, "diff": f"@@ -{line},2 +{line},2 @@\n-old\n+new\n"}]}


class FakeServer:
    """What talks to Codex (adapters.codex.AppServer's shape), answering from `threads`: each thread's record,
    its turns and its items with their times, both oldest first."""

    def __init__(self) -> None:
        self.threads: dict[str, tuple[dict, list[dict], list[dict]]] = {}
        self.asked: list[tuple[str, dict]] = []
        self.commands: list[list[str]] = []  # each program it was "started" as
        self.error: Exception | None = None
        self.refuses: set[str] = set()  # threads it can't give
        self.limits: dict | Exception | None = None  # what account/rateLimits/read gives; None: it doesn't know it
        self.models: list[dict] = []  # what model/list gives
        self.closed = 0

    def __call__(self, command: list[str]) -> FakeServer:  # as Codex's `connect`
        self.commands.append(command)
        return self

    def add(self, record: dict, turns: list[dict], entries: list[dict] | None = None) -> None:
        if entries is None:
            entries = [entry(item, t["id"]) for t in turns for item in t["items"]]
        self.threads[record["id"]] = (record, turns, entries)

    def close(self) -> None:
        self.closed += 1

    def call(self, method: str, params: dict | None) -> dict:
        self.asked.append((method, params))
        if self.error is not None:
            raise self.error
        if method == "account/rateLimits/read":
            if self.limits is None:
                raise Refused("Codex couldn't do account/rateLimits/read: no such method")
            if isinstance(self.limits, Exception):
                raise self.limits
            return self.limits
        if method == "model/list":
            return {"data": self.models}
        if method == "thread/list":  # your sessions, or the subagents they started
            agents = "subAgentThreadSpawn" in (params.get("sourceKinds") or [])
            rows = sorted((t[0] for t in self.threads.values() if bool(t[0].get("parentThreadId")) == agents),
                          key=lambda t: t.get("updatedAt") or 0, reverse=True)
        elif method == "thread/read":
            if params["threadId"] not in self.threads or params["threadId"] in self.refuses:
                raise Refused("Codex couldn't do it: no such thread")
            return {"thread": self.threads[params["threadId"]][0]}
        else:
            if params["threadId"] in self.refuses:
                raise Refused("Codex couldn't do it: no such thread")
            _, turns, entries = self.threads[params["threadId"]]
            rows = list({"thread/turns/list": turns, "thread/items/list": entries}[method])
            if params.get("sortDirection") == "desc":
                rows.reverse()
        start = int(params.get("cursor") or 0)
        end = start + params["limit"]
        return {"data": rows[start:end], "nextCursor": str(end) if end < len(rows) else None}


def conversation(server: FakeServer, thread_id: str, ended: datetime, *, status: str = "completed",
                 open_turn: bool = False, reply: str = "**Done.** The build passes.", **more) -> None:
    """One short session in `server`, whose only turn ended then (or, `open_turn`, has no end)."""
    began = ended - timedelta(minutes=5)
    server.add(thread(thread_id, began, ended, **more),
               [turn("turn-1", began, None if open_turn else ended, "inProgress" if open_turn else status)],
               [entry(you("fix the build"), "turn-1", began),
                entry(ran("cmake --build build"), "turn-1", began + timedelta(minutes=1)),
                entry(changed(f"{CWD}\\src\\main.cpp"), "turn-1", began + timedelta(minutes=2)),
                entry(said(reply), "turn-1", ended)])


PROGRAM = textwrap.dedent('''\
    """Stands in for `codex app-server`: JSON lines in, JSON lines out."""
    import json, sys

    mode, ready = sys.argv[1], False
    if mode == "broken":
        sys.exit("error: your config.toml has a mistake in it")
    for line in sys.stdin:
        asked = json.loads(line)
        if asked["method"] == "initialized":
            ready = True
            continue
        if asked["method"] == "initialize":
            answer = {"result": {"userAgent": "stand-in"}}
        elif not ready:
            answer = {"error": {"code": -32600, "message": "Not initialized"}}
        elif mode == "silent":
            continue
        elif mode == "stops":
            sys.exit("thread panicked")
        elif asked["method"] == "thread/list":
            # What it tells everyone, what it asks, and a line that isn't JSON come between the answers.
            print(json.dumps({"method": "thread/started", "params": {}}))
            print(json.dumps({"id": 1, "method": "item/commandExecution/requestApproval", "params": {}}))
            print("not json")
            answer = {"result": {"data": [], "nextCursor": None}}
        elif asked["method"] == "account/rateLimits/read" and "params" not in asked:  # it takes none
            answer = {"result": {"rateLimits": {"primary": {"usedPercent": 12, "windowDurationMins": 300}}}}
        else:
            answer = {"error": {"code": -32601, "message": "no such method"}}
        print(json.dumps({"id": asked["id"], **answer}), flush=True)
''')


def program(folder: Path, mode: str = "answers") -> list[str]:
    """The command that starts the stand-in."""
    path = folder / "stand_in.py"
    path.write_text(PROGRAM, encoding="utf-8")
    return [sys.executable, str(path), mode]


NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
