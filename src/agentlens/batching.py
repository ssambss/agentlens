"""Experimental: batched alerts, for the sessions agentlens runs, with decision cards on.

By default a session that starts needing you rings at once: a bell and a toast. Batched, it doesn't: its
card joins the decisions screen (b) quietly, and at each batch time with anything waiting, one ring and
one toast ("5 decisions waiting") call you for all of them. The batch times are on the clock: every so
many minutes from midnight (every 30: at :00 and :30), or times of day you pick.

Some ring at once anyway:
- a card its writer marked urgent: waiting on it holds up other work, or it's time-sensitive;
- any, while nothing of yours is at work: every session then waits on you, or on nothing, so holding
  them back only wastes your time.

Sessions in a terminal or an editor aren't batched: they ring as they always did.

Quiet alerts, the other way to be called less, go by you rather than by the clock:
- one that has just finished, with nothing for you to decide or do, doesn't ring: it gets a mark (✓) on the wall;
- one that needs you rings once you haven't written to another session for PAUSE;
- with a session or a goal in front (z), the others wait until you're done with it.
An urgent card rings at once here too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

# The intervals the settings screen offers, in minutes, and how it names them. 0 rings at once.
INTERVALS = {15: "every 15 minutes", 30: "every 30 minutes", 60: "every hour", 120: "every 2 hours"}
DAY = 24 * 60
TIME = re.compile(r"^([01]?\d|2[0-3])(?::([0-5]\d))?$")  # 9, 9:00, 09:00, 14:30
PAUSE = timedelta(minutes=3)  # quiet alerts: this long since you wrote to a session, you're free for another
TICK_SECONDS = 2.0  # how often the app looks whether a batch is due


@dataclass(frozen=True)
class Schedule:
    """When batched alerts ring: every `minutes` on the clock, or at `times` of day (minutes from midnight),
    which go first. Neither: at once."""

    minutes: int = 0
    times: tuple[int, ...] = ()

    @property
    def batched(self) -> bool:
        return bool(self.times or self.minutes)

    def next_after(self, now: datetime) -> datetime | None:
        """The first batch time after `now`, in your own time zone; None if not batched."""
        if not self.batched:
            return None
        local = now.astimezone()
        # By your clock, as a time without a zone made local: a day that changes to summer time still rings at 9:00.
        midnight = local.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        # An interval that doesn't divide the day starts again at midnight.
        slots = sorted(self.times) if self.times else range(0, DAY, self.minutes)
        for day in (0, 1):
            for slot in slots:
                at = (midnight + timedelta(days=day, minutes=slot)).astimezone()
                if at > local:
                    return at
        return None  # not reached: tomorrow's first slot is always later

    def describe(self) -> str:
        """As the settings screen and the README say it: "every 30 minutes", "at 9:00, 12:00 and 15:30"."""
        if self.times:
            return "at " + listed([clock(t) for t in sorted(self.times)])
        if self.minutes:
            return INTERVALS.get(self.minutes, f"every {self.minutes} minutes")
        return "at once"


def schedule(minutes: int, times: list[str]) -> Schedule:
    """The schedule the settings give: their times of day if any are readable, else every `minutes`."""
    read = [m for t in times if (m := minutes_of(t)) is not None]
    return Schedule(minutes=max(0, min(int(minutes or 0), DAY)), times=tuple(sorted(set(read))))


def minutes_of(text: str) -> int | None:
    """A time of day, as minutes from midnight: 9, 9:00, 09:00, 14:30. None if it isn't one."""
    found = TIME.match(str(text).strip())
    if not found:
        return None
    return int(found.group(1)) * 60 + int(found.group(2) or 0)


def clock(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}"


def parse_times(text: str) -> list[str] | None:
    """Times of day as you type them, separated by spaces or commas ("9:00, 12:30 16"), as the settings keep
    them: ["9:00", "12:30", "16:00"], in order, each once. None if one of them isn't a time; [] for none."""
    words = [w for w in re.split(r"[\s,;]+", text.strip()) if w]
    read = [minutes_of(w) for w in words]
    if any(m is None for m in read):
        return None
    return [clock(m) for m in sorted(set(read))]  # type: ignore[arg-type]


def from_yaml(value: object) -> str | None:
    """A time of day as the settings file holds it. YAML reads 12:00 unquoted as 720, minutes in base 60:
    that's 12:00 again."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return clock(value) if 0 <= value < DAY else None
    return str(value) if minutes_of(str(value)) is not None else None


def rings_at_once(batched: bool, urgent: bool, anything_at_work: bool) -> bool:
    """Whether a session agentlens runs that starts needing you rings now, rather than waiting for the batch."""
    return not batched or urgent or not anything_at_work


def writing_elsewhere(wrote: tuple[str, datetime] | None, session: str, now: datetime) -> bool:
    """Whether you're in the middle of something with a session other than this one. `wrote`: the session you last
    wrote to, and when. That one's own answer is no interruption."""
    return wrote is not None and wrote[0] != session and now - wrote[1] < PAUSE


def listed(words: list[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]
