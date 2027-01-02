"""Nothing that has gone from a screen stays drawn on it."""

import asyncio

import pytest
from textual.app import App
from textual.widgets import Static
from textual.widgets._toast import Toast

from agentlens.frames import PacedScreen


class Wall(PacedScreen):
    def compose(self):
        yield Static("\n".join(["still"] * 24), id="still")  # never changes, so only what covers it has it painted

    DEFAULT_CSS = "#still { height: 1fr; }"


class Terminal(App):
    """Keeps the lines as the terminal has them: each frame's spans are put on what was there."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: dict[int, list[str]] = {}

    def get_default_screen(self):
        return Wall()

    def _display(self, screen, renderable) -> None:
        spans = getattr(renderable, "spans", None)
        if renderable is not None:
            now = ["".join(s.text for s in strip).ljust(self.size.width)
                   for strip in screen._compositor.render_strips()]
            if spans is None:
                spans = [(y, 0, self.size.width) for y in range(self.size.height)]
            for y, x1, x2 in spans:
                line = self.lines.setdefault(y, [" "] * self.size.width)
                line[x1:x2] = now[y][x1:x2]
        super()._display(screen, renderable)

    def shown(self) -> str:
        return "\n".join("".join(self.lines[y]) for y in sorted(self.lines))


@pytest.mark.parametrize("rebuilt", [False, True])
def test_an_alert_that_has_gone_is_painted_over(rebuilt):
    """Also when the map of the screen is rebuilt after the alert has gone and before the layout without it, as
    asking where a widget is does once one that isn't in view has changed."""
    app = Terminal()

    async def go():
        async with app.run_test(size=(80, 24), notifications=True) as pilot:
            app.notify("an alert", timeout=60)
            await pilot.pause(0.2)
            assert "an alert" in app.shown()
            toast = app.screen.query_one(Toast)
            real_refresh = app.screen.query_one("ToastRack").refresh

            def refresh(*args, **kwargs):  # Textual asks for the layout once the alert is out of the tree
                if rebuilt and not toast.is_attached:
                    app.screen._compositor._full_map_invalidated = True
                    assert toast not in app.screen._compositor.full_map
                return real_refresh(*args, **kwargs)

            app.screen.query_one("ToastRack").refresh = refresh
            toast._expire()
            await pilot.pause(0.3)
            assert not app.screen.query(Toast)
            assert "an alert" not in app.shown()
    asyncio.run(go())
