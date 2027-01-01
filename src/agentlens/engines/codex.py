"""Codex's engine: your own `codex app-server`, one for each pane, running the session (experimental).

The app-server is the interface Codex documents for programs that run its sessions (its editor extension and desktop
app use it): thread/start or thread/resume, then turn/start for each message, which goes into the turn under way if
there is one, and turn/interrupt. What it does comes back as notifications (a turn starting and ending, each item of
it, the reply as it's written), and what it waits on you for as requests: running a command, changing files, more
permissions, a question. Those become what the session asks you (DrivenSession.asks), as Claude Code's do.

It runs Codex as you set it up: its config, sign-in, approval rules and sandbox are your ~/.codex's. agentlens
passes no credentials and changes none of it.

The Codex app runs its own app-server, so agentlens can't tell whether the app has a chat open. A chat whose last
turn has no end saved is running somewhere else right now, so it isn't continued here. Any other is, and the pane
says once that the Codex app shows what happens here only once you open the chat there again.

Codex calls the interface experimental, so what it says is read defensively: what agentlens doesn't know is skipped.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentlens import providers, session_tools
from agentlens.adapters.claude_transcripts import DETAIL_CHARS, question_event, short_path
from agentlens.adapters import codex as adapter, codex_programs
from agentlens.adapters.codex import CodexError, Refused, _failed, _line, _said, _tool, asked_you
from agentlens.engines import Answer, ConversationGone, Engine, codex_reads, codex_stop
from agentlens.model import Event

if TYPE_CHECKING:
    from agentlens.clipboard import PastedImage
    from agentlens.driver import DrivenSession

ANSWER_SECONDS = 60  # how long a request may take: resuming a long session loads it whole
STOP_SECONDS = 2  # how long it gets to quit by itself
TOOLS_START_SECONDS = 30  # how long Codex gives agentlens's tools to start, on a busy computer too
TOOL_SECONDS = 120  # and a call of one: starting another session takes a while
LINE_BYTES = 64 * 1024 * 1024  # the longest line read: an item can carry a command's whole output
# Said many times a second, and of no use to a pane: left out, if this Codex lets a program say so.
NOT_WANTED = ["item/commandExecution/outputDelta", "item/fileChange/outputDelta", "item/reasoning/textDelta",
              "item/reasoning/summaryTextDelta", "item/reasoning/summaryPartAdded", "process/outputDelta",
              "command/exec/outputDelta", "thread/sample/textDelta", "rawResponseItem/completed",
              "rawResponse/completed"]
NOT_FOUND = ("Codex isn't installed where agentlens looks (your PATH, and on Windows the desktop app). Its program "
             "can be set under Codex in the settings.")
OPEN_ELSEWHERE = ("another Codex has this session open (its app, say), and only one can write to it at a time. Quit "
                  "that Codex, its icon by the clock too, and continue the session here.")
WAITS = ("Another Codex has this session open (its app, say), and only one can write to it at a time. Quit that Codex, "
         "its icon by the clock too, and your message goes by itself. Stop the turn here to stop waiting.")
WAITING_FOR_IT = "waiting for the other Codex to close"
GAVE_UP = "you stopped waiting for the other Codex to close, so your message wasn't sent."
NOTHING_SAVED = ("no rollout found", "thread not loaded")  # Codex 0.180's, for a session it has nothing of
HAS_A_WRITER = "already has an active writer"  # Codex 0.179's words for a session another Codex has open
AGAIN_SECONDS = 2.0  # how often it's asked for again
CONTINUED = ("Continued here. If the Codex app has this chat open, it shows what happens here only once you open the "
             "chat there again. Use one at a time.")
DENIED = "You didn't allow it"
# Codex records a turn stopped after a tool that ends it as one the user interrupted, and that tool as cut short.
ENDED_BY = ("agentlens ended that turn, not the user, as {tool} does: it had gone through, whatever its result says here. "
            "Don't call it again for that.")
# Before what a session is told anew when it's continued. A session's log is searched for it: keep its words.
TOLD_NOW = ("These instructions from agentlens replace the ones it gave you earlier in this conversation. Where they "
            "differ, go by these, whatever your earlier replies looked like.\n\n")


def _told_last(log: Path, told: str) -> bool:
    """Whether `told` is what the session was told last, by its log. One that can't be read counts as told, or it
    would be told again each time."""
    last = False
    try:
        with log.open("rb") as lines:
            for raw in lines:
                if b'"developer"' not in raw:
                    continue
                try:
                    payload = json.loads(raw).get("payload")
                except (ValueError, AttributeError):
                    continue
                if not isinstance(payload, dict) or payload.get("role") != "developer":
                    continue
                for part in payload.get("content") or []:
                    text = str(part.get("text") or "") if isinstance(part, dict) else ""
                    if text == told or text.startswith(TOLD_NOW):
                        last = text.removeprefix(TOLD_NOW) == told
    except OSError:
        return True
    return last


@dataclass
class Said:
    """One thing the app-server said that wasn't an answer: a notification, or a request of its own (`id`) that
    waits for agentlens's answer."""

    client: AppServerClient
    method: str
    params: dict = field(default_factory=dict)
    id: Any = None


class AppServerClient:
    """One running `codex app-server` for one pane: requests out and answers in, as JSON lines, and what it says
    and asks besides, in order."""

    def __init__(self, command: list[str], cwd: str, on_stderr: Callable[[str], None] = lambda line: None) -> None:
        self.command, self.cwd, self.on_stderr = command, cwd, on_stderr
        self.env: dict[str, str] = {}  # beside agentlens's own environment
        self.thread_id = ""  # the session it runs
        self.turn_id = ""  # the turn under way, if one is
        self._process: asyncio.subprocess.Process | None = None
        self._next = 0
        self._waiting: dict[int, asyncio.Future] = {}
        self._said: asyncio.Queue[Said | None] = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []
        self._last_said = ""  # on stderr, to say why it stopped
        self._ended = False

    async def start(self) -> None:
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        cwd = self.cwd if Path(self.cwd).is_dir() else str(Path.home())
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=cwd, limit=LINE_BYTES,
                env={**os.environ, **self.env} if self.env else None, **flags)
        except OSError as e:
            raise CodexError(f"Couldn't start Codex ({self.command[0]}): {e.strerror or e}.") from e
        self._tasks = [asyncio.ensure_future(self._read()), asyncio.ensure_future(self._listen())]
        await self.request("initialize", {
            "clientInfo": {"name": "agentlens", "title": "agentlens", "version": "1"},
            "capabilities": {"experimentalApi": False, "requestAttestation": False,
                             "optOutNotificationMethods": NOT_WANTED}})
        await self._write({"method": "initialized"})

    async def request(self, method: str, params: dict, seconds: float = ANSWER_SECONDS) -> dict:
        if self._process is None or self._ended:
            raise CodexError(self._why())
        self._next += 1
        wanted = self._next
        future = asyncio.get_running_loop().create_future()
        self._waiting[wanted] = future
        await self._write({"id": wanted, "method": method, "params": params})
        try:
            answer = await asyncio.wait_for(future, seconds)
        except asyncio.TimeoutError:
            raise CodexError(f"Codex didn't answer within {seconds:g} seconds.") from None
        finally:
            self._waiting.pop(wanted, None)
        if isinstance(error := answer.get("error"), dict):
            raise Refused(f"Codex couldn't do {method}: {str(error.get('message') or 'no reason given')[:200]}")
        result = answer.get("result")
        return result if isinstance(result, dict) else {}

    async def respond(self, request_id: Any, result: dict | None = None, error: str = "") -> None:
        """Answer one of its requests: with `result`, or as one agentlens doesn't take."""
        answer = {"id": request_id, "error": {"code": -32601, "message": error}} if error else \
            {"id": request_id, "result": result or {}}
        try:
            await self._write(answer)
        except CodexError:
            pass  # it stopped: nothing waits for this any more

    async def said(self) -> AsyncIterator[Said]:
        while (said := await self._said.get()) is not None:
            yield said
        if self._last_said and not self._closing:
            raise CodexError(self._why())

    _closing = False

    async def close(self) -> None:
        self._closing = True
        process = self._process
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()  # it quits when its input ends
            await asyncio.wait_for(process.wait(), STOP_SECONDS)
        except (OSError, asyncio.TimeoutError):
            try:
                process.kill()
                await asyncio.wait_for(process.wait(), STOP_SECONDS)
            except (OSError, asyncio.TimeoutError):
                pass
        if self._tasks:  # its pipes read to their end, so none is left open for later
            await asyncio.wait(self._tasks, timeout=STOP_SECONDS)

    def _why(self) -> str:
        return f"Codex stopped{': ' + self._last_said[:200] if self._last_said else ''}."

    async def _write(self, message: dict) -> None:
        process = self._process
        if process is None or process.stdin is None or self._ended:
            raise CodexError(self._why())
        try:
            process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            await process.stdin.drain()
        except (OSError, RuntimeError, ValueError) as e:
            raise CodexError(self._why()) from e

    async def _read(self) -> None:
        process = self._process
        try:
            while raw := await process.stdout.readline():
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if isinstance(message.get("method"), str):
                    params = message.get("params") if isinstance(message.get("params"), dict) else {}
                    thread = params.get("threadId")
                    if thread and self.thread_id and thread != self.thread_id:
                        continue  # another session's: not this pane's
                    self._said.put_nowait(Said(self, message["method"], params, message.get("id")))
                elif (future := self._waiting.get(message.get("id"))) is not None and not future.done():
                    future.set_result(message)
        except (OSError, ValueError, asyncio.LimitOverrunError) as e:
            self._last_said = self._last_said or str(e)
        finally:
            self._ended = True
            try:
                await asyncio.wait_for(process.wait(), STOP_SECONDS)
            except asyncio.TimeoutError:
                pass
            if len(self._tasks) > 1:
                await asyncio.wait([self._tasks[1]], timeout=STOP_SECONDS)
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(CodexError(self._why()))
            self._said.put_nowait(None)

    async def _listen(self) -> None:
        try:
            while raw := await self._process.stderr.readline():
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._last_said = line
                    self.on_stderr(line)
        except (OSError, ValueError):
            pass


def _how_long(ms: Any) -> str:
    seconds = max(0, int(ms or 0) // 1000) if isinstance(ms, (int, float)) else 0
    return f"{seconds // 60}m" if seconds >= 120 else f"{seconds}s"


def _image(image: PastedImage) -> dict:
    return {"type": "image", "url": f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"}


class CodexEngine(Engine):
    provider = providers.CODEX

    def __init__(self, program: str | None = None, client_factory: Callable[..., Any] | None = None) -> None:
        """`program`: the codex to run, if not the one found. `client_factory`: what talks to it (tests' stand-ins)."""
        self.program = program
        self.client_factory = client_factory or AppServerClient
        self._changes: dict[str, list[str]] = {}  # the files each change under way is to, for asking you
        self._asking: dict[Any, asyncio.Task] = {}  # what it asked, by its request id, until you've answered
        self._one_at_a_time = asyncio.Lock()  # a pane asks you one thing at once
        self._output_before: int | None = None  # its output tokens before this turn
        self._told_continued = False
        self._allowed: set[str] = set()  # the calls you've allowed at the stop, by id, for Codex's own asking after
        self._stops: dict[asyncio.Task, str] = {}  # the calls stopped for you now, each with its turn's id
        # Your messages and agentlens's that Codex hasn't said it read, each with its turn's id once that's known: a turn
        # stopped after a tool that ends it loses them, so they go again.
        self._unread: list[list] = []
        self._ended_by = ""  # the tool that ends the turn under way, called: what it says after that isn't shown
        self._ending: asyncio.Task | None = None  # stopping a turn so, or what follows
        self._waits: asyncio.Event | None = None  # while it waits for another Codex to let go: set, it gives up

    # Its program ---------------------------------------------------------------------------

    def make(self, session: DrivenSession) -> Any:
        program = self.program or adapter.find_codex()  # looked up when it starts, as the wall's is
        if program is None:
            raise CodexError(NOT_FOUND)
        return self.client_factory([program, "app-server"], session.cwd, session._on_stderr)

    async def _start_with_stop(self, s: DrivenSession, client: Any, server: dict | None) -> None:
        """Start it with what stops a push for you (codex_stop), or holds it to reading (codex_reads), and make sure
        that's in force. A run of its own says the hook's hash first, as Codex takes what it trusts only as it starts: a
        tenth of a second."""
        not_sure = codex_reads.NOT_SURE if s.reads_only else codex_stop.NOT_SURE
        if server is None:
            raise CodexError(not_sure.format(why=codex_stop.NOT_LISTENING))
        first = self.make(s)
        for one in (first, client):
            one.env = {**one.env, **server["env"]}
            one.command = [*one.command, *codex_stop.flags()]
        try:
            await first.start()
            hook = await codex_stop.find(first, s.cwd, not_sure)
            if s.reads_only:
                client.command += await codex_reads.flags(first)
        finally:
            await first.close()
        client.command += codex_stop.trust(hook)
        await client.start()
        await codex_stop.check(client, {"cwds": [s.cwd]}, not_sure, commands=not s.reads_only)
        if s.reads_only:
            await codex_reads.check(client, s.cwd)

    async def connect(self, s: DrivenSession, client: Any) -> None:
        server = await s.tools_server()
        if s.always_yours is not None or s.reads_only:
            await self._start_with_stop(s, client, server)
        else:
            await client.start()
        params: dict = {"cwd": s.cwd, **(codex_reads.HOW if s.reads_only else {})}
        if s.model:
            params["model"] = s.model
        if told := "\n\n".join(text for text in s.instructions() if text):
            params["developerInstructions"] = told
        if server:
            # For this session alone, beside the servers of your own config, on a new one and on one resumed (seen with
            # 0.180.0-alpha.5.1). Its tools are agentlens's own, so none asks you first, as in Claude Code: unsaid, Codex asks for
            # each call, or refuses it where your approvals are "never".
            params["config"] = {"mcp_servers": {session_tools.OUTSIDE: {
                **server, "default_tools_approval_mode": "approve", "startup_timeout_sec": TOOLS_START_SECONDS,
                "tool_timeout_sec": TOOL_SECONDS}}}
        if s.resume:
            thread_id = providers.native_id(providers.CODEX, s.resume)
            result = await self._resume(s, client, {"threadId": thread_id, "excludeTurns": True, **params})
        else:
            result = await client.request("thread/start", params)
        thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
        client.thread_id = str(thread.get("id") or "")
        if not client.thread_id:
            raise CodexError("Codex didn't say which session it started.")
        if s.always_yours is not None:  # before anything is asked of it
            await codex_stop.check(client, {"threadId": client.thread_id})
        if s.reads_only:
            codex_reads.check_thread(result)
            await codex_stop.check(client, {"threadId": client.thread_id}, codex_reads.NOT_SURE, commands=False)
        key = providers.key(providers.CODEX, client.thread_id)
        if s.resume:
            await self._tell_again(client, told, str(thread.get("path") or ""))
            s.session_id = key
        else:
            s.new_id = key  # its own once a turn has been saved in it: until then, there's nothing to continue
        if model := str(result.get("model") or thread.get("model") or ""):
            s.running_model = model
        s.running_effort = str(result.get("reasoningEffort") or thread.get("reasoningEffort") or "")
        if s.resume and not self._told_continued:
            self._told_continued = True
            at = len(s.events)  # before the message that continued it, if one did
            while at and s.events[at - 1].kind == "you":
                at -= 1
            s.events.insert(at, Event(datetime.now(timezone.utc), "notice", CONTINUED[:240], CONTINUED))
            s.on_change(s)

    async def _resume(self, s: DrivenSession, client: Any, params: dict) -> dict:
        """Resume the session. With another Codex at it, your message waits until that one lets go of it, or you
        stop the turn; without a message there's nothing to wait with, and it stays paused."""
        try:
            while (result := await self._resumed(client, params)) is None:
                if not s.message_waits:
                    raise CodexError(OPEN_ELSEWHERE)
                if self._waits is None:
                    self._waits = asyncio.Event()
                    s._note(WAITS)
                s.doing(WAITING_FOR_IT)
                try:
                    await asyncio.wait_for(self._waits.wait(), AGAIN_SECONDS)
                except asyncio.TimeoutError:
                    continue
                raise CodexError(GAVE_UP)
            return result
        finally:
            self._waits = None

    @staticmethod
    async def _tell_again(client: Any, told: str, path: str) -> None:
        """Codex takes developerInstructions only as a session starts: resumed, it goes by the ones it started with
        (seen with 0.179). So what it's told now is added to the conversation, unless it's what it was told last."""
        if not told or not path or await asyncio.to_thread(_told_last, Path(path), told):
            return
        try:
            await client.request("thread/inject_items", {"threadId": client.thread_id, "items": [
                {"type": "message", "role": "developer",
                 "content": [{"type": "input_text", "text": TOLD_NOW + told}]}]})
        except Refused:
            pass  # a Codex without it: the session goes on as it was told at first

    async def _resumed(self, client: Any, params: dict) -> dict | None:
        """What Codex gives of the session, resumed. None: another Codex has it."""
        if await self._running_elsewhere(client, params["threadId"]):
            return None
        try:
            return await client.request("thread/resume", params)
        except Refused as e:
            if HAS_A_WRITER in str(e):
                return None
            if NOTHING_SAVED[0] in str(e):
                raise ConversationGone("Codex has nothing saved of this session.") from e
            raise

    @staticmethod
    async def _running_elsewhere(client: Any, thread_id: str) -> bool:
        """Whether the session's last turn has no end saved, and a Codex that could be at it is running. One cut off,
        as by a restart of the computer, never gets an end: with nobody at it, it's continued."""
        try:
            result = await client.request("thread/turns/list", {"threadId": thread_id, "limit": 1, "sortDirection": "desc",
                                                                "itemsView": "notLoaded"})
        except Refused as e:
            if NOTHING_SAVED[1] in str(e):
                return False  # resuming it says what's wrong
            raise
        data = result.get("data")
        last = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
        if not last or last.get("completedAt") or last.get("status") not in ("inProgress", "interrupted"):
            return False
        return await asyncio.to_thread(codex_programs.may_be_running, adapter._seconds(last.get("startedAt")), True)

    def messages(self, client: Any) -> AsyncIterator[Any]:
        return client.said()

    async def send(self, client: Any, text: str, images: list[PastedImage]) -> None:
        content = [_image(image) for image in images]
        if text:
            content.append({"type": "text", "text": text, "text_elements": []})
        # With a turn under way, this goes into it, as typing while Codex works does in its own window.
        await self._give(client, content)

    async def _give(self, client: Any, content: list[dict]) -> None:
        unread = ["", content]
        self._unread.append(unread)
        try:
            result = await client.request("turn/start", {"threadId": client.thread_id, "input": content})
        except BaseException:
            self._unread = [one for one in self._unread if one is not unread]
            raise
        turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
        unread[0] = str(turn.get("id") or "")

    async def _end_turn(self, s: DrivenSession, client: Any) -> None:
        """Stop the turn there, after a tool that ends it. Codex has no way for a tool to say so itself: a hook's "don't
        continue" only changes what the model reads of it (seen with 0.180.0-alpha.5.1)."""
        try:
            await self.interrupt(client)
        except CodexError as e:
            s._note(f"Codex didn't end its turn there: {e}", kind="error")

    async def _after_end(self, s: DrivenSession, client: Any, tool: str, lost: list[list[dict]]) -> None:
        """Say in the conversation what ended that turn, and send again what Codex hadn't read."""
        try:
            try:
                await client.request("thread/inject_items", {"threadId": client.thread_id, "items": [
                    {"type": "message", "role": "developer",
                     "content": [{"type": "input_text", "text": ENDED_BY.format(tool=tool)}]}]})
            except Refused:
                pass  # a Codex without it: the lead's instructions say so too
            for content in lost:
                await self._give(client, content)
        except CodexError as e:
            s._note(f"Codex couldn't be told what came as its turn ended: {e}", kind="error")

    async def interrupt(self, client: Any) -> None:
        if self._waits is not None:
            self._waits.set()
            return
        if client.turn_id:
            try:
                await client.request("turn/interrupt", {"threadId": client.thread_id, "turnId": client.turn_id})
            except Refused as e:
                if "no active turn" not in str(e):  # Codex 0.179's words for one that ended meanwhile
                    raise

    async def disconnect(self, client: Any) -> None:
        for task in self._asking.values():
            task.cancel()
        self._asking.clear()
        for stop in self._stops:
            stop.cancel()
        if self._waits is not None:
            self._waits.set()
        await client.close()

    # What it says ---------------------------------------------------------------------------

    def fold(self, s: DrivenSession, said: Any) -> None:
        if not isinstance(said, Said):
            return
        if said.id is not None:
            self._asking[said.id] = asyncio.ensure_future(self._asked(s, said))
            return
        method, params, now = said.method, said.params, datetime.now(timezone.utc)
        if method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            said.client.turn_id = str(turn.get("id") or "")
            if s.session_id is None and said.client.thread_id:
                s.session_id = providers.key(providers.CODEX, said.client.thread_id)  # saved: there's one to continue
            self._output_before, self._ended_by = None, ""
            s.turn_began()
            s.on_change(s)
        elif self._ended_by and (method == "item/agentMessage/delta" or
                                 isinstance(params.get("item"), dict) and params["item"].get("type") == "agentMessage"):
            return  # begun before the turn could be stopped: what it asked you is the last it says
        elif method == "item/started":
            self._started(s, params.get("item") if isinstance(params.get("item"), dict) else {}, now)
        elif method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            s.reply_grew(None, len(delta))
            s.writing(delta)
        elif method == "item/completed":
            item = params.get("item") if isinstance(params.get("item"), dict) else {}
            self._completed(s, item, now)
            if item.get("type") == "userMessage":
                read = _said(item.get("content"))
                at = next((i for i, (_, content) in enumerate(self._unread) if _said(content) == read), None)
                if at is not None:
                    del self._unread[at]
            elif (item.get("type") == "mcpToolCall" and item.get("server") == session_tools.OUTSIDE
                    and item.get("tool") in s.ends_turn and not _failed(item) and not self._ended_by):
                self._ended_by = str(item["tool"])
                self._ending = asyncio.ensure_future(self._end_turn(s, said.client))
        elif method == "turn/completed":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            said.client.turn_id = ""
            for stop, turn_id in self._stops.items():
                if turn_id == turn.get("id"):
                    stop.cancel()  # the turn was stopped while it waited on you: Codex runs nothing of it
            self._allowed.clear()
            ended_by, self._ended_by = self._ended_by, ""
            lost = [content for turn_id, content in self._unread if turn_id == turn.get("id")] if ended_by else []
            self._unread = [one for one in self._unread if one[0] != turn.get("id")]
            s.result_id = str(turn.get("id") or "")
            if s.partial.strip():  # a reply cut off, as when you stop it: what it had written stays
                s.events.append(Event(now, "claude", _line(s.partial), s.partial))
            errors = None
            if turn.get("status") == "failed":
                error = turn.get("error") if isinstance(turn.get("error"), dict) else {}
                errors = [str(error.get("message") or "the turn failed")]
            s.turn_ended(errors)
            if ended_by:
                self._ending = asyncio.ensure_future(self._after_end(s, said.client, ended_by, lost))
        elif method == "thread/name/updated" and params.get("threadName"):
            s.retitled(str(params["threadName"]))
            s.known_as = s.title  # Codex's own name for it, which it keeps
            s.on_change(s)
        elif method == "thread/tokenUsage/updated":
            self._count(s, params.get("tokenUsage"))
        elif method == "account/rateLimits/updated":
            if windows := adapter.limits_changed(params.get("rateLimits")):
                s.on_rate_limit(windows)
        elif method == "model/rerouted" and params.get("toModel"):
            s.running_model = str(params["toModel"])
            s.on_change(s)
        elif method == "thread/settings/updated" and isinstance(params.get("threadSettings"), dict):
            s.running_effort = str(params["threadSettings"].get("effort") or "")
            s.on_change(s)
        elif method == "error" and isinstance(params.get("error"), dict) and params.get("willRetry"):
            s.doing(f"retrying: {_line(str(params['error'].get('message') or ''), 120)}")
        elif method == "serverRequest/resolved":
            task = self._asking.pop(params.get("requestId"), None)
            if task is not None:
                task.cancel()  # answered some other way: it no longer waits on you

    def _started(self, s: DrivenSession, item: dict, now: datetime) -> None:
        kind = item.get("type")
        if kind == "agentMessage":
            s.reply_began(None)
            s.doing("writing")
        elif kind == "reasoning":
            s.doing("thinking")
        elif kind == "fileChange":
            paths = [str(c.get("path") or "") for c in item.get("changes") or [] if isinstance(c, dict)]
            self._changes[str(item.get("id"))] = [p for p in paths if p]
            for change in item.get("changes") or []:
                if not isinstance(change, dict) or not change.get("path"):
                    continue
                what = change.get("kind")
                what = what.get("type") if isinstance(what, dict) else what
                name = {"add": "Write", "delete": "Delete"}.get(str(what), "Edit")
                where = short_path(str(change["path"]), s.cwd)
                s.events.append(Event(now, "tool", f"{name}: {where}"))
                s.detail = f"running {name}: {where}"
            s.on_change(s)
        elif kind == "sleep":  # its clock.sleep tool: waiting, as for a build, or for your answer to what it asked
            s.doing(f"waiting {_how_long(item.get('durationMs'))}")
        elif (question := asked_you(item, now)) is not None:
            s.events.append(question)
            s.on_change(s)
        elif (tool := _tool(item, s.cwd)) is not None:
            name, what = tool
            if item.get("type") == "commandExecution":  # a commit or a push it makes goes in the attention log
                s.attention.tool_called(str(item.get("id")), "Bash", {"command": str(item.get("command") or "")})
            s.events.append(Event(now, "tool", f"{name}: {what}" if what else name))
            s.detail = f"running {name}: {what}" if what else f"running {name}"
            s.on_change(s)

    def _completed(self, s: DrivenSession, item: dict, now: datetime) -> None:
        kind = item.get("type")
        if kind == "agentMessage":
            body = str(item.get("text") or "")
            s.reply_ended(None, 0)  # its tokens come with Codex's count
            s.partial = ""
            if body.strip():
                s.events.append(Event(now, "claude", _line(body), body))
            s.on_change(s)
        elif kind == "sleep":
            s.doing("thinking")
        elif kind == "plan" and str(item.get("text") or "").strip():
            body = str(item["text"])
            s.events.append(Event(now, "plan", _line(body), body))
            s.on_change(s)
        elif kind == "contextCompaction":
            s.events.append(Event(now, "compact", "context compacted"))
            s.on_change(s)
        elif kind in ("enteredReviewMode", "exitedReviewMode"):
            s.events.append(Event(now, "notice", "review started" if kind == "enteredReviewMode" else "review finished"))
            s.on_change(s)
        elif kind == "fileChange":
            self._changes.pop(str(item.get("id")), None)
            if item.get("status") in ("failed", "declined"):
                s.events.append(Event(now, "error", _failed(item) or "the change failed"))
                s.on_change(s)
        elif _tool(item, s.cwd) is not None:
            failed = _failed(item)
            if kind == "commandExecution":
                s.attention.tool_result(str(item.get("id")), str(item.get("aggregatedOutput") or ""), bool(failed))
            if failed:
                s.events.append(Event(now, "error", _line(failed), failed[:DETAIL_CHARS]))
            s.detail = "thinking"
            s.on_change(s)

    def _count(self, s: DrivenSession, usage: Any) -> None:
        """Its output tokens this turn, from Codex's own count of the session's."""
        if not isinstance(usage, dict) or not isinstance(usage.get("total"), dict):
            return
        total = usage["total"].get("outputTokens")
        last = usage.get("last", {}).get("outputTokens") if isinstance(usage.get("last"), dict) else 0
        if not isinstance(total, int):
            return
        if self._output_before is None:
            self._output_before = total - (last if isinstance(last, int) else 0)
        s.turn_tokens = max(0, total - self._output_before)
        s.on_change(s)

    # What it asks you ------------------------------------------------------------------------

    async def may_run(self, s: DrivenSession, call: dict) -> str:
        """agentlens's hook asks, before each tool of a session with always_yours, those of its subagents too. One that's
        yours waits here for your answer. One that only reads runs agentlens's tools alone. `call`: as Codex gives it to a
        hook."""
        name, given = str(call.get("tool_name") or ""), call.get("tool_input")
        if s.reads_only:
            return codex_reads.may_run(s.toolset, name)
        if name == "apply_patch":
            return ""  # its `command` is the patch: what's written in a file isn't run
        try:
            what = s.always_yours(name, given) if s.always_yours is not None else ""
        except Exception as e:  # noqa: BLE001 - not known to be fine, so it's yours
            what = f"something agentlens couldn't check ({type(e).__name__})"
        if not what:
            return ""
        from agentlens.driver import running

        given = given if isinstance(given, dict) else {}
        command = given.get("command")
        tool = "Shell" if isinstance(command, str) else name.removeprefix("mcp__").replace("__", ": ")
        summary = _line(command if isinstance(command, str) else json.dumps(given), 400)
        task = asyncio.current_task()
        self._stops[task] = str(call.get("turn_id") or "")
        try:
            async with self._one_at_a_time:
                answer = await s.asks("permission", tool, given, summary, then=running(tool, summary), yours=what)
        finally:
            del self._stops[task]
        if answer.allow:
            self._allowed.add(str(call.get("tool_use_id") or ""))
            return ""
        now = datetime.now(timezone.utc)  # Codex tells nothing of a call that a hook turned down
        s.events += [Event(now, "tool", f"{tool}: {summary}"), Event(now, "error", DENIED)]
        s.on_change(s)
        return answer.message or DENIED

    async def _asked(self, s: DrivenSession, said: Said) -> None:
        try:
            async with self._one_at_a_time:
                answer = await self._ask(s, said)
        except asyncio.CancelledError:
            return  # it stopped, or it was answered some other way
        finally:
            self._asking.pop(said.id, None)
        if answer is not None:
            await said.client.respond(said.id, answer)

    async def _ask(self, s: DrivenSession, said: Said) -> dict | None:
        method, p, now = said.method, said.params, datetime.now(timezone.utc)
        from agentlens.driver import running

        if method == "item/commandExecution/requestApproval":
            if (call := str(p.get("itemId") or "")) and call in self._allowed:
                self._allowed.discard(call)  # this very call: you've just said yes to it
                return {"decision": "accept"}
            # What it would run, without the shell Codex starts for it, where Codex says it apart (as the wall).
            actions = [a for a in p.get("commandActions") or [] if isinstance(a, dict) and a.get("command")]
            command = _line(str(actions[0]["command"] if len(actions) == 1 else p.get("command") or ""), 400)
            summary = " · ".join(filter(None, (command, _line(str(p.get("reason") or ""), 200)))) or "a command"
            answer = await s.asks("permission", "Shell", dict(p), summary, then=running("Shell", command))
            offered = p.get("availableDecisions") if isinstance(p.get("availableDecisions"), list) else None
            always = (answer.always and (offered is None or "acceptForSession" in offered)
                      and not (s.always_yours is not None and s.always_yours("Shell", dict(p))))
            return await self._decided(s, said, answer, always)
        if method == "item/fileChange/requestApproval":
            files = [short_path(f, s.cwd) for f in self._changes.get(str(p.get("itemId")), [])]
            summary = " · ".join(filter(None, (", ".join(files), _line(str(p.get("reason") or ""), 200)))) \
                or "changing files"
            answer = await s.asks("permission", "Edit", dict(p), summary,
                                  then=running("Edit", ", ".join(files)) if files else "thinking")
            return await self._decided(s, said, answer, answer.always)
        if method == "item/permissions/requestApproval":
            wanted = p.get("permissions") if isinstance(p.get("permissions"), dict) else {}
            what = [name for name, key in (("the network", "network"), ("more of your files", "fileSystem"))
                    if wanted.get(key)]
            summary = " · ".join(filter(None, (" and ".join(what), _line(str(p.get("reason") or ""), 200)))) \
                or "more permissions"
            answer = await s.asks("permission", "Permissions", dict(p), summary)
            granted = {k: v for k, v in wanted.items() if v is not None} if answer.allow else {}
            await self._said_why(s, said, answer)
            return {"permissions": granted, "scope": "session" if answer.always else "turn"}
        if method == "item/tool/requestUserInput":
            questions = [q for q in p.get("questions") or [] if isinstance(q, dict) and q.get("question")]
            shown = {"questions": [{"question": str(q["question"]), "header": str(q.get("header") or ""),
                                    "options": [{"label": str(o.get("label") or ""),
                                                 "description": str(o.get("description") or "")}
                                                for o in q.get("options") or [] if isinstance(o, dict)],
                                    "multiSelect": False} for q in questions]}
            s.events.append(question_event(now, shown))
            answer = await s.asks("question", "Question", shown, _line(str(questions[0]["question"])) if questions else "")
            answers = {str(q["id"]): {"answers": [answer.answers[str(q["question"])]]}
                       for q in questions if answer.allow and str(q["question"]) in answer.answers}
            if answers:
                said_text = "\n".join(f"{q.get('header') or q['question']}: {answer.answers[str(q['question'])]}"
                                      for q in questions if str(q["question"]) in answer.answers)
                s.events.append(Event(datetime.now(timezone.utc), "answer", _line(said_text), said_text))
            return {"answers": answers}
        if method == "mcpServer/elicitation/request":
            server = str(p.get("serverName") or "an MCP server")
            s._note(f"{server} asked for something through Codex that agentlens can't show, so it was declined. "
                    "Answer it in Codex if it's needed.")
            return {"action": "decline", "content": None, "_meta": None}
        if method in ("applyPatchApproval", "execCommandApproval"):  # an older Codex's: not asked of this one
            return {"decision": "denied"}
        await said.client.respond(said.id, error=f"agentlens doesn't take {method}")
        return None

    async def _decided(self, s: DrivenSession, said: Said, answer: Answer, always: bool) -> dict:
        if answer.allow:
            return {"decision": "acceptForSession" if always else "accept"}
        await self._said_why(s, said, answer)
        return {"decision": "cancel" if answer.interrupt else "decline"}

    @staticmethod
    async def _said_why(s: DrivenSession, said: Said, answer: Answer) -> None:
        """A reason you typed for saying no goes to Codex with it, into the turn: it can't take one with the answer."""
        if answer.allow or answer.interrupt or not answer.yours:
            return
        try:
            await said.client.request("turn/start", {"threadId": said.client.thread_id,
                                                     "input": [{"type": "text", "text": answer.yours,
                                                                "text_elements": []}]})
        except CodexError:
            s._note(f"Codex didn't take your reason: {answer.yours}", kind="error")


__all__ = ["AppServerClient", "CodexEngine", "Said", "_said"]
