"""Full sweeps of the garbage collector wait until you pause (agentlens.tidying)."""

import gc

import pytest

from agentlens import tidying


@pytest.fixture
def sweeps(monkeypatch):
    done = []
    monkeypatch.setattr(gc, "collect", lambda *a: done.append("sweep"))
    monkeypatch.setattr(gc, "freeze", lambda: done.append("apart"))
    return done


def waiting(monkeypatch, n):
    monkeypatch.setattr(gc, "get_count", lambda: (0, 0, n))


def test_a_sweep_waits_until_you_pause_but_not_for_ever(sweeps, monkeypatch):
    tidier = tidying.Tidier()
    waiting(monkeypatch, tidying.DUE - 1)
    assert not tidier.check(quiet=60)  # none due
    waiting(monkeypatch, tidying.DUE)
    assert not tidier.check(quiet=0.5) and sweeps == []  # you're at the keys
    assert tidier.check(quiet=60) and sweeps == ["sweep", "apart"]
    assert tidier.check(quiet=60) and sweeps[2:] == ["sweep"]  # what's from launch is set apart once
    waiting(monkeypatch, tidying.OVERDUE)
    assert tidier.check(quiet=0.5)


def test_nothing_is_set_apart_before_the_sessions_are_read(sweeps, monkeypatch):
    tidier = tidying.Tidier()
    waiting(monkeypatch, tidying.DUE)
    assert tidier.check(quiet=60, loaded=False) and sweeps == ["sweep"]
    assert tidier.check(quiet=60) and sweeps == ["sweep", "sweep", "apart"]


def test_python_starts_none_itself_until_agentlens_stops():
    before = gc.get_threshold()
    tidier = tidying.Tidier()
    tidier.start()
    try:
        assert gc.get_threshold() == (*before[:2], tidying.NEVER)
    finally:
        tidier.stop()
    assert gc.get_threshold() == before
