"""Claude Code's conversations, whole, from its transcripts."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

from agentlens.adapters import Conversation, Reader, claude_transcripts as transcripts


class ClaudeReader(Reader):
    def __init__(self, root: Path) -> None:
        self.root = root

    def whole(self, since: datetime, skip: Callable[[str], bool] = lambda cwd: False) -> Iterator[Conversation]:
        for file in transcripts.recent_transcripts(self.root, since):
            records = transcripts._read(file)
            cwd = next((str(r["cwd"]) for r in records if r.get("cwd")), "")
            if not skip(cwd):
                yield Conversation(file.stem, cwd, transcripts.extract_events(records, is_main=True))
