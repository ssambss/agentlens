"""The coding agents whose sessions agentlens shows, and what it can do with each one's.

A provider is the program a session runs in (Claude Code, Codex), not the model it runs on: one program
runs many models, and a model's name doesn't say which program has the session. So a session keeps both.

Reading a provider's sessions and controlling them are apart. Each provider lists what it can, and says why
for what it can't, so a key that does nothing for a session can tell you so. Claude Code is the one
agentlens does everything with. Codex is read only (agentlens.adapters.codex), unless you have agentlens run its
sessions too (`drive`, experimental): then it can do what Codex's `runs` lists (agentlens.engines.codex).

Which ones show is your setting (`providers` in config.yaml): Claude Code alone, unless you pick otherwise.
One that isn't picked is never looked for.

To add one: a module here with its `Provider` (agentlens.providers.base), which says what it can and gives its reader
(agentlens.adapters), its engine (agentlens.engines) and how it's asked a question (agentlens.asking), as far as it has
them; and its place in PROVIDERS below. The wall, History, usage, the settings, autopilot and the suggestions go by that.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations

from agentlens.providers import claude, codex
from agentlens.providers.base import (  # noqa: F401 (what others take from here)
    APPROVE, BACKGROUND, BUDGET, CAPABILITIES, CHANGES, CLAUDE, COMMANDS, CONTEXT, HISTORY, LEAD, LIVE_STATE, MACHINES, MESSAGE,
    MODEL_AND_EFFORT, PEERS, PICK, Provider, RUN_IT, START, STOP, SUBAGENTS, TERMINAL, USAGE, WALL,
)
from agentlens.providers.codex import CODEX

# In the order the settings and the wall name them.
PROVIDERS: dict[str, Provider] = {CLAUDE: claude.PROVIDER, CODEX: codex.PROVIDER}


def named(listed: Sequence[str]) -> str:
    """Their names in words: "Claude Code and Codex"."""
    *most, last = [get(p).name for p in listed]
    return f"{', '.join(most)} and {last}" if most else last


def drivable() -> list[str]:
    """Whose sessions agentlens can run besides Claude Code's, if you have it do so (`drive`)."""
    return [p for p, provider in PROVIDERS.items() if p != CLAUDE and provider.runs]


def choices() -> dict[tuple[str, ...], str]:
    """What the settings offer: Claude Code alone, as it has always been, first; with others; then without it."""
    picks = [pick for n in range(1, len(PROVIDERS) + 1) for pick in combinations(PROVIDERS, n)]
    picks.sort(key=lambda pick: CLAUDE not in pick)
    return {pick: f"{PROVIDERS[pick[0]].name} only" if len(pick) == 1 and pick[0] != CLAUDE
            else named(pick) for pick in picks}


def get(provider: str, runs: bool = False) -> Provider:
    """One agentlens doesn't know (a newer version's, say) can be shown, and nothing else. `runs`: as it is while
    agentlens runs its sessions."""
    found = PROVIDERS.get(provider) or Provider(provider, provider.capitalize() or "Another program", "The agent")
    return found.running() if runs else found


def drives(value: object) -> list[str]:
    """The providers the settings file says agentlens runs the sessions of, besides Claude Code: those it can."""
    return [p for p in listed(value) if p in drivable()]


def listed(value: object) -> list[str]:
    """The providers a setting lists, in agentlens's order: those it knows."""
    given = {str(v).strip().lower() for v in (value if isinstance(value, list) else [value])}
    return [p for p in PROVIDERS if p in given]


def picked(value: object) -> list[str]:
    """The providers the settings file lists, in agentlens's order. None it knows: Claude Code."""
    return listed(value) or [CLAUDE]


def key(provider: str, native_id: str) -> str:
    """What a session goes by in agentlens. Claude Code's go by their own id, as they always have; any other
    provider's has the provider in front, so two with the same id stay two."""
    return native_id if provider == CLAUDE else f"{provider}-{native_id}"


def of(key: str) -> str:
    """Whose session goes by this (key, the other way)."""
    return next((p for p in PROVIDERS if p != CLAUDE and key.startswith(f"{p}-")), CLAUDE)


def native_id(provider: str, key: str) -> str:
    """The id the provider itself knows the session by."""
    return key if provider == CLAUDE else key.removeprefix(f"{provider}-")
