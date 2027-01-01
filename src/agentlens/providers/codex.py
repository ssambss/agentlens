"""Codex: read only, unless you have agentlens run its sessions too (experimental)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentlens import asking
from agentlens.providers.base import (
    APPROVE, BACKGROUND, BUDGET, CHANGES, COMMANDS, CONTEXT, HISTORY, LEAD, LIVE_STATE, MACHINES, MESSAGE, MODEL_AND_EFFORT, PEERS,
    PICK, RUN_IT, START, STOP, SUBAGENTS, TERMINAL, USAGE, WALL, Provider,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

    from agentlens.adapters import Reader
    from agentlens.engines import Engine

CODEX = "codex"

# What a session may do without asking you (agentlens.engines.codex has what each is to Codex). Their names are no mode of
# Claude Code's: panes kept from before you could pick have one of those, which meant nothing to Codex and still doesn't.
OWN_MODE, READ_ONLY, ASK, REVIEWED, PLAN = "codex-own", "codex-read-only", "codex-ask", "codex-reviewed", "codex-plan"
MODES = {
    OWN_MODE: "As your Codex is set up (default)",
    READ_ONLY: "Read only, ask for anything more",
    ASK: "Work in its folder, ask for anything more",
    REVIEWED: "Work in its folder, Codex's reviewer answers for you",
    PLAN: "Plan first, no changes until you approve",
}

_IN_CODEX = "agentlens only reads Codex's sessions. {what} in Codex."


@dataclass(frozen=True)
class CodexProvider(Provider):
    def reader(self, program: str | None, root: Path) -> Reader:
        from agentlens.adapters.codex import Codex  # only once you've picked it

        return Codex(program)

    def place(self, cwd: str) -> str:
        from agentlens.adapters.codex import CHATS, chat_folder

        return CHATS if chat_folder(cwd) else ""  # its chats share one space

    def engine(self, **given: Any) -> Engine:
        from agentlens.engines.codex import CodexEngine

        return CodexEngine(**given)

    def not_found(self, program: str | None) -> str:
        from agentlens.adapters.codex import find_codex
        from agentlens.engines.codex import NOT_FOUND

        return "" if program or find_codex() else NOT_FOUND

    def transcripts(self, root: Path, native_id: str) -> list[Path]:
        from agentlens.adapters.codex_used import transcripts

        return transcripts(native_id)

    def replies(self, path: Path) -> dict[str, tuple[str, dict | None]]:
        from agentlens.adapters.codex_used import replies

        return replies(path)

    def written_since(self, root: Path, since: datetime) -> list[Path]:
        from agentlens.adapters.codex_used import written_since

        return written_since(since)

    def costs(self, path: Path) -> dict[str, tuple[datetime, float]]:
        from agentlens.adapters.codex_used import costs

        return costs(path)

    def worked_in(self, root: Path, native_ids: tuple[str, ...] = (), name: str = "") -> Iterator[str]:
        from agentlens.adapters.codex_used import worked_in

        return worked_in(native_ids, name)

    def _found(self, program: str | None) -> str:
        from agentlens.adapters.codex import find_codex

        if found := program or find_codex():
            return found
        raise RuntimeError(self.not_found(program))

    def in_terminal(self, program: str | None, native_id: str) -> list[str]:
        # By itself: in a server of Codex's own, which this would start, it would be open there after you've quit, and
        # Codex's desktop app has none (seen with 0.180).
        found = self._found(program)
        return [found, "resume", native_id, *(["--no-daemon"] if _knows(found, "--no-daemon") else [])]

    def to_background(self, program: str | None, native_id: str, cwd: str, instruction: str, mode: str = "",
                      model: str = "") -> None:
        from agentlens.adapters import codex_background
        from agentlens.engines import codex_commands

        codex_background.start(self._found(program), native_id, cwd, codex_commands.MODES.get(mode, {}), instruction,
                               mode, model)

    def stop_background(self, native_id: str) -> tuple[str, str]:
        from agentlens.adapters import codex_background

        left = codex_background.find(native_id)
        codex_background.stop(native_id)
        return (left.mode, left.model) if left else ("", "")

    def attach(self, program: str | None, native_id: str) -> tuple[list[str], dict[str, str]]:
        from agentlens.adapters import codex_background

        return codex_background.attached(self._found(program), native_id)

    def ask(self, question: asking.Question, program: str | None = None) -> dict:
        """On its own default model."""
        from agentlens.adapters.codex import find_codex

        found = program or find_codex()
        if not found:
            raise RuntimeError("Codex isn't installed where agentlens looks")
        with tempfile.TemporaryDirectory() as folder:
            shape, answer = Path(folder) / "schema.json", Path(folder) / "answer.json"
            shape.write_text(json.dumps(asking.strict(question.schema)), encoding="utf-8")
            printed = asking.run(
                [found, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only",
                 "--disable", "shell_tool", "--web-search", "disabled", "--no-subagents",
                 "--effort", "medium" if question.thorough else "low",
                 "--output-schema", str(shape), "-o", str(answer), "--json", "-"],
                f"{question.system}\n\n{question.text}", timeout=question.timeout, cwd=question.cwd)
            try:
                got = asking.without_nulls(json.loads(answer.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                raise RuntimeError(_error(printed) or "codex didn't answer") from None
        if not isinstance(got, dict):
            raise RuntimeError("codex's answer wasn't the shape asked for")
        return got


def _knows(program: str, flag: str) -> bool:
    """Whether this Codex's `resume` takes a flag, which another version may not."""
    try:
        said = subprocess.run([program, "resume", "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return flag in said.stdout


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


PROVIDER = CodexProvider(CODEX, "Codex", "Codex", frozenset({
    WALL, HISTORY, CHANGES, MODEL_AND_EFFORT, CONTEXT, SUBAGENTS, USAGE, BUDGET,
    TERMINAL, MACHINES}), {
    LIVE_STATE: "Codex tells another program only what it has saved of a session: whether its last turn ended, "
                "not that it waits on an approval.",
    START: _IN_CODEX.format(what="Start or continue one") + RUN_IT,
    PICK: _IN_CODEX.format(what="Pick them") + RUN_IT,
    MESSAGE: _IN_CODEX.format(what="Type to it or stop it") + RUN_IT,
    COMMANDS: _IN_CODEX.format(what="Use them") + RUN_IT,
    PEERS: "Codex's sessions have no tool to message each other with, and agentlens gives one only to those it runs." + RUN_IT,
    APPROVE: _IN_CODEX.format(what="Answer it") + RUN_IT,
    STOP: _IN_CODEX.format(what="Allow or deny what it does") + RUN_IT,
    LEAD: "agentlens has to run a goal's lead itself." + RUN_IT,
    BACKGROUND: _IN_CODEX.format(what="Have it work on") + RUN_IT,
}, frozenset({LIVE_STATE, START, PICK, MESSAGE, COMMANDS, PEERS, APPROVE, STOP, LEAD,
              BACKGROUND}), setting="codex_path",
    found="codex on your PATH, or the desktop app's",
    about="Codex's come from Codex's own program, which agentlens runs in the background while they're on, and only "
          "then: the ones active in the past day are on the wall. Read only, you go to Codex to type to one or answer "
          "it, and agentlens can't tell you that one waits on an approval, as Codex doesn't say.",
    modes=MODES)
