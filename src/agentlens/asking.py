"""One question to a provider's own program, for one answer in a shape you give: no tools, nothing kept, none of your
settings, hooks or MCP servers.

What a session said goes only to the program it runs in: a Codex session's to your `codex`, a Claude Code one's to
your `claude`. Which subscription reads a conversation is yours to choose, by where you hold it, so nothing here falls
back to another program: one that can't be asked is an error, and whoever asked goes without.

How each program is asked is its provider's (Provider.ask in agentlens.providers); what they share is here.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SESSION_NAME = "agentlens autopilot"  # how a `claude` asked shows in `claude agents`, so the wall leaves it off


@dataclass(frozen=True)
class Question:
    text: str
    schema: dict  # the answer's shape, as a JSON schema
    system: str
    timeout: int
    cwd: Path  # where the program runs: a folder with nothing in it, so no project's notes come with it
    thorough: bool = False  # worth the provider's better model, or more thought: asked rarely, and nobody waits


def run(command: list[str], text: str, *, timeout: int, cwd: Path, env: Mapping[str, str] | None = None) -> str:
    """What it printed, given `text`. Blocking."""
    try:
        ran = subprocess.run(command, input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env=env, cwd=cwd,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"no answer in {timeout} seconds") from None
    if not ran.stdout.strip():
        raise RuntimeError(ran.stderr.strip()[-300:] or f"{Path(command[0]).stem} exited with {ran.returncode}")
    return ran.stdout


def strict(shape: Any) -> Any:
    """A JSON schema as Codex takes it: every object says all its fields are there and no others. One that may be
    left out can be null instead, which `without_nulls` takes out of the answer again."""
    if not isinstance(shape, dict):
        return shape
    if shape.get("type") == "array" and "items" in shape:
        return {**shape, "items": strict(shape["items"])}
    if "properties" not in shape:
        return shape
    needed = shape.get("required") or []
    return {**shape, "additionalProperties": False, "required": list(shape["properties"]), "properties": {
        name: strict(value) if name in needed else {"anyOf": [strict(value), {"type": "null"}]}
        for name, value in shape["properties"].items()}}


def without_nulls(answer: Any) -> Any:
    if isinstance(answer, dict):
        return {name: without_nulls(value) for name, value in answer.items() if value is not None}
    return [without_nulls(value) for value in answer] if isinstance(answer, list) else answer
