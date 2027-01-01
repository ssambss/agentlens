"""What the replies in a Codex session used, by Codex's own count, for a task handed over (agentlens.metrics).

Codex's app-server gives no count of a saved session, so this is the one place that looks in the files Codex keeps of them
(`sessions` in its home folder), and only for a task's own. Their layout isn't documented: this is as 0.180.0-alpha.5.1
writes it, a token_usage_record for each reply. What's laid out another way isn't known, rather than none.
"""

from __future__ import annotations

import json
import os
from glob import escape
from pathlib import Path


def _home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


_OF: dict[Path, str] = {}  # by file, once it's known: it stays


def _belongs_to(path: Path) -> str:
    """The session a file is of: a subagent's has the one that started it. Its first line says so."""
    if path in _OF:
        return _OF[path]
    try:
        with path.open("rb") as f:
            payload = json.loads(f.readline())["payload"]
        _OF[path] = str(payload.get("session_id") or payload.get("id") or "")
        return _OF[path]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""  # being written: it's looked at again


def transcripts(thread_id: str) -> list[Path]:
    """The session's file and its subagents'. None if its own isn't here."""
    if not thread_id or escape(thread_id) != thread_id:
        return []
    folder = _home() / "sessions"
    own = next(iter(folder.glob(f"*/*/*/rollout-*-{thread_id}.jsonl")), None)
    if own is None:
        return []
    day = own.parent.relative_to(folder).parts  # its subagents started on that day or later
    return [own, *(path for path in folder.glob("*/*/*/rollout-*.jsonl")
                   if path != own and path.parent.relative_to(folder).parts >= day and _belongs_to(path) == thread_id)]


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
        with path.open("rb") as f:
            for at, line in enumerate(f):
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
    except OSError:
        return {}
    return found or ({path.name: ("Codex", None)} if replied else {})
