"""When Python's garbage collector goes over everything agentlens holds.

With some twenty sessions open that is hundreds of thousands of objects, and a full sweep stops everything for
about 100 ms. Python starts one whenever enough new objects have come, which is often just as a screen is built
for a key you pressed. So it's left to the quick sweeps of what's new, and the full ones wait for a moment when
you aren't at the keys."""

from __future__ import annotations

import gc

CHECK_SECONDS = 5.0  # how often to look whether one is due
QUIET_SECONDS = 2.0  # without a key or a click: you've paused
DUE = 10  # sweeps of the middle generation since the last full one: as many as Python itself waits for
OVERDUE = 100  # so many without a pause from you, and it's done anyway, rather than let memory grow
NEVER = 1_000_000


class Tidier:
    """Does the full sweeps, from `check`, called every few seconds."""

    def __init__(self) -> None:
        self._settled = False  # what the sessions loaded at launch has been set apart
        self._before: tuple[int, int, int] | None = None

    def start(self) -> None:
        self._before = gc.get_threshold()
        gc.set_threshold(self._before[0], self._before[1], NEVER)

    def stop(self) -> None:
        if self._before is not None:
            gc.set_threshold(*self._before)
            self._before = None

    def check(self, quiet: float, loaded: bool = True) -> bool:
        """Sweep if one is due. `quiet`: seconds since you last did anything. `loaded`: the sessions are read in
        full. Whether it did."""
        waiting = gc.get_count()[2]
        if waiting < DUE or (quiet < QUIET_SECONDS and waiting < OVERDUE):
            return False
        gc.collect()
        if loaded and not self._settled:
            # Once: most of what was read at launch stays, so later sweeps needn't go over it.
            self._settled = True
            gc.freeze()
        return True
