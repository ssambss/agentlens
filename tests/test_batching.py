"""Batched alerts: when a session agentlens runs that starts needing you rings, by the settings, and what the
attention log makes of it. No real CLI: a fake Claude Code."""

import asyncio
from datetime import datetime, timedelta, timezone

import yaml
from conftest import plain
from test_decisions import CARD
from test_driver import app_with_session, done, started, text, until
from textual.widgets import Input, Select

from agentlens import attention, batching, config as config_mod, tui as tui_mod
from agentlens.batching import Schedule
from agentlens.driver import WAITING, WORKING

DOCS_CARD = CARD.replace("Which cache should the parser use?", "Which docs site should we move to?")
URGENT = "\n**Urgent:** yes, the release waits on it"


def local(*args) -> datetime:
    """A time by your own clock, as the batches go."""
    return datetime(*args).astimezone()


# When the next batch is -------------------------------------------------------------------------------

def test_an_interval_goes_by_the_clock_from_midnight():
    every_30 = Schedule(minutes=30)
    assert every_30.next_after(local(2026, 12, 2, 14, 10)) == local(2026, 12, 2, 14, 30)
    assert every_30.next_after(local(2026, 12, 2, 14, 30)) == local(2026, 12, 2, 15, 0)  # just rung: the next
    assert every_30.next_after(local(2026, 12, 2, 23, 50)) == local(2026, 12, 3, 0, 0)
    hourly = Schedule(minutes=60)
    assert hourly.next_after(local(2026, 12, 2, 9, 59, 59)) == local(2026, 12, 2, 10, 0)
    # One that doesn't divide the day starts again at midnight.
    assert Schedule(minutes=45).next_after(local(2026, 12, 2, 23, 20)) == local(2026, 12, 3, 0, 0)


def test_times_of_day_ring_at_those_times_and_go_on_tomorrow():
    times = batching.schedule(0, ["12:30", "9:00"])
    assert times.next_after(local(2026, 12, 2, 8, 0)) == local(2026, 12, 2, 9, 0)
    assert times.next_after(local(2026, 12, 2, 10, 0)) == local(2026, 12, 2, 12, 30)
    assert times.next_after(local(2026, 12, 2, 13, 0)) == local(2026, 12, 3, 9, 0)
    assert times.describe() == "at 9:00 and 12:30"


def test_at_once_has_no_batch_and_times_go_before_an_interval():
    assert not Schedule().batched and Schedule().next_after(local(2026, 12, 2, 9, 0)) is None
    assert batching.schedule(30, ["9:00"]) == Schedule(minutes=30, times=(540,))
    assert batching.schedule(30, ["9:00"]).next_after(local(2026, 12, 2, 9, 10)) == local(2026, 12, 3, 9, 0)
    assert batching.schedule(30, ["noon"]).describe() == "every 30 minutes"  # one it can't read is left out
    assert batching.schedule(30, []).describe() == "every 30 minutes"


def test_times_read_as_you_type_them():
    assert batching.parse_times("9:00, 12:30 16") == ["9:00", "12:30", "16:00"]
    assert batching.parse_times("16:00 09:00 9:00") == ["9:00", "16:00"]  # in order, each once
    assert batching.parse_times("") == []
    assert batching.parse_times("9:00 noon") is None
    assert batching.parse_times("25:00") is None and batching.parse_times("9:75") is None


# When it rings ----------------------------------------------------------------------------------------

def test_batched_it_waits_unless_urgent_or_nothing_of_yours_is_at_work():
    assert batching.rings_at_once(batched=False, urgent=False, anything_at_work=True)  # at once, as always
    assert not batching.rings_at_once(batched=True, urgent=False, anything_at_work=True)  # held for the batch
    assert batching.rings_at_once(batched=True, urgent=True, anything_at_work=True)
    assert batching.rings_at_once(batched=True, urgent=False, anything_at_work=False)  # waiting would only waste time


# The setting ------------------------------------------------------------------------------------------

def test_the_setting_is_kept_and_its_times_read_back(tmp_path):
    path = tmp_path / "config.yaml"
    config_mod.save(config_mod.Config(path=path, batch_minutes=30, batch_times=["9:00", "12:00"]))
    back = config_mod.load(path)
    assert (back.batch_minutes, back.batch_times) == (30, ["9:00", "12:00"])
    assert config_mod.Config().batch_minutes == 0 and config_mod.Config().batch_times == []  # at once
    # Typed in the file unquoted, YAML reads 12:00 as minutes in base 60: still 12:00.
    path.write_text("batch_times: [9:00, 12:00, nonsense]\nbatch_minutes: -5\n", encoding="utf-8")
    assert yaml.safe_load(path.read_text())["batch_times"][:2] == [540, 720]
    back = config_mod.load(path)
    assert (back.batch_minutes, back.batch_times) == (0, ["9:00", "12:00"])
    assert "batch_minutes" in config_mod.PORTABLE and "batch_times" in config_mod.PORTABLE


# In the app --------------------------------------------------------------------------------------------

def far_off() -> list[str]:
    """A batch time half a day from now, so none comes while a test runs: it calls _batch_check at that time."""
    later = datetime.now().astimezone() + timedelta(hours=12)
    return [f"{later.hour}:{later.minute:02d}"]


def batched_app(projects, tmp_path, scripts):
    app, folder, fakes = app_with_session(projects, tmp_path, scripts)
    app.config.decision_cards, app.config.batch_times = True, far_off()
    rang = []
    app.bell = lambda: rang.append(1)
    return app, folder, rang


def rings() -> list[dict]:
    return [e for e in attention.load() if e["kind"] == attention.RING]


def alerts(app) -> list:
    return [n for n in app._notifications if n.severity == "warning"]


def test_batched_a_session_that_needs_you_waits_for_the_batch_and_one_ring_calls_you_for_all(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)],
        "speed up the parser": [("pause", 1.2), text(CARD), done()],
        "move the docs": [("pause", 1.2), text(DOCS_CARD), done()],
        "In-memory": [text("Using in-memory."), done()]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            build = await started(app, pilot, folder, prompt="build it")  # at work all along
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            docs = await started(app, pilot, folder, prompt="move the docs")
            await started(app, pilot, folder)  # you're on another session when they ask
            await until(pilot, lambda: {parser.key, docs.key} <= set(app._held))
            assert build.state == WORKING and parser.state == docs.state == WAITING
            # No bell, no toast: their cards are in the decisions screen, quietly.
            assert rang == [] and alerts(app) == [] and rings() == []
            assert len(app.open_cards()) == 2
            batch_at = app._next_batch
            assert batch_at == batching.schedule(0, app.config.batch_times).next_after(datetime.now(timezone.utc))

            await pilot.press("b")  # it opens any time, and says what's queued and when it rings, by the clock
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen))
            when = batch_at.astimezone()
            day = "at" if when.date() == datetime.now().astimezone().date() else "tomorrow at"
            top = plain(app.screen.query_one("#decisions-head").render()).splitlines()[0]
            assert top.startswith("What your sessions wait on you to decide")
            assert top.rstrip().endswith(f"2 queued for the next batch, {day} {when:%H:%M}")
            await pilot.press("escape")
            await until(pilot, lambda: not isinstance(app.screen, tui_mod.DecisionsScreen))

            app._batch_check(now=batch_at)  # the batch time
            await pilot.pause(0.1)
            assert rang == [1] and app._held == {}
            (toast,) = alerts(app)
            assert toast.title == "2 decisions waiting"
            assert "Which cache should the parser use?" in toast.message
            assert "Which docs site should we move to?" in toast.message
            assert "[@click=app.open_decisions] Decide [/]" in toast.message
            # One ring for the batch, recorded as one interruption with both sessions in it.
            (ring,) = rings()
            assert ring["how"] == attention.BATCH and sorted(ring["sessions"]) == sorted([parser.key, docs.key])
            day_start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            measured = attention.measure(attention.load(), day_start, day_start + timedelta(days=1))
            assert measured.rings == 1
            assert app._next_batch > batch_at  # the next one

            app._batch_check(now=app._next_batch)  # a batch time with nothing new queued: no ring
            assert rang == [1] and len(rings()) == 1

            app.action_open_decisions()  # the toast's button
            await until(pilot, lambda: isinstance(app.screen, tui_mod.DecisionsScreen) and app.screen.shown)
            assert toast not in app._notifications
            assert app.screen.shown[0].key == parser.key
            await pilot.press("2")
            await until(pilot, lambda: any(e["kind"] == attention.ANSWERED for e in attention.load()))
            # Its response time counts from when it asked, not from the batch's ring.
            events = attention.load()
            asked = next(e for e in events if e["kind"] == attention.NEEDS and e["session"] == parser.key)
            answered = next(e for e in events if e["kind"] == attention.ANSWERED)
            assert answered["session"] == parser.key and answered["asked"] == asked["at"].isoformat()
            assert asked["at"] < ring["at"]
            assert answered["waited"] >= (ring["at"] - asked["at"]).total_seconds()

    asyncio.run(go())


def test_batched_an_urgent_card_rings_at_once(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)], "speed up the parser": [("pause", 1.0), text(CARD + URGENT), done()]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            build = await started(app, pilot, folder, prompt="build it")
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._alerts)
            assert build.state == WORKING and app._held == {} and rang == [1]
            (toast,) = alerts(app)
            assert toast.message.startswith("[b]Urgent: Which cache should the parser use?[/b]\n")
            (ring,) = rings()
            assert ring["how"] == attention.BELL and ring["sessions"] == [parser.key]

    asyncio.run(go())


def test_batched_it_rings_at_once_while_nothing_of_yours_is_at_work(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {"speed up the parser": [("pause", 1.0), text(CARD), done()]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)  # idle: nothing else is at work
            await until(pilot, lambda: parser.key in app._alerts)
            assert app._held == {} and rang == [1]
            (toast,) = alerts(app)  # its own alert, as at once always was
            assert toast.title.endswith("is waiting on you")
            assert "[@click=app.open_session" in toast.message
            (ring,) = rings()
            assert ring["how"] == attention.BELL and ring["sessions"] == [parser.key]

    asyncio.run(go())


def test_once_the_last_session_at_work_stops_what_was_held_rings_with_it_as_one(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 2.5), text(DOCS_CARD), done()],
        "speed up the parser": [("pause", 0.8), text(CARD), done()]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            build = await started(app, pilot, folder, prompt="build it")
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._held)
            assert build.state == WORKING and rang == [] and rings() == []
            await until(pilot, lambda: rang)  # the build's turn ends: nothing of yours is at work now
            await pilot.pause(0.2)
            assert rang == [1] and app._held == {}
            (toast,) = alerts(app)
            assert toast.title == "2 decisions waiting"
            (ring,) = rings()
            assert ring["how"] == attention.BELL and sorted(ring["sessions"]) == sorted([parser.key, build.key])

    asyncio.run(go())


def test_held_ones_you_answer_before_the_batch_dont_ring(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)], "speed up the parser": [("pause", 1.0), text(CARD), done()],
        "In-memory": [("pause", 10)]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await started(app, pilot, folder, prompt="build it")
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._held)
            app.composer_submit(parser.key, "In-memory")  # answered in its pane
            await until(pilot, lambda: app.sessions[parser.key].state == WORKING)  # on the wall too
            app._batch_check(now=app._next_batch)
            await pilot.pause(0.1)
            assert rang == [] and rings() == [] and app._held == {}

    asyncio.run(go())


def test_without_decision_cards_or_batches_it_rings_at_once(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)], "speed up the parser": [("pause", 1.0), text("Done, have a look."), done()]})
    app.config.decision_cards = False  # batches go with decision cards

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            assert not app.batch_schedule().batched and app._next_batch is None
            await started(app, pilot, folder, prompt="build it")
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._alerts)
            assert rang == [1] and [r["how"] for r in rings()] == [attention.BELL]

    asyncio.run(go())


def test_the_settings_screen_picks_an_interval_or_times_of_day(projects, tmp_path, isolated_home):
    app, folder, _ = app_with_session(projects, tmp_path, {"hi": [text("Hello."), done()]})
    app.config.path = isolated_home / "config.yaml"
    app.config.decision_cards = True

    async def go():
        async with app.run_test(size=(160, 60)) as pilot:
            await pilot.press("comma")
            await pilot.pause(0.2)
            select = app.screen.query_one("#set-batch", Select)
            assert select.value == 0 and not select.disabled  # at once, by default
            assert not app.screen.query_one("#set-batch-own").display
            select.value = 30
            await pilot.pause(0.1)
            assert (app.config.batch_minutes, app.config.batch_times) == (30, [])
            assert config_mod.load(app.config.path).batch_minutes == 30
            assert app.batch_schedule() == Schedule(minutes=30) and app._next_batch is not None
            note = plain(app.screen.query_one("#set-batch-note").render())
            assert note.startswith("Batched every 30 minutes.")

            select.value = "times"
            await pilot.pause(0.1)
            box = app.screen.query_one("#set-batch-times", Input)
            assert app.screen.query_one("#set-batch-own").display and app.screen.focused is box
            assert app.config.batch_minutes == 30  # nothing to batch at until you type the times
            box.value = "9:00, 12:30 noon"
            await pilot.pause(0.1)
            assert app.config.batch_minutes == 30  # not times yet
            assert plain(app.screen.query_one("#set-batch-note").render()).startswith("Times of day as 9:00")
            box.value = "16:00, 9:00 12:30"
            await pilot.pause(0.1)
            assert (app.config.batch_minutes, app.config.batch_times) == (0, ["9:00", "12:30", "16:00"])
            assert config_mod.load(app.config.path).batch_times == ["9:00", "12:30", "16:00"]
            assert "Batched at 9:00, 12:30 and 16:00." in plain(app.screen.query_one("#set-batch-note").render())

            select.value = 0
            await pilot.pause(0.1)
            assert (app.config.batch_minutes, app.config.batch_times) == (0, [])
            assert not app.batch_schedule().batched and app._next_batch is None

            app.screen.query_one("#set-decision-cards").value = False  # batches go with decision cards
            await pilot.pause(0.1)
            assert select.disabled

            app.screen.query_one("#set-decision-cards").value = True
            await pilot.pause(0.1)
            app.change_setting("batch_minutes", 60)  # as an import from another PC takes it
            assert app.batch_schedule() == Schedule(minutes=60) and app._next_batch is not None
            await app.screen._show_file_changes()  # the screen built again, as after an import
            assert plain(app.screen.query_one("#set-batch-note").render()).startswith("Batched every hour.")

    asyncio.run(go())


def test_no_longer_batched_what_was_held_rings_now(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)], "speed up the parser": [("pause", 1.0), text(CARD), done()]})

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await started(app, pilot, folder, prompt="build it")
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._held)
            app.change_batch(0, [])  # at once, from the settings
            await pilot.pause(0.1)
            assert rang == [1] and app._held == {} and parser.key in app._alerts
            assert [r["how"] for r in rings()] == [attention.BELL]

    asyncio.run(go())


def test_assumptions_to_review_never_ring_but_a_batch_names_them(projects, tmp_path):
    app, folder, rang = batched_app(projects, tmp_path, {
        "build it": [("pause", 10)], "speed up the parser": [("pause", 1.0), text(CARD), done()]})
    app.config.assume_and_flag = True

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await started(app, pilot, folder, prompt="build it")
            app.assumed.add(["Kept the cache in memory rather than on disk"], session_id="s-1", title="Cache")
            app.cards_changed()
            app._batch_check(now=app._next_batch)  # a batch time with only an assumption to review: no ring
            assert rang == [] and rings() == []
            parser = await started(app, pilot, folder, prompt="speed up the parser")
            await started(app, pilot, folder)
            await until(pilot, lambda: parser.key in app._held)
            app._batch_check(now=app._next_batch)
            await pilot.pause(0.1)
            assert rang == [1]
            (toast,) = alerts(app)
            assert toast.title == "1 decision waiting" and "Also 1 assumption to review" in toast.message
            (ring,) = rings()
            assert ring["sessions"] == [parser.key]  # what it rang for: the decision, not the assumption

    asyncio.run(go())
