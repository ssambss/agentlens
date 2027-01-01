"""This machine's sessions on another machine's wall: what goes between two agentlens over SSH.

A running agentlens listens on this machine only (127.0.0.1, on a port picked when it starts), and
keeps the port and a token in ~/.agentlens/link.json, which only you can read. Another machine's
agentlens runs `ssh <this machine> agentlens link`. That `link` connects to the agentlens running
here with the token and passes lines both ways. So nothing listens on the network, and SSH does the
signing in and the encryption.

What goes out: the wall this agentlens shows (its sessions, their states, their conversations as
far back as its panes have them, the files they changed, their subagents, and each one's part in a
goal this machine's coordinator leads: the goal's name and, for its lead, its tasks), its plan usage
reading, and, when asked, what this machine's sessions cost this month. What comes in: your messages and
answers for the sessions it runs, sessions you start here from this machine's space on the other
wall, and the other machine's usage reading. With no agentlens running here, `link` reads the open
sessions itself, and they can only be read.

One JSON object a line. `link` first sends the app {"type": "auth", "token": ...}. The machine that
has the sessions then says {"type": "hello", "protocol": 3, "machine": "mursu", "driving": true}, and
sends its wall: everything at first, then only what changed (see Publisher). Claude Code's sessions go to any; those of
another program only to one that says it shows them, {"type": "shows", "providers": ["codex"]}: an agentlens from before
would take them for Claude Code's. {"type": "offers"} says which programs a session can start in there.

A program on this machine that hands tasks over (agentlens.tasks, experimental) comes in here too, with
"role": "tasks" in its auth. It's answered, a line for each it sends, and that's all it gets: never the wall,
and nothing it says goes to a session except through its task.

So does the program a session here runs in, if it isn't Claude Code, for the tools agentlens gives that session
(agentlens.session_tools): with "role": "session" and that session's own token, which opens nothing else. And so does
what such a program runs before each tool, in a session that does a task handed over, to ask whether it may: with
"role": "stop" and the same token (agentlens.engines.codex_stop).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import secrets
import shutil
import socket
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from agentlens import budget as budget_mod
from agentlens import providers, session_tools, session_tools_stdio
from agentlens import usage as usage_mod
from agentlens.commands import Catalog, Choice, Command
from agentlens.config import repo_name
from agentlens.live import LiveSession, LiveSubagent
from agentlens.model import Event, FileChange, Span
from agentlens.preferences import home, write_whole
from agentlens.session_tools import Toolset

PROTOCOL = 3
STARTS_SESSIONS = 2  # the protocol from which a machine starts a session the other one asks for ("open")
SHOWS_OTHERS = 3  # the one from which it takes "shows", and sends other programs' sessions
TICK = 0.25  # how often the app looks for changes to its wall to send
ALONE_TICK = 2.0  # how often `link` reads the open sessions itself, with no agentlens running here
OTHERS_TICK = 10.0  # and other programs' saved ones
# How many of a session's latest conversation events go across: the panes and a zoomed-in session
# show these. A long session's transcript tail has thousands.
FEED_CAP = 1500
LINE_LIMIT = 256 * 1024 * 1024  # the longest line read: the first wall has every session's conversation in it
AUTH_SECONDS = 10.0
STOP = session_tools_stdio.STOP  # that of what it runs before each tool there, to ask whether it may
SESSION = session_tools_stdio.ROLE  # that of a program agentlens runs a session in, for that session's tools
TASKS = "tasks"  # the role of a program that hands tasks over. Another machine's agentlens has none


def info_path() -> Path:
    return home() / "link.json"


def machine_name() -> str:
    """What this machine calls itself, without its domain: mursu, not mursu.int.example.com."""
    return socket.gethostname().split(".")[0] or "this machine"


# Encoding ---------------------------------------------------------------------------------


def _when(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def encode_event(e: Event) -> list:
    row = [_when(e.at), e.kind, e.text, e.detail, e.tag]
    while len(row) > 3 and not row[-1]:
        row.pop()
    return row


def decode_event(row: list) -> Event:
    at, kind, text, *rest = row
    return Event(_at(at) or datetime.now(timezone.utc), str(kind), str(text), *(str(x) for x in rest))


def _spans(spans: Iterable[Span]) -> list:
    return [[s.kind, _when(s.start), _when(s.end)] for s in spans]


def _unspans(rows: Any) -> list[Span]:
    found = []
    for row in rows or []:
        try:
            kind, start, end = row
        except (TypeError, ValueError):
            continue
        if (start := _at(start)) and (end := _at(end)):
            found.append(Span(str(kind), start, end))
    return found


def _subagent(sub: LiveSubagent) -> dict:
    return {"id": sub.id, "description": sub.description, "last_tool": sub.last_tool,
            "last_active": _when(sub.last_active), "started": _when(sub.started), "agent_type": sub.agent_type,
            "background": sub.background, "parent": sub.parent, "running": sub.running, "finished": sub.finished,
            "spans": _spans(sub.spans)}


def _unsubagent(d: dict) -> LiveSubagent:
    return LiveSubagent(
        id=str(d.get("id", "")), description=str(d.get("description", "")), last_tool=d.get("last_tool"),
        last_active=_at(d.get("last_active")) or datetime.now(timezone.utc), started=_at(d.get("started")),
        agent_type=str(d.get("agent_type", "")), background=bool(d.get("background")),
        parent=str(d.get("parent") or "main"), running=bool(d.get("running")), finished=bool(d.get("finished")),
        spans=_unspans(d.get("spans")))


def encode_session(s: LiveSession) -> dict:
    """Everything about a session but its conversation, which goes as changes (see feed_delta)."""
    return {
        "name": s.name, "session_id": s.session_id, "project": s.project, "title": s.title, "kind": s.kind,
        "state": s.state, "since": _when(s.since), "detail": s.detail,
        "subagents": [_subagent(x) for x in s.subagents], "past_subagents": [_subagent(x) for x in s.past_subagents],
        "main_spans": _spans(s.main_spans), "started": _when(s.started), "worktree": s.worktree, "cwd": s.cwd,
        "job_id": s.job_id, "changes": [[c.path, _when(c.at), c.line, c.edits] for c in s.changes],
        "context_tokens": s.context_tokens, "context_window": s.context_window, "model": s.model,
        "effort": s.effort, "provider": s.provider,
        "via_sdk": sorted(_when(t) for t in s.via_sdk), "by_program": s.by_program,
        # Its repository's name, as this machine finds it: the other one can't look for its .git.
        "repo": repo_name(s.cwd) if s.cwd else "",
    }


def decode_session(meta: dict, feed: list[Event], key: str, machine: str) -> LiveSession:
    """A session on another machine, as this wall shows it: under `key`, this wall's, on `machine`."""
    changes = []
    for row in meta.get("changes") or []:
        try:
            path, at, line, edits = row
            changes.append(FileChange(str(path), _at(at) or datetime.now(timezone.utc), line, int(edits)))
        except (TypeError, ValueError):
            continue
    tokens = meta.get("context_tokens")
    return LiveSession(
        name=str(meta.get("name", "")), session_id=key, project=str(meta.get("project", "")),
        title=str(meta.get("title", "")), kind=str(meta.get("kind", "")), state=str(meta.get("state", "other")),
        since=_at(meta.get("since")), detail=str(meta.get("detail", "")),
        subagents=[_unsubagent(x) for x in meta.get("subagents") or [] if isinstance(x, dict)],
        past_subagents=[_unsubagent(x) for x in meta.get("past_subagents") or [] if isinstance(x, dict)],
        main_spans=_unspans(meta.get("main_spans")), feed=feed, started=_at(meta.get("started")),
        worktree=str(meta.get("worktree", "")), cwd=str(meta.get("cwd", "")), job_id=str(meta.get("job_id", "")),
        changes=changes, context_tokens=tokens if isinstance(tokens, int) else None,
        context_window=int(meta.get("context_window") or 0), model=str(meta.get("model", "")),
        effort=str(meta.get("effort") or ""),  # an older agentlens doesn't send it
        via_sdk=frozenset(t for t in map(_at, meta.get("via_sdk") or []) if t is not None),
        by_program=bool(meta.get("by_program")), machine=machine, repo=str(meta.get("repo", "")),
        provider=_whose(meta),
    )


def _whose(meta: dict) -> str:
    """The program it runs in: Claude Code for an agentlens from before others' went across."""
    said = str(meta.get("provider") or providers.CLAUDE)
    return said if said in providers.PROVIDERS else providers.CLAUDE


def encode_catalog(catalog: Catalog) -> dict:
    return {"commands": [[c.name, c.description, c.hint, c.builtin] for c in catalog.commands],
            "models": [[m.value, m.label, m.description] for m in catalog.models]}


def decode_catalog(d: Any) -> Catalog | None:
    if not isinstance(d, dict):
        return None
    try:
        return Catalog([Command(str(n), str(about), str(hint), builtin=bool(own)) for n, about, hint, own in d["commands"]],
                       [Choice(*map(str, row)) for row in d["models"]])
    except (KeyError, TypeError, ValueError):
        return None


def encode_driven(d) -> dict:
    """What a session the app runs has beyond what the wall shows: what it asks you, and the line above its box."""
    p = d.pending
    return {
        "pending": None if p is None else {"kind": p.kind, "tool_name": p.tool_name, "tool_input": p.tool_input,
                                           "summary": p.summary, "answers": dict(p.answers)},
        "error": d.error or "", "turn_started": _when(d.turn_started), "tokens": d.tokens,
        "connected": d.connected, "paused": d.state == "paused", "autopilot": d.autopilot, "own_autopilot": d.own_autopilot,
        "coordinated": d.on_turn_end is not None, "session_id": d.session_id or "",
        # Another program's commands. Claude Code's are the same on both, near enough, and many.
        **({"catalog": encode_catalog(d.catalog)} if d.provider != providers.CLAUDE and d.catalog is not None else {}),
    }


def encode_goal(goal, task, *, label: str, yours: bool, task_keys: dict[int, str]) -> dict:
    """A session's part in a goal this machine's coordinator leads, under "goal" in what encode_driven sends, for
    another machine's wall to show it as this one does (remote.goal_part reads it): the goal's name, what the session's
    border says of it, whether it's yours (you wrote to it or stopped it), and, for its lead, the goal's tasks with the
    keys of their sessions here."""
    part: dict = {"goal": goal.id, "name": goal.title, "label": label, "yours": yours}
    if task is not None:
        part["task"] = {"id": task.id, "title": task.title, "status": task.status}
    else:
        part["done"] = goal.done
        part["tasks"] = [{"id": t.id, "title": t.title, "status": t.status, "after": list(t.after),
                          "report": t.report, "key": task_keys.get(t.id, "")} for t in goal.tasks]
    return part


def encode_usage(usage: usage_mod.Usage, at: datetime | None, source: str = "") -> dict | None:
    """A plan usage reading: the plan's windows (not the budget, which is each machine's own) and
    when it was taken. `at`: when its windows last changed, by /usage or a session's rate-limit event.
    `source`: the machine that asked /usage for it, if not this one."""
    windows = [w for w in usage.windows.values() if w.key != budget_mod.KEY]
    if not windows or usage.checked is None:
        return None
    return {"type": "usage", "at": _when(at or usage.checked), "checked": _when(usage.checked),
            "from": source or machine_name(), "notes": list(usage.notes),
            "windows": [{"key": w.key, "used": w.used, "resets_at": _when(w.resets_at), "resets": w.resets,
                         "status": w.status, "label": w.label} for w in windows]}


def decode_windows(message: dict) -> list[usage_mod.Window]:
    found = []
    for w in message.get("windows") or []:
        if not isinstance(w, dict) or not w.get("key") or w.get("key") == budget_mod.KEY:
            continue
        try:
            found.append(usage_mod.Window(str(w["key"]), float(w.get("used") or 0.0), _at(w.get("resets_at")),
                                          str(w.get("resets") or ""), str(w.get("status") or "allowed"),
                                          str(w.get("label") or "")))
        except (TypeError, ValueError):
            continue
    return found


def feed_delta(old: list[Event], new: list[Event]) -> list:
    """How to turn the conversation the other side has into this one: [drop, keep, add] keeps `keep`
    events after the first `drop`, then adds these. A conversation mostly grows at its end; a long
    one's oldest events also fall off the front."""
    drop = 0
    if old and new and old[0] != new[0]:
        drop = next((i for i, e in enumerate(old) if e == new[0]), len(old))
    keep, most = 0, min(len(old) - drop, len(new))
    while keep < most and old[drop + keep] == new[keep]:
        keep += 1
    return [drop, keep, [encode_event(e) for e in new[keep:]]]


def apply_delta(old: list[Event], delta: list) -> list[Event]:
    drop, keep, add = delta
    return old[drop:drop + keep] + [decode_event(row) for row in add]


class Publisher:
    """What one viewer has been sent of the wall, to send it only what changed: a session's details
    when they change, its conversation as a feed_delta."""

    def __init__(self, cap: int = FEED_CAP) -> None:
        self.cap = cap
        self._seen: dict[str, LiveSession] = {}  # the object last looked at: the app replaces one that changes
        self._meta: dict[str, str] = {}
        self._feeds: dict[str, list[Event]] = {}
        self._driven: dict[str, str] = {}

    def changes(self, sessions: dict[str, LiveSession], driven: dict[str, dict]) -> dict | None:
        changed: dict[str, dict] = {}
        feeds: dict[str, list] = {}
        extras: dict[str, dict | None] = {}
        for key, s in sessions.items():
            if self._seen.get(key) is s:
                continue
            self._seen[key] = s
            meta = encode_session(s)
            text = json.dumps(meta, sort_keys=True, default=str)
            if text != self._meta.get(key):
                self._meta[key] = text
                changed[key] = meta
            new = s.feed[-self.cap:]
            old = self._feeds.get(key)
            if old is None or old != new:
                feeds[key] = feed_delta(old or [], new)
                self._feeds[key] = list(new)
        gone = [key for key in self._seen if key not in sessions]
        for key in gone:
            for kept in (self._seen, self._meta, self._feeds):
                kept.pop(key, None)
        for key, extra in driven.items():
            if key not in sessions:
                continue
            text = json.dumps(extra, sort_keys=True, default=str)
            if text != self._driven.get(key):
                self._driven[key] = text
                extras[key] = extra
        for key in [key for key in self._driven if key not in driven or key not in sessions]:
            del self._driven[key]
            if key in sessions:
                extras[key] = None  # still on the wall, but no longer one the app runs
        if not (changed or feeds or extras or gone):
            return None
        return {"type": "wall", "set": changed, "feed": feeds, "driven": extras, "gone": gone}


def line(message: dict) -> bytes:
    return (json.dumps(message, separators=(",", ":"), default=str) + "\n").encode("utf-8")


# The app's end --------------------------------------------------------------------------------


@dataclass
class Host:
    """What the app gives the link: its own sessions (not other machines') with what those it runs
    have beyond that, its usage reading, and what to do with a message from the other machine,
    which answers with messages back (a notice of what went wrong, say). `tasks`: the answer to a request
    from a program that hands tasks over. `session_tools`: the tools of the session a token is for, None if it's no
    session's (agentlens.session_tools). `may_run`: why a tool call of the session a token is for may not run, empty if it
    may: it can wait for you."""

    wall: Callable[[], tuple[dict[str, LiveSession], dict[str, dict]]]
    usage: Callable[[], dict | None]
    command: Callable[[dict], Awaitable[list[dict]] | list[dict] | None]
    driving: bool = True
    tasks: Callable[[dict], dict] | None = None
    session_tools: Callable[[str], Toolset | None] | None = None
    may_run: Callable[[str, dict], Awaitable[str]] | None = None
    # The programs a session can start in here, and the models each but Claude Code has: {"runs": [..], "models": {..}}.
    offers: Callable[[], dict] | None = None


class LinkServer:
    """The app's end of links: on 127.0.0.1, for `agentlens link` run on this machine."""

    def __init__(self, host: Host, path: Path | None = None, machine: str | None = None) -> None:
        self.host = host
        self.path = path or info_path()
        self.machine = machine or machine_name()
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._serving: set[asyncio.Task] = set()  # one for each link, until it ends

    @property
    def clients(self) -> int:
        return len(self._writers)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=LINE_LIMIT)
        self.port = self._server.sockets[0].getsockname()[1]
        write_info(self.path, {"port": self.port, "token": self.token, "pid": os.getpid(), "machine": self.machine})

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()
        serving = list(self._serving)
        for task in serving:
            task.cancel()
        await asyncio.gather(*serving, return_exceptions=True)
        with contextlib.suppress(OSError, ValueError):
            if json.loads(self.path.read_text(encoding="utf-8")).get("token") == self.token:
                self.path.unlink()  # another agentlens started since has its own in it: that one stays

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sender = None
        task = asyncio.current_task()
        if task is not None:
            self._serving.add(task)
        try:
            first = await asyncio.wait_for(reader.readline(), AUTH_SECONDS)
            try:
                auth = json.loads(first)
                token, role = str(auth.get("token", "")), auth.get("role")
            except (ValueError, AttributeError):
                token, role = "", None
            if role == SESSION:  # by that session's own token: it opens nothing below, and the link's doesn't open this
                await self._answer_session(reader, writer, token)
                return
            if role == STOP:
                await self._answer_stop(reader, writer, token)
                return
            if not hmac.compare_digest(token.encode(), self.token.encode()):
                return
            if role:  # one this doesn't know gets nothing, rather than the wall
                if role == TASKS and self.host.tasks is not None:
                    await self._answer_tasks(reader, writer, self.host.tasks)
                return
            self._writers.add(writer)
            writer.write(line({"type": "hello", "protocol": PROTOCOL, "machine": self.machine,
                               "driving": self.host.driving}))
            shown: set[str] = {providers.CLAUDE}
            sender = asyncio.ensure_future(self._send_changes(writer, shown))
            async for raw in reader:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "shows":
                    shown.clear()
                    shown.update(_shown(message))
                    continue
                replies = self.host.command(message)
                if asyncio.iscoroutine(replies) or isinstance(replies, asyncio.Future):
                    replies = await replies
                for reply in replies or []:
                    writer.write(line(reply))
        except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError, ValueError):
            pass  # gone, or said something too long to be a message
        finally:
            if sender is not None:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            self._writers.discard(writer)
            writer.close()
            if task is not None:
                self._serving.discard(task)

    async def _answer_tasks(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                            answer: Callable[[dict], dict]) -> None:
        writer.write(line({"type": "hello", "protocol": PROTOCOL, "machine": self.machine, "role": TASKS}))
        async for raw in reader:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if isinstance(message, dict):
                writer.write(line(answer(message)))
                await writer.drain()

    async def _answer_session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, token: str) -> None:
        """A session's program, with its tools' messages: each answered as it's done, so one that takes a while holds
        up no other. The token is looked up each time: once the session is closed, it gets nothing more."""
        find, calls = self.host.session_tools, set()
        if find is None or find(token) is None:
            return

        async def reply(toolset: Toolset, message: Any) -> None:
            said = await session_tools.answer(toolset, message)
            if said is not None and not writer.is_closing():
                writer.write(line(said))
                await writer.drain()

        try:
            async for raw in reader:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if (toolset := find(token)) is None:
                    return
                call = asyncio.ensure_future(reply(toolset, message))
                calls.add(call)
                call.add_done_callback(calls.discard)
            if calls:  # it has closed its end: what it still waits for
                await asyncio.wait(calls, timeout=session_tools_stdio.LAST_SECONDS)
        finally:
            left = list(calls)
            for call in left:
                call.cancel()
            await asyncio.gather(*left, return_exceptions=True)

    async def _answer_stop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, token: str) -> None:
        """One tool call of a session's, which its program holds until it's answered. Once whoever asks is gone, nobody
        waits for the answer, and what you're asked goes too."""
        call = json.loads(await asyncio.wait_for(reader.readline(), AUTH_SECONDS))
        if self.host.may_run is None or not isinstance(call, dict):
            return
        asking = asyncio.ensure_future(self.host.may_run(token, call))
        gone = asyncio.ensure_future(reader.read())
        try:
            await asyncio.wait({asking, gone}, return_when=asyncio.FIRST_COMPLETED)
            if asking.done() and not asking.cancelled():
                try:
                    why = asking.result()
                except Exception as e:  # noqa: BLE001 - not known to be fine, so it doesn't run
                    why = f"agentlens couldn't check this call ({type(e).__name__}), so it doesn't run."
                writer.write(line({"may_run": why == "", "why": why}))
                await writer.drain()
        finally:
            for task in (asking, gone):
                task.cancel()
            await asyncio.gather(asking, gone, return_exceptions=True)

    async def _send_changes(self, writer: asyncio.StreamWriter, shown: set[str]) -> None:
        publisher, last_usage, last_offers, failed = Publisher(), None, None, False
        while not writer.is_closing():
            try:
                sessions, driven = self.host.wall()
                message = publisher.changes({k: s for k, s in sessions.items() if s.provider in shown}, driven)
                if message is not None:
                    writer.write(line(message))
                usage = self.host.usage()
                if usage is not None and usage != last_usage:
                    last_usage = usage
                    writer.write(line(usage))
                offers = self.host.offers() if self.host.offers is not None and len(shown) > 1 else None
                if offers != last_offers and offers is not None:
                    last_offers = offers
                    writer.write(line({"type": "offers", **offers}))
            except Exception as e:  # noqa: BLE001 - kept in the crash log once, and the link goes on
                if not failed:
                    failed = True
                    from agentlens import crash

                    crash.write(e, "couldn't send this machine's sessions to another machine")
            try:
                await writer.drain()
            except (ConnectionError, OSError):
                return
            await asyncio.sleep(TICK)


def _shown(message: dict) -> set[str]:
    """Whose sessions the other machine shows, by what it said: Claude Code's always."""
    said = message.get("providers")
    return {providers.CLAUDE, *(p for p in (said if isinstance(said, list) else []) if p in providers.PROVIDERS)}


def write_info(path: Path, info: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_whole(path, json.dumps(info))
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)  # the token lets whoever has it type into your sessions


# `agentlens link`: run over SSH by another machine's agentlens --------------------------------------


class Lines:
    """Lines out, from more than one thread."""

    def __init__(self, out: BinaryIO) -> None:
        self.out = out
        self._lock = threading.Lock()

    def send(self, data: bytes | dict) -> bool:
        with self._lock:
            try:
                self.out.write(data if isinstance(data, bytes) else line(data))
                self.out.flush()
                return True
            except (OSError, ValueError):
                return False


def budget_reply(spend: budget_mod.Spend, root: Path, since: str, programs: Iterable[str] = (providers.CLAUDE,)) -> dict:
    """What this machine's sessions cost this month, from `since` if that's later: its share of the budget. `programs`:
    whose sessions are counted."""
    now = datetime.now(timezone.utc)
    return {"type": "budget", "since": since, "start": _when(budget_mod.month_start(now, since)),
            "spent": round(spend.month(root, now, since, programs), 4), "machine": machine_name()}


def connect_app(path: Path | None = None, timeout: float = 5.0,
                role: str = "") -> tuple[socket.socket, BinaryIO, bytes] | None:
    """The agentlens running here, signed in to: its socket, what it says, read from (already past its
    hello), and the hello. None if there's none. `role`: TASKS to hand tasks over, rather than see the wall."""
    try:
        info = json.loads((path or info_path()).read_text(encoding="utf-8"))
        port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError:
        return None  # it has quit, and left the file behind
    try:
        sock.sendall(line({"type": "auth", "token": token, **({"role": role} if role else {})}))
        said = sock.makefile("rb")
        hello = said.readline()
        if not hello:
            sock.close()
            return None
        sock.settimeout(None)
        return sock, said, hello
    except OSError:
        sock.close()
        return None


class _Budgets:
    """Answers the other machine's budget questions on a thread of their own, one at a time: the
    first reads the month's transcripts, which can take a while."""

    def __init__(self, out: Lines, root: Path) -> None:
        self.out, self.root = out, root
        self.spend = budget_mod.Spend()
        self._lock = threading.Lock()

    def ask(self, since: str, shown: set[str]) -> None:
        """`shown`: whose sessions the other machine shows; those of them are counted that this one's settings have on,
        and Claude Code's if it's among them."""
        threading.Thread(target=self._answer, args=(since, shown), daemon=True).start()

    def _answer(self, since: str, shown: set[str]) -> None:
        from agentlens import config as config_mod

        with self._lock:
            try:
                here = [providers.CLAUDE, *config_mod.load().others()]
                self.out.send(budget_reply(self.spend, self.root, since, [p for p in here if p in shown]))
            except Exception as e:  # noqa: BLE001 - said, not raised: the link goes on
                self.out.send({"type": "notice", "text": f"Couldn't count this machine's spending: {e}"})


def find_claude(user_home: Path | None = None) -> None:
    """ssh runs `agentlens link` in a shell that hasn't read your profile, so its PATH can lack the folder Claude
    Code's installer puts claude in, and the sessions here couldn't be listed: that folder goes on it."""
    if shutil.which("claude"):
        return
    user_home = user_home or Path.home()
    for folder in (user_home / ".local" / "bin", user_home / ".claude" / "local"):
        if shutil.which("claude", path=str(folder)):
            os.environ["PATH"] = os.pathsep.join([str(folder), os.environ.get("PATH", "")])
            return


def run(stdin: BinaryIO | None = None, stdout: BinaryIO | None = None, root: Path | None = None,
        path: Path | None = None) -> int:
    """Pass lines between the other machine (stdin, stdout) and the agentlens running here, or with none
    running, show it the open sessions read here."""
    from agentlens.adapters.claude_transcripts import DEFAULT_ROOT

    root = root or DEFAULT_ROOT
    stdin = stdin or sys.stdin.buffer
    out = Lines(stdout or sys.stdout.buffer)
    budgets = _Budgets(out, root)
    found = connect_app(path)
    if found is None:
        find_claude()
        return _alone(stdin, out, budgets, root)
    sock, said, hello = found
    out.send(hello)
    done = threading.Event()

    def from_app() -> None:
        try:
            for raw in said:
                if not out.send(raw):
                    break
        except OSError:
            pass
        finally:
            done.set()

    def to_app() -> None:
        try:
            for raw in stdin:
                if _ours(raw, budgets):
                    continue
                sock.sendall(raw)
        except OSError:
            pass
        finally:
            done.set()

    threading.Thread(target=from_app, daemon=True).start()
    threading.Thread(target=to_app, daemon=True).start()
    done.wait()
    with contextlib.suppress(OSError):
        sock.close()
    return 0


def _ours(raw: bytes, budgets: _Budgets) -> bool:
    """A message for `link` itself rather than the app: a question about this machine's spending."""
    if b'"budget?"' not in raw:
        return False
    try:
        message = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(message, dict) or message.get("type") != "budget?":
        return False
    said = message.get("programs")  # an agentlens from before other programs' were counted doesn't say
    budgets.ask(str(message.get("since") or ""), set(map(str, said)) if isinstance(said, list) else {providers.CLAUDE})
    return True


class _Others:
    """Other programs' sessions, with no agentlens running here: those the other machine shows, of the programs this one's
    settings have on, each read as the wall does."""

    def __init__(self, root: Path) -> None:
        self.root, self.opened = root, datetime.now(timezone.utc)
        self.shown: set[str] = set()
        self._readers: dict[str, Any] = {}
        self._found: list[LiveSession] = []
        self._next = 0.0

    def told(self, raw: bytes) -> bool:
        """Whether this line says whose sessions the other machine shows."""
        if b'"shows"' not in raw:
            return False
        try:
            message = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(message, dict) or message.get("type") != "shows":
            return False
        self.shown, self._next = _shown(message), 0.0
        return True

    def sessions(self, now: datetime) -> list[LiveSession]:
        from agentlens import config as config_mod
        from agentlens.live import READ_ONLY_WINDOW, from_reading

        if time.monotonic() < self._next:
            return self._found
        self._next = time.monotonic() + OTHERS_TICK
        config, found = config_mod.load(), []
        for provider in config.others():
            if provider not in self.shown:
                continue
            try:
                if provider not in self._readers:
                    self._readers[provider] = providers.get(provider).reader(config.program(provider), self.root)
                found += [from_reading(r, now=now, watching=self.opened)
                          for r in self._readers[provider].recent(now - READ_ONLY_WINDOW)]
            except RuntimeError:
                found += [s for s in self._found if s.provider == provider]  # as last read
        self._found = found
        return found

    def close(self) -> None:
        for reader in self._readers.values():
            reader.close()


def _alone(stdin: BinaryIO, out: Lines, budgets: _Budgets, root: Path) -> int:
    """No agentlens runs here: read the open sessions as the wall does, every ALONE_TICK seconds."""
    from agentlens import config as config_mod
    from agentlens.live import TranscriptTails, derive, open_sessions, run_by_program

    machine = machine_name()
    out.send({"type": "hello", "protocol": PROTOCOL, "machine": machine, "driving": False})
    stop = threading.Event()
    others = _Others(root)

    def watch() -> None:
        tails, publisher, last_usage, last_error = TranscriptTails(root), Publisher(), None, ""
        hidden = set(config_mod.load().hidden_sessions)
        while not stop.is_set():
            now = datetime.now(timezone.utc)
            try:
                entries = open_sessions()
                sessions = [run_by_program(derive(e, *tails.get(e["sessionId"]), now=now)) for e in entries]
                sessions += others.sessions(now)
                message = publisher.changes({s.session_id: s for s in sessions if s.session_id not in hidden}, {})
                if message is not None and not out.send(message):
                    return
                last_error = ""
            except Exception as e:  # noqa: BLE001 - said once, then tried again
                if str(e) != last_error:
                    last_error = str(e)
                    out.send({"type": "notice", "text": f"Couldn't list the sessions on {machine}: {e}"})
            usage = encode_usage(usage_mod.load_cached(now), None)
            if usage is not None and usage != last_usage:
                last_usage = usage
                out.send(usage)
            stop.wait(ALONE_TICK)

    threading.Thread(target=watch, daemon=True).start()
    try:
        for raw in stdin:
            if not _ours(raw, budgets) and not others.told(raw) and raw.strip():
                out.send({"type": "notice", "text": f"agentlens isn't running on {machine}, so its sessions there "
                                                     "can only be read."})
    except OSError:
        pass
    stop.set()
    others.close()
    return 0
