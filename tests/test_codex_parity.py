"""What a Codex session has in agentlens that Claude Code's had first: how full its context is, its subagents, plans you
approve, a mode and a model as it starts, `/` commands, and what your MCP servers and its subagents ask. Against the
stand-in (codex_stand_in.py), and then the same on the real Codex with a scripted model (real_codex.py)."""

import asyncio
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from codex_records import FakeServer, conversation, entry, ran, said as says, thread, turn, you
from conftest import plain
from real_codex import CODEX, RealCodex, call, needs_codex, run
from test_codex_panes import StandIn, closed, driving_app, replied, said, session, settle, wall_app
from test_coordinator import said as said_by
from test_providers import now, pane
from test_tui import make_projects, run_app, until
from textual.widgets import Select, Static

from agentlens import config as config_mod, coordinator, paused, peers, providers
from agentlens.adapters.codex import Codex, CodexError
from agentlens.adapters.codex_used import TAIL_BYTES, context
from agentlens.driver import APPROVAL, PAUSED, PERMISSION, QUESTION, WAITING, WORKING, DrivenSession
from agentlens.engines import codex_asks
from agentlens.engines.codex import GO_AHEAD, CodexEngine
from agentlens.engines.codex_commands import NOT_WRITING
from agentlens.live import from_reading
from agentlens.model import APPROVED, SENT_BACK, Event
from agentlens.other_panes import OtherPanes
from agentlens.providers.codex import ASK, MODES, OWN_MODE, PLAN, READ_ONLY, REVIEWED
from agentlens.tui_driven import NewSessionScreen, as_live

PLANNED = "# Split the parser\n1. Move it"
SKILLS = [{"name": "tidy", "description": "Tidy the code", "path": "C:\\skills\\tidy\\SKILL.md", "enabled": True},
          {"name": "off", "description": "Off", "path": "C:\\skills\\off\\SKILL.md", "enabled": False},
          {"name": "review", "description": "Not Codex's", "path": "C:\\skills\\review\\SKILL.md", "enabled": True}]
MODELS = [{"model": "gpt-a", "displayName": "GPT A", "description": "", "hidden": False, "isDefault": True,
           "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}]},
          {"model": "gpt-old", "displayName": "Old", "description": "", "hidden": True, "isDefault": False}]


def form(**fields) -> dict:
    needed = [name for name, field in fields.items() if field.pop("needed", True)]
    return {"serverName": "notes", "mode": "form", "message": "Where to?", "_meta": None,
            "requestedSchema": {"type": "object", "properties": fields, "required": needed}}


def tool_call(**meta) -> dict:
    return {"serverName": "notes", "mode": "form", "message": "Allow it?", "requestedSchema": {"type": "object", "properties": {}},
            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_name": "save", "tool_params": {"text": "hi"},
                      "persist": ["session", "always"], **meta}}


# How full its context is, and its subagents -------------------------------------------------------------------


def counted(tokens, window=200_000) -> str:
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": {"total_tokens": tokens}, "model_context_window": window}}})


def test_how_full_a_saved_sessions_context_is_comes_from_the_last_count_in_its_file(tmp_path):
    file = tmp_path / "rollout.jsonl"
    nothing = json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": None}})
    file.write_text("\n".join([counted(10), counted(50_000), nothing, '{"type": "event_msg", "payload": {"type": "token_c']),
                    encoding="utf-8")
    assert context(str(file)) == (50_000, 200_000)
    file.write_text(counted(70_000) + "\n" + "x" * (TAIL_BYTES[0] + 10), encoding="utf-8")  # a long output after it
    assert context(str(file)) == (70_000, 200_000)
    file.write_text('{"type": "session_meta"}\n"token_count"\n[1]', encoding="utf-8")
    assert context(str(file)) is context(str(tmp_path / "gone")) is context(None) is None  # not known, not empty


def test_one_read_from_codex_has_its_context_and_its_subagents(tmp_path):
    server, at = FakeServer(), now()
    file = tmp_path / "rollout.jsonl"
    file.write_text(counted(50_000), encoding="utf-8")
    conversation(server, "t-1", at - timedelta(minutes=1), path=str(file), open_turn=True)

    def agent(key, parent, ended, **more):
        began = at - timedelta(minutes=4)
        server.add(thread(key, began, at, parentThreadId=parent, preview=f"Look at {key}\nclosely", **more),
                   [turn("a", began, at if ended else None, "completed" if ended else "inProgress")],
                   [entry(ran("rg parser"), "a", began)])

    agent("a-1", "t-1", True, agentRole="explorer", agentNickname="Ada")
    agent("a-2", "a-1", False, agentNickname="Bo")
    agent("a-3", "somebody-elses", True)
    reader = Codex("codex", connect=server)
    (reading,) = reader.recent(at - timedelta(days=1))  # a subagent is no session of its own on the wall
    live = from_reading(reading, now=at, watching=at)
    assert (live.context_tokens, live.context_window, live.context_fill) == (50_000, 200_000, 0.25)
    (running,), (past,) = live.subagents, live.past_subagents
    assert (past.id, past.agent_type, past.description, past.parent, past.last_tool) == (
        "a-1", "explorer", "Look at a-1", "main", "Shell")
    assert (running.id, running.agent_type, running.parent, running.running) == ("a-2", "Bo", "a-1", True)
    assert reader.conversation("t-1").session.subagents
    # Only the one still at work is read again.
    server.asked.clear()
    reader.recent(at - timedelta(days=1))
    assert {p["threadId"] for m, p in server.asked if m == "thread/items/list"} == {"t-1", "a-2"}


def test_a_codex_that_lists_no_subagents_still_has_its_sessions(tmp_path):
    server = FakeServer()
    conversation(server, "t-1", now() - timedelta(minutes=1))
    answer = server.call

    def call(method, params):
        from agentlens.adapters.codex import Refused
        if (params or {}).get("sourceKinds"):
            raise Refused("unknown variant")
        return answer(method, params)

    server.call = call
    (reading,) = Codex("codex", connect=server).recent(now() - timedelta(days=1))
    assert reading.session.subagents == [] and reading.session.main.context_tokens is None


def test_one_that_runs_here_says_how_full_it_is_itself(tmp_path):
    async def go():
        d = session(StandIn(tmp_path), str(tmp_path))
        await d.start("hello")
        await settle(lambda: replied(d, "You said: hello") and d.context_tokens is not None)
        assert as_live(d, d.since).context_tokens == 30 and as_live(d, d.since).context_window == 200_000
        await d.close()
    asyncio.run(go())


# Plans ----------------------------------------------------------------------------------------------------------


def modes_sent(stand_in) -> list[str | None]:
    return [(t.get("collaborationMode") or {}).get("mode") for t in stand_in.asked("turn/start")]


def test_a_plan_waits_for_you_and_starts_once_you_approve(tmp_path):
    stand_in = StandIn(tmp_path, turns={"split it": [{"plan": PLANNED}], "smaller steps": [{"plan": "# Smaller"}],
                                        GO_AHEAD: [{"say": "Split."}]})

    async def go():
        d = session(stand_in, str(tmp_path), permission_mode=PLAN)
        await d.start("split it")
        await settle(lambda: d.state == APPROVAL)
        assert d.pending.kind == "plan" and d.pending.summary == "Split the parser" and d.in_turn
        d.deny("smaller steps")
        await settle(lambda: d.state == APPROVAL and d.pending.summary == "Smaller")
        d.approve_plan()
        await settle(lambda: replied(d, "Split."))
        assert modes_sent(stand_in) == ["plan", "plan", "default"]
        assert stand_in.asked("turn/start")[0]["collaborationMode"]["settings"] == {
            "model": "gpt-stand-in", "reasoning_effort": None, "developer_instructions": None}
        assert [(e.kind, e.tag) for e in d.events if e.kind in ("plan", "answer")] == [
            ("plan", ""), ("answer", SENT_BACK), ("plan", ""), ("answer", APPROVED)]
        assert d.permission_mode == OWN_MODE  # continued later, it doesn't plan again
        await d.send("and now")
        await settle(lambda: replied(d, "You said: and now"))
        assert modes_sent(stand_in)[-1] is None
        await d.close()
    asyncio.run(go())


@pytest.mark.parametrize("how", ["deny", "interrupt", "close"])
def test_a_plan_you_dont_take_leaves_the_session_to_you(tmp_path, how):
    stand_in = StandIn(tmp_path, turns={"split it": [{"plan": PLANNED}]})

    async def go():
        d = session(stand_in, str(tmp_path), permission_mode=PLAN)
        await d.start("split it")
        await settle(lambda: d.state == APPROVAL)
        if how == "close":
            await d.close()
            assert d.state == "ended"
            return
        await d.interrupt() if how == "interrupt" else d.deny()
        await settle(lambda: d.state == WAITING)
        assert not d.in_turn and len(stand_in.asked("turn/start")) == 1
        await d.close()
    asyncio.run(go())


def test_a_goals_lead_neither_plans_first_nor_gets_codexs_question_tool(tmp_path):
    async def go():
        stand_in = StandIn(tmp_path)
        d = session(stand_in, str(tmp_path), permission_mode=PLAN)
        d.reads_only = True
        engine, client = d.engine, d.engine.make(d)
        with pytest.raises(Exception):  # nothing here listens for its hook: it isn't started
            await engine.connect(d, client)
        assert client.experimental is False and engine._planning is False
        engine._session = d
        assert {c.name for c in engine._catalog().commands} == {"compact", "model", "effort", "rename"}
    asyncio.run(go())


# The mode and model it starts with ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode, sent", [
    (OWN_MODE, {}), ("plan", {}), ("default", {}),  # Claude Code's, which panes from before have: nothing to Codex
    (READ_ONLY, {"sandbox": "read-only", "approvalPolicy": "on-request", "approvalsReviewer": "user"}),
    (ASK, {"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "user"}),
    (REVIEWED, {"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "auto_review"})])
def test_a_mode_is_codexs_sandbox_and_approvals(tmp_path, mode, sent):
    stand_in = StandIn(tmp_path)

    async def go():
        d = session(stand_in, str(tmp_path), permission_mode=mode, model="gpt-a")
        await d.start("hello")
        await settle(lambda: replied(d, "You said: hello"))
        (started,) = stand_in.asked("thread/start")
        assert {k: v for k, v in started.items() if k in ("sandbox", "approvalPolicy", "approvalsReviewer")} == sent
        assert started["model"] == "gpt-a" and modes_sent(stand_in) == [None]
        assert NOT_WRITING not in [e.detail for e in d.events]
        await d.close()
    asyncio.run(go())


def test_it_says_so_when_codex_cant_hold_it_to_its_folder(tmp_path):
    async def go():
        d = session(StandIn(tmp_path, sandbox="read-only"), str(tmp_path), permission_mode=ASK)
        await d.start()
        assert NOT_WRITING in [e.detail for e in d.events]
        await d.close()
    asyncio.run(go())


def test_the_dialog_has_codexs_modes_and_models_and_keeps_your_pick_apart_from_claude_codes(tmp_path, tmp_path_factory):
    projects = tmp_path_factory.mktemp("projects")
    make_projects(projects)
    server = FakeServer()
    server.models = MODELS
    stand_in = StandIn(tmp_path)
    app, _ = driving_app(projects, tmp_path, stand_in, server)
    app._new_session_folder = lambda: str(tmp_path)

    async def steps(app, pilot):
        app.action_new_session()
        await until(pilot, lambda: isinstance(app.screen, NewSessionScreen) and app.screen.query("#new-prompt"))
        mode, model = app.screen.query_one("#new-mode", Select), app.screen.query_one("#new-model", Select)
        mode.value = "acceptEdits"
        await pilot.pause()
        runs = app.screen.query_one("#new-runs", Select)
        runs.value = providers.CODEX
        await until(pilot, lambda: mode.value == OWN_MODE)
        assert mode.display and [v for _, v in mode._options] == list(MODES)
        await until(pilot, lambda: [v for _, v in model._options] == ["default", "gpt-a"])
        mode.value, model.value = READ_ONLY, "gpt-a"
        await pilot.pause()
        runs.value = providers.CLAUDE  # each keeps its own pick while you look at the other
        await until(pilot, lambda: mode.value == "acceptEdits" and model.value == "default")
        runs.value = providers.CODEX
        await until(pilot, lambda: mode.value == READ_ONLY)
        model.value = "gpt-a"
        app.screen.query_one("#new-prompt").text = "hello"
        await pilot.press("enter")
        await until(pilot, lambda: bool(app.driven), steps=200)
        (driven,) = app.driven.values()
        await until(pilot, lambda: replied(driven, "You said: hello"), steps=300)
        assert stand_in.asked("thread/start")[0]["sandbox"] == "read-only" and driven.model == "gpt-a"
        assert app.config.default_mode == "default" and app.config.mode_for(providers.CODEX) == READ_ONLY
        await until(pilot, lambda: bool(OtherPanes().entries))
        assert OtherPanes().entries[0]["mode"] == READ_ONLY
        for d in list(app.driven.values()):
            await app._end_driven(d)

    run_app(app, steps)
    assert config_mod.load().mode_for(providers.CODEX) == READ_ONLY


def test_the_settings_have_it_while_codexs_sessions_run_here(tmp_path, tmp_path_factory):
    projects = tmp_path_factory.mktemp("projects")
    make_projects(projects)
    app, _ = driving_app(projects, tmp_path, StandIn(tmp_path))

    async def steps(app, pilot):
        app.action_settings()
        await until(pilot, lambda: bool(app.screen.query("#set-codex-mode")))
        row = app.screen.query_one("#set-codex-mode-row")
        assert row.display and app.screen.query_one("#set-codex-mode", Select).value == OWN_MODE
        app.screen.query_one("#set-codex-mode", Select).value = PLAN
        await until(pilot, lambda: app.config.mode_for(providers.CODEX) == PLAN)
        # It's for those you start here: one Codex has already stays as it had it.
        assert app._mode_to_start(providers.CODEX, None) == PLAN and app._mode_to_start(providers.CODEX, "codex-t") == ""
        assert app.config.default_mode == "default"
        app.screen.query_one("#set-codex-drive", Select).value = "read"
        await until(pilot, lambda: not row.display)

    run_app(app, steps, size=(160, 60))
    assert config_mod.load().default_modes == {providers.CODEX: PLAN}
    assert "default_modes" not in config_mod.PORTABLE


# Its commands --------------------------------------------------------------------------------------------------


def test_its_commands_are_those_that_mean_something_in_a_pane_and_your_skills(tmp_path):
    stand_in = StandIn(tmp_path, skills=SKILLS, models=MODELS, turns={"$tidy the parser": [{"say": "Tidied."}]})

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start()
        await settle(lambda: bool(d.catalog.models))
        assert [c.name for c in d.catalog.commands] == ["plan", "review", "compact", "model", "effort", "rename", "tidy"]
        assert [m.value for m in d.catalog.models] == ["gpt-a"] and d.catalog.find("effort").hint == "<low|high>"

        async def does(text, then):
            await d.send(text)
            await settle(lambda: d.state == WAITING and d.events[-1].text == then)

        await does("/model gpt-a", "gpt-a from your next message on.")
        await does("/effort high", "high from your next message on.")
        assert not stand_in.asked("turn/start") and d.running_model == "gpt-a" and d.running_effort == "high"
        await does("go", "You said: go")
        await does("more", "You said: more")
        first, second = stand_in.asked("turn/start")
        assert (first["model"], first["effort"]) == ("gpt-a", "high") and "model" not in second  # Codex keeps it
        await does("/rename Parser work", "Named “Parser work”.")
        await settle(lambda: d.title == "Parser work")
        assert stand_in.asked("thread/name/set")[0]["name"] == "Parser work"
        await does("/compact", "context compacted")
        await does("/review", "review started")
        await does("/review the tests", "review started")
        assert [r["target"] for r in stand_in.asked("review/start")] == [
            {"type": "uncommittedChanges"}, {"type": "custom", "instructions": "the tests"}]
        await does("/tidy the parser", "Tidied.")
        assert stand_in.asked("turn/start")[-1]["input"][-1] == {
            "type": "skill", "name": "tidy", "path": "C:\\skills\\tidy\\SKILL.md"}
        await does("/plan", "Planning first: say what you want, and nothing changes until you approve the plan.")
        await does("it", "You said: it")
        await does("/plan off", "No plan first: it works on what you say next.")
        await does("do it", "You said: do it")
        assert modes_sent(stand_in)[-2:] == ["plan", "default"]
        await does("/tmp/x is the file", "You said: /tmp/x is the file")  # no command: a message
        await d.close()
    asyncio.run(go())


def test_a_command_codex_turns_down_says_so_and_the_session_goes_on(tmp_path, monkeypatch):
    stand_in = StandIn(tmp_path)

    async def go():
        d = session(stand_in, str(tmp_path))
        await d.start()
        asked = d._client.request

        async def request(method, params, *more):
            from agentlens.adapters.codex import Refused
            if method == "thread/compact/start":
                raise Refused("no")
            return await asked(method, params, *more)

        d._client.request = request
        await d.send("/compact")
        assert d.state == WAITING and "/compact didn't go through" in d.events[-1].text and d.connected
        await d.close()
    asyncio.run(go())


# What it asks --------------------------------------------------------------------------------------------------


def answered(d) -> dict:
    return json.loads(d.events[-1].text)


@pytest.mark.parametrize("answer, sent", [
    (lambda d: d.allow(), {"action": "accept", "content": {}, "_meta": None}),
    (lambda d: d.allow(always=True), {"action": "accept", "content": {}, "_meta": {"persist": "session"}}),
    (lambda d: d.deny(), {"action": "decline", "content": None, "_meta": None})])
def test_a_tool_of_your_mcp_server_waits_for_your_answer(tmp_path, answer, sent):
    async def go():
        d = session(StandIn(tmp_path, turns={"save it": [{"elicit": tool_call()}]}), str(tmp_path))
        await d.start("save it")
        await settle(lambda: d.state == PERMISSION)
        assert (d.pending.tool_name, d.pending.summary) == ("notes: save", '{"text": "hi"}')
        answer(d)
        await settle(lambda: d.state == WAITING)
        assert answered(d) == sent
        await d.close()
    asyncio.run(go())


def test_a_tool_thats_yours_each_time_is_never_allowed_for_the_session(tmp_path):
    async def go():
        d = session(StandIn(tmp_path, turns={"save it": [{"elicit": tool_call()}]}), str(tmp_path))
        await d.start()
        d.always_yours = lambda name, given: "a push" if name == "mcp__notes__save" else ""
        await d.send("save it")
        await settle(lambda: d.state == PERMISSION)
        d.allow(always=True)
        await settle(lambda: d.state == WAITING)
        assert answered(d)["_meta"] is None
        await d.close()
    asyncio.run(go())


def test_a_call_youve_allowed_at_the_stop_isnt_asked_about_again(tmp_path):
    async def go():
        d = session(StandIn(tmp_path, turns={"save it": [{"elicit": tool_call(), "call": "mcp-9"}]}), str(tmp_path))
        await d.start()
        d.engine._allowed.add("mcp-9")
        await d.send("save it")
        await settle(lambda: d.state == WAITING and bool(d.events[-1].text.startswith("{")))
        assert answered(d)["action"] == "accept" and not d.engine._allowed
        await d.close()
    asyncio.run(go())


def test_a_servers_form_is_questions_and_one_it_cant_take_is_asked_again(tmp_path):
    asked = form(where={"type": "string", "enum": ["a", "b"], "enumNames": ["Here", "There"]}, count={"type": "integer"},
                 sure={"type": "boolean"}, why={"type": "string", "needed": False})

    async def go():
        d = session(StandIn(tmp_path, turns={"go": [{"elicit": asked}]}), str(tmp_path))
        await d.start("go")
        await settle(lambda: d.state == QUESTION)
        assert d.pending.current_question["question"] == "Where to? where"
        d.choose(2)
        d.answer("many")
        d.choose(1)
        d.answer(codex_asks.LEAVE_OUT)
        await settle(lambda: d.pending is not None and "has to be a number" in (d.pending.current_question or {}).get("question", ""))
        d.answer("3")
        await settle(lambda: d.state == WAITING)
        assert answered(d) == {"action": "accept", "content": {"where": "b", "sure": True, "count": 3}, "_meta": None}
        await d.close()
    asyncio.run(go())


def test_what_else_a_server_can_ask():
    asked = codex_asks.Form(form(tags={"type": "array", "items": {"anyOf": [{"const": "x", "title": "Ex"}, {"const": "y", "title": "Why"}]}},
                                 size={"type": "number"}))
    first, second = asked.questions()["questions"]
    assert "comma" in first["question"] and [o["label"] for o in first["options"]] == ["Ex", "Why"]
    assert asked.content({first["question"]: "Ex, y", second["question"]: "1.5"}) == ({"tags": ["x", "y"], "size": 1.5}, {})
    assert asked.content({first["question"]: "zed", second["question"]: "1"})[1] == {"tags": "“zed” isn't one of them"}


@pytest.mark.parametrize("asks, action", [
    ({"serverName": "notes", "mode": "url", "url": "https://example.com/in", "message": "Sign in"}, "accept"),
    (form(), "accept"), ({"serverName": "notes", "mode": "something-new"}, "decline")])
def test_a_page_to_open_a_plain_yes_and_one_agentlens_doesnt_know(tmp_path, asks, action):
    async def go():
        d = session(StandIn(tmp_path, turns={"go": [{"elicit": asks}]}), str(tmp_path))
        await d.start("go")
        if action == "accept":
            await settle(lambda: d.state == PERMISSION)
            assert asks.get("url", "") in d.pending.summary
            d.allow()
        await settle(lambda: d.state == WAITING)
        assert answered(d)["action"] == action
        assert any("can't show" in t for _, t in said(d)) == (action == "decline")
        await d.close()
    asyncio.run(go())


def test_what_a_subagent_asks_is_asked_in_the_sessions_pane(tmp_path):
    async def go():
        d = session(StandIn(tmp_path, turns={"go": [{"subagent": "npm test"}]}), str(tmp_path))
        await d.start("go")
        await settle(lambda: d.state == PERMISSION)
        assert d.pending.summary == "npm test" and d.partial == ""  # what it writes isn't the session's reply
        d.allow()
        await settle(lambda: replied(d, "accept"))
        # One that asks after the turn: your answer starts none, so the session is yours again.
        d._in_turn = False
        d._set(WORKING, "x")
        from agentlens.engines.codex import Said
        await d.engine._asked(d, Said(d._client, "nothing/known", {}, 99, True))
        assert d.state == WAITING
        await d.close()
    asyncio.run(go())


# The real Codex ------------------------------------------------------------------------------------------------

SERVER = """import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {"initialize": {"protocolVersion": (m.get("params") or {}).get("protocolVersion"), "capabilities": {"tools": {}},
                        "serverInfo": {"name": "notes", "version": "1"}},
         "tools/list": {"tools": [{"name": "save", "description": "Save", "inputSchema": {"type": "object", "properties": {
             "text": {"type": "string"}}}, "annotations": {"readOnlyHint": False, "destructiveHint": True}}]},
         "tools/call": {"content": [{"type": "text", "text": "SAVED"}]}}.get(m["method"], {})
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


def with_server(root: Path) -> str:
    (root / "notes.py").write_text(SERVER, encoding="utf-8")
    return f'[mcp_servers.notes]\ncommand={json.dumps(sys.executable)}\nargs={json.dumps([str(root / "notes.py")])}\n'


# A message for one that agentlens doesn't run ------------------------------------------------------------------


def test_a_reply_is_the_last_thing_said_in_the_turn_the_message_started():
    at = datetime.now(timezone.utc)
    waiting = peers.Waiting("codex-a", "Which cache?", at)
    asked = Event(at, "you", "Which cache?", "Which cache?", tag=peers.TAG)
    before, first, last = (Event(at, "claude", t, t) for t in ("Earlier.", "Looking.", "The disk one."))
    assert peers.replied(waiting, [before]) is None
    assert peers.replied(waiting, [before, asked, first, last, Event(at, "you", "And now?"), before]) == "The disk one."
    assert peers.replied(waiting, [before, asked]) == ""  # it was stopped, say
    assert peers.replied(waiting, [replace(asked, at=at - timedelta(hours=1)), last]) is None  # the same, asked before
    note = peers.note("Codex", "Docs", replies=True)
    assert peers.MESSAGE not in note and coordinator.said_by_it(f"Which cache?\n\n{note}") == (peers.TAG, "Which cache?")


def test_a_session_agentlens_doesnt_run_is_messaged_and_its_reply_comes_back(projects, tmp_path):
    app, _ = wall_app(projects, tmp_path)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-thr-wall" in app.sessions)
        mine = app.open_driven(str(tmp_path), prompt="Docs", provider="codex")
        await until(pilot, lambda: mine.state == WAITING)
        (named,) = app.mentionable(mine.key)
        assert (named.title, named.key) == ("fix the build", "")
        tool = {t.name: t.handler for t in mine.toolset.tools}
        assert "not run by agentlens" in said_by(await tool[paused.OPEN]({}))
        server = app.sources["codex"].reader._connect
        real, given = server.call, []

        def call(method, params):
            if method != "thread/queue/add":
                return real(method, params)
            given.append(params)
            return {"queuedSubmission": {}}

        server.call = call
        sent = said_by(await tool[paused.MESSAGE]({"session": "fix the build", "message": "Which cache?"}))
        assert sent.startswith('Sent to "fix the build". It gets it between turns, in the Codex that has it open')
        (params,) = given
        text = params["input"][0]["text"]
        assert params["threadId"] == "thr-wall" and text == f"Which cache?\n\n{peers.note('Codex', mine.title, replies=True)}"
        # Its Codex takes it and replies: that goes to the one that asked, once the turn has ended.
        at = datetime.now(timezone.utc)
        record, turns, entries = server.threads["thr-wall"]
        turns.append(turn("t-2", at, None, "inProgress"))
        entries += [entry(you(text), "t-2", at), entry(says("The disk one."), "t-2", at)]
        record["updatedAt"] += 5000
        app.action_refresh()
        await until(pilot, lambda: app.sessions["codex-thr-wall"].state == WORKING)
        assert not any(e.tag == peers.TAG for e in mine.events)
        turns[-1] = turn("t-2", at, at)
        record["updatedAt"] += 5
        app.action_refresh()
        await until(pilot, lambda: any(e.tag == peers.TAG and e.text == "The disk one." for e in mine.events))
        assert app._waiting_for == {}
        server.call = lambda method, params: (_ for _ in ()).throw(CodexError("too old")) if "queue" in method else real(method, params)
        assert "Codex didn't take it: too old" in said_by(await tool[paused.MESSAGE]({"session": "fix the build", "message": "x"}))
        assert app._waiting_for == {}
        await closed(app)

    run_app(app, steps)


@needs_codex
def test_the_real_codex_gives_a_session_open_elsewhere_the_message_and_it_starts_on_it(tmp_path, monkeypatch):
    with RealCodex(tmp_path) as codex:
        codex.play()
        thread_id = codex.thread()
        codex.turn(thread_id, "hello")
        monkeypatch.setenv("CODEX_HOME", str(codex.home))
        reader = Codex(CODEX)
        try:
            text = f"Which cache?\n\n{peers.note('Codex', 'Docs', replies=True)}"
            at = datetime.now(timezone.utc)
            reader.pass_on(thread_id, text)
            codex.until(lambda m: m.get("method") == "turn/completed")  # the Codex that has it open, by itself
            (read,) = reader.recent(at - timedelta(hours=1))
            assert peers.replied(peers.Waiting("codex-a", "Which cache?", at), read.feed) == "done"
        finally:
            reader.close()


@needs_codex
def test_the_real_codex_plans_asks_for_a_subagent_and_a_server_and_says_how_full_it_is(tmp_path, monkeypatch):
    codex = RealCodex(tmp_path, config='approval_policy="on-request"\nsandbox_mode="read-only"\n', tables=with_server)
    monkeypatch.setenv("CODEX_HOME", str(codex.home))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # whatever it would fetch from outside goes nowhere
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    plan = {"type": "message", "role": "assistant", "content": [
        {"type": "output_text", "text": f"<proposed_plan>\n{PLANNED}\n</proposed_plan>\n"}]}
    codex.play(run("echo hi > x.txt", sandbox_permissions="require_escalated", justification="write it"), when="CHILDTASK")
    codex.play(call("spawn_agent", "multi_agent_v1", message="CHILDTASK"),
               lambda out: call("wait_agent", "multi_agent_v1", targets=[json.loads(out[0])["agent_id"]], timeout_ms=30000),
               call("save", "mcp__notes", text="1"), when="PARENT")
    codex.play(plan, when="SPLIT")

    async def go():
        made = [DrivenSession(str(codex.repo), engine=CodexEngine(program=CODEX), permission_mode=mode, cli_path="claude")
                for mode in (PLAN, READ_ONLY)]
        plans, works = made
        try:
            await plans.start("SPLIT it")
            await settle(lambda: plans.state == APPROVAL, 3000)
            assert plans.pending.summary == "Split the parser"
            codex.model.scripts.pop()  # what it does next isn't a plan
            plans.approve_plan()
            await settle(lambda: replied(plans, "done"), 3000)
            assert "# Collaboration Mode: Default" in json.dumps(codex.model.requests[-1]["input"])
            assert plans.context_tokens == 2 and plans.context_window > 100_000
            await settle(lambda: bool(plans.catalog.models), 1000)
            await plans.send("/compact")
            await settle(lambda: plans.state == WAITING and plans.events[-1].kind == "compact", 3000)
            await plans.send("/review")
            await settle(lambda: replied(plans, "done") and ("notice", "review finished") in said(plans), 3000)
            await works.start("PARENT")
            await settle(lambda: works.state == PERMISSION, 3000)
            assert "echo hi" in works.pending.summary
            works.deny()
            await settle(lambda: works.pending is not None and works.pending.tool_name == "notes: save", 3000)
            works.allow()
            await settle(lambda: replied(works, "done"), 3000)
        finally:
            for d in made:
                await d.close()
        assert works.state != PAUSED
    asyncio.run(go())
    reader = Codex(CODEX)
    try:
        found = {r.session.id: r.session for r in reader.recent(now() - timedelta(days=1))}
    finally:
        reader.close()
        codex.model.server.shutdown()
        codex.model.server.server_close()
        codex._errors.close()
    (with_one,) = [s for s in found.values() if s.subagents]
    assert len(found) == 2 and with_one.subagents[0].description == "CHILDTASK" and with_one.subagents[0].finished
    assert with_one.main.context_tokens == 2


def test_the_zoomed_view_shows_its_context_and_its_map(tmp_path, tmp_path_factory):
    projects = tmp_path_factory.mktemp("projects")
    make_projects(projects)
    server = FakeServer()
    file = tmp_path / "rollout.jsonl"
    file.write_text(counted(50_000), encoding="utf-8")
    conversation(server, "t-1", now() - timedelta(minutes=5), path=str(file))
    server.add(thread("a-1", now() - timedelta(minutes=8), now() - timedelta(minutes=6), parentThreadId="t-1",
                      preview="Look at the parser", agentRole="explorer"),
               [turn("a", now() - timedelta(minutes=8), now() - timedelta(minutes=6))])
    app, _ = driving_app(projects, tmp_path, StandIn(tmp_path), server)

    async def steps(app, pilot):
        await until(pilot, lambda: "codex-t-1" in app.sessions)
        pane(app, "codex-t-1").focus()
        await pilot.pause(0.1)
        await pilot.press("enter")
        await until(pilot, lambda: bool(app.screen.query("#zoom-context")))
        await until(pilot, lambda: "25%" in plain(app.screen.query_one("#zoom-context", Static).content))
        assert [a.description for a in app.sessions["codex-t-1"].past_subagents] == ["Look at the parser"]

    run_app(app, steps)
