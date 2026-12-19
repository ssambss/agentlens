"""The tools a program such as Codex has for agentlens's tasks (`agentlens task mcp`), spoken to by the protocol's own
client, and what docs/handoffs.md says of setting them up. No Codex, Claude Code or model is started."""

import asyncio
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from simulated_worker import QUESTION
from test_tasks import brief, lens, on, project  # noqa: F401 - fixtures

from agentlens import cli, tasks, tasks_mcp, workers
from agentlens import config as config_mod
from agentlens import handoffs as handoffs_mod

SOURCE = str(Path(cli.__file__).parents[1])
DOC = (Path(__file__).parent.parent / "docs" / "handoffs.md").read_text(encoding="utf-8")


def use_tools(steps, *args):
    """`agentlens task mcp`, started as such a program starts it."""
    async def go():
        server = StdioServerParameters(command=sys.executable, args=["-m", "agentlens.cli", "task", "mcp", *args],
                                       env={**os.environ, "PYTHONPATH": SOURCE})
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            await steps(session)

    asyncio.run(asyncio.wait_for(go(), 60))


async def call(session, name, **given) -> tuple[bool, str]:
    """Whether it failed, and what it said. The client's own names for that differ between its versions."""
    said = await session.call_tool(name, given)
    return (said.is_error if hasattr(said, "is_error") else said.isError), said.content[0].text


def test_a_program_does_it_all_with_its_tools_each_call_one_question_to_agentlens(lens, project):  # noqa: F811
    given = {k: v for k, v in brief(project, objective="Split the parser – à part.").items() if k != "version"}

    async def steps(session):
        assert [t.name for t in (await session.list_tools()).tools] == list(tasks_mcp.OPS)
        assert not lens.asked  # it's there, and has asked nothing
        failed, said = await call(session, "submit_task", **given)
        assert not failed and said.startswith("agentlens has taken split-parser.")
        assert "Handed over by codex, as coordinator" in said
        assert (await call(session, "submit_task", **given))[1].startswith("split-parser was handed over before.")
        await asyncio.to_thread(lens.step)
        await asyncio.sleep(0.5)
        assert len(lens.asked) == 2  # it's blocked now, and nothing looked: that's for the next question to say
        failed, said = await call(session, "task_status", task_id="split-parser")
        assert not failed and f"Question 1, waiting for a reply: {QUESTION}" in said
        failed, said = await call(session, "reply_to_task", task_id="split-parser", text="Yes.")
        assert failed and "by its number" in said and said.endswith("(refused)")
        await call(session, "reply_to_task", task_id="split-parser", number=1, text="Yes.")
        await asyncio.to_thread(lens.step)
        failed, said = await call(session, "task_result", task_id="split-parser")
        assert not failed and "The parser is split." in said and "- pytest: 41 passed" in said
        failed, said = await call(session, "cancel_task", task_id="split-parser", why="Enough")
        assert not failed and said.startswith("split-parser is cancelled.\nWhy: Enough")
        assert await call(session, "task_status", task_id="other") == (
            True, "No task called other has been handed over. Those that have: split-parser. (unknown_task)")

    use_tools(steps, "--caller", "codex")
    assert [m["op"] for m in lens.asked] == ["submit", "submit", "status", "reply", "reply", "result", "cancel",
                                             "status"]
    assert {m["caller"] for m in lens.asked} == {"codex"} and lens.wall_asked == 0
    kept = lens.worker.handoffs.get("split-parser")
    assert kept.brief.objective == "Split the parser – à part." and kept.brief.version == 1
    assert len(lens.worker.panes) == 1  # the worker's, and no other for watching it


def test_while_its_off_there_are_no_tools_and_a_call_is_turned_down(lens, project, on):  # noqa: F811
    config_mod.save(config_mod.Config(path=on))

    async def steps(session):
        assert (await session.list_tools()).tools == []
        assert await call(session, "submit_task", **brief(project)) == (True, f"{tasks.TURN_ON} (off)")

    use_tools(steps)
    assert not lens.asked


def test_it_answers_what_the_protocol_asks_and_is_called_what_its_setup_says(on):  # noqa: F811
    start = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "codex-mcp-client"}}}
    server = tasks_mcp.Server()
    said = server.handle(start)["result"]
    assert said["protocolVersion"] == "2025-06-18" and said["instructions"] == tasks_mcp.INSTRUCTIONS
    assert server.caller == "codex-mcp-client"  # what the program calls itself, as its setup doesn't say
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle({"jsonrpc": "2.0", "id": 3, "result": {}}) is None
    assert server.handle({"jsonrpc": "2.0", "id": "a", "method": "ping"}) == {"jsonrpc": "2.0", "id": "a", "result": {}}
    assert server.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})["error"]["code"] == -32601
    assert server.handle(["a batch"])["error"]["code"] == -32600
    start["params"]["protocolVersion"] = "1999-01-01"
    named = tasks_mcp.Server("codex")
    assert named.handle(start)["result"]["protocolVersion"] == tasks_mcp.PROTOCOLS[0] and named.caller == "codex"


def test_its_tools_take_what_a_brief_has_and_say_which_only_read():
    by_name = {t["name"]: t for t in tasks_mcp.TOOLS}
    assert list(by_name) == list(tasks_mcp.OPS) and set(tasks_mcp.OPS.values()) == set(tasks.OPS)
    schema = by_name["submit_task"]["inputSchema"]
    assert set(schema["properties"]) == set(handoffs_mod.Brief.__dataclass_fields__) - {"version"} | {"check"}
    assert set(schema["properties"]) - set(schema["required"]) == {"runtime", "check"}
    assert {n for n, t in by_name.items() if t["annotations"]["readOnlyHint"]} == {"task_status", "task_result"}
    assert {n for n, t in by_name.items() if t["annotations"]["destructiveHint"]} == {"cancel_task"}


# What's written of it ----------------------------------------------------------------------------------------


def test_the_documents_setup_commands_and_errors_are_the_ones_there_are():
    (codex,) = re.findall(r"```toml\n(.+?)```", DOC, re.S)
    codex = tomllib.loads(codex)["mcp_servers"]["agentlens"]
    added = re.search(r"^codex mcp add agentlens -- (.+)$", DOC, re.M)[1].split()
    assert [codex["command"], *codex["args"]] == added
    parser = cli._parser()
    commands = [" ".join(added[1:]), *re.findall(r"^agentlens (task .+)$", DOC, re.M)]
    assert [parser.parse_args(shlex.split(c)).op for c in commands] == [
        "mcp", "submit", "submit", "status", "reply", "result", "cancel"]
    assert re.findall(r"^\| (\w+_\w+) \|", DOC, re.M) == list(tasks_mcp.OPS)
    assert re.findall(r"^\| `(\w+)` \|", DOC.split("## When it can't be done")[1], re.M) == [
        tasks.OFF, tasks.UNAVAILABLE, tasks.BAD_BRIEF, tasks.NOT_A_PROJECT, tasks.UNKNOWN, tasks.UNSUPPORTED,
        tasks.NO_RESULT, tasks.FOR_USER, tasks.REFUSED]
    (settings,) = re.findall(r"```yaml\n(.+?)```", DOC, re.S)
    cfg = config_mod.parse(yaml.safe_load(settings))
    assert cfg.handoffs and cfg.handoff_projects == ["D:/work/demo"]
    assert (cfg.handoff_worker, cfg.handoff_workers, cfg.handoff_turns) == ("claude", {"D:/work/demo": "claude"}, 10)
    for name in workers.TOOLS:
        assert f"`{name}`" in DOC


def test_the_simulated_worker_a_person_can_try_takes_the_brief_it_prints(tmp_path):
    process = subprocess.Popen(
        [sys.executable, "-u", str(Path(__file__).parent / "simulated_worker.py"), str(tmp_path / "try")],
        stdout=subprocess.PIPE, text=True, encoding="utf-8", env={**os.environ, "PYTHONPATH": SOURCE})
    try:
        printed = []
        for said in process.stdout:
            printed.append(said)
            if said.startswith("Ctrl+C"):
                break
        snippet = tomllib.loads("".join(printed).split("plan):")[1].split("Ctrl+C")[0])["mcp_servers"]["agentlens-try"]
        env = {**os.environ, **snippet["env"]}

        def task(*args) -> str:
            return subprocess.run([snippet["command"], *snippet["args"][:3], *args], env=env, capture_output=True,
                                  text=True, encoding="utf-8", timeout=30).stdout

        assert task("submit", str(tmp_path / "try" / "brief.json")).startswith("agentlens has taken split-parser.")
        assert task("cancel", "split-parser").startswith("split-parser is cancelled.")
    finally:
        process.kill()
        process.wait(10)
