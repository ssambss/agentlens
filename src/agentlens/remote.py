"""Your other machines' sessions on this wall, through `ssh <machine> agentlens link` (see agentlens.link).

Each machine in the settings' `machines` has a RemoteMachine: it runs ssh, keeps that machine's wall
up to date from what comes back, and sends what you type into the sessions agentlens runs there. When
the connection drops, it tries again, waiting longer each time it fails (RETRY).

Its sessions go by keys of this wall's own, `r-<machine>-<its key there>`, so they never clash with
this machine's, and the app can tell whose a pane is.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import shutil
import subprocess
import sys
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from agentlens import link as link_mod
from agentlens.clipboard import PastedImage
from agentlens.config import Machine
from agentlens.driver import PendingRequest
from agentlens.live import LiveSession
from agentlens.model import Event

RETRY = (5, 15, 30, 60)  # seconds before trying again, after each failure in a row
STDERR_LINES = 20
CONNECTING, CONNECTED, FAILED = "connecting", "connected", "failed"


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name) or "machine"


def encode_image(image: PastedImage) -> dict:
    return {"media_type": image.media_type, "data": base64.b64encode(image.data).decode("ascii"),
            "width": image.width, "height": image.height}


def decode_image(d: Any) -> PastedImage | None:
    if not isinstance(d, dict) or d.get("media_type") not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        return None
    try:
        return PastedImage(str(d["media_type"]), base64.b64decode(str(d["data"]), validate=True),
                           int(d.get("width") or 0), int(d.get("height") or 0))
    except (KeyError, ValueError, TypeError):
        return None


def host_key(key: str) -> str:
    """What a session's key is on its own machine, from this wall's `r-<machine>-<key there>`."""
    return key.split("-", 2)[2] if key.startswith("r-") and key.count("-") >= 2 else key


def ssh_command(ssh: str, machine: Machine) -> list[str]:
    """ssh that never asks: a machine it can't sign in to without asking fails, saying why."""
    return [ssh, "-T", "-C", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3", machine.ssh, machine.command]


@dataclass
class Connection:
    reader: asyncio.StreamReader
    writer: Any  # write(bytes), close()
    # Ends it and waits until it has: at once (now) when this app stops, or else letting the other end say why.
    close: Callable[[bool], Awaitable[None]]
    errors: Callable[[], str] = lambda: ""  # what went wrong, as the other end said it


async def ssh_connect(machine: Machine) -> Connection:
    ssh = shutil.which("ssh")
    if ssh is None:
        raise ConnectionError("ssh isn't installed on this machine")
    # Without a console of its own in Windows: it never asks anything (BatchMode), and the app's is the app's.
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = await asyncio.create_subprocess_exec(
        *ssh_command(ssh, machine), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=link_mod.LINE_LIMIT, **flags)
    said: deque[str] = deque(maxlen=STDERR_LINES)

    async def collect() -> None:
        assert process.stderr is not None
        async for raw in process.stderr:
            text = raw.decode("utf-8", "replace").strip()
            if text:
                said.append(text)

    collecting = asyncio.ensure_future(collect())

    async def close(now: bool) -> None:
        # Waited for, so its pipes are closed here rather than left to Python's clean-up, which says so on the
        # terminal. Not now: ssh ends once its stdin does, and what it writes on its way out is why it ended.
        assert process.stdin is not None
        with contextlib.suppress(OSError, RuntimeError):
            process.stdin.close()
        if not now:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(collecting), 2)
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        collecting.cancel()
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(process.wait(), 5)

    assert process.stdout is not None
    return Connection(process.stdout, process.stdin, close, lambda: explain(list(said)))


def explain(said: list[str]) -> str:
    """Why a connection ended, in a line, from what ssh and the other end wrote."""
    text = "\n".join(said)
    if "invalid choice: 'link'" in text:
        return "its agentlens is too old to link: update it there"
    if "command not found" in text or "is not recognized" in text or "No such file" in text:
        return "agentlens isn't found there: set the machine's command in the settings file"
    if "Permission denied" in text or "Host key verification failed" in text:
        return said[-1] + " (ssh has to sign in without asking: connect once yourself, with a key)"
    return said[-1] if said else ""


# Sessions another machine's agentlens runs ------------------------------------------------------


class RemoteDriven:
    """A session another machine's agentlens runs: what its pane's box shows here, and what you type
    into it, which goes there. Read like a DrivenSession by the pane, whose box and card it fills."""

    def __init__(self, machine: RemoteMachine, key: str, host_key: str) -> None:
        self.machine, self.key, self.host_key = machine, key, host_key
        self.images: list = []  # pasted into this box, to go with your next message
        self.pending: PendingRequest | None = None
        self.state = "starting"
        self.detail = ""
        self.since = datetime.now(timezone.utc)
        self.turn_started: datetime | None = None
        self.tokens = 0
        self.connected = False
        self.error: str | None = None
        self.autopilot = "off"
        self.own_autopilot = False
        self.on_turn_end: Callable | None = None  # set (to no use here) when the coordinator answers its turns
        self.title = ""
        self.cwd = ""
        self.session_id = ""  # Claude Code's id for it there, once it has one
        self.events: list[Event] = []
        self.partial = ""
        self.catalog = None  # its slash commands: the box offers this machine's

    def update(self, live: LiveSession, extra: dict) -> None:
        self.state, self.detail, self.title, self.cwd = live.state, live.detail, live.title, live.cwd
        self.since = live.since or self.since
        self.events = live.feed
        self.session_id = str(extra.get("session_id") or "")
        p = extra.get("pending")
        self.pending = PendingRequest(str(p.get("kind", "")), str(p.get("tool_name", "")),
                                      p.get("tool_input") if isinstance(p.get("tool_input"), dict) else {},
                                      str(p.get("summary", "")), answers=dict(p.get("answers") or {})) \
            if isinstance(p, dict) else None
        self.error = str(extra.get("error") or "") or None
        self.turn_started = link_mod._at(extra.get("turn_started"))
        self.tokens = int(extra.get("tokens") or 0)
        self.connected = bool(extra.get("connected"))
        self.autopilot = str(extra.get("autopilot") or "off")
        self.own_autopilot = bool(extra.get("own_autopilot"))
        self.on_turn_end = _coordinated if extra.get("coordinated") else None

    def tell(self, kind: str, **fields) -> bool:
        """Send the machine it runs on something for it: False if that machine isn't connected."""
        return self.machine.send({"type": kind, "key": self.host_key, **fields})


def _coordinated(*_args) -> None:
    return None


# A machine ------------------------------------------------------------------------------------


@dataclass
class RemoteMachine:
    """One of your other machines, as this wall sees it."""

    machine: Machine
    # What changed on its wall: the keys of the sessions that did, and whether some came or went (or
    # became, or stopped being, one its agentlens runs), which changes the panes and not only what they show.
    on_change: Callable[[RemoteMachine, set[str], bool], None] = lambda m, keys, panes: None
    on_status: Callable[[RemoteMachine], None] = lambda m: None
    on_usage: Callable[[RemoteMachine, dict], None] = lambda m, message: None
    on_budget: Callable[[RemoteMachine], None] = lambda m: None
    on_notice: Callable[[RemoteMachine, str], None] = lambda m, text: None
    connect: Callable[[Machine], Awaitable[Connection]] = ssh_connect
    status: str = CONNECTING
    error: str = ""
    driving: bool = False  # agentlens runs there, so its sessions there can be typed into
    protocol: int = 0  # the link's, as its hello said
    sessions: dict[str, LiveSession] = field(default_factory=dict)  # by this wall's key
    driven: dict[str, RemoteDriven] = field(default_factory=dict)
    budget: dict | None = None  # what its sessions cost this month, as it last said
    connected_at: datetime | None = None
    failures: int = 0  # in a row

    def __post_init__(self) -> None:
        self.prefix = f"r-{slug(self.machine.name)}-"
        self._meta: dict[str, dict] = {}
        self._feeds: dict[str, list[Event]] = {}
        self._extras: dict[str, dict] = {}
        self._writer = None
        self._task: asyncio.Task | None = None

    @property
    def name(self) -> str:
        return self.machine.name

    def key(self, host_key: str) -> str:
        return self.prefix + host_key

    def owns(self, key: str) -> bool:
        return key.startswith(self.prefix)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def cannot_start(self) -> str:
        """Why a session can't start there now, in a line; empty if it can."""
        if self.status != CONNECTED:
            return f"agentlens can't reach {self.name} right now."
        if not self.driving:
            # Its link read the sessions itself when it connected, and goes on doing so if agentlens starts there since.
            return (f"agentlens wasn't running on {self.name} when this PC connected, so nothing there can start a "
                    f"session. Start it there; this PC can start them once it next connects to {self.name}.")
        if self.protocol < link_mod.STARTS_SESSIONS:
            return f"{self.name}'s agentlens is too old to start sessions from here: update it there."
        return ""

    def open_session(self, cwd: str, prompt: str, images: list[PastedImage], mode: str, model: str | None) -> bool:
        """Ask its agentlens to start a session in `cwd`, a folder there: False if that machine isn't connected."""
        return self.send({"type": "open", "cwd": cwd, "prompt": prompt, "images": [encode_image(i) for i in images],
                          "mode": mode, "model": model})

    def send(self, message: dict) -> bool:
        writer = self._writer
        if writer is None or self.status != CONNECTED:
            return False
        try:
            writer.write(link_mod.line(message))
        except (OSError, RuntimeError):
            return False
        return True

    async def _run(self) -> None:
        while True:
            self.status, self.error = CONNECTING, ""
            self.on_status(self)
            try:
                await self._session()
                error = ""
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - shown on the wall, then tried again
                error = str(e) or type(e).__name__
            self._writer = None
            self._forget()
            self.failures += 1
            self.status, self.error = FAILED, error or "the connection closed"
            self.on_status(self)
            await asyncio.sleep(RETRY[min(self.failures - 1, len(RETRY) - 1)])

    async def _session(self) -> None:
        connection = await self.connect(self.machine)
        self._writer = connection.writer
        try:
            async for raw in connection.reader:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self.handle(message)
        except BaseException:
            await connection.close(True)  # this app is stopping, or the line was too long to read
            raise
        # It ended. What the other end said on its way out is the reason.
        self._writer = None
        await connection.close(False)
        raise ConnectionError(connection.errors() or "the connection closed")

    def _forget(self) -> None:
        had = bool(self.sessions)
        self.sessions, self.driven = {}, {}
        self._meta, self._feeds, self._extras = {}, {}, {}
        self.budget = None
        if had:
            self.on_change(self, set(), True)

    def handle(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "hello":
            self.driving = bool(message.get("driving"))
            protocol = message.get("protocol")
            self.protocol = protocol if isinstance(protocol, int) else 1
            self.status, self.error, self.failures = CONNECTED, "", 0
            self.connected_at = datetime.now(timezone.utc)
            self.on_status(self)
        elif kind == "wall":
            self._wall(message)
        elif kind == "usage":
            self.on_usage(self, message)
        elif kind == "budget":
            self.budget = message
            self.on_budget(self)
        elif kind == "notice":
            self.on_notice(self, str(message.get("text", "")))

    def _wall(self, message: dict) -> None:
        changed: set[str] = set()
        panes = False
        for host_key in message.get("gone") or []:
            key = self.key(str(host_key))
            panes |= self.sessions.pop(key, None) is not None
            self.driven.pop(key, None)
            self._meta.pop(key, None)
            self._feeds.pop(key, None)
            self._extras.pop(key, None)
        for host_key, meta in (message.get("set") or {}).items():
            if isinstance(meta, dict):
                self._meta[self.key(host_key)] = meta
                changed.add(self.key(host_key))
        for host_key, delta in (message.get("feed") or {}).items():
            key = self.key(host_key)
            try:
                self._feeds[key] = link_mod.apply_delta(self._feeds.get(key, []), delta)
            except (TypeError, ValueError):
                continue
            changed.add(key)
        for host_key, extra in (message.get("driven") or {}).items():
            key = self.key(host_key)
            if isinstance(extra, dict):
                self._extras[key] = extra
            else:
                self._extras.pop(key, None)
            changed.add(key)
        for key in list(changed):
            meta = self._meta.get(key)
            if meta is None:
                changed.discard(key)
                continue
            live = link_mod.decode_session(meta, self._feeds.get(key, []), key, self.name)
            panes |= key not in self.sessions
            self.sessions[key] = live
            extra = self._extras.get(key)
            if extra is None:
                panes |= self.driven.pop(key, None) is not None
            else:
                driven = self.driven.get(key)
                if driven is None:
                    driven = self.driven[key] = RemoteDriven(self, key, key[len(self.prefix):])
                    panes = True
                driven.update(live, extra)
        if changed or panes:
            self.on_change(self, changed, panes)
