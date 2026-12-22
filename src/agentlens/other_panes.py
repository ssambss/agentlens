"""The sessions agentlens runs in programs besides Claude Code (agentlens.engines), kept so they come back paused
next launch, as config.yaml's driven_sessions keeps Claude Code's.

They're kept in ~/.agentlens/other-panes.json, apart from Claude Code's: an agentlens from before other programs
ran here reads every pane in driven_sessions as Claude Code's, and saving its settings drops what it doesn't know.
It never reads this file, so it neither brings them back as Claude Code's nor loses them.
"""

from __future__ import annotations

import json
from pathlib import Path

from agentlens import providers
from agentlens.preferences import home, write_whole

FIELDS = ("session_id", "cwd", "title", "mode", "own_autopilot", "model", "provider")


def panes_path() -> Path:
    return home() / "other-panes.json"


class OtherPanes:
    """Each pane's session id, folder, title, mode, its own autopilot level, model and program, in the wall's order."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or panes_path()
        self.entries: list[dict] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # none kept yet, or a file it can't read: none to bring back
        for d in data if isinstance(data, list) else []:
            if isinstance(d, dict) and d.get("session_id") and d.get("cwd") and \
                    d.get("provider") not in (None, "", providers.CLAUDE):
                self.entries.append({k: str(d.get(k) or "") for k in FIELDS})

    def remember(self, session_id: str, cwd: str, title: str, mode: str, own_autopilot: str, model: str,
                 provider: str) -> None:
        entry = {"session_id": session_id, "cwd": cwd, "title": title, "mode": mode, "own_autopilot": own_autopilot,
                 "model": model, "provider": provider}
        for i, saved in enumerate(self.entries):
            if saved["session_id"] == session_id:
                if saved != entry:
                    self.entries[i] = entry  # in place: panes come back in this order
                    self._save()
                return
        self.entries.append(entry)
        self._save()

    def retitle(self, session_id: str, title: str) -> None:
        saved = next((d for d in self.entries if d["session_id"] == session_id), None)
        if saved is not None and saved["title"] != title:
            saved["title"] = title
            self._save()

    def forget(self, session_id: str | None) -> None:
        kept = [d for d in self.entries if d["session_id"] != session_id]
        if len(kept) != len(self.entries):
            self.entries = kept
            self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_whole(self.path, json.dumps(self.entries, indent=1))
        except OSError:
            pass  # only so the next launch brings them back
