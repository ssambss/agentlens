"""The setups the settings offer: how much agentlens does for you, as one pick rather than a switch for each part.

Each turns on the features that belong together, and off the rest of them. Picking one only sets those settings,
which are still there one by one under Advanced; change one there and you're on a mix of your own. What isn't here
stays as you have it: what sends conversations somewhere new or needs folders listed (Codex's sessions, tasks from
other programs, sessions asking each other, noticing) is for you to turn on by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# The settings a setup sets, as they are when agentlens does nothing for you: config.Config's own defaults.
WATCHING: dict[str, Any] = {
    "autopilot": "off", "decision_cards": False, "quiet_alerts": False, "batch_minutes": 0, "batch_times": [],
    "journey": False, "coordinator": False, "goals_not_sessions": False,
}


@dataclass(frozen=True)
class Setup:
    name: str
    about: str  # what you get, with {decisions}, {goal}, {journey} and {autopilot} for the keys
    settings: dict[str, Any]


SETUPS = {
    "watch": Setup(
        "Just watch",
        "The wall shows every session and calls you when one needs you. agentlens answers nothing for you and tells "
        "your sessions nothing.",
        WATCHING),
    "list": Setup(
        "Answer from one list",
        "Questions from the sessions you start here come as cards in one list ({decisions}), to answer without opening "
        "each session. They call you only when something waits on you, once you pause.",
        {**WATCHING, "decision_cards": True, "quiet_alerts": True}),
    "run": Setup(
        "Let it run",
        "The same list, and autopilot gives the go-aheads you'd only nod along to, in the sessions you start here. Each "
        "ends bigger work with an overview ({journey}), and {goal} starts a goal that a lead Claude runs across "
        "several. Autopilot reads each reply as a turn ends, which counts against your plan. Finished work, design "
        "choices, and pushes, merges and deletes stay yours; {autopilot} on a session lets it decide more.",
        {**WATCHING, "decision_cards": True, "quiet_alerts": True, "autopilot": "balanced", "journey": True,
         "coordinator": True, "goals_not_sessions": True}),
}


def current(config: Any) -> dict[str, Any]:
    """What your settings have for what a setup sets."""
    return {name: getattr(config, name) for name in WATCHING}


def of(config: Any) -> str | None:
    """The setup your settings are, or None for a mix of your own."""
    now = current(config)
    return next((id for id, setup in SETUPS.items() if setup.settings == now), None)
