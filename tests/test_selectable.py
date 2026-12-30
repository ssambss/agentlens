"""The feeds' text widget (agentlens.selectable), on its own."""

import asyncio

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll

from agentlens.selectable import Selectable


class Shown(App):
    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Selectable()


def test_text_shows_when_the_screen_is_laid_out_while_a_layout_is_pending():
    """The order that left the wall's panes empty at launch: the feed, still without text, asks for a layout,
    the screen is laid out before that request goes out, and only then does the text come."""

    async def run() -> None:
        app = Shown()
        async with app.run_test(size=(40, 10)) as pilot:
            await pilot.pause()
            feed, body = app.query_one(VerticalScroll), app.query_one(Selectable)
            feed.anchor()
            body.refresh(layout=True)
            feed._clear_arrangement_cache()
            app.screen._refresh_layout()  # nothing awaited since: the request is still pending
            assert body.size.height == 0
            body.show(Text("\n".join(f"line {n}" for n in range(30))))
            await pilot.pause()
            await pilot.pause()
            assert body.size.height == 30
            assert feed.scroll_y == feed.max_scroll_y == 20

    asyncio.run(run())
