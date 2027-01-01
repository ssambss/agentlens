"""Claude Code: the one agentlens does everything with."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agentlens import asking
from agentlens.providers.base import CAPABILITIES, CLAUDE, Provider

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from agentlens.adapters import Reader
    from agentlens.engines import Engine


@dataclass(frozen=True)
class ClaudeProvider(Provider):
    def reader(self, program: str | None, root: Path) -> Reader:
        from agentlens.adapters.claude import ClaudeReader

        return ClaudeReader(root)

    def engine(self, **given: Any) -> Engine:
        from agentlens.engines.claude import ClaudeEngine

        return ClaudeEngine(**given)

    def transcripts(self, root: Path, native_id: str) -> list[Path]:
        from agentlens.adapters.claude_transcripts import transcripts_of

        return transcripts_of(root, native_id)

    def replies(self, path: Path) -> dict[str, tuple[str, dict | None]]:
        from agentlens.adapters.claude_transcripts import replies

        return replies(path)

    def written_since(self, root: Path, since: datetime) -> list[Path]:
        from agentlens.budget import transcripts

        return transcripts(root, since)

    def costs(self, path: Path) -> dict[str, tuple[datetime, float]]:
        from agentlens.budget import read_costs

        return read_costs(path)

    def worked_in(self, root: Path, native_ids: tuple[str, ...] = (), name: str = "") -> Iterator[str]:
        from agentlens.adapters.claude_transcripts import worked_in, worked_in_named

        yield from worked_in(root, native_ids)
        if name:
            yield from worked_in_named(root, name)

    def ask(self, question: asking.Question, program: str | None = None) -> dict:
        from agentlens.terminal import claude_env

        claude = program or shutil.which("claude")
        if not claude:
            raise RuntimeError("`claude` CLI not found on PATH")
        return answer(asking.run(command(claude, question), question.text, timeout=question.timeout, cwd=question.cwd,
                                 env=claude_env()))


def command(claude: str, question: asking.Question) -> list[str]:
    # Sonnet at medium effort for the quick ones: on sample turns of autopilot's it was faster than Haiku (3 seconds a
    # check against 8, the slowest 5 against 39), and steadier in what it said.
    return [claude, "-p", "--no-session-persistence", "-n", asking.SESSION_NAME,
            "--model", "opus" if question.thorough else "sonnet", "--effort", "medium", "--tools", "",
            "--strict-mcp-config", "--system-prompt", question.system, "--output-format", "json",
            "--json-schema", json.dumps(question.schema)]


def answer(printed: str) -> dict:
    """Its answer, as `claude -p` prints it."""
    result = json.loads(printed)
    if not isinstance(result, dict) or result.get("is_error") or result.get("subtype", "success") != "success":
        detail = result.get("result") if isinstance(result, dict) else None
        raise RuntimeError(str(detail or "claude didn't answer"))
    if not isinstance(result.get("structured_output"), dict):
        raise RuntimeError("claude's answer wasn't the shape asked for")
    return result["structured_output"]


MODES = {
    "default": "Ask before edits and commands (default)",
    "acceptEdits": "Accept file edits, ask for commands",
    "plan": "Plan first, no changes until you approve",
    "auto": "Auto: a classifier approves safe actions",
}

PROVIDER = ClaudeProvider(CLAUDE, "Claude Code", "Claude", frozenset(CAPABILITIES), setting="cli_path",
                          found="claude on your PATH", modes=MODES)
