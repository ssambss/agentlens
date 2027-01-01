"""A monthly spending budget, shown like the plan's usage limits.

When a plan no longer includes usage, what's left to watch is what your sessions cost. agentlens
prices the token counts in what your own programs saved of them (every session, subagents included)
at list prices, and sums the calendar month, from `budget_since` if that is later. It's one budget for
all the programs whose sessions you show, each counted by its own provider (Provider.costs): Claude Code's
transcripts by the table below, Codex's by adapters.codex_prices. It's an estimate: the tables are
agentlens's own and move when prices do. Nothing is sent anywhere, and only this PC's sessions are counted:
with other machines, this is this PC's share.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from datetime import date, datetime, time, timezone
from pathlib import Path

from agentlens import providers
from agentlens.usage import Window

KEY = "budget"
DEFAULT_LIMIT = 100.0
DEFAULT_SINCE = "2026-11-22"  # the old usage model ran until Saturday the 21st; the budget counts from after it
CHOICES = (50.0, 100.0, 200.0, 500.0, 1000.0)

# US dollars per million tokens: (input, output, cache read). Writing to the cache costs 1.25x the
# input price for 5 minutes and 2x for an hour. Listed by the start of the model's id; the longest wins.
PRICES = {
    "claude-fable-5": (10.0, 50.0, 0.25),
    "claude-mythos-5": (10.0, 50.0, 0.25),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.25),
    "claude-opus-4": (5.0, 25.0, 0.50),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-sonnet-4": (3.0, 15.0, 0.30),
    "claude-haiku-5": (0.10, 0.50, 0.01),
    "claude-haiku-4": (1.0, 5.0, 0.10),
}
FALLBACK = PRICES["claude-opus-5"]  # a model not in the table: priced like a mid-range one


def price_of(model: str) -> tuple[float, float, float] | None:
    if not model.startswith("claude-"):
        return None  # <synthetic> and the like
    best = max((p for p in PRICES if model.startswith(p)), key=len, default=None)
    return PRICES[best] if best else FALLBACK


def cost_of(model: str, usage: dict) -> float:
    prices = price_of(model)
    if prices is None or not isinstance(usage, dict):
        return 0.0
    rate_in, rate_out, rate_read = prices
    created = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    hour = created.get("ephemeral_1h_input_tokens") or 0
    five = created.get("ephemeral_5m_input_tokens") or 0
    total_created = usage.get("cache_creation_input_tokens") or 0
    five += max(0, total_created - hour - five)  # counted, but not said for how long: the shorter
    return (rate_in * (usage.get("input_tokens") or 0) + rate_out * (usage.get("output_tokens") or 0)
            + rate_read * (usage.get("cache_read_input_tokens") or 0)
            + rate_in * 1.25 * five + rate_in * 2.0 * hour) / 1e6


def month_start(now: datetime, since: str = "") -> datetime:
    """Where this month's counting starts: its first moment, or the `since` date if that is later.
    In your time zone, as UTC."""
    local = now.astimezone()
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    try:
        first = datetime.combine(date.fromisoformat(since), time.min).astimezone()
    except ValueError:
        first = start
    return max(start, first).astimezone(timezone.utc)


def next_month(now: datetime) -> datetime:
    local = now.astimezone().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
    return local.replace(year=year, month=month).astimezone(timezone.utc)


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def transcripts(root: Path, since: datetime) -> list[Path]:
    """Sessions' and subagents' transcripts written to since `since`."""
    found = []
    for pattern in ("*/*.jsonl", "*/*/subagents/*.jsonl"):
        for path in root.glob(pattern):
            stamp = _stamp(path)
            if stamp and stamp[0] / 1e9 >= since.timestamp():
                found.append(path)
    return found


def read_costs(path: Path) -> dict[str, tuple[datetime, float]]:
    """What each reply in one transcript cost, by its message id: a reply is written more than once
    while it streams, and the last copy has the final counts."""
    costs: dict[str, tuple[datetime, float]] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return costs
    for i, line in enumerate(lines):
        if '"usage"' not in line:
            continue
        try:
            entry = json.loads(line)
            message = entry["message"]
            when = datetime.fromisoformat(str(entry["timestamp"]).replace("Z", "+00:00"))
            cost = cost_of(str(message.get("model") or ""), message.get("usage"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if cost:
            costs[str(message.get("id") or f"{path.name}:{i}")] = (when, cost)
    return costs


class Spend:
    """The month's cost so far. Keeps what it read from each transcript until the file changes,
    so asking again reads only what's new."""

    def __init__(self) -> None:
        self._files: dict[str, dict[Path, tuple[tuple[int, int], dict[str, tuple[datetime, float]]]]] = {}
        self._one_at_a_time = threading.Lock()
        self.cant: dict[str, str] = {}  # the programs that couldn't be counted in full the last time, and why

    def month(self, root: Path, now: datetime, since: str = "", programs: Iterable[str] = (providers.CLAUDE,)) -> float:
        return sum(self.by_program(root, now, since, programs).values())

    def by_program(self, root: Path, now: datetime, since: str = "",
                   programs: Iterable[str] = (providers.CLAUDE,)) -> dict[str, float]:
        """Each program's, of those that can be counted."""
        start, found, cant = month_start(now, since), {}, {}
        with self._one_at_a_time:
            for program in programs:
                provider = providers.get(program)
                paths = provider.written_since(root, start)
                if paths is None:
                    cant[program] = provider.missing(providers.BUDGET) or f"agentlens can't read what {provider.name}'s sessions use."
                    continue
                try:
                    found[program] = self._one(provider, paths, start)
                except RuntimeError as e:
                    cant[program] = str(e)
            self.cant = cant
        return found

    def _one(self, provider: providers.Provider, paths: list[Path], start: datetime) -> float:
        files = self._files.setdefault(provider.id, {})
        seen: dict[str, float] = {}  # a resumed or forked session repeats replies another transcript has
        for path in paths:
            stamp = _stamp(path)
            hit = files.get(path)
            if stamp is None:
                continue
            if hit is None or hit[0] != stamp:
                try:
                    hit = (stamp, provider.costs(path))
                except OSError:
                    continue  # gone since, or not all there yet: it's read the next time
                files[path] = hit
            for key, (when, cost) in hit[1].items():
                if when >= start:
                    seen[key] = cost
        for gone in set(files) - set(paths):
            del files[gone]
        return sum(seen.values())


def window(spent: float, limit: float, now: datetime, label: str = "Budget (this PC)") -> Window:
    """`label`: whose spending it counts: this PC's, or its and your other machines' (agentlens.remote)."""
    used = spent / limit if limit > 0 else 0.0
    return Window(KEY, min(1.0, used), next_month(now), status="rejected" if used >= 1 else "allowed",
                  label=label, detail=f"${spent:,.0f}/${limit:,.0f}")
