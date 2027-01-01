"""The `/` commands a Codex pane takes, and the modes a session can start in.

Codex's own commands belong to its terminal: its app-server takes none, and a message that starts with / is a message to it.
What those commands do has requests of its own there, though, so agentlens has the ones that mean something in a pane, by
Codex's names, and your skills, each by its own. The rest (/theme, /vim, /status and the like) are about that terminal.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentlens.commands import Catalog, Choice, Command
from agentlens.providers.codex import ASK, READ_ONLY, REVIEWED

COMPACT, REVIEW, PLAN, MODEL, EFFORT, RENAME = "compact", "review", "plan", "model", "effort", "rename"
BUILT_IN = (
    Command(PLAN, "Plan first: Codex changes nothing until you approve its plan", "[what to plan, or off]", builtin=True),
    Command(REVIEW, "Have Codex review the changes that aren't committed yet", "[what to look at instead]", builtin=True),
    Command(COMPACT, "Summarize the conversation so far, to free up the context window", builtin=True),
    Command(MODEL, "The model it goes on with", "<model>", builtin=True),
    Command(EFFORT, "How hard it thinks from now on", "<level>", builtin=True),
    Command(RENAME, "Name this session", "<name>", builtin=True),
)
# For a goal's lead, which only reads: a skill can tell it to do what it can't, and it plans as it is.
READING = (COMPACT, MODEL, EFFORT, RENAME)

# How each mode starts a session (providers.codex.MODES). One that isn't here is as your Codex is set up. There's none that
# never asks: agentlens offers Claude Code's neither, and your own set-up can have it.
_ASKS = {"approvalPolicy": "on-request", "approvalsReviewer": "user"}
MODES: dict[str, dict] = {
    READ_ONLY: {"sandbox": "read-only", **_ASKS},
    ASK: {"sandbox": "workspace-write", **_ASKS},
    REVIEWED: {"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "auto_review"},
}
NOT_WRITING = ("Codex runs this session read only, so it asks you before each change: it can't hold one to its folder on this "
               "computer yet. Set up its sandbox in Codex for that.")


def catalog(skills: Iterable[dict], models: Iterable[dict] = (), model: str = "", only_reads: bool = False) -> Catalog:
    """`skills`, `models`: as skills/list and model/list give them. `model`: the one it runs on, for its efforts."""
    offered = [m for m in models if m.get("model") and not m.get("hidden")]
    now = next((m for m in offered if m["model"] == model), None) or next((m for m in offered if m.get("isDefault")), {})
    levels = [str(e["reasoningEffort"]) for e in now.get("supportedReasoningEfforts") or []
              if isinstance(e, dict) and e.get("reasoningEffort")]
    commands = [Command(c.name, c.description, f"<{'|'.join(levels)}>" if c.name == EFFORT and levels else c.hint,
                        builtin=True) for c in BUILT_IN if not only_reads or c.name in READING]
    names = {c.name for c in commands}
    for skill in [] if only_reads else skills:
        name = str(skill.get("name") or "")
        if name and " " not in name and name not in names and skill.get("enabled") is not False:
            names.add(name)
            shown = skill.get("interface") if isinstance(skill.get("interface"), dict) else {}
            commands.append(Command(name, str(shown.get("shortDescription") or skill.get("shortDescription")
                                              or skill.get("description") or "")))
    return Catalog(commands, [Choice(str(m["model"]), str(m.get("displayName") or ""), str(m.get("description") or ""))
                              for m in offered])
