"""Adapter for Codex sessions, read through Codex's own `codex app-server`.

That's the interface Codex documents for other programs (https://learn.chatgpt.com/docs/app-server). Its session
files under ~/.codex aren't documented, so agentlens leaves them alone, but for how full a
session's context window is and what a task's replies used (codex_used). agentlens keeps one app-server
running while Codex is picked in the settings, and asks it only for what's saved: which sessions there are
(thread/list), the subagents they started (the same), their turns (thread/turns/list) and what was said and done in them
(thread/items/list), and for your plan's limits (account/rateLimits/read). None of these starts a turn, resumes a session or changes one.

The app-server is a program of its own, beside the Codex you work in. It knows what that one has saved, not
what it's doing: every session is "not loaded" to it. So a turn with no end saved yet reads as working, unless
no Codex running now could be at it (codex_programs), and an approval Codex waits on you for can't be seen.
If it ever does say (the session's `status`), that's taken. The Codex a session is in while it's in the background does
(codex_background).

Codex calls the interface experimental, so every field is read defensively: an item or a state agentlens
doesn't know is skipped, never fatal.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agentlens import autopilot, coordinator, providers, session_tools
from agentlens.adapters import Conversation, Reader, codex_programs, codex_used
from agentlens.adapters.claude_transcripts import DETAIL_CHARS, EVENT_LIMIT, ask_you_event, image_marks, short_path
from agentlens.model import (
    AUTOPILOT,
    AWAY,
    DORMANT,
    MODEL,
    TURN_APPROVAL,
    TURN_ENDED,
    TURN_FAILED,
    TURN_NONE,
    TURN_QUESTION,
    TURN_STOPPED,
    TURN_WORKING,
    WAITING_ON_YOU,
    AgentRun,
    Event,
    FileChange,
    Reading,
    Session,
    Span,
)
from agentlens.usage import Window

ANSWER_SECONDS = 20  # how long a request may take before Codex counts as not answering
THREADS = 100  # sessions on the wall at most, the last active first
PAGE = 100
SUBAGENTS = 300  # subagents at most, of all those sessions, the last active first
WALL_TURNS = 50  # of a session's turns, the newest: for its state, and the times of items without their own
AWAY_AFTER = timedelta(hours=2)  # as for Claude Code's: waiting longer than this, you weren't there
STDERR_LINES = 10
PLAN_LIMIT = "codex"  # what Codex calls the plan's own limit, among those it lists by id
STOP_SECONDS = 2  # how long it gets to quit by itself
# The Codex desktop app's package. Its `codex` is in its own folder, which isn't on the PATH.
WINDOWS_PACKAGE = "OpenAI.Codex_"
WINDOWS_PACKAGES = (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel"
                    r"\Repository\Packages")
FIRST_LINE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)", re.M)  # where a diff's first change is, in the new file
# A chat that isn't in a project gets a folder of its own from the Codex app, under the day it began and named
# after the first few letters you typed: Documents\Codex\2026-10-20\fix-the-bu. Those chats share one space, not
# one each named after half a word. Codex doesn't document the folders; should they change, each chat goes by its
# folder's name again, as a session in any other folder does.
CHATS = "Codex chats"
CHAT_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class CodexError(RuntimeError):
    """Codex's sessions can't be read: why, in a sentence for you."""


class Refused(CodexError):
    """Codex turned one request down, and answers others."""


# Codex's program, and talking to it ------------------------------------------------------------


def find_codex() -> str | None:
    """`codex` on the PATH, else the desktop app's own."""
    return shutil.which("codex") or _desktop_codex()


def _desktop_codex() -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    found: list[tuple[tuple[int, ...], str]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_PACKAGES) as packages:
            for i in range(winreg.QueryInfoKey(packages)[0]):
                name = winreg.EnumKey(packages, i)
                if not name.startswith(WINDOWS_PACKAGE):
                    continue
                with winreg.OpenKey(packages, name) as package:
                    folder = str(winreg.QueryValueEx(package, "PackageRootFolder")[0])
                version = tuple(int(n) for n in re.findall(r"\d+", name.split("_")[1]))
                found.append((version, str(Path(folder) / "app" / "resources" / "codex.exe")))
    except OSError:
        pass  # none installed, or Windows keeps them somewhere else now
    return next((program for _, program in sorted(found, reverse=True) if Path(program).is_file()), None)


class AppServer:
    """One running `codex app-server`: requests out and answers in, as JSON lines. Started by the first
    request, and again by the next one if it stopped."""

    experimental = False  # set before the first call: whether it may be asked what Codex calls experimental

    def __init__(self, command: list[str], answer_seconds: float = ANSWER_SECONDS) -> None:
        self.command = command
        self.answer_seconds = answer_seconds
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()  # the wall and History both ask, from threads of their own
        self._answers: dict[int, dict] = {}
        self._arrived = threading.Condition()
        self._said: deque[str] = deque(maxlen=STDERR_LINES)
        self._next = 0
        self._closed = False

    def call(self, method: str, params: dict | None) -> dict:
        """`params`: None for a method that takes none, which then has none sent."""
        with self._lock:
            if self._closed:
                raise CodexError("agentlens stopped reading Codex.")
            if self._process is None or self._process.poll() is not None:
                self._start()
            return self._ask(method, params)

    def close(self) -> None:
        """Stops it. A request under way fails, so this doesn't wait for its answer."""
        self._closed = True
        self._stop()

    def _start(self) -> None:
        self._stop()
        self._said.clear()
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        try:
            # In your home folder, not the one agentlens was started in, whose project settings it would load.
            process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                       cwd=Path.home(), env=dict(os.environ), **flags)
        except OSError as e:
            raise CodexError(f"Couldn't start Codex ({self.command[0]}): {e.strerror or e}.") from e
        self._process = process
        if self._closed:  # while it was starting
            self._stop()
            raise CodexError("agentlens stopped reading Codex.")
        self._answers.clear()
        listener = threading.Thread(target=self._listen, args=(process,), daemon=True)
        listener.start()
        threading.Thread(target=self._read, args=(process, listener), daemon=True).start()
        self._ask("initialize", {"clientInfo": {"name": "agentlens", "title": "agentlens", "version": "1"},
                                 **({"capabilities": {"experimentalApi": True}} if self.experimental else {})})
        self._write(process, {"method": "initialized"})

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()  # it quits when its input ends
            process.wait(STOP_SECONDS)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            process.kill()
        with self._arrived:
            self._arrived.notify_all()

    def _read(self, process: subprocess.Popen, listener: threading.Thread) -> None:
        try:
            for raw in process.stdout:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                # Only answers: what it tells everyone, and asks of a program that runs turns, isn't for agentlens.
                if isinstance(message, dict) and "method" not in message and isinstance(message.get("id"), int):
                    with self._arrived:
                        self._answers[message["id"]] = message
                        self._arrived.notify_all()
        except (OSError, ValueError):
            pass  # closed under it
        # Its output ends a moment before it does: once it's gone, and what it said of why is in, whoever waits
        # for an answer hears at once that there won't be one.
        try:
            process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        listener.join(STOP_SECONDS)
        with self._arrived:
            self._arrived.notify_all()

    def _listen(self, process: subprocess.Popen) -> None:
        try:
            for said in process.stderr:
                self._said.append(said.strip())
        except (OSError, ValueError):
            pass

    @staticmethod
    def _write(process: subprocess.Popen, message: dict) -> None:
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
        except (OSError, ValueError) as e:
            raise CodexError("Codex stopped.") from e

    def _ask(self, method: str, params: dict | None) -> dict:
        process = self._process
        if process is None:
            raise CodexError("Codex stopped.")
        self._next += 1
        wanted = self._next
        self._write(process, {"id": wanted, "method": method, **({} if params is None else {"params": params})})
        with self._arrived:
            self._arrived.wait_for(lambda: wanted in self._answers or process.poll() is not None,
                                   self.answer_seconds)
            answer = self._answers.pop(wanted, None)
        if answer is None:
            if process.poll() is None:
                self._stop()  # hung: the next request starts another
                raise CodexError(f"Codex didn't answer within {self.answer_seconds:g} seconds.")
            said = next((line for line in reversed(self._said) if line), "")
            raise CodexError(f"Codex stopped{': ' + said[:200] if said else ''}.")
        if isinstance(error := answer.get("error"), dict):
            raise Refused(f"Codex couldn't do {method}: {str(error.get('message') or 'no reason given')[:200]}")
        result = answer.get("result")
        return result if isinstance(result, dict) else {}


# Its sessions ----------------------------------------------------------------------------------


class Codex(Reader):
    """Codex's saved sessions, as agentlens's. Only the ones that changed are read again."""

    passes_on = True

    def __init__(self, program: str | None = None, connect: Callable[[list[str]], Any] = AppServer) -> None:
        """`program`: the codex to run, if not the one found. `connect`: what talks to it."""
        self.program = program
        self._connect = connect
        self._server: Any = None
        self._starting = threading.Lock()  # the wall and History both ask, and share one server
        self._closed = False
        self._read: dict[str, tuple[tuple, Reading]] = {}
        self._subagents: dict[str, tuple[Any, AgentRun]] = {}  # by thread, with when Codex last saved of it

    def close(self) -> None:
        with self._starting:
            self._closed = True
        if self._server is not None:
            self._server.close()

    def recent(self, since: datetime) -> list[Reading]:
        from agentlens.adapters import codex_background  # which takes this module's errors

        found, kept = [], {}
        started, left = self._started(since), codex_background.statuses()
        for thread in self._threads(since, THREADS):
            thread_id = str(thread["id"])
            if thread_id in left:
                thread = {**thread, "status": left[thread_id]}
            agents = _tree(thread_id, started)
            stamp = (thread_id in left, tuple((a["id"], a.get("updatedAt")) for a in agents), thread.get("updatedAt"),
                     thread.get("recencyAt"), thread.get("name"), thread.get("model"), thread.get("reasoningEffort"),
                     json.dumps(thread.get("status"), sort_keys=True))
            before = self._read.get(thread_id)
            at_work = before is not None and any(a.finished is False for a in before[1].session.subagents)
            if before is not None and before[0] == stamp and before[1].turn != TURN_WORKING and not at_work:
                kept[thread_id] = before
            else:
                try:
                    kept[thread_id] = (stamp, replace(self._reading(thread, agents), background=thread_id in left))
                except Refused:
                    if before is None:
                        continue  # this one can't be read; the others can
                    kept[thread_id] = before
            found.append(kept[thread_id][1])
        self._read = kept
        here = {str(a["id"]) for a in started}
        self._subagents = {k: v for k, v in self._subagents.items() if k in here}
        return found

    def sessions(self, since: datetime | None = None) -> Iterator[Session]:
        started = None
        for thread in self._threads(since, None):
            if started is None:
                started = self._started(since)
            try:
                turns = self._pages("thread/turns/list", {"threadId": thread["id"], "itemsView": "full",
                                                          "sortDirection": "asc"})
                made = self._made(thread, turns)
                self._give_agents(made, _tree(str(thread["id"]), started))
                yield made.session
            except Refused:
                continue  # this one can't be read; the others can

    def whole(self, since: datetime, skip: Callable[[str], bool] = lambda cwd: False) -> Iterator[Conversation]:
        for thread in self._threads(since, None):
            if skip(str(thread.get("cwd") or "")):
                continue
            try:
                turns = self._pages("thread/turns/list", {"threadId": thread["id"], "itemsView": "full",
                                                          "sortDirection": "asc"})
                read = reading(thread, turns, most=None)
                yield Conversation(read.session.id, read.session.cwd, read.feed)
            except (Refused, TypeError, ValueError, KeyError, AttributeError):
                continue  # this one can't be read, or is laid out in a way agentlens doesn't know

    def pass_on(self, native_id: str, text: str) -> None:
        """Into the session's queue, which Codex keeps for each: the Codex that has it open starts a turn on it once it's
        between turns, and with none, the next one to open it does (seen with 0.180.0-alpha.5.1)."""
        server = self._connect([self._found(), "app-server"])  # its own: the other one asks nothing experimental
        server.experimental = True
        try:
            server.call("thread/queue/add", {"threadId": native_id, "clientUserMessageId": str(uuid.uuid4()),
                                             "input": [{"type": "text", "text": text, "text_elements": []}]})
        finally:
            server.close()

    def replies(self, native_id: str) -> list[tuple[datetime | None, str]]:
        thread = self._call("thread/read", {"threadId": native_id}).get("thread")
        if not isinstance(thread, dict) or not thread.get("id"):
            raise Refused("Codex didn't give that session.")
        turns = self._pages("thread/turns/list", {"threadId": native_id, "itemsView": "full", "sortDirection": "asc"})
        try:
            return [(e.at, e.detail or e.text) for e in reading(thread, turns, most=None).feed if e.kind == "claude"]
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            raise Refused(f"agentlens couldn't read one of Codex's sessions: {type(e).__name__}") from e

    def conversation(self, thread_id: str) -> Reading:
        thread = self._call("thread/read", {"threadId": thread_id}).get("thread")
        if not isinstance(thread, dict) or not thread.get("id"):
            raise Refused("Codex didn't give that session.")
        return self._reading(thread, _tree(thread_id, self._started(_seconds(thread.get("createdAt")))))

    def limits(self) -> tuple[list[Window], list[str]]:
        """Your Codex plan's limits, as Codex has them of OpenAI, and what else it says of your plan. It asks with
        your own sign-in, which agentlens never sees; no session and no turn is needed for it."""
        return plan_limits(self._call("account/rateLimits/read", None))

    def models(self) -> list[str]:
        """Those Codex's own picker has for you, its default first. No session and no turn is needed for it."""
        rows = [m for m in self._pages("model/list", {}) if m.get("model") and not m.get("hidden")]
        return [str(m["model"]) for m in sorted(rows, key=lambda m: not m.get("isDefault"))]

    def _call(self, method: str, params: dict | None) -> dict:
        with self._starting:
            if self._closed:
                raise CodexError("agentlens stopped reading Codex.")
            if self._server is None:
                self._server = self._connect([self._found(), "app-server"])
        return self._server.call(method, params)

    def _found(self) -> str:
        if (program := self.program or find_codex()) is None:
            raise CodexError("Codex isn't installed where agentlens looks (your PATH, and on Windows the "
                             "desktop app). Its program can be set under Codex in the settings.")
        return program

    def _pages(self, method: str, params: dict, most: int | None = None) -> list[dict]:
        rows: list[dict] = []
        cursor = None
        while True:
            limit = PAGE if most is None else min(PAGE, most - len(rows))
            result = self._call(method, {**params, "limit": limit, **({"cursor": cursor} if cursor else {})})
            page = _rows(result)
            rows += page
            cursor = result.get("nextCursor")
            if not cursor or not page or (most is not None and len(rows) >= most):
                return rows

    def _started(self, since: datetime | None) -> list[dict]:
        """The subagents your sessions started, those last active since then."""
        try:
            return list(self._threads(since, SUBAGENTS, {"sourceKinds": ["subAgentThreadSpawn"]}))
        except Refused:
            return []  # a Codex that doesn't list them: the sessions still show

    def _agent(self, thread: dict) -> AgentRun | None:
        """One subagent, for the map. Read again only once Codex has saved more of it, or while it's at work."""
        key, stamp = str(thread["id"]), thread.get("updatedAt")
        before = self._subagents.get(key)
        if before is not None and before[0] == stamp and before[1].finished:
            return before[1]
        try:
            turns = self._pages("thread/turns/list", {"threadId": key, "itemsView": "notLoaded",
                                                      "sortDirection": "desc"}, WALL_TURNS)
            entries = self._pages("thread/items/list", {"threadId": key, "sortDirection": "desc"}, EVENT_LIMIT)
            run = _as_agent(thread, self._made(thread, turns[::-1], entries[::-1]))
        except Refused:
            return before[1] if before is not None else None
        self._subagents[key] = (stamp, run)
        return run

    def _threads(self, since: datetime | None, most: int | None, which: dict | None = None) -> Iterator[dict]:
        """The sessions you talk to (not the ones Codex starts for itself, or that a script ran), or with `which` those
        it says, the last active first."""
        cursor, count = None, 0
        while True:
            result = self._call("thread/list", {"limit": PAGE, "sortKey": "updated_at", "sortDirection": "desc",
                                                **(which or {}), **({"cursor": cursor} if cursor else {})})
            page = [t for t in _rows(result) if t.get("id")]
            for thread in page:
                updated = _seconds(thread.get("updatedAt"))
                if since is not None and updated is not None and updated < since:
                    return
                yield thread
                count += 1
                if most is not None and count >= most:
                    return
            cursor = result.get("nextCursor")
            if not cursor or not page:
                return

    def _reading(self, thread: dict, agents: list[dict] | None = None) -> Reading:
        turns = self._pages("thread/turns/list", {"threadId": thread["id"], "itemsView": "notLoaded",
                                                  "sortDirection": "desc"}, WALL_TURNS)
        entries = self._pages("thread/items/list", {"threadId": thread["id"], "sortDirection": "desc"}, EVENT_LIMIT)
        made = self._made(thread, turns[::-1], entries[::-1])
        self._give_agents(made, agents or [])
        if (fill := codex_used.context(thread.get("path"))) is not None:
            made.session.main.context_tokens, made.session.main.context_window = fill
        return made

    def _give_agents(self, made: Reading, agents: list[dict]) -> None:
        runs = {str(a["id"]): run for a in agents if (run := self._agent(a)) is not None}
        for agent in agents:
            if (run := runs.get(str(agent["id"]))) is not None:
                # Each by its own id as the call that started it: Codex's item for that isn't among the last ones read.
                runs.get(_parent(agent), made.session.main).agent_calls[run.launched_by or ""] = bool(run.finished)
        made.session.subagents = list(runs.values())

    @staticmethod
    def _made(thread: dict, turns: list[dict], entries: list[dict] | None = None) -> Reading:
        try:
            return reading(thread, turns, entries, codex_programs.may_be_running)
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            # Laid out in a way agentlens doesn't know, as another version of Codex might: the others still show.
            raise Refused(f"agentlens couldn't read one of Codex's sessions: {type(e).__name__}") from e


def _parent(thread: dict) -> str:
    """The thread that started this subagent; "" if it isn't one."""
    return str(thread.get("parentThreadId") or "")


def _tree(thread_id: str, started: list[dict]) -> list[dict]:
    """The subagents a session started, and those they did, of all there are."""
    found, by = [], {thread_id}
    while more := [a for a in started if _parent(a) in by and a not in found]:
        found += more
        by = {str(a["id"]) for a in more}
    return found


def _as_agent(thread: dict, read: Reading) -> AgentRun:
    """A subagent's thread as the map has it: what it was told to do, by the role and the name Codex gave it."""
    run = read.session.main
    run.id = run.launched_by = str(thread["id"])
    nickname, role = str(thread.get("agentNickname") or ""), str(thread.get("agentRole") or "")
    run.agent_type = role or nickname
    told = _line(str(thread.get("preview") or ""), 80)
    run.description = told or nickname or "subagent"
    run.background = True  # Codex's go on while the session that started them does
    run.spans = [replace(s, kind=DORMANT) if s.kind in (WAITING_ON_YOU, AWAY) else s for s in run.spans]
    run.finished = read.turn not in (TURN_WORKING, TURN_APPROVAL, TURN_QUESTION, TURN_NONE)
    return run


def _rows(result: dict) -> list[dict]:
    """What one page of an answer lists."""
    data = result.get("data")
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


# Your plan's limits ----------------------------------------------------------------------------


def plan_limits(answer: dict) -> tuple[list[Window], list[str]]:
    """The limits account/rateLimits/read gives: the plan's own (`rateLimits`), then any beside it, as some models
    have (`rateLimitsByLimitId`). Refused if it has none agentlens knows the layout of: not known isn't none used."""
    by_id = answer.get("rateLimitsByLimitId")
    by_id = {str(k): v for k, v in by_id.items() if isinstance(v, dict)} if isinstance(by_id, dict) else {}
    main = answer.get("rateLimits")
    main = main if isinstance(main, dict) else by_id.get(PLAN_LIMIT)
    if main is None:
        raise Refused("Codex didn't give your plan's limits in a way agentlens knows.")
    windows = _limit_windows(main, "")
    for limit_id, snapshot in by_id.items():
        if limit_id not in (PLAN_LIMIT, str(main.get("limitId") or PLAN_LIMIT)):
            windows += _limit_windows(snapshot, limit_id)
    notes = []
    if plan := str(main.get("planType") or ""):
        notes.append(f"Plan: {plan.replace('_', ' ')}")
    if reached := str(main.get("rateLimitReachedType") or ""):
        notes.append(f"Codex says: {reached.replace('_', ' ')}")
    credits = main.get("credits")
    if isinstance(credits, dict) and credits.get("hasCredits"):
        notes.append("Credits: " + ("unlimited" if credits.get("unlimited") else str(credits.get("balance") or "some")))
    return windows, notes


def limits_changed(snapshot: Any) -> list[Window]:
    """The windows an account/rateLimits/updated notification has: those of one limit, and only what changed."""
    if not isinstance(snapshot, dict):
        return []
    limit_id = str(snapshot.get("limitId") or PLAN_LIMIT)
    return _limit_windows(snapshot, "" if limit_id == PLAN_LIMIT else limit_id)


def _limit_windows(snapshot: dict, extra: str) -> list[Window]:
    """`extra`: the limit's id, for one beside the plan's own. A window without its percentage is left out."""
    found = []
    for slot in ("primary", "secondary"):
        window = snapshot.get(slot)
        percent = window.get("usedPercent") if isinstance(window, dict) else None
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            continue
        key, label = _window_name(window.get("windowDurationMins"), slot)
        if extra:
            key, label = f"{extra}:{key}", f"{label} ({snapshot.get('limitName') or extra})"
        used = max(0.0, min(1.0, percent / 100))
        found.append(Window(key, used, _seconds(window.get("resetsAt")), status="rejected" if used >= 1 else "allowed",
                            label=label))
    return found


def _window_name(minutes: Any, slot: str) -> tuple[str, str]:
    """What a window is called, by how long it is: which of the two Codex lists it as doesn't say."""
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return slot, "Limit" if slot == "primary" else "Second limit"
    minutes = round(minutes)
    if abs(minutes - 5 * 60) <= 5:
        return "five_hour", "Session"
    if abs(minutes - 7 * 24 * 60) <= 60:
        return "seven_day", "Week"
    long = (f"{minutes // 1440} days" if minutes % 1440 == 0 else f"{minutes // 60} hours" if minutes % 60 == 0
            else f"{minutes} minutes")
    return f"minutes_{minutes}", long


# Codex's records as agentlens's ----------------------------------------------------------------


def reading(thread: dict, turns: list[dict], entries: list[dict] | None = None,
            may_be_running: Callable[[datetime | None], bool] = lambda began: True,
            most: int | None = EVENT_LIMIT) -> Reading:
    """A session from what Codex gives of it: the thread, its turns, oldest first, and its items with their
    times (thread/items/list), or none to take them from the turns. `may_be_running`: whether a turn that began
    then, with no end saved, could still be under way. `most`: how much of the conversation's end, None for all."""
    created = _seconds(thread.get("createdAt")) or datetime.fromtimestamp(0, timezone.utc)
    updated = _seconds(thread.get("updatedAt")) or created
    turns = [t for t in turns if isinstance(t, dict)]
    began = {str(t.get("id")): _seconds(t.get("startedAt")) for t in turns}
    if entries is None:
        entries = [{"item": item, "turnId": t.get("id")} for t in turns for item in t.get("items") or []]
    cwd = str(thread.get("cwd") or "")
    chat = chat_folder(cwd)
    main = AgentRun("main", "main", "", False, created, max(created, updated))
    session = Session(
        id=providers.key(providers.CODEX, str(thread["id"])),
        project=CHATS if chat else Path(cwd.replace("\\", "/")).name or cwd, title=_title(thread),
        entrypoint=_source(thread.get("source")), version=str(thread.get("cliVersion") or ""), main=main, cwd=cwd,
        name=str(thread.get("name") or ""), provider=providers.CODEX)
    if model := str(thread.get("model") or ""):
        main.models.add(model)
        main.last_model = model
    main.last_effort, main.effort_at = str(thread.get("reasoningEffort") or ""), updated
    feed: list[Event] = []
    for entry in entries:
        item = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(item, dict):
            continue
        at = (_milliseconds(entry.get("startedAtMs")) or _milliseconds(entry.get("completedAtMs"))
              or began.get(str(entry.get("turnId"))) or updated)
        _take(item, at, session, feed)
    _spend(main, turns)
    turn, turn_at, error = _turn(thread.get("status"), turns, updated, may_be_running)
    return Reading(session, feed[-most:] if most else feed, turn, turn_at, error, place=CHATS if chat else "")


def chat_folder(cwd: str) -> bool:
    """Whether it's the folder the Codex app made for a chat that isn't in a project: Codex/<day>/<chat>."""
    parts = [part for part in re.split(r"[\\/]+", cwd) if part]
    return len(parts) >= 3 and parts[-3].lower() == "codex" and bool(CHAT_DAY.fullmatch(parts[-2]))


def _take(item: dict, at: datetime, session: Session, feed: list[Event]) -> None:
    """One item of a session: what it shows in the conversation, and what it counts as. One of a kind
    agentlens doesn't know, or that isn't for reading (Codex's reasoning, a hook's prompt), is left out."""
    kind, main = item.get("type"), session.main
    if kind == "userMessage":
        body = _said(item.get("content"))
        session.human_prompts.append(at)
        # One agentlens sent there, which the conversation keeps with its note: whose it was, as in the pane.
        if (piloted := autopilot.said_by_it(body)) is not None:
            tag, body = AUTOPILOT, piloted
        else:
            tag, body = coordinator.said_by_it(body) or ("", body)
        feed.append(Event(at, "you", _line(body), body, tag=tag))
    elif (question := asked_you(item, at)) is not None:
        feed.append(question)
    elif kind in ("agentMessage", "plan"):
        body = str(item.get("text") or "")
        if body.strip():
            main.final_chars = len(body)
            feed.append(Event(at, "claude" if kind == "agentMessage" else "plan", _line(body), body))
    elif kind == "contextCompaction":
        session.compactions += 1
        feed.append(Event(at, "compact", "context compacted"))
    elif kind == "enteredReviewMode":
        feed.append(Event(at, "notice", "review started"))
    elif kind == "exitedReviewMode":
        feed.append(Event(at, "notice", "review finished"))
    elif kind == "fileChange":
        _changed(item, at, session, feed)
    elif (tool := _tool(item, session.cwd)) is not None:
        name, what = tool
        main.tool_calls[name] += 1
        main.last_tool = name
        feed.append(Event(at, "tool", f"{name}: {what}" if what else name))
        if failed := _failed(item):
            feed.append(Event(at, "error", _line(failed), failed[:DETAIL_CHARS]))


def asked_you(item: dict, at: datetime) -> Event | None:
    """What a goal's lead asked you with its ask_you tool, as its question; None for anything else."""
    if (item.get("type"), item.get("server"), item.get("tool")) != ("mcpToolCall", session_tools.OUTSIDE, coordinator.ASK_YOU):
        return None
    given = item.get("arguments")
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            return None
    return ask_you_event(at, given) if isinstance(given, dict) else None


def _tool(item: dict, cwd: str) -> tuple[str, str] | None:
    """What a tool call is called, and what it was on."""
    kind = item.get("type")
    if kind == "commandExecution":
        # What it ran, without the shell Codex started for it, where Codex says it apart.
        actions = [a for a in item.get("commandActions") or [] if isinstance(a, dict) and a.get("command")]
        return "Shell", _line(str(actions[0]["command"] if len(actions) == 1 else item.get("command") or ""))
    if kind == "mcpToolCall":
        return f"{item.get('server') or 'mcp'}.{item.get('tool') or '?'}", ""
    if kind == "dynamicToolCall":
        return str(item.get("tool") or "Tool"), ""
    if kind == "functionCallOutput":
        return str(item.get("name") or "Tool"), ""
    if kind == "webSearch":
        return "Web search", _line(str(item.get("query") or ""))
    if kind == "imageView":
        return "View image", short_path(str(item.get("path") or ""), cwd)
    if kind == "imageGeneration":
        return "Make image", ""
    if kind == "collabAgentToolCall":
        return "Agent", _line(str(item.get("prompt") or ""))
    return None


def _failed(item: dict) -> str:
    """What a tool call that failed says of it; empty if it didn't."""
    if item.get("status") == "declined":
        return "You didn't allow it"
    code = item.get("exitCode")
    if item.get("status") != "failed" and not (isinstance(code, int) and code):
        return ""
    error = item.get("error")
    said = (error.get("message") if isinstance(error, dict) else error) or item.get("aggregatedOutput")
    return str(said or (f"exit code {code}" if isinstance(code, int) else "it failed"))


def _changed(item: dict, at: datetime, session: Session, feed: list[Event]) -> None:
    done = item.get("status") not in ("failed", "declined")
    for change in item.get("changes") or []:
        path = str(change.get("path") or "") if isinstance(change, dict) else ""
        if not path:
            continue
        kind = change.get("kind")
        kind = kind.get("type") if isinstance(kind, dict) else kind
        name = {"add": "Write", "delete": "Delete"}.get(str(kind), "Edit")
        session.main.tool_calls[name] += 1
        session.main.last_tool = name
        feed.append(Event(at, "tool", f"{name}: {short_path(path, session.cwd)}"))
        if not done or kind == "delete":
            continue  # a deleted file isn't there to open
        key = path.replace("\\", "/").lower()
        before = session.main.files_changed.get(key)
        first = FIRST_LINE.search(str(change.get("diff") or ""))
        session.main.files_changed[key] = FileChange(path, at, int(first[1]) if first else None,
                                                     (before.edits if before else 0) + 1)
    if not done:
        feed.append(Event(at, "error", _failed(item) or "the change failed"))


def _spend(main: AgentRun, turns: list[dict]) -> None:
    """Where its time went: each turn is work, and between two it waited on you."""
    ended = None
    for turn in turns:
        start, end = _seconds(turn.get("startedAt")), _seconds(turn.get("completedAt"))
        if start is None:
            continue
        if ended is not None and start > ended:
            main.spans.append(Span(AWAY if start - ended > AWAY_AFTER else WAITING_ON_YOU, ended, start))
        if end is not None and end >= start:
            main.spans.append(Span(MODEL, start, end))
        ended = end if end is not None else start


def _turn(status: Any, turns: list[dict], updated: datetime,
          may_be_running: Callable[[datetime | None], bool]) -> tuple[str, datetime | None, str]:
    """How its newest turn stands, since when, and what went wrong in it."""
    last = turns[-1] if turns else {}
    began, ended = _seconds(last.get("startedAt")), _seconds(last.get("completedAt"))
    status = status if isinstance(status, dict) else {}
    if status.get("type") == "active":  # it knows: the session is its own
        flags = status.get("activeFlags") or []
        waits = (TURN_APPROVAL if "waitingOnApproval" in flags else
                 TURN_QUESTION if "waitingOnUserInput" in flags else TURN_WORKING)
        return waits, updated if waits != TURN_WORKING else began or updated, ""
    if not last:
        return TURN_NONE, updated, ""
    state = last.get("status")
    if state == "failed":
        error = last.get("error")
        return TURN_FAILED, ended or updated, _line(str(error.get("message") or "") if isinstance(error, dict) else "")
    if ended is None and state in ("inProgress", "interrupted"):
        # One you stopped has an end. Without one, the Codex that runs it hasn't saved that it ended, or
        # it was cut off, as by a restart of the computer, and never will.
        if not may_be_running(began):
            return TURN_STOPPED, updated, ""
        return TURN_WORKING, began or updated, ""
    if state == "interrupted":
        return TURN_STOPPED, ended, ""
    if state == "completed":
        return TURN_ENDED, ended or updated, ""
    return TURN_NONE, updated, ""  # a state agentlens doesn't know


def _title(thread: dict) -> str:
    """Its name in Codex, else the first line of your first message, as Codex lists it."""
    name = str(thread.get("name") or "").strip() or str(thread.get("preview") or "").strip()
    return _line(name, 80) or "(untitled)"


def _source(source: Any) -> str:
    """Where it was started, as Codex says: "cli", "vscode" (its desktop app too)."""
    if isinstance(source, dict):
        return str(source.get("custom") or next(iter(source), "codex"))
    return str(source or "codex")


def _said(content: Any) -> str:
    parts = [part for part in content or [] if isinstance(part, dict)] if isinstance(content, list) else []
    images = sum(1 for part in parts if "image" in str(part.get("type") or "").lower())
    words = "\n".join(str(part["text"]) for part in parts if part.get("type") == "text" and part.get("text"))
    return f"{image_marks(images)} {words}".strip()


def _line(text: str, limit: int = 240) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _seconds(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _milliseconds(value: Any) -> datetime | None:
    return _seconds(value / 1000) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
