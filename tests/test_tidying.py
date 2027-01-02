"""Full sweeps of the garbage collector wait until you pause, and stay short (agentlens.tidying)."""

import asyncio
import gc
import threading
import time
import weakref
from datetime import datetime, timezone

import pytest
from rich.console import Console

from agentlens import feed, tidying
from agentlens.model import Event
from agentlens.tui import DrivenPane
from test_driver import app_with_session, started
from test_tui import until

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)


class Clock:
    now = 1000.0


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(tidying, "monotonic", lambda: clock.now)
    return clock


@pytest.fixture
def sweeps(monkeypatch):
    done = []
    monkeypatch.setattr(gc, "collect", lambda *a: done.append("sweep"))
    monkeypatch.setattr(gc, "freeze", lambda: done.append("apart"))
    monkeypatch.setattr(gc, "unfreeze", lambda: done.append("everything"))
    left(monkeypatch, tidying.LEFT + 1)
    return done


def waiting(monkeypatch, n):
    monkeypatch.setattr(gc, "get_count", lambda: (0, 0, n))


def left(monkeypatch, n):
    monkeypatch.setattr(tidying, "left", lambda: n)


def test_a_sweep_waits_until_you_pause_but_not_for_ever(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    waiting(monkeypatch, tidying.DUE - 1)
    assert not tidier.check(quiet=60)  # none due
    waiting(monkeypatch, tidying.DUE)
    assert not tidier.check(quiet=0.5) and sweeps == []  # you're at the keys
    assert tidier.check(quiet=60) and sweeps == ["sweep", "apart"]
    # However much comes while you type, it waits its time; then it's done, as it takes longer the longer it waits.
    waiting(monkeypatch, 100 * tidying.DUE)
    clock.now += tidying.OVERDUE_SECONDS - 1
    assert not tidier.check(quiet=0.5)
    clock.now += 1
    assert tidier.check(quiet=0.5) and sweeps[2:] == ["sweep", "apart"]
    assert not tidier.check(quiet=0.5)


def test_whats_left_is_set_apart_once_there_is_much_of_it(clock, sweeps, monkeypatch):
    """Each time takes a little that soon goes out of use along with it, so not after every sweep."""
    tidier = tidying.Tidier()
    waiting(monkeypatch, tidying.DUE)
    left(monkeypatch, tidying.LEFT)
    assert tidier.check(quiet=60) and sweeps == ["sweep"]
    left(monkeypatch, tidying.LEFT + 1)
    assert tidier.check(quiet=60) and sweeps[1:] == ["sweep", "apart"]


def test_nothing_is_set_apart_before_the_sessions_are_read(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    waiting(monkeypatch, tidying.DUE)
    assert tidier.check(quiet=60, loaded=False) and sweeps == ["sweep"]
    assert tidier.check(quiet=60) and sweeps == ["sweep", "sweep", "apart"]
    assert tidier.check(quiet=60, loaded=False) and sweeps[3:] == ["sweep", "apart"]  # a later listing is no launch


def test_everything_is_gone_over_now_and_then_once_youve_been_away(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    waiting(monkeypatch, 0)
    clock.now += tidying.EVERYTHING_SECONDS
    assert not tidier.check(quiet=tidying.AWAY_SECONDS - 1) and sweeps == []  # a pause isn't enough
    assert tidier.check(quiet=tidying.AWAY_SECONDS) and sweeps == ["everything", "sweep", "apart"]
    clock.now += tidying.EVERYTHING_SECONDS - 1
    assert not tidier.check(quiet=3600)
    clock.now += 1
    assert tidier.check(quiet=3600) and sweeps[3:] == ["everything", "sweep", "apart"]


def set_apart(tidier, monkeypatch, n):
    """A tidier that has set `n` objects apart since what was loaded at launch."""
    waiting(monkeypatch, tidying.DUE)
    left(monkeypatch, 10 * tidying.MUCH)
    assert tidier.check(quiet=5)  # launch's: most of that stays, so it doesn't count
    left(monkeypatch, n)
    assert tidier.check(quiet=5)
    waiting(monkeypatch, 0)


def test_once_much_is_set_apart_a_short_pause_is_enough_to_go_over_everything(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    set_apart(tidier, monkeypatch, tidying.MUCH)
    sweeps.clear()
    assert not tidier.check(quiet=tidying.BREAK_SECONDS - 1) and sweeps == []  # you may be about to press a key
    assert tidier.check(quiet=tidying.BREAK_SECONDS) and sweeps == ["everything", "sweep", "apart"]
    assert not tidier.check(quiet=tidying.BREAK_SECONDS + 1)  # once: what's left of it doesn't count again


def test_with_less_set_apart_it_waits_until_youre_away(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    set_apart(tidier, monkeypatch, tidying.MUCH - 1)
    assert not tidier.check(quiet=tidying.AWAY_SECONDS - 1, in_front=False) and "everything" not in sweeps


def test_with_another_window_in_front_it_doesnt_wait_for_the_pause(clock, sweeps, monkeypatch):
    tidier = tidying.Tidier()
    set_apart(tidier, monkeypatch, tidying.MUCH)
    assert not tidier.check(quiet=tidying.QUIET_SECONDS) and "everything" not in sweeps
    assert not tidier.check(quiet=tidying.QUIET_SECONDS - 1, in_front=False)
    assert tidier.check(quiet=tidying.QUIET_SECONDS, in_front=False) and "everything" in sweeps


def test_counting_whats_left_breaks_nothing_another_thread_is_making():
    keep, broken, done = [[n] for n in range(60_000)], [], threading.Event()
    gc.collect()

    def making():
        while not done.is_set():
            try:
                tuple([n] for n in range(3000))
            except SystemError as error:
                broken.append(error)

    threads = [threading.Thread(target=making) for _ in range(2)]
    for thread in threads:
        thread.start()
    until = time.perf_counter() + 2
    while time.perf_counter() < until:
        assert tidying.left() >= len(keep)
        gc.collect(1)
    done.set()
    for thread in threads:
        thread.join()
    assert not broken


def test_python_starts_none_itself_until_agentlens_stops():
    before = gc.get_threshold()
    tidier = tidying.Tidier()
    tidier.start()
    try:
        assert gc.get_threshold() == (*before[:2], tidying.NEVER)
    finally:
        tidier.stop()
    assert gc.get_threshold() == before


def test_a_closed_panes_memory_is_freed_once_youve_been_away(projects, tmp_path, clock):
    """With the real collector: what was set apart while the pane was open goes too."""
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            await started(app, pilot, folder)
            closing = await started(app, pilot, folder)
            pane = weakref.ref(next(p for p in app.query(DrivenPane) if p.session_id == closing.key))
            app.tidier._settled = True
            gc.collect()
            gc.freeze()
            await app._end_driven(closing, quiet=True)
            await pilot.pause(0.2)
            assert not app.query(f"#s-{closing.key}")
            gc.collect()
            assert pane() is not None  # an everyday sweep doesn't see it
            clock.now += tidying.EVERYTHING_SECONDS
            assert app.tidier.check(quiet=tidying.AWAY_SECONDS)
            assert pane() is None and gc.get_freeze_count() > 0

    try:
        asyncio.run(go())
    finally:
        gc.unfreeze()


async def closed_for_good(app, pilot, closed):
    """Wait till they've stopped, and the app has handled something since: its loop holds on to the last message it
    handled, which may be from one of them, until the next one comes."""
    await until(pilot, lambda: not any(widget.is_running for ref in closed if (widget := ref()) is not None))
    handled = asyncio.Event()
    app.call_later(handled.set)
    await asyncio.wait_for(handled.wait(), 10)


@pytest.mark.parametrize("opens", ["action_open_session", "action_settings"])
def test_a_screen_you_closed_is_freed_by_the_next_sweep(projects, tmp_path, opens):
    """Its header watches the app's title, and its footer's keys each other: that kept every one of them."""
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder)
            app.tidier.stop()  # only the sweeps here
            closed = []
            for _ in range(3):
                getattr(app, opens)(*([driven.key] if opens == "action_open_session" else []))
                await pilot.pause(0.3)
                closed += [weakref.ref(widget) for widget in (app.screen, *app.screen.walk_children())]
                app.pop_screen()
                await pilot.pause(0.2)
            await closed_for_good(app, pilot, closed)
            gc.unfreeze()
            app._let_go_of_the_closed(everything=False)
            gc.collect()
            assert len(closed) > 30 and [ref() for ref in closed if ref() is not None] == []

    asyncio.run(go())


def test_what_still_watches_a_value_is_told_of_it_after_a_sweep(projects, tmp_path):
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            told = []
            app.watch(app.screen, "title", lambda title: told.append(title), init=False)
            app._let_go_of_the_closed()
            app.screen.title = "another"
            await pilot.pause(0.1)
            assert told == ["another"]

    asyncio.run(go())


# What a reply being written leaves behind -------------------------------------------------------------


def drawn(event, **how) -> list:
    console = Console(width=70, color_system="truecolor", force_terminal=True)
    return list(console.render(feed.conversation([event], feed.Palette(), **how)))


@pytest.mark.parametrize("how", [{}, {"full": True}])
def test_a_reply_being_written_looks_the_same_and_isnt_kept(how, monkeypatch):
    monkeypatch.setattr(feed, "_blocks", type(feed._blocks)())
    said = "\n".join(f"- **point {n}** reads `it`" for n in range(8))
    for end in range(10, len(said), 10):
        writing = drawn(Event(NOW, "claude", "- point", said[:end], writing=True), **how)
        assert not feed._blocks
        assert writing == drawn(Event(NOW, "claude", "- point", said[:end]), **how)
        feed._blocks.clear()


def test_the_lines_a_pane_shows_of_a_long_one_are_laid_out_once(monkeypatch):
    monkeypatch.setattr(feed, "_blocks", type(feed._blocks)())
    made = []
    monkeypatch.setattr(feed, "ReadableMarkdown",
                        lambda *a, real=feed.ReadableMarkdown, **kw: made.append(a) or real(*a, **kw))
    said = "\n\n".join(f"Paragraph {n}." for n in range(40))
    for end in range(200, len(said), 20):
        drawn(Event(NOW, "claude", "Paragraph", said[:end], writing=True))
    assert len(made) == 1 and len(feed._blocks) == 1


def test_a_session_says_which_reply_is_still_being_written():
    from agentlens.driver import DrivenSession
    from agentlens.tui_driven import as_live

    session = DrivenSession("D:/work/demo", client_factory=lambda options: None)
    session.events.append(Event(NOW, "claude", "Done."))
    session.partial = "And now"
    assert [e.writing for e in as_live(session, NOW).feed] == [False, True]
