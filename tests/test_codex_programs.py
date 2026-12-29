"""Whether a Codex running now could still be at a turn with no end saved. The programs are made up, but for the
last test, which lists this computer's."""

import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agentlens.adapters import codex_programs
from agentlens.adapters.codex_programs import Program, others_started, parse_ps

REAL = codex_programs.may_be_running  # before conftest's stand-in for it
NOW = datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc)
M = timedelta(minutes=1)
ME = Program(10, 1, "python.exe", NOW - 60 * M)
APP = Program(20, 2, "codex.exe", NOW - 30 * M)


def started(*programs):
    return others_started(lambda: [ME, *programs], me=10)


def test_agentlenss_own_and_codexs_helpers_dont_count():
    assert started(
        APP,
        Program(21, 20, "codex.exe", None),  # the app's own helper, run as another user
        Program(22, 1, "codex-windows-sandbox-service.exe", NOW - 900 * M),
        Program(30, 10, "codex.exe", NOW - 59 * M),  # the wall's
        Program(31, 10, "node.exe", None), Program(32, 31, "codex.exe", NOW - 5 * M),  # a pane's, through npm's
    ) == [APP.started]


def test_one_older_than_agentlens_isnt_its_own_whatever_its_parents_number():
    assert started(Program(30, 10, "codex", NOW - 90 * M)) == [NOW - 90 * M]


def test_what_cant_be_listed_isnt_known():
    def fails():
        raise OSError("no")
    assert others_started(fails) is None and others_started(lambda: [APP], me=10) is None


@pytest.mark.parametrize("running, began, expected", [
    ([], NOW - M, False),  # no Codex at all
    ([NOW - 30 * M], NOW - 31 * M, False),  # it started after the turn did
    ([NOW - 30 * M], NOW - 29 * M, True),
    ([NOW - 30 * M], NOW - 30 * M - timedelta(seconds=1), True),  # the same second, rounded
    ([NOW - 30 * M, NOW - 90 * M], NOW - 60 * M, True),
    ([None], NOW - 60 * M, True),  # one whose start can't be told
    (None, NOW - 60 * M, True),
    ([], None, True),
])
def test_a_turn_can_only_be_run_by_a_codex_older_than_it(monkeypatch, running, began, expected):
    monkeypatch.setattr(codex_programs, "others_started", lambda: running)
    assert REAL(began, fresh=True) is expected


def test_ps_is_read():
    found = parse_ps("    1     0 Mon Dec 29 17:08:33 2026 /sbin/launchd\n"
                     "  431     1 Tue Dec  1 07:05:02 2026 /Applications/My Codex.app/Contents/codex\nodd\n")
    assert [(p.pid, p.parent, p.name) for p in found] == [(1, 0, "launchd"), (431, 1, "codex")]
    assert found[1].started == datetime(2026, 12, 1, 7, 5, 2).astimezone(timezone.utc)


@pytest.mark.skipif(sys.platform not in ("win32", "darwin", "linux"), reason="no list of programs here")
def test_this_computers_programs_are_listed_with_this_one():
    (me,) = [p for p in codex_programs._programs() if p.pid == os.getpid()]
    assert me.parent == os.getppid()
    assert timedelta(0) <= datetime.now(timezone.utc) - me.started + codex_programs.ROUNDING < timedelta(days=1)
