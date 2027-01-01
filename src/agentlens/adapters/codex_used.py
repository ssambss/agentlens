"""What the replies in Codex's sessions used, by Codex's own count, for a task handed over (agentlens.metrics) and the
monthly budget (agentlens.budget), how full a session's context window is, for the wall, and where past ones worked.

Codex's app-server gives no count of a saved session, only of one it runs, so this is the one place that looks in the files
Codex keeps of them (`sessions` in its home folder). It only reads them. Their layout isn't documented: this is as
0.180.0-alpha.5.1 writes it, a token_usage_record for each reply, and a token_count with the window's size after it. What's
laid out another way isn't known, rather than none. Codex compresses a file it hasn't written to for about a week, in place
or where it moves the archived ones (.jsonl.zst).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime
from glob import escape
from pathlib import Path
from typing import IO

from agentlens.adapters import codex_prices

TAIL_BYTES = (256 * 1024, 8 * 1024 * 1024)  # how much of a file's end is looked in for the last count: this, then this
DAY = len("rollout-2027-01-01")  # of a file's name
LOOKED_IN = 500  # of the newest files, for the folders past sessions worked in


def _home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


class NoZstd(RuntimeError):
    """This Python can't read what Codex compressed."""


def _open(path: Path) -> IO[bytes]:
    if path.suffix != ".zst":
        return path.open("rb")
    try:
        from compression import zstd  # Python 3.14's own
    except ImportError:
        try:
            from backports import zstd
        except ImportError:
            raise NoZstd("Codex has compressed its older sessions, and the Python package that reads those, backports.zstd, "
                         "isn't installed with agentlens") from None
    return zstd.open(path, "rb")


def _lines(path: Path) -> Iterator[bytes]:
    try:
        with _open(path) as f:
            yield from f
    except EOFError as e:  # not all there yet
        raise OSError(str(e)) from e
    except Exception as e:  # zstd's own error, whichever module it's from
        if type(e).__name__ != "ZstdError":
            raise
        raise OSError(str(e)) from e


_FIRST: dict[Path, tuple[str, str]] = {}  # what a file's first line says, once it's known: it stays


def _first(path: Path) -> tuple[str, str]:
    """The session a file is of (a subagent's: the one that started it) and the folder it works in, by its first line."""
    if path in _FIRST:
        return _FIRST[path]
    try:
        payload = json.loads(next(_lines(path)))["payload"]
        _FIRST[path] = str(payload.get("session_id") or payload.get("id") or ""), str(payload.get("cwd") or "")
        return _FIRST[path]
    except (OSError, NoZstd, StopIteration, ValueError, KeyError, TypeError, AttributeError):
        return "", ""  # being written, say: it's looked at again


def _files(since: float = 0.0) -> list[Path]:
    """Every session's and subagent's file written to since then, archived ones too, the last written first."""
    found = {}
    for pattern in ("sessions/*/*/*/rollout-*.jsonl*", "archived_sessions/rollout-*.jsonl*"):
        for path in _home().glob(pattern):
            if path.name.endswith((".jsonl", ".jsonl.zst")):
                try:
                    at = path.stat().st_mtime
                except OSError:
                    continue
                if at >= since:
                    found[path] = at
    return sorted(found, key=lambda path: found[path], reverse=True)


def transcripts(thread_id: str) -> list[Path]:
    """The session's file and its subagents'. None if its own isn't here."""
    if not thread_id or escape(thread_id) != thread_id:
        return []
    files = _files()
    own = next((path for path in files if path.name.split(".jsonl")[0].endswith(f"-{thread_id}")), None)
    if own is None:
        return []
    # Each is named after the day it started, its subagents' that day or later.
    return [own, *(path for path in files
                   if path != own and path.name[:DAY] >= own.name[:DAY] and _first(path)[0] == thread_id)]


def worked_in(thread_ids: tuple[str, ...] = (), name: str = "") -> Iterator[str]:
    """The folders past sessions worked in, the last active first: of those whose ids start with one of these, or those in
    a folder called `name` or under one."""
    for path in _files()[:LOOKED_IN]:
        thread, cwd = _first(path)
        parts = cwd.replace("\\", "/").casefold().split("/")
        if cwd and (any(t and thread.startswith(t) for t in thread_ids) or name and name.casefold() in parts):
            yield cwd


def written_since(since: datetime) -> list[Path]:
    return _files(since.timestamp())


def costs(path: Path) -> dict[str, tuple[datetime, float]]:
    """When each reply was and what it would cost at list prices, by its id (codex_prices). Raises RuntimeError if that
    can't be read here. Codex's older files don't say what each reply used: none."""
    found: dict[str, tuple[datetime, float]] = {}
    for at, line in enumerate(_lines(path)):
        if b'"token_usage_record"' not in line:
            continue
        try:
            record = json.loads(line)
            said = record["payload"]
            if record.get("type") != "token_usage_record" or not isinstance(said["usage"], dict):
                continue
            when = datetime.fromisoformat(str(record["timestamp"]).replace("Z", "+00:00"))
            cost = codex_prices.cost_of(str(said.get("model") or ""), said["usage"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        found[str(said.get("response_id") or f"{path.name}:{at}")] = when, cost
    return found


def context(file: object) -> tuple[int, int] | None:
    """How many tokens a session's context holds and how many it can, by the last count in its file. None: not known."""
    if not isinstance(file, str) or not file:
        return None
    try:
        with open(file, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            for tail in TAIL_BYTES:
                f.seek(max(0, size - tail))
                for line in reversed(f.read(tail).split(b"\n")):
                    if b'"token_count"' in line and (found := _context_in(line)) is not None:
                        return found
                if tail >= size:
                    break
    except OSError:
        pass
    return None


def _context_in(line: bytes) -> tuple[int, int] | None:
    try:
        payload = json.loads(line)["payload"]
        info = payload["info"] if payload.get("type") == "token_count" else None
        tokens, window = info["last_token_usage"]["total_tokens"], info["model_context_window"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None  # cut off, or a count with nothing in it
    return (tokens, window) if isinstance(tokens, int) and isinstance(window, int) and window > 0 else None


def _count(usage: dict, name: str) -> int | None:
    n = usage.get(name)
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def _reported(usage: object) -> dict | None:
    """A reply's counts as agentlens.metrics names them. Codex's input has what's read from the cache and written to it
    in it, and agentlens's doesn't."""
    if not isinstance(usage, dict):
        return None
    given, read, written = (_count(usage, n) for n in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens"))
    return {"input_tokens": None if None in (given, read, written) else given - read - written,
            "output_tokens": _count(usage, "output_tokens"), "cache_read_input_tokens": read,
            "cache_creation_input_tokens": written}


def replies(path: Path) -> dict[str, tuple[str, dict | None]]:
    """Each reply's model and counts, by the reply's id. Codex's older files have none of these, only running totals: a
    file with replies and no record of them gives one that's unknown."""
    found: dict[str, tuple[str, dict | None]] = {}
    replied = False
    try:
        for at, line in enumerate(_lines(path)):
            if b'"token_usage_record"' not in line:
                replied = replied or b'"role":"assistant"' in line
                continue
            try:
                record = json.loads(line)
                said = record["payload"] if record.get("type") == "token_usage_record" else None
            except (ValueError, KeyError, AttributeError):
                continue
            if isinstance(said, dict):
                found[str(said.get("response_id") or f"{path.name}:{at}")] = (
                    str(said.get("model") or "Codex"), _reported(said.get("usage")))
    except NoZstd:
        return {path.name: ("Codex", None)}  # it has some, which can't be read here: not known
    except OSError:
        return {}
    return found or ({path.name: ("Codex", None)} if replied else {})
