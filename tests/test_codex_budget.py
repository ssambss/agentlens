"""What Codex's sessions cost, in the one monthly budget for all the programs you show, and Codex in the commands for
scripting. The files are made up, laid out as Codex 0.180 writes them, but for the last, which the real Codex writes."""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from codex_records import FakeServer, conversation, entry, said, thread, turn, you
from conftest import common, human, text, write_jsonl
from real_codex import RealCodex, needs_codex
from test_provider_usage import PRINTED, body, codex_server, make_app
from test_tui import run_app, until

from agentlens import budget, cli, config as config_mod, link, providers
from agentlens.adapters import codex_prices, codex_used
from agentlens.adapters.codex import Codex
from agentlens.providers.base import Provider

NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
M = 1_000_000


def reply(n: str, when: str, model: str = "gpt-6.2-sol", **usage) -> dict:
    return {"type": "token_usage_record", "timestamp": when, "payload": {"response_id": n, "model": model, "usage": {
        "input_tokens": 0, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 0, **usage}}}


def rollout(home: Path, thread_id: str, *records: dict, day: str = "2026-11-20", cwd: str = "D:\\work\\demo",
            archived: bool = False, session: str = "", at: datetime | None = None) -> Path:
    folder = home / "archived_sessions" if archived else home / "sessions" / day.replace("-", "/")
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"rollout-{day}T00-00-00-{thread_id}.jsonl"
    meta = {"type": "session_meta", "payload": {"id": thread_id, "session_id": session or thread_id, "cwd": cwd}}
    file.write_text("".join(json.dumps(r) + "\n" for r in (meta, *records)), encoding="utf-8")
    if at is not None:
        os.utime(file, (at.timestamp(), at.timestamp()))
    return file


def compressed(file: Path) -> Path:
    """As Codex leaves one it hasn't written to for a while."""
    zstd = pytest.importorskip("compression.zstd" if sys.version_info >= (3, 14) else "backports.zstd")
    made = file.with_name(file.name + ".zst")
    made.write_bytes(zstd.compress(file.read_bytes()))
    os.utime(made, (file.stat().st_mtime, file.stat().st_mtime))
    file.unlink()
    return made


@pytest.fixture
def home(monkeypatch, tmp_path) -> Path:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return tmp_path / "codex"


def test_a_reply_is_priced_by_its_models_list_price_what_it_read_and_wrote_apart():
    used = {"input_tokens": 200_000, "cached_input_tokens": 100_000, "cache_write_input_tokens": 50_000, "output_tokens": 10_000}
    assert codex_prices.cost_of("gpt-6.3-astra", used) == pytest.approx(0.05 * 8 + 0.1 * 0.4 + 0.05 * 10 + 0.01 * 40)
    assert codex_prices.cost_of("gpt-5.4-mini", {"output_tokens": M}) == pytest.approx(4.5)  # not gpt-5.4's
    assert codex_prices.cost_of("codex-auto-review", {"output_tokens": M}) == pytest.approx(10)  # has none of its own
    # A long request costs more, all of it; counts that aren't there, or aren't numbers, are none.
    assert codex_prices.cost_of("gpt-6.2-sol", {"input_tokens": M, "output_tokens": M}) == pytest.approx(2 * 2 + 10 * 1.5)
    assert codex_prices.cost_of("gpt-6.2-sol", {"input_tokens": None, "output_tokens": "5"}) == 0


def test_the_month_has_codexs_replies_once_each_archived_and_compressed_ones_too(tmp_path, home):
    a = reply("a", "2026-11-20T10:00:00Z", output_tokens=M)
    rollout(home, "one", a, reply("old", "2026-10-02T10:00:00Z", output_tokens=M))
    rollout(home, "fork", a, reply("b", "2026-11-21T10:00:00Z", output_tokens=M))  # has the first one's reply again
    rollout(home, "sub", reply("c", "2026-11-21T10:00:00Z", output_tokens=M), session="one")
    compressed(rollout(home, "kept", reply("d", "2026-11-03T10:00:00Z", output_tokens=M), day="2026-11-03", at=NOW))
    compressed(rollout(home, "gone", reply("e", "2026-11-04T10:00:00Z", output_tokens=M), archived=True, at=NOW))
    rollout(home, "before", reply("f", "2026-11-21T10:00:00Z", output_tokens=M), at=NOW - timedelta(days=60))
    spend = budget.Spend()
    assert spend.by_program(tmp_path, NOW, "", ["codex"]) == {"codex": pytest.approx(50)} and spend.cant == {}
    assert spend.month(tmp_path, NOW) == 0  # Claude Code's alone, unless it's asked for more
    (project := tmp_path / "proj").mkdir()
    (project / "s.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": "2026-11-20T10:00:00Z", "message": {
        "id": "a", "model": "claude-sonnet-5-5", "usage": {"output_tokens": M}}}), encoding="utf-8")
    assert spend.by_program(tmp_path, NOW, "", ["claude", "codex"]) == {
        "claude": pytest.approx(10), "codex": pytest.approx(50)}  # the same id in two programs is two replies


def test_what_cant_be_counted_says_why_and_leaves_the_others(tmp_path, home, monkeypatch):
    compressed(rollout(home, "one", reply("a", "2026-11-20T10:00:00Z", output_tokens=M), at=NOW))

    def unread(path):
        raise codex_used.NoZstd("no zstd here")

    monkeypatch.setattr(codex_used, "_open", unread)
    monkeypatch.setitem(providers.PROVIDERS, "bare", Provider("bare", "Bare", "Bare"))
    spend = budget.Spend()
    assert spend.by_program(tmp_path, NOW, "", ["claude", "codex", "bare"]) == {"claude": 0}
    assert spend.cant == {"codex": "no zstd here", "bare": "agentlens can't do that with Bare's sessions."}


def test_what_a_task_used_is_read_from_a_compressed_file_too(home):
    own = compressed(rollout(home, "t-1", reply("a", "2026-11-20T10:00:00Z", output_tokens=5)))
    sub = rollout(home, "t-2", reply("b", "2026-11-20T10:00:00Z", output_tokens=5), session="t-1", day="2026-11-21")
    assert codex_used.transcripts("t-1") == [own, sub]
    assert codex_used.replies(own)["a"][1]["output_tokens"] == 5
    own.write_bytes(own.read_bytes()[:30])  # still being written
    assert codex_used.replies(own) == {}


def test_a_closed_space_knows_where_codexs_sessions_worked(tmp_path, home, projects):
    rollout(home, "t-1", cwd="D:\\work\\parser\\src", at=NOW)
    compressed(rollout(home, "t-2", cwd="D:\\work\\docs", at=NOW - timedelta(days=1)))
    provider = providers.get("codex")
    assert list(provider.worked_in(projects, ("t-2",))) == ["D:\\work\\docs"]
    assert list(provider.worked_in(projects, name="parser")) == ["D:\\work\\parser\\src"]
    assert list(provider.worked_in(projects, name="pars")) == [] == list(provider.worked_in(projects, ("",)))
    app = make_app(projects, None)
    assert list(app._worked_in(["codex-t-1", "t-2"])) == ["D:\\work\\parser\\src"]  # t-2 would be Claude Code's
    app.config.providers = ["claude"]
    assert list(app._worked_in(["codex-t-1"], name="parser")) == []  # Codex's aren't looked for unless you picked it


def month_reply(n: str, **usage) -> dict:
    return reply(n, datetime.now(timezone.utc).isoformat(), **usage)


@pytest.mark.parametrize("picked", [["claude", "codex"], ["codex"]])
def test_the_meter_has_one_budget_for_the_programs_you_show(projects, home, no_usage_probe, picked):
    no_usage_probe.append(PRINTED)
    rollout(home, "t-1", month_reply("a", output_tokens=3 * M))
    app = make_app(projects, codex_server(), picked=picked, budget_dollars=100.0)

    async def steps(app, pilot):
        await until(pilot, lambda: all("budget" in app.usages[p].windows for p in picked))
        window = app.usages["codex"].windows["budget"]
        assert window.detail == "$30/$100" and window.label == "Budget (this PC)"
        app.action_usage("codex")
        await until(pilot, lambda: "$30.00" in body(app))
        assert "The budget, this month on this PC" in body(app) and ("Claude Code  $0.00" in body(app)) is (len(picked) > 1)
        await until(pilot, lambda: not app.usage_asking)
        app.refresh_usage("codex")  # its limits are read again: the budget stays beside them
        await until(pilot, lambda: not app.usage_asking and "five_hour" in app.usages["codex"].windows)
        assert "budget" in app.usages["codex"].windows
        app.change_setting("budget_dollars", 0.0)
        assert not any("budget" in app.usages[p].windows for p in picked)

    run_app(app, steps)


def test_with_claude_code_alone_codexs_files_arent_looked_at(projects, home, no_usage_probe, monkeypatch):
    no_usage_probe.append(PRINTED)
    monkeypatch.setattr(codex_used, "_files", lambda since=0.0: pytest.fail("looked"))
    app = make_app(projects, None, picked=["claude"], budget_dollars=100.0)

    async def steps(app, pilot):
        await until(pilot, lambda: "budget" in app.usage.windows)
        assert app.usage.windows["budget"].detail == "$0/$100"
        app.action_usage()
        await until(pilot, lambda: "$0/$100" in body(app))
        assert "The budget, this month" not in body(app)  # there's nothing to tell apart

    run_app(app, steps)


def test_another_machine_counts_the_programs_both_show(home, isolated_home, tmp_path):
    rollout(home, "t-1", month_reply("a", output_tokens=2 * M))

    class Out(list):
        send = list.append

    def spent(raw: dict) -> float:
        out = Out()
        budgets = link._Budgets(out, tmp_path)
        budgets.ask = lambda since, shown: budgets._answer(since, shown)
        assert link._ours(link.line({"type": "budget?", "since": "", **raw}), budgets)
        return out[0]["spent"]

    assert spent({"programs": ["claude", "codex"]}) == 0  # not on there
    config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", providers=["claude", "codex"]))
    assert spent({"programs": ["claude", "codex"]}) == 20 and spent({"programs": ["codex"]}) == 20
    assert spent({"programs": ["claude"]}) == 0 == spent({})  # nor asked for, as an agentlens from before doesn't


# The commands for scripting -----------------------------------------------------------------------------------------------


@pytest.fixture
def both(projects, isolated_home, monkeypatch):
    """A Claude Code session, and one of Codex's with a subagent."""
    write_jsonl(projects / "demo" / "abc-1.jsonl", common([human(0), text(1)], "abc-1"))
    server, at = FakeServer(), datetime.now(timezone.utc) - timedelta(hours=1)
    conversation(server, "01a2cd05-c29c-71a1", at)
    conversation(server, "01a2cd05-d000-71a1", at, name="Another")
    server.add(thread("sub-1", at, at, parentThreadId="01a2cd05-c29c-71a1", preview="Look around"),
               [turn("t", at, at)], [entry(said("Seen."), "t", at), entry(you("Look"), "t", at)])
    agents = server.threads.pop("sub-1")
    listed = server.call

    def call(method, params):
        if method == "thread/list" and (params or {}).get("sourceKinds"):
            return {"data": [agents[0]]}
        if (params or {}).get("threadId") == "sub-1":
            server.threads["sub-1"] = agents
            try:
                return listed(method, params)
            finally:
                del server.threads["sub-1"]
        return listed(method, params)

    server.call = call
    monkeypatch.setattr(Codex.__init__, "__defaults__", (None, server))
    monkeypatch.setattr("agentlens.live.open_sessions", lambda: [])

    def picked(*names):
        config_mod.save(config_mod.Config(path=isolated_home / "config.yaml", providers=list(names), codex_path="codex"))
        return server

    return picked


def ran(capsys, *command) -> tuple[int, str]:
    code = cli.main(list(command))
    return code, capsys.readouterr().out


def test_sessions_lists_the_programs_you_show(both, projects, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    root = ["--root", str(projects)]
    server = both("claude")
    _, out = ran(capsys, "sessions", *root)
    assert "abc-1" in out and "program" not in out and server.asked == []  # as before, and Codex isn't started
    both("claude", "codex")
    code, out = ran(capsys, "sessions", *root)
    assert code == 0 and "Claude Code" in out and "01a2cd05-c" in out and "01a2cd05-d" in out  # enough to tell them apart
    assert server.closed == 1
    assert "01a2cd05" not in ran(capsys, "sessions", "--project", "no-such", *root)[1]
    both("codex")
    _, out = ran(capsys, "sessions", *root)
    assert "abc-1" not in out and "Another" in out
    server.error = RuntimeError("Codex stopped.")
    code = cli.main(["sessions", *root])
    said = capsys.readouterr()
    assert code == 1 and "Codex's sessions couldn't be read: Codex stopped." in said.err and "No Codex sessions found" in said.out
    both("claude", "codex")
    assert "abc-1" in ran(capsys, "sessions", *root)[1]  # the others still come


def test_session_shows_one_of_codexs_by_its_own_id_with_its_subagents(both, projects, capsys):
    both("claude", "codex")
    root = ["--root", str(projects)]
    code, out = ran(capsys, "session", "01a2cd05-c", *root)
    assert code == 0 and "Codex · 01a2cd05-c29c-71a1" in out and "Look around" in out
    assert ran(capsys, "session", "codex-01a2cd05-c", *root)[0] == 0  # as agentlens has it
    code, out = ran(capsys, "session", "01a2cd05", *root)
    assert code == 1 and "2 session ids start with" in out and "  01a2cd05-d000-71a1" in out
    assert ran(capsys, "session", "abc", *root)[0] == 0


def test_watch_once_has_them_too(both, projects, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    root = ["--root", str(projects)]
    both("claude")
    assert "No open Claude Code sessions." in ran(capsys, "watch", "--once", *root)[1]
    both("claude", "codex")
    out = ran(capsys, "watch", "--once", *root)[1]
    assert "program" in out and "Codex" in out and "idle" in out
    monkeypatch.setattr("agentlens.live.open_sessions", lambda: pytest.fail("Claude Code isn't picked"))
    both("codex")
    assert "Another" in ran(capsys, "watch", "--once", *root)[1]
    assert "No open Codex sessions." in ran(capsys, "watch", "--once", "--project", "no-such", *root)[1]


def test_a_long_codex_sessions_journey_is_read_whole():
    server, at = FakeServer(), datetime.now(timezone.utc)
    turns = [turn(f"t-{i}", at, at, items=[you("Go"), said(f"Reply {i}")]) for i in range(400)]
    server.add(thread("long", at, at), turns)
    reader = Codex("codex", connect=server)
    assert [text for _, text in reader.replies("long")] == [f"Reply {i}" for i in range(400)]
    assert len(reader.conversation("long").feed) < 400  # what the wall has


@needs_codex
def test_the_real_codex_writes_what_the_budget_reads(tmp_path, monkeypatch):
    with RealCodex(tmp_path) as codex:
        codex.play()
        codex.turn(codex.thread())
        monkeypatch.setenv("CODEX_HOME", str(codex.home))
        (file,) = codex_used.written_since(datetime.now(timezone.utc) - timedelta(hours=1))
        found = codex_used.costs(file)
        assert found and all(abs(datetime.now(timezone.utc) - when) < timedelta(hours=1) for when, _ in found.values())
        assert list(codex_used.worked_in(name=codex.repo.name))
