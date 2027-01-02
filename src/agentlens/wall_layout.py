"""How the wall lays its sessions out: the ways to pick from in the settings (config.wall).

The first is every session alike, with all there is to say about it. The others are quieter: they say each
thing once, leave out what's as usual, and have a box to type in only on the session you're on. Of those, one
shrinks the sessions you've read to a line each, and one gives most of the wall to a session you pick.

`plan` works out where the panes go, and `step` where an arrow key leads; both only count, so they can be
tried without a wall. `arrange` puts a plan on the wall's grid.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from rich.text import Text
from textual.containers import Grid
from textual.css.scalar import Scalar

from agentlens.config import WALL_FULL, WALL_LARGE, WALL_LINES
from agentlens.driver import ENDED, PAUSED
from agentlens.live import APPROVAL, IDLE, QUESTION, WAITING, LiveSession

if TYPE_CHECKING:
    from agentlens.tui import SessionPane

NAMES = {
    "full": ("Full", "Every session alike, with where it runs, its model, what it's doing and a box to type in."),
    "quieter": ("Quieter", "The same grid, with each thing said once: what's as usual is left out, and only the session "
                "you're on has a box, so each shows more of its conversation."),
    "lines": ("Read ones on a line", "Like Quieter, and a session you've opened since it stopped takes one line at the bottom, "
              "the latest first, so the rest get its room. Going to its line opens it there, and leaving folds it again."),
    "large": ("One large", "Like Quieter, with one session filling most of the wall and the others in a column beside it. "
              "The arrows go to the column and along it, and Enter makes the one you're on the large one."),
}
AT_REST = {WAITING, IDLE, ENDED, PAUSED}
SAID_ANYWAY = {"turn finished", "new session", "nothing under way"}  # the border has it, in fewer words
LARGE_SHARE = "2fr 1fr"
BRIEF = 3  # a session at rest beside the large one: its border, and a line of what it said last
PLACE_FROM = 70  # a line this wide has room for the project, and for its state in a column
STATE_WIDTH = 26  # "coordinator · finished 12h", the longest of the usual ones
LEAST = 5  # the fewest lines worth giving one that isn't


def usual_columns(n: int) -> int:
    return 1 if n <= 1 else 2 if n <= 4 else 3 if n <= 9 else 4


@dataclass(frozen=True)
class Plan:
    columns: int
    rows: tuple[str, ...]  # each row's height, as the grid takes it
    order: tuple[str, ...]  # the panes, as the grid fills up
    lines: frozenset[str] = frozenset()  # those on a line of their own at the bottom, the one you're on among them
    large: str | None = None  # the one with the rest beside it
    brief: frozenset[str] = frozenset()  # beside it: with a border and a line, or `thin`, a line
    thin: bool = False

    def span(self, key: str) -> int:
        """How many columns a pane takes. The last before the lines has what's left of its row: with a gap there,
        Textual's grid starts a line in it."""
        if key in self.lines:
            return self.columns
        grid = len(self.order) - len(self.lines)
        if self.lines and key == self.order[grid - 1]:
            return 1 + -grid % self.columns
        return 1

    @property
    def folded(self) -> frozenset[str]:
        return self.brief if self.thin else frozenset()


def plan(wall: str, keys: Sequence[str], resting: set[str], on: str | None, was: frozenset[str] = frozenset(),
         columns: int | None = None, height: int = 0, large: str | None = None,
         since: Mapping[str, datetime] | None = None) -> Plan:
    """Where the panes `keys`, in wall order, go. `resting`: those read and not at work. `on`: the one you're on.
    `was`: the ones that had a line until now, so that going to one opens it where it is. `height`: the wall's.
    `large`: the one picked as the large one; while that isn't showing, it's the one you're on.
    `since`: when each stopped, for the lines: the latest is on top."""
    keys = tuple(keys)
    if wall == WALL_LARGE and len(keys) > 1:
        large = next((k for k in (large, on) if k in keys), keys[0])
        beside = [k for k in keys if k != large]
        brief = [k for k in beside if k in resting]
        busy = len(beside) - len(brief)
        thin = bool(height) and len(brief) * BRIEF + busy * LEAST > height
        if thin and len(brief) + busy * LEAST > height:
            brief = beside  # too many for the room: a line each, whatever they're doing
        rows = tuple(("1" if thin else str(BRIEF)) if k in brief else "1fr" for k in beside)
        if "1fr" not in rows and (not height or len(rows) < height):
            rows += ("1fr",)  # none beside it takes the room that's left, so an empty row does, for the large one
        return Plan(2, rows, (large, *beside), large=large, brief=frozenset(brief), thin=thin)
    lines = [k for k in keys if k in resting and (k != on or k in was)] if wall == WALL_LINES and len(keys) > 1 else []
    if since:  # what you worked on last is nearest; any without a time keep wall order, at the end
        lines.sort(key=lambda k: since[k].timestamp() if k in since else 0.0, reverse=True)
    grid = [k for k in keys if k not in lines]
    across = columns or usual_columns(len(grid))
    if lines:
        across = max(1, min(across, len(grid)))  # no empty columns beside a few
    rows = ("1fr",) * max(1 if not lines else 0, -(-len(grid) // across))
    rows += tuple("1fr" if k == on else "1" for k in lines)
    return Plan(across, rows, (*grid, *lines), lines=frozenset(lines))


def step(at: Plan, here: str, dx: int, dy: int) -> str | None:
    """The pane an arrow key goes to from `here`, or None off the left edge, to the spaces."""
    order, index = at.order, at.order.index(here)
    if at.large is not None:  # it's on the left, as high as the wall, and the rest are in a column beside it
        if here == at.large:
            return None if dx < 0 else order[1] if dx > 0 else here
        if dx:
            return at.large if dx < 0 else here
        return order[max(1, min(len(order) - 1, index + dy))]
    grid = len(order) - len(at.lines)
    if index >= grid:  # on a line, which goes all the way across
        if dx:
            return None if dx < 0 else here
        if dy < 0 and index == grid and grid:
            return order[(grid - 1) // at.columns * at.columns]  # the last row's first
        return order[max(0, min(len(order) - 1, index + dy))]
    if dx < 0 and index % at.columns == 0:
        return None
    if dy > 0 and at.lines and index // at.columns == (grid - 1) // at.columns:
        return order[grid]
    last = len(order) - 1 if not at.lines else grid - 1
    return order[max(0, min(last, index + dx + dy * at.columns))]


def arrange(grid: Grid, panes: Sequence[SessionPane], at: Plan, wall: str, on: str | None) -> None:
    """Put a plan on the wall. Only what's different from before is set, so it can be called for every change."""
    by_key = {pane.session_id: pane for pane in panes}
    place = {key: i for i, key in enumerate(at.order)}
    if [pane.session_id for pane in panes] != list(at.order):
        # Those not showing go last: they take no room, and find their place once they do.
        grid.sort_children(key=lambda child: place.get(getattr(child, "session_id", ""), len(place)))
    for key, pane in by_key.items():
        folded = (key in at.lines and key != on) or key in at.folded
        brief = key in at.brief and not at.thin
        changed = pane.has_class("fold") != folded or pane.has_class("brief") != brief
        # All at once: each change by itself has Textual style the pane and everything in it again.
        pane.lay_out_as({
            "quiet": wall != WALL_FULL, "fold": folded, "brief": brief,
            # Beside a large one, the box stays on that one: you may only be passing the others.
            "open": wall != WALL_FULL and (key == (at.large or on) or pane.has_draft())})
        _set(pane.styles, "column_span", at.span(key))
        _set(pane.styles, "row_span", len(at.rows) if key == at.large else 1)
        if changed:
            pane.paint_line()
    _set(grid.styles, "grid_size_columns", at.columns)
    _set(grid.styles, "grid_size_rows", max(1, len(at.rows)))
    shape = (at.rows, at.large is not None)
    if getattr(grid, "wall_shape", None) != shape:
        grid.wall_shape = shape  # type: ignore[attr-defined]
        _tracks(grid, "grid_rows", " ".join(at.rows) if at.rows else "1fr")
        _tracks(grid, "grid_columns", LARGE_SHARE if at.large is not None else "1fr")


def _set(styles, name: str, value: int) -> None:
    if getattr(styles, name) != value:
        setattr(styles, name, value)


def _tracks(grid: Grid, name: str, value: str) -> None:
    """The heights of the grid's rows, or the widths of its columns. Set as a style, Textual lays out and paints
    again every widget in every pane, and a line that opens as you go to it changes the rows at each arrow key.
    Only the panes that come out another size need that, and the layout finds them."""
    sizes = tuple(Scalar.parse(size) for size in value.split())
    if grid.styles.set_rule(name, sizes):
        grid.refresh(layout=True, repaint=False)  # the layout has those that moved painted, and where they were


# What a quiet pane says ---------------------------------------------------------------------------------


def state_word(s: LiveSession, box_says: bool, unread: bool) -> str:
    """The state, for the border. `box_says`: the line above the pane's box has it, with how long."""
    if box_says:
        return ""
    if s.state == WAITING:
        return "your turn" if unread else "waiting" if s.by_program else "read"
    return "asks you" if s.state == QUESTION else s.state


def detail(s: LiveSession, box_says: bool) -> str:
    """What the session is doing, where nothing else on the pane says so. `box_says`: what's above its box does."""
    return "" if box_says or s.state in (QUESTION, APPROVAL) or s.detail in SAID_ANYWAY else s.detail


def last_said(s: LiveSession) -> str:
    """The first line of the last thing its program said, for a session with a border and a line."""
    said = next((e.text for e in reversed(s.feed) if e.kind == "claude"), "")
    line = next((x for x in said.splitlines() if x.strip()), "") or s.detail
    return line.replace("**", "").replace("`", "").lstrip("# ").strip()


def line_state(s: LiveSession, unread: bool, done: bool, part: str, when: str) -> str:
    """The state, for a session on a line: what it is in a goal first, and how long in one figure."""
    state = ("✓ " if unread else "") + "finished" if done else state_word(s, False, unread)
    return " · ".join(filter(None, (part, f"{state} {when.split(' ')[0]}".strip())))


def one_line(mark: Text, name: str, place: str, state: Text, width: int) -> Text:
    """A session on a line, in columns that line up with the lines around it: a goal's mark, its name, its project
    where there's room, and its state."""
    state = state.copy()
    if width >= PLACE_FROM:
        state.pad_right(max(0, STATE_WIDTH - state.cell_len))
    places = min(24, width // 5) if width >= PLACE_FROM else 0
    line = mark.copy()
    line.truncate(2, pad=True)
    room = width - 2 - state.cell_len - 2 - (places + 2 if places else 0)
    for text, cells, style in ((name, max(1, room), "bold"), (place, places, "dim")):
        if cells:
            column = Text(text, style=style)
            column.truncate(cells, overflow="ellipsis", pad=True)
            line.append_text(column)
            line.append("  ")
    line.append_text(state)
    return line
