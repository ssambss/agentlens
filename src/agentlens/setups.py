"""The setups the settings offer: how much agentlens does for you, as one pick rather than a switch for each part.

Each turns on the features that belong together, and off the rest of them. Picking one only sets those settings,
which are still there one by one on the other pages; change one there and you're on a mix of your own. What isn't here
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
    """One of the choices. Someone who has never used agentlens picks from these words alone, with all of them in view:
    say what happens and who does it, and explain a feature rather than name it. {decisions}, {goal}, {journey} and
    {autopilot} are the keys."""
    name: str
    about: str
    settings: dict[str, Any]
    also: str = ""  # the lesser things it turns on, on lines of their own


SETUPS = {
    "watch": Setup(
        "Show me, and I'll answer",
        "You see every session and get called when one needs you. You answer each one yourself, where it's open.",
        WATCHING),
    "list": Setup(
        "Collect their questions in one list",
        "You answer the sessions you start here in one place ({decisions}), without opening each one. They call you only "
        "when something waits on you, once you pause.",
        {**WATCHING, "decision_cards": True, "quiet_alerts": True}),
    "run": Setup(
        "Keep them going for me",
        "Also one list. When a session you started here stops just to ask if it should go on, agentlens says yes for you. "
        "Questions with a real choice, finished work, and anything that pushes, merges or deletes still come to you. "
        "A model reads each reply to tell which it is, and that uses some of your plan.",
        {**WATCHING, "decision_cards": True, "quiet_alerts": True, "autopilot": "balanced", "journey": True,
         "coordinator": True, "goals_not_sessions": True},
        "Also turns on: an overview of what changed when bigger work is done ({journey}), and goals ({goal}): you say what "
        "you want, and a lead session splits it between several and follows them for you. Saying yes for you is called "
        "autopilot; {autopilot} sets how much it does in one session."),
}


def current(config: Any) -> dict[str, Any]:
    """What your settings have for what a setup sets."""
    return {name: getattr(config, name) for name in WATCHING}


def of(config: Any) -> str | None:
    """The setup your settings are, or None for a mix of your own."""
    now = current(config)
    return next((id for id, setup in SETUPS.items() if setup.settings == now), None)
