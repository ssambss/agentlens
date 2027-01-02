"""A message you send shows at once: not with the next batch, not under the edge, not only once its program is ready."""

import asyncio

from rich.console import Console
from test_driver import app_with_session, make, partial, settle, started

from agentlens.feed import Palette, conversation
from agentlens.model import Event
from agentlens.selectable import Selectable, flatten
from agentlens.tui import Composer, ComposerInput, Feed, ZoomScreen
from textual.geometry import Offset
from textual.selection import Selection

LONG = "\n\n".join(f"line {i}" for i in range(120))


def in_view(app, feed, words: str) -> bool:
    rows = app.screen._compositor.render_strips()[feed.region.y:feed.region.bottom]
    return any(words in row.text for row in rows)


async def zoomed(app, pilot, folder):
    driven = await started(app, pilot, folder)
    driven.events.append(Event(driven.since, "claude", "line 0", LONG))
    driven.on_change(driven)
    app.push_screen(ZoomScreen(driven.key))
    await pilot.pause(0.5)
    return driven, app.screen.query_one("#zoom-main", Feed)


async def send(app, pilot, words: str) -> None:
    box = app.screen.query_one(Composer).query_one(ComposerInput)
    box.focus()
    box.value = words
    await pilot.press("enter")


def test_your_message_does_not_wait_for_the_batch_of_a_streaming_reply(projects, tmp_path, monkeypatch):
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven, feed = await zoomed(app, pilot, folder)
            monkeypatch.setattr("agentlens.tui.FLUSH_SECONDS", 30.0)  # a batch that won't come in this test
            driven.handle(partial("word "))
            await pilot.pause(0.05)
            await send(app, pilot, "stop there")
            await settle(lambda: in_view(app, feed, "stop there"))

    asyncio.run(go())


def test_your_message_is_in_view_in_the_first_frame_that_has_it(projects, tmp_path, monkeypatch):
    app, folder, _ = app_with_session(projects, tmp_path)
    frames = []

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            _, feed = await zoomed(app, pilot, folder)
            body = feed.query_one(Selectable)
            paint = ZoomScreen._compositor_refresh

            def painted(screen):
                paint(screen)
                # Laid out, so the text's last row counts: the frame before only has the box emptied.
                if "look here" in body.text and body.size.height == len(body._lines):
                    frames.append(in_view(app, feed, "look here"))

            monkeypatch.setattr(ZoomScreen, "_compositor_refresh", painted)
            await send(app, pilot, "look here")
            await settle(lambda: frames)
            assert frames[0]

    asyncio.run(go())


def test_sending_goes_back_to_the_end_if_you_had_scrolled_up_or_selected_text(projects, tmp_path):
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            _, feed = await zoomed(app, pilot, folder)
            feed.scroll_to(y=3, animate=False)
            await pilot.pause(0.1)
            assert in_view(app, feed, "line 3")
            await send(app, pilot, "from up here")
            await settle(lambda: in_view(app, feed, "from up here"))
            body = feed.query_one(Selectable)
            app.screen.selections = {body: Selection(Offset(0, 0), Offset(4, 0))}
            await send(app, pilot, "with text selected")
            await settle(lambda: in_view(app, feed, "with text selected"))

    asyncio.run(go())


def test_a_message_sent_while_its_program_shuts_down_shows_meanwhile_and_once(tmp_path):
    async def go():
        d, fakes = make({})
        await d.start()
        await settle(lambda: d.session_id)
        let_go = asyncio.Event()

        async def slow():
            await let_go.wait()

        fakes[0].disconnect = slow
        await fakes[0].queue.put(RuntimeError("gone"))
        await settle(lambda: d._stopping is not None)
        sending = asyncio.ensure_future(d.send("still there?"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert d.events[-1].text == "still there?" and len(fakes) == 1
        let_go.set()
        await sending
        assert [e.text for e in d.events if e.kind == "you"] == ["still there?"]
        assert d.events[-1].kind == "you"  # after what's said of it stopping
        assert fakes[1].sent == ["still there?"]
        await d.close()

    asyncio.run(go())


def test_a_conversation_laid_out_by_the_block_is_as_it_was_whole():
    class Whole:
        def __init__(self, inner):
            self.inner = inner

        def __rich_console__(self, console, options):
            yield self.inner

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    said = ["hi\n\nthere", "# A\n\n- b\n- c\n\n```py\nx = 1\n```\n\n> quoted", "| a | b |\n|---|---|\n| 1 | 2 |", "---", ""]
    events = [Event(now, kind, t[:9], t) for t in said for kind in ("you", "claude")]
    console = Console(width=100, force_terminal=True)
    shown = conversation(events, Palette(), full=True)
    for width in (30, 90, 30):
        assert flatten(shown, width, console, console.options) == flatten(Whole(shown), width, console, console.options)
