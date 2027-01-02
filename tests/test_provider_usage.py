"""Each provider's plan usage by itself: whose the meter shows where, and what it says when it isn't known. Codex's
answers are made up, laid out as its app-server gives them; no test starts Codex or Claude Code."""

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest
from codex_records import FakeServer, conversation, program
from conftest import settings_filled
from test_codex_panes import StandIn, replied, session, settle
from test_tui import entry, make_projects, run_app, until
from test_usage import PRINTED
from textual.widgets import Select

from agentlens import config as config_mod, providers, settings_file, usage
from agentlens.adapters import codex as codex_mod
from agentlens.adapters.codex import AppServer, Codex, CodexError, Refused, limits_changed, plan_limits
from agentlens.tui import AgentlensApp, UsageScreen, ZoomScreen
from agentlens.usage import Usage, Window

CLAUDE, CODEX = providers.CLAUDE, providers.CODEX
BOTH = [CLAUDE, CODEX]
COLORS = ("blue", "yellow", "red")
NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch):
    def looked():
        raise AssertionError("looked for Codex")

    monkeypatch.setattr(codex_mod, "find_codex", looked)


def now() -> datetime:
    return datetime.now(timezone.utc)


def snapshot(session: float = 21, week: float = 63, **more) -> dict:
    later = int((now() + timedelta(hours=3)).timestamp())
    return {"limitId": "codex", "limitName": None, "planType": "plus", "credits": None, "rateLimitReachedType": None,
            "primary": {"usedPercent": session, "windowDurationMins": 300, "resetsAt": later},
            "secondary": {"usedPercent": week, "windowDurationMins": 10080, "resetsAt": later + 86_400 * 3}, **more}


def make_app(projects, server, picked=BOTH, **settings) -> AgentlensApp:
    make_projects(projects)
    app = AgentlensApp(provider=lambda: [entry("waiting", "idle", 1)], root=projects, interval=60,
                       config=config_mod.Config(**{"providers": list(picked), "usage_minutes": 5.0, **settings}))
    if server is not None:
        conversation(server, "t-1", now() - timedelta(hours=2))
        app.reader_factories["codex"] = lambda codex: Codex("codex", connect=server)
    return app


def codex_server(**more) -> FakeServer:
    server = FakeServer()
    server.limits = {"rateLimits": snapshot(**more), "rateLimitsByLimitId": None}
    return server


def wall(app) -> str:
    return str(app.screen_stack[0].query_one("#usage-meter").content)


def zoomed(app) -> str:
    return str(app.screen.query_one("#zoom-usage").content)


def body(app) -> str:
    return str(app.screen.query_one("#body").content)


def limit_reads(server) -> int:
    return sum(method == "account/rateLimits/read" for method, _ in server.asked)


async def zoom(app, pilot, session_id) -> None:
    app._focus_key(session_id)
    await pilot.pause(0.1)
    await pilot.press("enter")
    await until(pilot, lambda: isinstance(app.screen, ZoomScreen) and app.screen.session_id == session_id)
    # Laid out too: until it is, it has no place on the screen, and a click on it lands on something else.
    await until(pilot, lambda: zoomed(app) != "" and app.screen.query_one("#zoom-usage").region.width > 0)
    await pilot.pause()


async def usage_opened(app, pilot) -> None:
    """Once the usage screen is there with what it says. It's the app's screen before its widgets are mounted, and
    closed while they still are, its header looks for a title that's gone."""
    await until(pilot, lambda: isinstance(app.screen, UsageScreen) and body(app) != "")
    await pilot.pause()  # and its widgets have done what mounting them left to do


# What Codex says ----------------------------------------------------------------------------------


def test_codexs_windows_are_named_by_how_long_they_are():
    windows, notes = plan_limits({"rateLimits": snapshot(21, 100)})
    assert [(w.key, w.title, w.used, w.status) for w in windows] == [
        ("five_hour", "Session", 0.21, "allowed"), ("seven_day", "Week", 1.0, "rejected")]
    assert all(w.resets_at is not None for w in windows) and notes == ["Plan: plus"]
    # The week alone, listed first, is still the week; and one of another length says what it is.
    only = snapshot(primary={"usedPercent": 5, "windowDurationMins": 10080}, secondary=None)
    assert [(w.key, w.resets_at) for w in plan_limits({"rateLimits": only})[0]] == [("seven_day", None)]
    month = snapshot(primary={"usedPercent": 5, "windowDurationMins": 43200}, secondary={"usedPercent": 1})
    assert [w.title for w in plan_limits({"rateLimits": month})[0]] == ["30 days", "Second limit"]


def test_a_models_own_limit_stays_apart_from_the_plans():
    other = snapshot(90, 10, limitId="codex_other", limitName="Some model")
    windows, _ = plan_limits({"rateLimits": snapshot(), "rateLimitsByLimitId": {"codex": snapshot(), "codex_other": other}})
    assert [w.key for w in windows] == ["five_hour", "seven_day", "codex_other:five_hour", "codex_other:seven_day"]
    known = Usage(checked=NOW)
    known.merge(windows)
    line = usage.meter(known, NOW, COLORS, name="Codex").plain
    assert "Session (Some model)" in line and "90%" in line and "Week (Some model)" not in line  # nearly used: shown
    assert [w.key for w in limits_changed(other)] == ["codex_other:five_hour", "codex_other:seven_day"]


def test_what_codex_leaves_out_isnt_made_up():
    empty = snapshot(primary=None, secondary={"usedPercent": None, "windowDurationMins": 10080})
    assert plan_limits({"rateLimits": empty})[0] == []
    for unknown in ({}, {"rateLimits": None}, {"rateLimits": [1], "rateLimitsByLimitId": 7}):
        with pytest.raises(Refused):
            plan_limits(unknown)
    assert limits_changed(None) == [] and limits_changed({"tokenUsage": {"total": 5}}) == []


def test_it_asks_codex_over_the_connection_the_wall_reads_with(tmp_path):
    server = AppServer(program(tmp_path))
    try:
        assert server.call("account/rateLimits/read", None)["rateLimits"]["primary"]["usedPercent"] == 12
    finally:
        server.close()


def test_a_session_run_here_passes_on_what_codex_says_of_the_limits(tmp_path):
    stand_in = StandIn(tmp_path, turns={"go": [{"limits": snapshot(44)}, {"say": "Done."}]})
    heard = []

    async def go():
        d = session(stand_in, str(tmp_path), on_rate_limit=heard.append)
        await d.start("go")
        await settle(lambda: replied(d, "Done."))
        await d.close()

    asyncio.run(go())
    assert [(w.key, w.used) for w in heard[0]] == [("five_hour", 0.44), ("seven_day", 0.63)]


# The line ----------------------------------------------------------------------------------------


def test_the_meter_says_when_a_named_plan_isnt_known_and_claude_code_alone_stays_as_it_was():
    def line(known, name="Codex"):
        return usage.meter(known, NOW, COLORS, name=name).plain

    assert line(Usage()) == "Codex usage not known yet"
    assert line(Usage(error="no such method")) == "Codex usage unavailable"
    assert line(Usage(checked=NOW)) == "Codex no plan limits"
    assert line(Usage(error="timed out"), name="") == ""
    old = Usage(checked=NOW - timedelta(hours=1), last_run=True)
    old.merge([Window("five_hour", 0.3)])
    at = f"{old.checked.astimezone():%H:%M}"
    assert line(old).endswith(f"as of {at}") and "as of" not in line(old, name="")


def test_a_window_that_has_reset_since_is_dimmed():
    known = Usage(checked=NOW - timedelta(minutes=5), asked=NOW - timedelta(minutes=5))
    known.merge([Window("five_hour", 0.95, NOW - timedelta(minutes=1)), Window("seven_day", 0.95, NOW + timedelta(days=1))])
    text = usage.meter(known, NOW, COLORS)
    styles = {text.plain[s.start:s.end]: str(s.style) for s in text.spans}
    assert styles["Session "] == "dim" and "Week " not in styles


def test_a_narrow_line_drops_the_least_first():
    known = Usage(checked=NOW)
    known.merge([Window("five_hour", 0.2, NOW + timedelta(hours=2)), Window("seven_day", 0.9, NOW + timedelta(days=2))])
    full = usage.meter(known, NOW, COLORS, name="Codex")
    assert usage.meter(known, NOW, COLORS, name="Codex", fit=full.cell_len).plain == full.plain
    for fit in range(full.cell_len, 16, -1):
        line = usage.meter(known, NOW, COLORS, name="Codex", fit=fit)
        assert line.cell_len <= fit and line.plain.startswith("Codex") and "90%" in line.plain
    assert usage.meter(known, NOW, COLORS, name="Codex", fit=16).plain == "Codex  Week 90%"


# The setting --------------------------------------------------------------------------------------


@pytest.mark.parametrize("wanted, picked, shown", [
    (None, [CLAUDE], CLAUDE), (None, BOTH, CLAUDE), (None, [CODEX], CODEX), ("codex", BOTH, CODEX),
    ("Codex", BOTH, CODEX), ("codex", [CLAUDE], CLAUDE), ("claude", [CODEX], CODEX), ("somebody", BOTH, CLAUDE),
])
def test_whose_the_wall_shows(wanted, picked, shown):
    data = {"providers": picked, **({"usage_provider": wanted} if wanted else {})}
    assert config_mod.parse(data).meter_provider() == shown


def test_the_pick_is_saved_and_stays_on_this_pc(tmp_path):
    mine = config_mod.Config(path=tmp_path / "config.yaml", providers=BOTH, usage_provider=CODEX)
    config_mod.save(mine)
    assert config_mod.load(mine.path).usage_provider == CODEX
    assert "usage_provider" not in settings_file.export(mine, tmp_path / "out.yaml").read_text(encoding="utf-8")


# The app ------------------------------------------------------------------------------------------


def test_claude_code_alone_never_asks_codex(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    app = make_app(projects, None, picked=[CLAUDE], usage_provider=CODEX)

    async def steps(app, pilot):
        await until(pilot, lambda: "49%" in wall(app))
        app.refresh_usage(CODEX)
        app._usage_due()
        await app.workers.wait_for_complete()
        assert "codex" not in app.sources and CODEX not in app.usage_asking
        assert wall(app).startswith("Session") and "Claude Code" not in wall(app)
        await pilot.press("U")
        await until(pilot, lambda: "49% used" in body(app))
        assert body(app).startswith("Plan usage\n") and "From your own Claude Code's /usage" in body(app)

    run_app(app, steps)
    assert not usage.cache_path(CODEX).exists()


def test_codex_alone_shows_codexs_and_never_asks_claude_code(projects, monkeypatch):
    asks = []
    monkeypatch.setattr("agentlens.usage.run_probe", lambda claude, timeout=60: asks.append(1) or PRINTED)
    app = make_app(projects, codex_server(), picked=[CODEX])

    async def steps(app, pilot):
        await until(pilot, lambda: "21%" in wall(app))
        assert wall(app).startswith("Codex") and "49%" not in wall(app)
        app.refresh_usage()
        app._usage_due()
        await app.workers.wait_for_complete()
        await pilot.press("U")
        await until(pilot, lambda: isinstance(app.screen, UsageScreen) and "21% used" in body(app))
        assert "Plan: plus" in body(app) and "/usage" not in body(app)

    run_app(app, steps)
    assert asks == [] and usage.cache_path(CODEX).exists() and not usage.cache_path().exists()


def test_zoomed_in_its_the_sessions_and_back_on_the_wall_yours(projects, no_usage_probe):
    """A read-only Codex session has it as well: the plan's limits need no session run here."""
    no_usage_probe.append(PRINTED)
    app = make_app(projects, codex_server())
    assert app.config.drive == []

    async def steps(app, pilot):
        await until(pilot, lambda: "49%" in wall(app) and bool(app.usages[CODEX].windows))
        assert wall(app).startswith("Claude Code") and "21%" not in wall(app)
        await zoom(app, pilot, "codex-t-1")
        assert zoomed(app).startswith("Codex") and "21%" in zoomed(app) and "49%" not in zoomed(app)
        assert "49%" in wall(app)  # the wall's own, under it
        await pilot.click("#zoom-usage")
        await usage_opened(app, pilot)
        assert app.screen.provider == CODEX and "21% used" in body(app) and "49% used" not in body(app)
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(app.screen, ZoomScreen))
        await pilot.press("U")  # and the key, from the same place
        await usage_opened(app, pilot)
        assert app.screen.provider == CODEX
        await pilot.press("escape")
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        assert wall(app).startswith("Claude Code") and "49%" in wall(app)
        await zoom(app, pilot, "waiting")
        assert zoomed(app).startswith("Claude Code") and "49%" in zoomed(app)
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        await pilot.click("#usage-meter")
        await usage_opened(app, pilot)
        assert app.screen.provider == CLAUDE

    run_app(app, steps)


def test_checking_now_asks_only_the_one_youre_looking_at(projects, monkeypatch):
    asks = []
    monkeypatch.setattr("agentlens.usage.run_probe", lambda claude, timeout=60: asks.append(1) or PRINTED)
    server = codex_server()
    app = make_app(projects, server, usage_provider=CODEX)

    async def steps(app, pilot):
        await until(pilot, lambda: "21%" in wall(app) and app.usage.checked is not None)
        await app.workers.wait_for_complete()
        claude, codex = len(asks), limit_reads(server)
        await pilot.press("U")
        await usage_opened(app, pilot)
        server.limits ={"rateLimits": snapshot(35)}
        before = app.usage.checked
        app.screen.action_check()
        await until(pilot, lambda: "35% used" in body(app))
        assert (len(asks), limit_reads(server)) == (claude, codex + 1) and app.usage.checked == before

    run_app(app, steps)


def test_picking_another_in_the_settings_changes_the_wall_at_once(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    app = make_app(projects, codex_server())

    async def steps(app, pilot):
        await until(pilot, lambda: "49%" in wall(app) and bool(app.usages[CODEX].windows))
        app.action_settings()
        await until(pilot, lambda: settings_filled(app))
        select = app.screen.query_one("#set-usage-provider", Select)
        assert select.value == CLAUDE and app.screen.query_one("#set-usage-provider-row").display
        select.value = CODEX
        await until(pilot, lambda: wall(app).startswith("Codex") and "21%" in wall(app))
        assert config_mod.load(app.config.path).usage_provider == CODEX
        app.screen.query_one("#set-providers", Select).value = (CLAUDE,)  # Codex off: Claude Code's, unnamed again
        await until(pilot, lambda: wall(app).startswith("Session"))
        assert not app.screen.query_one("#set-usage-provider-row").display
        assert app.config.usage_provider == CODEX and not app.usages[CODEX].windows  # the pick waits for it
        app.screen.query_one("#set-providers", Select).value = (CLAUDE, CODEX)
        await until(pilot, lambda: wall(app).startswith("Codex") and "21%" in wall(app))

    run_app(app, steps, size=(160, 60))


def test_codex_failing_says_so_and_leaves_claude_codes(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    server = codex_server()
    server.limits = Refused("Codex couldn't do account/rateLimits/read: sign in with ChatGPT")
    app = make_app(projects, server, usage_provider=CODEX)

    async def steps(app, pilot):
        await until(pilot, lambda: wall(app) == "Codex usage unavailable" and bool(app.usage.windows))
        assert app.usage.error == ""
        await pilot.press("U")
        await until(pilot, lambda: "Couldn't ask Codex" in body(app) and CODEX not in app.usage_asking)
        assert "sign in with ChatGPT" in body(app) and "49%" not in body(app)
        await pilot.press("escape")
        await zoom(app, pilot, "waiting")
        assert "49%" in zoomed(app) and "unavailable" not in zoomed(app)

    run_app(app, steps)


def test_a_reading_from_the_last_launch_is_said_to_be_old_until_codex_answers(projects):
    saved = Usage(checked=now() - timedelta(minutes=30))
    saved.merge([Window("five_hour", 0.77, now() + timedelta(hours=1), label="Session")])
    usage.save_cached(saved, usage.cache_path(CODEX))
    server = codex_server()
    server.limits = CodexError("Codex didn't answer within 20 seconds.")
    app = make_app(projects, server, picked=[CODEX])
    assert not app.usage.windows  # Claude Code's has nothing of it

    async def steps(app, pilot):
        await until(pilot, lambda: app.usages[CODEX].error != "")
        assert "77%" in wall(app) and f"as of {saved.checked.astimezone():%H:%M}" in wall(app)
        server.limits = {"rateLimits": snapshot()}
        app.refresh_usage(CODEX)
        await until(pilot, lambda: "21%" in wall(app))
        assert "as of" not in wall(app) and "77%" not in wall(app) and app.usages[CODEX].error == ""

    run_app(app, steps)


def test_an_answer_that_comes_after_codex_was_turned_off_isnt_taken(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    app = make_app(projects, codex_server())

    async def steps(app, pilot):
        await until(pilot, lambda: bool(app.usages[CODEX].windows))
        asked = app.usages[CODEX]
        app.change_setting("providers", [CLAUDE])
        app._plan_read("codex", asked, [Window("five_hour", 0.99)], [], "")
        app._rate_limit_seen([Window("five_hour", 0.98)], CODEX)
        await pilot.pause(0.1)
        assert not app.usages[CODEX].windows and "49%" in wall(app)

    run_app(app, steps)


def test_a_slow_codex_doesnt_hold_up_claude_codes(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    answer, server = threading.Event(), codex_server()

    class Slow(Codex):
        def limits(self):
            answer.wait(10)
            return super().limits()

    app = make_app(projects, server)
    app.reader_factories["codex"] = lambda codex: Slow("codex", connect=server)

    async def go():
        async with app.run_test(size=(160, 40)) as pilot:
            try:
                await until(pilot, lambda: "49%" in wall(app) and app.usage_asking == {CODEX})
                assert str(usage.meter(app.usages[CODEX], now(), COLORS, name="Codex")) == "Codex usage not known yet"
            finally:
                answer.set()
            await until(pilot, lambda: bool(app.usages[CODEX].windows))

    asyncio.run(go())


def test_a_sessions_rate_limit_event_moves_only_its_own_providers(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    app = make_app(projects, codex_server(), budget_dollars=100.0)

    async def steps(app, pilot):
        await until(pilot, lambda: "49%" in wall(app) and bool(app.usages[CODEX].windows))
        app._rate_limit_seen([Window("five_hour", 0.91)], CODEX)
        assert app.usages[CODEX].windows["five_hour"].used == 0.91 and app.usage.windows["five_hour"].used == 0.49
        assert app._five_hour_used() == 0.49  # a goal's limit goes by Claude Code's
        app._rate_limit_seen([Window("five_hour", 0.52)])
        assert app.usages[CODEX].windows["five_hour"].used == 0.91 and app.usage.windows["five_hour"].used == 0.52
        # One budget for both, beside each one's own limits.
        await until(pilot, lambda: "budget" in app.usage.windows)
        assert app.usages[CODEX].windows["budget"] == app.usage.windows["budget"]

    run_app(app, steps)


def test_in_a_narrow_terminal_the_meter_fits_its_line(projects, no_usage_probe):
    no_usage_probe.append(PRINTED)
    app = make_app(projects, codex_server())

    async def steps(app, pilot):
        await until(pilot, lambda: "49%" in wall(app) and bool(app.usages[CODEX].windows))
        for width in (80, 60, 160):
            await pilot.resize_terminal(width, 30)
            await until(pilot, lambda: app.size.width == width)
            await pilot.pause(0.2)
            meter = app.query_one("#usage-meter")
            assert "49%" in wall(app) and meter.region.right <= width, width
            assert len(wall(app)) <= meter.size.width, width  # none of it cut off
        assert "░" in wall(app) and "Week (Fable)" in wall(app)  # wide again: all of it
        await pilot.resize_terminal(80, 30)
        await pilot.pause(0.2)
        await zoom(app, pilot, "codex-t-1")
        await pilot.pause(0.2)
        meter, narrow = app.screen.query_one("#zoom-usage"), len(zoomed(app))
        assert "63%" in zoomed(app) and meter.region.right <= 80 and narrow <= meter.size.width
        # Resized while zoomed in, its meter follows too, both ways.
        await pilot.resize_terminal(160, 30)
        await until(pilot, lambda: len(zoomed(app)) > narrow)
        assert "21%" in zoomed(app) and "63%" in zoomed(app) and "░" in zoomed(app)
        wide = len(zoomed(app))
        await pilot.resize_terminal(80, 30)
        await until(pilot, lambda: len(zoomed(app)) < wide and meter.region.right <= 80)
        await pilot.pause(0.2)
        assert "63%" in zoomed(app) and len(zoomed(app)) <= meter.size.width
        # And the wall's, once it shows again at another width than it was left at.
        await pilot.resize_terminal(160, 30)
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1 and "░" in wall(app) and "Week (Fable)" in wall(app))

    run_app(app, steps)
