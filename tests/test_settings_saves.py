"""Saving the settings without holding up keys: when config.yaml is written, by what, and what a save must keep."""

import asyncio
import threading

import pytest
import yaml
from conftest import common, human, text, write_jsonl

from agentlens import config as config_mod, tui as tui_mod
from agentlens.driver import PAUSED
from agentlens.tui import ALL, AgentlensApp
from test_tui import until

SAVED = [f"s-{n}" for n in range(6)]
ODD = ["café 中文", "🎉 shipped", "a: b # c", " spaces ", "9:00", "true", "two\nlines", "C:\\Users\\me", "it's \"quoted\"",
       "x" * 200 + " y" * 60, ""]


@pytest.fixture
def last_time(projects, tmp_path, isolated_home):
    """Six sessions agentlens ran last time, in its settings and with their transcripts."""
    folder = tmp_path / "repo"
    folder.mkdir()
    cfg = config_mod.Config(path=isolated_home / "config.yaml")
    for sid in SAVED:
        write_jsonl(projects / "repo" / f"{sid}.jsonl", common(
            [human(0, f"start {sid}"), {"type": "ai-title", "aiTitle": f"Work on {sid}"}, text(1, f"Done with {sid}.")],
            sid, cwd=str(folder)))
        cfg.remember_driven(sid, str(folder), f"start {sid}", "default")
    config_mod.save(cfg)
    return cfg.path


@pytest.fixture
def writes(monkeypatch):
    """Each time the settings are written, the thread it was on."""
    real, made = config_mod.write, []
    monkeypatch.setattr(config_mod, "write", lambda config: made.append(threading.get_ident()) or real(config))
    return made


def by_hand(path, **changes):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.safe_dump({**data, **changes}, sort_keys=False), encoding="utf-8")


def saved_ids(path):
    return [d["session_id"] for d in config_mod.load(path).driven_sessions]


def run(app, steps):
    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            await until(pilot, lambda: app._restored and not app._listing, steps=1000)
            await steps(pilot)
    asyncio.run(go())


# The file ---------------------------------------------------------------------------------


def odd_config(path):
    cfg = config_mod.Config(path=path, last_folder="C:\\Users\\me", batch_times=["9:00"], columns=3, refresh_seconds=1.5,
                            keys={"history": "h"}, machines=[config_mod.Machine("mursu", "me@mursu")])
    for n, title in enumerate(ODD):
        cfg.remember_driven(f"id-{n}", "D:/w", title, "plan")
        cfg.assign(f"id-{n}", title or "none")
    return cfg


def test_what_a_save_says_it_wrote_is_what_reading_the_file_again_gives(tmp_path):
    cfg = odd_config(tmp_path / "config.yaml")
    saved = config_mod.write(cfg)
    assert saved.path == cfg.path and saved.stamp == config_mod.stamp(cfg.path)
    assert saved.config == config_mod.reread(cfg.path) == config_mod.load(cfg.path)
    assert [d["title"] for d in saved.config.driven_sessions] == ODD
    saved.config.spaces[0].sessions.append("another")  # its own, not the app's settings
    assert "another" not in cfg.spaces[0].sessions


def test_the_file_is_the_same_with_and_without_the_c_yaml(tmp_path, monkeypatch):
    cfg = odd_config(tmp_path / "config.yaml")
    config_mod.save(cfg)
    quick = cfg.path.read_bytes()
    assert "🎉 shipped".encode() in quick  # not as an escape
    monkeypatch.setattr(config_mod, "_LOADER", yaml.SafeLoader)
    monkeypatch.setattr(config_mod, "_DUMPER", yaml.SafeDumper)
    config_mod.save(cfg)
    assert cfg.path.read_bytes() == quick
    assert [d["title"] for d in config_mod.load(cfg.path).driven_sessions] == ODD


@pytest.mark.parametrize("mistake", ["columns: [\n", "a: b: c\n", "\tx: 1\n", 'theme: "nord\n'])
def test_a_mistake_in_the_file_is_told_in_the_same_words_with_the_c_yaml(tmp_path, monkeypatch, mistake):
    path = tmp_path / "config.yaml"
    path.write_text("wall: lines\n" + mistake, encoding="utf-8")
    with pytest.raises(config_mod.Unreadable) as quick:
        config_mod.reread(path)
    monkeypatch.setattr(config_mod, "_LOADER", yaml.SafeLoader)
    with pytest.raises(config_mod.Unreadable) as slow:
        config_mod.reread(path)
    assert str(quick.value) == str(slow.value) and " on line " in str(quick.value)


# Sessions coming back ---------------------------------------------------------------------


def test_sessions_come_back_with_one_save_their_conversations_read_off_the_apps_thread(
        projects, last_time, writes, monkeypatch):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    read, real = [], app._past
    monkeypatch.setattr(app, "_past", lambda sid: read.append((sid, threading.get_ident())) or real(sid))

    async def steps(pilot):
        assert writes == [threading.get_ident()]
        assert [sid for sid, _ in read] == SAVED  # once each
        assert threading.get_ident() not in {thread for _, thread in read}
        assert [d.resume for d in app.driven.values()] == SAVED
        for d in app.driven.values():
            assert d.state == PAUSED and d.title == f"Work on {d.resume}"
            assert any(f"Done with {d.resume}." in str(e) for e in d.events)
        assert [d["title"] for d in config_mod.load(last_time).driven_sessions] == [f"Work on {s}" for s in SAVED]

    run(app, steps)


def test_one_open_elsewhere_at_launch_is_read_off_the_apps_thread_too_once_it_comes_back(
        projects, last_time, monkeypatch):
    listed = [{"sessionId": "s-2", "status": "idle", "name": "x", "kind": "interactive", "cwd": "D:\\work"}]
    app = AgentlensApp(provider=lambda: list(listed), root=projects, interval=60)
    read, real = [], app._past
    monkeypatch.setattr(app, "_past", lambda sid: read.append((sid, threading.get_ident())) or real(sid))

    async def steps(pilot):
        assert len(app.driven) == 5 and "s-2" not in [sid for sid, _ in read]
        listed.clear()
        app.action_refresh()
        await until(pilot, lambda: len(app.driven) == 6, steps=1000)
        assert [sid for sid, _ in read].count("s-2") == 1 and len(read) == 6
        assert threading.get_ident() not in {thread for _, thread in read}
        assert saved_ids(last_time) == SAVED
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)  # its pane is there: closing just as it's made isn't what this is about

    run(app, steps)


def test_a_crash_while_sessions_come_back_or_right_after_loses_none_of_them(projects, last_time, monkeypatch):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    at_each, real = [], app.open_driven

    def open_driven(*args, **kwargs):
        at_each.append(saved_ids(last_time))  # what an agentlens killed here leaves
        driven = real(*args, **kwargs)
        at_each.append(saved_ids(last_time))
        return driven

    monkeypatch.setattr(app, "open_driven", open_driven)

    async def steps(pilot):
        assert at_each == [SAVED] * 12
        assert saved_ids(last_time) == SAVED  # and before anything else has saved or it has quit

    run(app, steps)


def test_an_error_as_sessions_come_back_keeps_them_all_saved_and_saves_go_on(projects, last_time, monkeypatch):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    with pytest.raises(RuntimeError, match="half-way"):
        with app._one_save():
            app._save_config()
            raise RuntimeError("half-way")
    assert saved_ids(last_time) == SAVED
    app.config.show_times = False
    app._save_config()
    assert config_mod.load(last_time).show_times is False and saved_ids(last_time) == SAVED


def test_a_change_by_hand_before_sessions_come_back_is_taken_and_kept(projects, last_time):
    kept = [s for s in SAVED if s != "s-3"]

    def listing():  # as you save the file in your editor while the first listing is under way
        if not app._restored:
            data = yaml.safe_load(last_time.read_text(encoding="utf-8"))
            by_hand(last_time, history_days=3,
                    driven_sessions=[d for d in data["driven_sessions"] if d["session_id"] != "s-3"])
        return []

    app = AgentlensApp(provider=listing, root=projects, interval=60)

    async def steps(pilot):
        assert [d.resume for d in app.driven.values()] == kept and app.config.history_days == 3
        assert saved_ids(last_time) == kept and config_mod.load(last_time).history_days == 3

    run(app, steps)


def test_a_change_by_hand_while_sessions_come_back_is_taken_and_kept(projects, last_time, monkeypatch):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    real = app.open_driven

    def open_driven(*args, **kwargs):
        if kwargs["resume"] == "s-3":
            by_hand(last_time, history_days=4)
        return real(*args, **kwargs)

    monkeypatch.setattr(app, "open_driven", open_driven)

    async def steps(pilot):
        assert len(app.driven) == 6 and app.config.history_days == 4
        assert saved_ids(last_time) == SAVED and config_mod.load(last_time).history_days == 4

    run(app, steps)


def test_a_file_with_a_mistake_in_it_is_not_saved_over_as_sessions_come_back(projects, last_time):
    good = last_time.read_text(encoding="utf-8")
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    last_time.write_text(good + "columns: [\n", encoding="utf-8")

    async def steps(pilot):
        assert len(app.driven) == 6
        assert last_time.read_text(encoding="utf-8") == good + "columns: [\n"
        last_time.write_text(good.replace("history_days: 7", "history_days: 5"), encoding="utf-8")
        app._watch_settings()
        saved = config_mod.load(last_time)
        assert saved.history_days == 5 and saved_ids(last_time) == SAVED

    run(app, steps)


def test_a_file_just_written_is_not_read_again_and_a_later_change_by_hand_still_shows(
        projects, last_time, monkeypatch):
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    reads, real = [], config_mod.reread
    monkeypatch.setattr(config_mod, "reread", lambda path: reads.append(path) or real(path))

    async def steps(pilot):
        reads.clear()
        app.change_setting("show_times", False)
        app.change_setting("show_tools", False)
        app._watch_settings()
        assert not reads
        by_hand(last_time, history_days=3)
        app.change_setting("sidebar", False)
        saved = config_mod.load(last_time)
        assert len(reads) == 1
        assert (saved.history_days, saved.show_times, saved.show_tools, saved.sidebar) == (3, False, False, False)

    run(app, steps)


# The space you're in ----------------------------------------------------------------------


def in_spaces(path):
    cfg = config_mod.load(path)
    for name in ("one", "two"):
        cfg.keep(name)
    config_mod.save(cfg)


def last_space(path):
    return config_mod.load(path).last_space


def test_going_through_spaces_saves_the_one_you_end_in_once_a_moment_later(projects, last_time, writes, monkeypatch):
    monkeypatch.setattr(tui_mod, "SPACE_SAVE_SECONDS", 0.3)
    in_spaces(last_time)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(pilot):
        writes.clear()
        for name in ("one", "two", ALL, "two"):
            app._set_space(name)
        assert not writes and last_space(last_time) is None
        await until(pilot, lambda: last_space(last_time) == "two", steps=1000)
        await pilot.pause(0.5)
        assert len(writes) == 1
        # Another save meanwhile has it, and there's none after that.
        app._set_space("one")
        app.change_setting("show_times", False)
        assert last_space(last_time) == "one" and len(writes) == 2
        await pilot.pause(0.5)
        assert len(writes) == 2

    run(app, steps)


def test_quitting_saves_the_space_you_just_went_to(projects, last_time, monkeypatch):
    monkeypatch.setattr(tui_mod, "SPACE_SAVE_SECONDS", 60)
    in_spaces(last_time)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(pilot):
        app._set_space("one")
        by_hand(last_time, history_days=3)  # and what you changed in the file just before stays
        assert last_space(last_time) is None
        await pilot.press("q")

    run(app, steps)
    assert (last_space(last_time), config_mod.load(last_time).history_days) == ("one", 3)
    assert saved_ids(last_time) == SAVED


def test_quitting_does_not_save_the_space_over_a_file_with_a_mistake_in_it(projects, last_time, monkeypatch):
    monkeypatch.setattr(tui_mod, "SPACE_SAVE_SECONDS", 60)
    in_spaces(last_time)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    async def steps(pilot):
        app._set_space("one")
        with last_time.open("a", encoding="utf-8") as file:
            file.write("columns: [\n")
        await pilot.press("q")

    run(app, steps)
    assert last_time.read_text(encoding="utf-8").endswith("columns: [\n")


def test_quitting_while_the_settings_cannot_be_written_still_quits(projects, last_time, monkeypatch):
    monkeypatch.setattr(tui_mod, "SPACE_SAVE_SECONDS", 60)
    in_spaces(last_time)
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)

    def full(config):
        raise OSError("the disk is full")

    async def steps(pilot):
        monkeypatch.setattr(config_mod, "write", full)
        app._set_space("one")
        await pilot.press("q")

    run(app, steps)
    assert saved_ids(last_time) == SAVED
