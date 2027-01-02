"""When Python's garbage collector goes over everything agentlens holds.

With some twenty sessions open that is hundreds of thousands of objects, and a full sweep stops everything for
100 ms and more. Python starts one whenever enough new objects have come, which is often just as a screen is built
for a key you pressed. So it's left to the quick sweeps of what's new, and the full ones are done here, kept short.

While sessions stream, what's drawn leaves thousands of objects a second that only a full sweep frees, so the longer
one waits, the longer it takes: left for half a minute, 250 ms. They wait for a pause in your typing, but no longer
than two seconds, and take some 20 ms.

What stays (conversations, and how they're drawn) is set apart once there's much of it, so the next ones don't go
over it again, however long agentlens has run. Not after each: what's on screen at that moment is set apart along
with it, and isn't found once it goes out of use. Nor are the parts of a pane or a screen you close. For those,
everything is gone over once you've been away a while, which takes half a second or more; and where much has been set
apart since the last time, as when you open one session after another, in a shorter pause."""

from __future__ import annotations

import gc
from collections.abc import Callable
from time import monotonic

CHECK_SECONDS = 1.0  # how often to look whether one is due
QUIET_SECONDS = 2.0  # without a key or a click: you've paused
DUE = 10  # sweeps of the middle generation since the last full one: as many as Python itself waits for
OVERDUE_SECONDS = 2.0  # so long without a pause from you, and it's done anyway: the longer it waits, the longer it takes
LEFT = 60_000  # objects left after one, and set apart: fewer make it quicker, but more go out of use unseen
AWAY_SECONDS = 120.0  # without a key or a click: you won't notice one that goes over everything
EVERYTHING_SECONDS = 600.0  # between those
MUCH = 500_000  # objects set apart since the last of those, some 65 MB if all are out of use: the next one comes sooner
BREAK_SECONDS = 10.0  # without a key or a click: soon enough for that one
NEVER = 1_000_000


def left() -> int:
    """How many objects the last full sweep left, but for those set apart.

    In one call from Python's side, so no other thread gets in between: the list refers to every object, a tuple
    another thread is still filling too, and Python can't finish one that something else refers to (SystemError)."""
    return next(map(len, map(gc.get_objects, (2,))))


class Tidier:
    """Does the full sweeps, from `check`, called every second."""

    def __init__(self, let_go: Callable[[bool], None] = lambda everything: None) -> None:
        self._let_go = let_go  # drops what only holds on to things out of use; more of it before everything is gone over
        self._settled = False  # the sessions loaded at launch are read, so what's left after a sweep is set apart
        self._before: tuple[int, int, int] | None = None
        self._swept = self._swept_everything = monotonic()
        self._apart: int | None = None  # objects set apart since everything was gone over; None: none yet, launch's too

    def start(self) -> None:
        self._before = gc.get_threshold()
        gc.set_threshold(self._before[0], self._before[1], NEVER)

    def stop(self) -> None:
        if self._before is not None:
            gc.set_threshold(*self._before)
            self._before = None

    def check(self, quiet: float, loaded: bool = True, in_front: bool = True) -> bool:
        """Sweep if one is due. `quiet`: seconds since you last did anything. `loaded`: the sessions are read in
        full. `in_front`: your keys come here, as far as the terminal says. Whether it did."""
        now = monotonic()
        everything = quiet >= AWAY_SECONDS and now - self._swept_everything >= EVERYTHING_SECONDS
        if (self._apart or 0) >= MUCH:
            everything = everything or quiet >= (BREAK_SECONDS if in_front else QUIET_SECONDS)
        if not everything:
            if gc.get_count()[2] < DUE or (quiet < QUIET_SECONDS and now - self._swept < OVERDUE_SECONDS):
                return False
        self._let_go(everything)
        if everything:
            gc.unfreeze()
            self._swept_everything = now
        gc.collect()
        self._swept = now
        self._settled = self._settled or loaded
        if self._settled and ((remains := left()) > LEFT or everything):
            gc.freeze()
            self._apart = 0 if everything or self._apart is None else self._apart + remains
        return True
