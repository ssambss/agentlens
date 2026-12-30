"""The coding agents whose sessions agentlens shows, and what it can do with each one's.

A provider is the program a session runs in (Claude Code, Codex), not the model it runs on: one program
runs many models, and a model's name doesn't say which program has the session. So a session keeps both.

Reading a provider's sessions and controlling them are apart. Each provider lists what it can, and says why
for what it can't, so a key that does nothing for a session can tell you so. Claude Code is the one
agentlens does everything with. Codex is read only (agentlens.adapters.codex), unless you have agentlens run its
sessions too (`drive`, experimental): then it can do what Codex's `runs` lists (agentlens.engines.codex).

Which ones show is your setting (`providers` in config.yaml): Claude Code alone, unless you pick otherwise.
One that isn't picked is never looked for.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

CLAUDE = "claude"
CODEX = "codex"

# What agentlens can do with a provider's sessions, and what each is called in the README's table.
WALL = "wall"
HISTORY = "history"
CHANGES = "changes"
LIVE_STATE = "live_state"
MODEL_AND_EFFORT = "model"
CONTEXT = "context"
SUBAGENTS = "subagents"
USAGE = "usage"
START = "start"
MESSAGE = "message"
APPROVE = "approve"
BACKGROUND = "background"
TERMINAL = "terminal"
MACHINES = "machines"
CAPABILITIES = {
    WALL: "Sessions on the wall",
    HISTORY: "Past sessions in History",
    CHANGES: "The files a session changed",
    LIVE_STATE: "What a session waits on you for, as it happens",
    MODEL_AND_EFFORT: "The model it runs on, and its thinking effort",
    CONTEXT: "How full its context window is",
    SUBAGENTS: "The map of its subagents",
    USAGE: "Your plan's usage",
    START: "Start or continue a session here",
    MESSAGE: "Type into it, stop its turn",
    APPROVE: "Answer its questions, permission prompts and plans",
    BACKGROUND: "Hand it to the background and back",
    TERMINAL: "Open it in its own program, in this terminal",
    MACHINES: "Sessions from your other machines",
}

_IN_CODEX = "agentlens only reads Codex's sessions. {what} in Codex."
RUN_IT = " Or have agentlens run them, under Experimental in the settings."


@dataclass(frozen=True)
class Provider:
    id: str
    name: str  # the program: "Claude Code"
    speaker: str  # who replies in its conversations: "Claude"
    can: frozenset[str] = frozenset()
    why_not: dict[str, str] = field(default_factory=dict, hash=False)  # for what it can't: why, and what to do
    # What it can besides, while agentlens runs its sessions (`drive` in the settings): those it runs, that is.
    runs: frozenset[str] = frozenset()

    @property
    def read_only(self) -> bool:
        return MESSAGE not in self.can

    def running(self) -> Provider:
        """As it is while agentlens runs its sessions."""
        return replace(self, can=self.can | self.runs, why_not={c: why for c, why in self.why_not.items()
                                                                 if c not in self.runs})

    def missing(self, capability: str) -> str:
        """Why it can't, in a sentence; empty if it can."""
        if capability in self.can:
            return ""
        return self.why_not.get(capability) or f"agentlens can't do that with {self.name}'s sessions."


PROVIDERS = {
    CLAUDE: Provider(CLAUDE, "Claude Code", "Claude", frozenset(CAPABILITIES)),
    CODEX: Provider(CODEX, "Codex", "Codex", frozenset({WALL, HISTORY, CHANGES, MODEL_AND_EFFORT, USAGE}), {
        LIVE_STATE: "Codex tells another program only what it has saved of a session: whether its last turn ended, "
                    "not that it waits on an approval.",
        CONTEXT: "Codex doesn't give another program how many tokens a saved session holds.",
        SUBAGENTS: "agentlens doesn't read the threads a Codex session starts.",
        START: _IN_CODEX.format(what="Start or continue one") + RUN_IT,
        MESSAGE: _IN_CODEX.format(what="Type to it or stop it") + RUN_IT,
        APPROVE: _IN_CODEX.format(what="Answer it") + RUN_IT,
        BACKGROUND: "Only Claude Code has a background service agentlens can hand a session to.",
        TERMINAL: "agentlens opens only Claude Code's sessions in this terminal. Open this one in Codex.",
        MACHINES: "Only Claude Code's sessions come from your other machines.",
    }, frozenset({LIVE_STATE, START, MESSAGE, APPROVE})),
}
# Whose sessions agentlens can run besides Claude Code's, if you have it do so (`drive`).
DRIVABLE = (CODEX,)

# What the settings offer: Claude Code alone, as it has always been, first.
CHOICES = {
    (CLAUDE,): "Claude Code",
    (CLAUDE, CODEX): "Claude Code and Codex",
    (CODEX,): "Codex only",
}


def get(provider: str, runs: bool = False) -> Provider:
    """One agentlens doesn't know (a newer version's, say) can be shown, and nothing else. `runs`: as it is while
    agentlens runs its sessions."""
    found = PROVIDERS.get(provider) or Provider(provider, provider.capitalize() or "Another program", "The agent")
    return found.running() if runs else found


def drives(value: object) -> list[str]:
    """The providers the settings file says agentlens runs the sessions of, besides Claude Code: those it can."""
    listed = {str(v).strip().lower() for v in (value if isinstance(value, list) else [value])}
    return [p for p in DRIVABLE if p in listed]


def picked(value: object) -> list[str]:
    """The providers the settings file lists, in agentlens's order. None it knows: Claude Code."""
    listed = {str(v).strip().lower() for v in (value if isinstance(value, list) else [value])}
    return [p for p in PROVIDERS if p in listed] or [CLAUDE]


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
