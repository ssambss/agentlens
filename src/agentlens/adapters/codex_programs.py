"""Whether a Codex running on this computer could still be at a turn with no end saved.

Codex saves a turn's end when it ends. One cut off, by a restart of the computer or a crash, never gets one, and
looks the same as one another Codex is at right now. A turn is only ever run by the program that started it, so
if every Codex running now started after the turn did, nobody is at it any more.

What can't be found out counts as still running: two programs would otherwise write to one session at once.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

NAMES = ("codex", "codex.exe")  # not its helpers, as codex-windows-sandbox-service.exe, which run no turns
ROUNDING = timedelta(seconds=2)  # Codex gives a turn's start in whole seconds, and so does `ps` a program's
KEPT_SECONDS = 5  # the wall asks for each unended turn, every time it reads


@dataclass
class Program:
    pid: int
    parent: int
    name: str
    started: datetime | None  # None: it can't be told


_kept: tuple[float, list[datetime | None] | None] | None = None
_lock = threading.Lock()


def may_be_running(began: datetime | None, fresh: bool = False) -> bool:
    """Whether a turn that began then, and has no end saved, could still be under way. `fresh`: look now, rather
    than take what was found a moment ago."""
    global _kept
    if began is None:
        return True
    with _lock:
        if fresh or _kept is None or time.monotonic() - _kept[0] > KEPT_SECONDS:
            _kept = (time.monotonic(), others_started())
        started = _kept[1]
    return started is None or any(at is None or at <= began + ROUNDING for at in started)


def others_started(listed: Callable[[], list[Program]] | None = None,
                   me: int | None = None) -> list[datetime | None] | None:
    """When each Codex running now started, but for agentlens's own. None: they can't be listed."""
    try:
        programs = {p.pid: p for p in (listed or _programs)()}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    me = os.getpid() if me is None else me
    if me not in programs:
        return None  # a list without agentlens itself isn't the whole of it
    from agentlens.adapters import codex_background

    left = codex_background.pids()  # one left running by an agentlens that has closed since has no parent to tell by
    found = []
    for program in programs.values():
        if program.name.lower() not in NAMES or program.pid in left:
            continue
        parent = programs.get(program.parent)
        if parent is not None and parent.name.lower() in NAMES:
            continue  # a Codex's own helper: the one that started it is older, and counted
        if not _under(program, me, programs):
            found.append(program.started)
    return found


def _under(program: Program, me: int, programs: dict[int, Program]) -> bool:
    """Whether agentlens started it, itself or through a launcher."""
    mine = programs[me].started
    if program.started is None or mine is None or program.started < mine - ROUNDING:
        return False  # older than agentlens: its parent's number was somebody else's then
    seen: set[int] = set()
    at: Program | None = program
    while at is not None and at.pid not in seen:
        if at.parent == me:
            return True
        seen.add(at.pid)
        at = programs.get(at.parent)
    return False


def _programs() -> list[Program]:
    return _windows() if sys.platform == "win32" else _ps()


def _ps() -> list[Program]:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,comm="], capture_output=True, text=True, timeout=5,
                         errors="replace", check=True, env={**os.environ, "LC_ALL": "C"}).stdout
    return parse_ps(out)


def parse_ps(out: str) -> list[Program]:
    found = []
    for line in out.splitlines():
        parts = line.split(None, 7)  # pid, parent, then "Mon Dec 29 17:57:52 2026", then the program
        if len(parts) < 8:
            continue
        started = datetime.strptime(" ".join(parts[3:7]), "%b %d %H:%M:%S %Y").astimezone(timezone.utc)
        found.append(Program(int(parts[0]), int(parts[1]), parts[7].strip().rsplit("/", 1)[-1], started))
    return found


def _windows() -> list[Program]:
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for walk in (kernel32.Process32FirstW, kernel32.Process32NextW):
        walk.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        walk.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def started(pid: int) -> datetime | None:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            ticks = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime  # 100 ns each, since 1601
            return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
        finally:
            kernel32.CloseHandle(handle)

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    found, me = [], os.getpid()
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            pid, name = entry.th32ProcessID, entry.szExeFile
            wanted = pid == me or name.lower() in NAMES
            found.append(Program(pid, entry.th32ParentProcessID, name, started(pid) if wanted else None))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return found
