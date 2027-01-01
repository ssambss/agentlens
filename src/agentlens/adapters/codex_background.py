"""Codex sessions that work on without agentlens: each in a `codex app-server` of its own, left running.

Codex's own background server (`codex app-server daemon`) needs its packaged command line, which the desktop app's copy
isn't. Any Codex can listen on this computer, though (`--listen ws://127.0.0.1:PORT`), and does a turn to its end with
nobody connected. So agentlens starts one for the session it hands over, apart from itself, has it continue there, and leaves.
An approval waits in it for whoever connects next: full Codex, attached (`codex resume --remote`), or agentlens, which asks it
how the session stands, as the wall shows it.

It listens on this computer alone and lets in only who has its token. Codex is given the token's hash; the token is in
~/.agentlens/codex-background.json, which only you can read, with the port. What's told over it is the app-server's JSON, as
over its standard input, each message a WebSocket text message (RFC 6455).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, fields
from datetime import timedelta
from pathlib import Path
from typing import Any

from agentlens.adapters.codex import CodexError, Refused
from agentlens.preferences import home, write_whole

START_SECONDS = 20.0  # how long it gets to listen
ANSWER_SECONDS = 20.0
LOOK_SECONDS = 3.0  # how long the wall waits for one to say how its session stands
STOP_SECONDS = 5.0  # how long a turn gets to end, stopped
LEFT_FOR = timedelta(days=1)  # one whose session has done nothing for this long is stopped: it's off the wall by then
TOKEN_VARIABLE = "AGENTLENS_CODEX_TOKEN"  # what full Codex, attached, reads the token from
NOT_THERE = "This session isn't in the background any more."
_lock = threading.Lock()


@dataclass
class Left:
    """One session in the background, and the Codex it's in."""

    thread: str
    port: int
    token: str
    pid: int
    mode: str = ""  # what it may do without asking you (providers.codex.MODES), and its model, for when it's back here
    model: str = ""


def path() -> Path:
    return home() / "codex-background.json"


def _load() -> dict[str, Left]:
    try:
        rows = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    known, found = {f.name for f in fields(Left)}, {}
    for row in rows if isinstance(rows, list) else []:
        try:
            left = Left(**{k: v for k, v in row.items() if k in known})
            found[left.thread] = left
        except (TypeError, AttributeError):
            continue
    return found


def _keep(thread: str, left: Left | None) -> None:
    with _lock:
        rows = _load()
        if left is None and thread not in rows:
            return
        rows.pop(thread, None)
        if left is not None:
            rows[thread] = left
        path().parent.mkdir(parents=True, exist_ok=True)
        write_whole(path(), json.dumps([asdict(r) for r in rows.values()]))
        try:
            os.chmod(path(), 0o600)  # the token lets whoever has it work in the session
        except OSError:
            pass


def find(thread: str) -> Left | None:
    return _load().get(thread)


def pids() -> set[int]:
    """The Codexes agentlens left running: each at its own session, and no other."""
    return {left.pid for left in _load().values()}


class Line:
    """Connected to one: requests out and answers in. What it says besides is left for whoever works in the session."""

    def __init__(self, left: Left, seconds: float = ANSWER_SECONDS, connect: float | None = None) -> None:
        self._next = 0
        self._socket = socket.create_connection(("127.0.0.1", left.port), timeout=connect or seconds)
        self._socket.settimeout(seconds)
        try:
            self._in = self._socket.makefile("rb")
            self._socket.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{left.port}\r\nUpgrade: websocket\r\n"
                                  f"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                                  f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                                  f"Authorization: Bearer {left.token}\r\n\r\n").encode())
            first = self._in.readline().split()
            while self._in.readline().strip():
                pass
            if first[1:2] != [b"101"]:
                raise ConnectionRefusedError("something else listens there")  # not the one agentlens left
            self.call("initialize", {"clientInfo": {"name": "agentlens", "title": "agentlens", "version": "1"},
                                     "capabilities": {"experimentalApi": True}})
            self._send(json.dumps({"method": "initialized"}).encode())
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Line:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._socket.close()

    def call(self, method: str, params: dict) -> dict:
        self._next += 1
        wanted = self._next
        self._send(json.dumps({"id": wanted, "method": method, "params": params}).encode())
        while True:
            message = self._receive()
            if not isinstance(message, dict) or message.get("id") != wanted or "method" in message:
                continue
            if isinstance(error := message.get("error"), dict):
                raise Refused(f"Codex couldn't do {method}: {str(error.get('message') or 'no reason given')[:200]}")
            return message["result"] if isinstance(message.get("result"), dict) else {}

    def _send(self, data: bytes, kind: int = 1) -> None:
        size = len(data)
        head = bytes([0x80 | kind]) + (bytes([0x80 | size]) if size < 126 else
                                       b"\xfe" + struct.pack(">H", size) if size < 1 << 16 else
                                       b"\xff" + struct.pack(">Q", size))
        mask = os.urandom(4)  # the protocol has a client mask what it sends
        self._socket.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _receive(self) -> Any:
        whole = b""
        while True:
            first, size = self._read(2)
            size &= 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            data, kind = self._read(size), first & 0x0F
            if kind == 8:
                raise ConnectionError("Codex closed the connection")
            if kind == 9:
                self._send(data, 10)
            if kind in (0, 1, 2):
                whole += data
                if first & 0x80:
                    try:
                        return json.loads(whole)
                    except ValueError:
                        return None

    def _read(self, size: int) -> bytes:
        data = self._in.read(size)
        if len(data) < size:
            raise ConnectionError("Codex stopped")
        return data


# Handing one over, and taking it back ------------------------------------------------------------


def start(program: str, thread: str, cwd: str, how: dict, instruction: str, mode: str = "", model: str = "") -> None:
    """Has a Codex of its own continue the session, with `instruction`, and leaves it at that. `how`: what it may do, as
    thread/resume takes it. Raises CodexError with nothing left running."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    token = secrets.token_urlsafe(32)
    command = [program, "app-server", "--listen", f"ws://127.0.0.1:{port}", "--ws-auth", "capability-token",
               "--ws-token-sha256", hashlib.sha256(token.encode()).hexdigest()]
    try:
        process = _apart(command, cwd)
    except OSError as e:
        raise CodexError(f"Couldn't start Codex ({program}): {e.strerror or e}.") from e
    left = Left(thread, port, token, process.pid, mode, model)
    try:
        with _once_it_listens(left, process) as line:
            line.call("thread/resume", {"threadId": thread, "cwd": cwd, "excludeTurns": True, **how,
                                        **({"model": model} if model else {})})
            line.call("turn/start", {"threadId": thread, "input": [
                {"type": "text", "text": instruction, "text_elements": []}]})
            _keep(thread, left)
    except (OSError, CodexError) as e:
        process.kill()
        raise e if isinstance(e, CodexError) else CodexError(f"Codex didn't take it over: {e}.") from e
    # It's Codex's own from here: nothing waits for it, and Python isn't to say at the end that nothing did.
    process.returncode = 0


def _apart(command: list[str], cwd: str) -> subprocess.Popen:
    """Started so that it goes on when agentlens, and the terminal it's in, close."""
    given: dict[str, Any] = {"cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                             "stderr": subprocess.DEVNULL}
    if sys.platform != "win32":
        return subprocess.Popen(command, start_new_session=True, **given)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:  # out of the terminal's job too, where it lets it: closing the job would end it
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **given)
    except PermissionError:
        return subprocess.Popen(command, creationflags=flags, **given)


def _once_it_listens(left: Left, process: subprocess.Popen) -> Line:
    until = time.monotonic() + START_SECONDS
    while True:
        try:
            return Line(left, connect=0.3)  # Windows takes seconds to say nobody listens yet
        except (ConnectionRefusedError, TimeoutError):
            if process.poll() is not None:
                raise CodexError("This Codex can't run a session in the background: it stopped as it started. A newer one "
                                 "may.") from None
            if time.monotonic() > until:
                raise
            time.sleep(0.05)


def stop(thread: str) -> None:
    """Ends it: its turn first, if one is under way, so that it's saved as stopped and the session can be continued."""
    left = find(thread)
    if left is None:
        raise CodexError(NOT_THERE)
    try:
        with Line(left) as line:
            _end_turn(line, thread)
            _kill(left.pid)  # only now: what answers to this token is the one agentlens left, and not another of that number
    except ConnectionRefusedError:
        pass  # it has stopped already, as by a restart of the computer
    except OSError as e:
        raise CodexError(f"Codex didn't answer in the background: {e}.") from e
    _keep(thread, None)


def _end_turn(line: Line, thread: str) -> None:
    last = line.call("thread/turns/list", {"threadId": thread, "limit": 1, "sortDirection": "desc", "itemsView": "notLoaded"})
    turn = next(iter(last.get("data") or []), None)
    if not isinstance(turn, dict) or turn.get("status") != "inProgress":
        return
    try:
        line.call("turn/interrupt", {"threadId": thread, "turnId": turn["id"]})
    except Refused:
        return  # it ended just now
    until = time.monotonic() + STOP_SECONDS
    while _stands(line, thread)[0].get("type") == "active" and time.monotonic() < until:
        time.sleep(0.05)


def _kill(pid: int) -> None:
    try:
        if sys.platform == "win32":  # with the commands it runs
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        pass


def _stands(line: Line, thread: str) -> tuple[dict, float]:
    """Its status as Codex gives it, and when it last did something."""
    found = line.call("thread/read", {"threadId": thread}).get("thread")
    found = found if isinstance(found, dict) else {}
    status, updated = found.get("status"), found.get("updatedAt")
    return status if isinstance(status, dict) else {}, float(updated) if isinstance(updated, (int, float)) else time.time()


def statuses() -> dict[str, dict]:
    """How each session in the background stands, by its thread. One whose Codex has stopped is in it no more; one long
    done with, its Codex is stopped."""
    found: dict[str, dict] = {}
    for thread, left in _load().items():
        try:
            with Line(left, LOOK_SECONDS) as line:
                status, updated = _stands(line, thread)
            if status.get("type") != "active" and time.time() - updated > LEFT_FOR.total_seconds():
                stop(thread)
                continue
            found[thread] = status
        except ConnectionRefusedError:
            _keep(thread, None)
        except (OSError, CodexError):
            found[thread] = {}  # busy, or not saying: it's there all the same
    return found


def attached(program: str, thread: str) -> tuple[list[str], dict[str, str]]:
    """Full Codex on the session where it is: the command, and what its environment has besides."""
    left = find(thread)
    if left is None:
        raise CodexError(NOT_THERE)
    return ([program, "resume", thread, "--remote", f"ws://127.0.0.1:{left.port}", "--remote-auth-token-env", TOKEN_VARIABLE],
            {TOKEN_VARIABLE: left.token})
