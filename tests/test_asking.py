"""What a session said goes only to the program it runs in: a Codex session's to `codex`, never to `claude`. No real
CLI: whatever would start one is caught here."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from test_autopilot import ev
from test_codex_panes import StandIn, no_real_codex, session, settle  # noqa: F401 - the fixture is used by name

from agentlens import asking, autopilot, learned, providers
from agentlens.adapters import codex as codex_mod
from agentlens.autopilot import Decision
from agentlens.driver import WAITING
from agentlens.learned import Case, Rule

EVENTS = [ev("you", "why does Claude Code say no?"), ev("tool", "Bash: make"), ev("claude", "Built. Shall I go on?")]


@pytest.fixture
def ran(monkeypatch, isolated_home):
    """Every program started, with what it was given. Codex answers `answer`, as it writes it to its file."""
    runs = []

    def run(command, input="", **kwargs):
        runs.append({"cmd": command, "text": input, "cwd": kwargs.get("cwd")})
        if "-o" in command:
            shape = Path(command[command.index("--output-schema") + 1]).read_text(encoding="utf-8")
            runs[-1]["schema"] = json.loads(shape)
            if run.answer is not None:
                Path(command[command.index("-o") + 1]).write_text(json.dumps(run.answer), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, run.printed, "")

    run.answer, run.printed = {"action": "continue", "message": "go on", "reason": "Codex asked", "card": None}, "{}"
    monkeypatch.setattr(subprocess, "run", run)
    runs_and_answer = (runs, run)
    return runs_and_answer


def every_object(shape):
    if isinstance(shape, dict):
        if "properties" in shape:
            yield shape
        for value in shape.values():
            yield from every_object(value)
    elif isinstance(shape, list):
        for value in shape:
            yield from every_object(value)


def test_a_codex_turn_is_read_by_codex_and_the_words_say_codex_but_yours_stay(ran):
    runs, _ = ran
    got = autopilot.decide("autonomous", "Build", EVENTS, "Built. Shall I go on?", "my-codex", card=True, done=True,
                           learned=["pushes are mine"], provider=providers.CODEX)
    assert got == Decision("go on", "Codex asked")
    [run] = runs
    assert run["cmd"][:2] == ["my-codex", "exec"] and "--ephemeral" in run["cmd"]
    assert run["cmd"][run["cmd"].index("-s") + 1] == "read-only" and run["cwd"] == autopilot.workdir()
    assert "why does Claude Code say no?" in run["text"]  # your own words aren't touched
    assert "Claude" not in run["text"].replace("why does Claude Code say no?", "")
    assert "Codex ran: Bash: make" in run["text"] and "several Codex sessions" in run["text"]
    # Codex takes a shape only if every object names all its fields and allows no others.
    objects = list(every_object(run["schema"]))
    assert len(objects) > 3
    assert all(o["additionalProperties"] is False and o["required"] == list(o["properties"]) for o in objects)


def test_a_claude_code_turn_is_asked_as_before():
    assert autopilot.prompt("autonomous", "B", EVENTS, "x", card=True) == autopilot.prompt(
        "autonomous", "B", EVENTS, "x", card=True, speaker=providers.get(providers.CLAUDE).speaker)
    assert "Claude's reply this turn:" in autopilot.prompt("autonomous", "B", EVENTS, "x")


def test_without_an_answer_from_codex_it_raises_and_asks_no_one_else(ran, monkeypatch):
    runs, run = ran
    run.answer, run.printed = None, '{"type": "turn.failed", "error": {"message": "limit reached"}}'
    with pytest.raises(RuntimeError, match="limit reached"):
        autopilot.decide("autonomous", "", EVENTS, "x", "my-codex", provider=providers.CODEX)
    monkeypatch.setattr(codex_mod, "find_codex", lambda: None)
    with pytest.raises(RuntimeError, match="isn't installed"):
        autopilot.decide("autonomous", "", EVENTS, "x", provider=providers.CODEX)
    with pytest.raises(RuntimeError, match="can't ask"):
        autopilot.decide("autonomous", "", EVENTS, "x", "claude", provider="another")
    with pytest.raises(RuntimeError, match="can't ask"):
        learned.learn(Case("a", "b", "c", "d", "e", "another"), "claude")
    assert [r["cmd"][0] for r in runs] == ["my-codex"]


def test_a_codex_pane_never_starts_claude(tmp_path, ran, no_real_codex):  # noqa: F811
    runs, _ = ran
    stand_in = StandIn(tmp_path, turns={"build it": [{"say": "Built. Shall I go on?"}], "go on": [{"say": "Done."}]})
    entries = []

    async def go():
        d = session(stand_in, str(tmp_path), autopilot="autonomous", on_pilot=entries.append)
        d.decision_cards = d.quiet_alerts = True
        await d.start("build it")
        await settle(lambda: any(e.tag == "autopilot" for e in d.events) or d.state == WAITING and entries)
        await d.close()

    asyncio.run(go())
    assert runs and {r["cmd"][0] for r in runs} == {"codex"}
    assert entries[0].provider == providers.CODEX


def test_the_log_says_whose_each_was_also_for_one_from_before(tmp_path):
    path, at = tmp_path / "log.jsonl", "2026-12-30T10:00:00+00:00"
    path.write_text("".join(json.dumps({"at": at, **e}) + "\n" for e in (
        {"session_id": "codex-1"}, {"session_id": "0a1b"}, {"session_id": "", "provider": "codex"})), encoding="utf-8")
    assert [e.provider for e in autopilot.load(path)] == ["codex", "claude", "codex"]
    assert providers.of(providers.key(providers.CODEX, "1")) == providers.CODEX


def test_a_rule_codex_wrote_holds_in_every_session_and_one_that_names_its_repository_only_there(ran):
    runs, run = ran
    learned.save([Rule("ask first"), Rule("the levels are mine", "NightRiver"), Rule("elsewhere", "other")])
    case = Case("Codex asked", "yes", "it's a purchase", "Level", "NightRiver", providers.CODEX)
    run.answer = {"rule": "purchases are always mine", "scope": "everywhere", "replaces": [1]}
    got = learned.learn(case, "my-codex")
    assert got.rule == Rule("purchases are always mine") and got.replaced == [Rule("ask first")]
    assert got.rule.text in learned.for_session("D:/work/anything")  # what a Claude Code check there gets too
    [asked] = runs
    assert asked["cmd"][0] == "my-codex" and "Claude" not in asked["text"] and "elsewhere" not in asked["text"]
    # Its name says what you work on: that one doesn't go to other sessions, and leaves theirs as they were.
    run.answer = {"rule": "art in Night River is mine", "scope": "everywhere", "replaces": [1, 2]}
    got = learned.learn(case, "my-codex")
    assert got.rule == Rule("art in Night River is mine", "NightRiver")
    assert learned.load() == [Rule("elsewhere", "other"), Rule("purchases are always mine"), got.rule]
    # One learned in Claude Code holds in Codex's as well, and Claude isn't given another repository's rules.
    run.printed = json.dumps({"subtype": "success", "structured_output": {
        "rule": "releases are mine", "scope": "everywhere", "replaces": []}})
    learned.learn(Case("Claude asked", "yes", "mine", "Parser", "agentlens"), "my-claude")
    assert runs[-1]["cmd"][0] == "my-claude" and "Night River" not in runs[-1]["text"]
    assert "releases are mine" in learned.for_session("D:/games/NightRiver")


def test_what_may_be_left_out_comes_back_as_left_out():
    shape = asking.strict({"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                           "required": ["a"]})
    assert shape["properties"]["b"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert asking.strict(shape)["required"] == ["a", "b"]
    assert asking.without_nulls({"a": "x", "b": None, "c": [{"d": None}]}) == {"a": "x", "c": [{}]}
