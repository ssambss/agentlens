"""One question to a provider's own program, for one answer in a shape you give: no tools, nothing kept, none of your
settings, hooks or MCP servers.

What a session said goes only to the program it runs in: a Codex session's to your `codex`, a Claude Code one's to
your `claude`. Which subscription reads a conversation is yours to choose, by where you hold it, so nothing here falls
back to another program: one that can't be asked is an error, and whoever asked goes without.

Codex's is here. Claude Code's is still with those who ask it (autopilot, learned, noticing), as each wants it its way.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def run(command: list[str], text: str, *, timeout: int, cwd: Path, env: Mapping[str, str] | None = None) -> str:
    """What it printed, given `text`. Blocking."""
    try:
        ran = subprocess.run(command, input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env=env, cwd=cwd,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"no answer in {timeout} seconds") from None
    if not ran.stdout.strip():
        raise RuntimeError(ran.stderr.strip()[-300:] or f"it exited with {ran.returncode}")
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


def codex(text: str, schema: dict, *, system: str, program: str | None, effort: str, timeout: int, cwd: Path) -> Any:
    """Your `codex`'s answer, on its own default model. `program`: the one your settings name, if not the one found.
    Blocking: run it in a thread."""
    from agentlens.adapters.codex import find_codex

    found = program or find_codex()
    if not found:
        raise RuntimeError("Codex isn't installed where agentlens looks")
    with tempfile.TemporaryDirectory() as folder:
        shape, answer = Path(folder) / "schema.json", Path(folder) / "answer.json"
        shape.write_text(json.dumps(strict(schema)), encoding="utf-8")
        printed = run([found, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only",
                       "--disable", "shell_tool", "--web-search", "disabled", "--no-subagents", "--effort", effort,
                       "--output-schema", str(shape), "-o", str(answer), "--json", "-"], f"{system}\n\n{text}",
                      timeout=timeout, cwd=cwd)
        try:
            return without_nulls(json.loads(answer.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            raise RuntimeError(_error(printed) or "codex didn't answer") from None


def _error(printed: str) -> str:
    said = ""
    for line in printed.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") in ("error", "turn.failed"):
            said = str(event.get("message") or (event.get("error") or {}).get("message") or said)
    return said[-300:]
