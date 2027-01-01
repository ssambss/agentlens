"""The tools agentlens gives a session it runs (agentlens.session_tools): described once, in Claude Code through its SDK,
and for any other program through a server it starts, which reaches that one session's tools with that session's token."""

import asyncio
import json
import os
import re
import subprocess
from contextlib import asynccontextmanager

import pytest
from test_coordinator import Panes

from agentlens import coordinator, link, paused, session_tools, session_tools_stdio, tasks_mcp, workers
from agentlens.engines.claude import in_process
from agentlens.session_tools import Tool, Toolset



def told(toolset, method, number=1, **params):
    return asyncio.run(session_tools.answer(toolset, {"jsonrpc": "2.0", "id": number, "method": method, "params": params}))


def every_toolset(tmp_path):
    async def start(key):
        return True, key

    c, goal = Panes().coordinator(tmp_path)
    c.paused_tools = lambda goal_id: paused.tools(list, lambda key: [], start)
    return [
        c.lead_tools(goal),
        paused.toolset(list, lambda key: [], start, hand_over=lambda goal, plan: (True, ""),
                       more=workers.tools(lambda: None, "t-1", lambda: "s-1")),
        paused.toolset(list, lambda key: [], start, by=paused.Program("Codex", "Codex")),
    ]


def test_a_tool_is_the_same_in_claude_code_and_in_any_other_program(tmp_path, monkeypatch):
    import claude_agent_sdk

    made = []
    real = claude_agent_sdk.create_sdk_mcp_server
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server",
                        lambda name, tools: made.append(tools) or real(name, tools=tools))
    lead, ordinary, others = every_toolset(tmp_path)
    for toolset in (lead, ordinary, others):
        options = in_process(toolset)
        in_claude = [(t.name, t.description, t.input_schema) for t in made[-1]]
        assert in_claude and in_claude == [(t["name"], t["description"], t["inputSchema"])
                                           for t in told(toolset, "tools/list")["result"]["tools"]]
        assert options["allowed_tools"] == [f"mcp__agentlens__{name}" for name, *_ in in_claude]
        assert [t.handler for t in made[-1]] == [t.handler for t in toolset.tools]
    assert {t.name for t in lead.tools} == {*coordinator.TOOLS, paused.LIST, paused.READ, paused.START}
    assert [t.name for t in ordinary.tools] == [paused.LIST, paused.READ, paused.START, coordinator.DELEGATE,
                                                *workers.TOOLS]


def test_another_programs_session_is_told_of_its_own_program_and_offered_nothing_it_cant_follow_up(tmp_path):
    others = every_toolset(tmp_path)[2]
    assert [t.name for t in others.tools] == [paused.LIST, paused.READ]  # it can't message one, so it starts none
    opened = told(others, "initialize", protocolVersion="2025-06-18")["result"]
    assert opened["protocolVersion"] == "2025-06-18" and "other Codex sessions" in opened["instructions"]
    said = json.dumps([opened, told(others, "tools/list"), told(others, "tools/call", name=paused.LIST),
                       told(others, "tools/call", name=paused.READ, arguments={"session": "x"})])
    assert not re.search("Claude|ListAgents|SendMessage", said) and "{name}" not in said


def test_what_a_call_gets_wrong_the_model_reads():
    async def breaks(args):
        raise RuntimeError("the board is gone")

    async def adds(args):
        return session_tools.said(str(args["a"] + 1))

    number = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}}}
    toolset = Toolset((Tool("adds", "Adds one", number, adds), Tool("breaks", "Breaks", {"type": "object"}, breaks)))

    def call(name, **given):
        said = told(toolset, "tools/call", name=name, arguments=given)["result"]
        return said["isError"], said["content"][0]["text"]

    assert call("adds", a=1) == (False, "2")
    assert call("adds", a="one") == (True, "Input validation error: 'one' is not of type 'integer'")
    assert call("adds") == (True, "Input validation error: 'a' is a required property")
    assert call("breaks") == (True, "the board is gone") and call("board") == (True, "Tool 'board' not found")
    assert told(toolset, "resources/list")["error"]["code"] == -32601 and told(toolset, "ping")["result"] == {}
    assert asyncio.run(session_tools.answer(toolset, {"method": "notifications/initialized"})) is None
    assert asyncio.run(session_tools.answer(toolset, [])) == tasks_mcp.Server().handle([])


# Over the link, through the server a program starts ------------------------------------------------------


@asynccontextmanager
async def serving(tmp_path, toolsets, **host):
    server = link.LinkServer(link.Host(wall=lambda: ({}, {}), usage=lambda: None, command=lambda m: None,
                                       session_tools=toolsets.get, **host), path=tmp_path / "link.json")
    await server.start()
    try:
        yield server
    finally:
        await server.close()


def whose(name) -> Toolset:
    async def mine(args):
        return session_tools.said(f"{name}'s own, für dich")

    return Toolset((Tool(f"for_{name}", "Its own", {"type": "object"}, mine),), f"You're {name}.")


async def run(server: dict, *messages, cwd=None) -> tuple[list[dict], int]:
    """What the server answers a program that starts it, sends these and closes its end."""
    def go():
        lines = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
        environment = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        done = subprocess.run([server["command"], *server["args"]], input=lines.encode(), capture_output=True, cwd=cwd,
                              env={**environment, **server["env"]}, timeout=30)
        return [json.loads(x) for x in done.stdout.splitlines()], done.returncode
    return await asyncio.to_thread(go)


def calls(name):
    return [{"id": 1, "method": "tools/list"}, {"id": 2, "method": "tools/call", "params": {"name": name}}]


def test_a_session_reaches_its_own_tools_and_no_others(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    for name in ("json", "socket", "agentlens"):  # a project's own files, not to be run for Python's or agentlens's
        (folder / f"{name}.py").write_text("raise SystemExit('ran the project\\'s')", encoding="utf-8")

    async def go():
        toolsets = {"token-a": whose("ann"), "token-b": whose("bo")}
        async with serving(tmp_path, toolsets) as server:
            both = await asyncio.gather(*(run(session_tools.server(server.port, token), *calls("for_ann"), cwd=folder)
                                          for token in toolsets))
            ann, bo = ({m["id"]: m["result"] for m in said} for said, _ in both)
            assert [t["name"] for t in ann[1]["tools"]] == ["for_ann"] and [t["name"] for t in bo[1]["tools"]] == ["for_bo"]
            assert ann[2] == {"content": [{"type": "text", "text": "ann's own, für dich"}], "isError": False}
            assert bo[2]["isError"] and "not found" in bo[2]["content"][0]["text"]
            # Nobody's token, one of a session closed since, and the link's own, which is for your other machines.
            del toolsets["token-b"]
            for token in ("nobody", "", "token-b", server.token):
                assert (await run(session_tools.server(server.port, token), *calls("for_ann")))[0] == []

    asyncio.run(go())


@pytest.mark.parametrize("role", [None, link.TASKS, "another"])
def test_a_sessions_token_opens_neither_the_wall_nor_the_tasks(tmp_path, role):
    async def go():
        async with serving(tmp_path, {"token-a": whose("ann")}, tasks=lambda m: {"ok": True}) as server:
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(link.line({"type": "auth", "token": "token-a", **({"role": role} if role else {})}))
            assert await asyncio.wait_for(reader.read(), 5) == b""
            writer.close()

    asyncio.run(go())


def test_a_slow_call_holds_up_no_other_and_closing_the_session_ends_it(tmp_path):
    async def go():
        let_go = asyncio.Event()

        async def slow(args):
            await let_go.wait()
            return session_tools.said("at last")

        toolsets = {"t": Toolset((Tool("slow", "Slow", {"type": "object"}, slow),))}
        async with serving(tmp_path, toolsets) as server:
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(link.line({"role": session_tools_stdio.ROLE, "token": "t"}))
            writer.write(link.line({"id": 1, "method": "tools/call", "params": {"name": "slow"}}))
            writer.write(link.line({"id": 2, "method": "ping"}))
            assert json.loads(await asyncio.wait_for(reader.readline(), 5))["id"] == 2
            let_go.set()
            assert json.loads(await asyncio.wait_for(reader.readline(), 5))["id"] == 1
            toolsets.clear()
            writer.write(link.line({"id": 3, "method": "tools/list"}))
            assert await asyncio.wait_for(reader.read(), 5) == b""
            writer.close()

    asyncio.run(go())


def test_with_no_agentlens_there_the_server_ends_and_says_so():
    said, code = asyncio.run(run(session_tools.server(1, "t"), *calls("x")))
    assert said == [] and code == 1
