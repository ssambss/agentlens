"""The tools agentlens gives a session it runs, the same for every provider.

What a tool is, what it takes and what it does is said once, as a `Tool`, by whoever gives it: the coordinator (a
lead's board, the delegate tool), agentlens.paused and agentlens.workers. A session's are its `Toolset`
(driver.DrivenSession.toolset). Claude Code gets them in this process (engines.claude.in_process). Any other program gets
them as an MCP server it starts (`server`): agentlens.session_tools_stdio, which only passes lines between that
program and the agentlens running here (agentlens.link), where `answer` answers them.

That program comes in with a token made for that one session, as its program starts. What it can list and call is that
session's tools, never another's, and neither the wall nor what handing tasks over takes; the link's own token isn't
given to it.
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentlens import mcp_protocol, session_tools_stdio

SERVER = "agentlens"  # what the tools go under in Claude Code: mcp__agentlens__board
# And in another program, whose own setup can have an "agentlens" already: the server tasks are handed over through.
OUTSIDE = "agentlens_session"


@dataclass(frozen=True)
class Tool:
    """One tool. `input_schema`: what it takes, as JSON Schema. `handler`: does it, given that, and gives what the
    model reads (`said`)."""

    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], Awaitable[dict]]


@dataclass(frozen=True)
class Toolset:
    """A session's tools, and what its model is told of them as it starts."""

    tools: tuple[Tool, ...]
    instructions: str = ""

    def names(self) -> list[str]:
        """As Claude Code calls them."""
        return [f"mcp__{SERVER}__{t.name}" for t in self.tools]


def said(text: str, error: bool = False) -> dict:
    """What a tool gives back."""
    return {"content": [{"type": "text", "text": text}], **({"is_error": True} if error else {})}


def server(port: int, token: str) -> dict:
    """The MCP server another program starts for a session's tools: its command, arguments and environment. Python runs
    it isolated, as the program starts it in the session's folder, whose files aren't to be taken for modules."""
    return {"command": sys.executable, "args": ["-I", str(Path(session_tools_stdio.__file__).resolve())],
            "env": {session_tools_stdio.PORT: str(port), session_tools_stdio.TOKEN: token}}


async def answer(toolset: Toolset, message: Any) -> dict | None:
    """The answer to one MCP message from a session's program; None for one that takes none."""
    request = mcp_protocol.asked(message)
    if not isinstance(request, tuple):
        return request
    method, number, params = request
    if method == "initialize":
        return mcp_protocol.result(number, mcp_protocol.opened(params, toolset.instructions))
    if method == "ping":
        return mcp_protocol.result(number, {})
    if method == "tools/list":
        return mcp_protocol.result(number, {"tools": [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in toolset.tools]})
    if method == "tools/call":
        given = await _call(toolset, params.get("name"), params.get("arguments"))
        return mcp_protocol.result(number, {"content": given.get("content", []), "isError": bool(given.get("is_error"))})
    return mcp_protocol.error(number, -32601, f"There's no {method} here.")


async def _call(toolset: Toolset, name: Any, given: Any) -> dict:
    """As the Claude Agent SDK runs one: what it's given is checked first, and whatever goes wrong the model reads."""
    import jsonschema  # the Claude Agent SDK's own, which checks with it too

    tool = next((t for t in toolset.tools if t.name == name), None)
    if tool is None:
        return said(f"Tool '{name}' not found", error=True)
    given = {} if given is None else given
    try:
        jsonschema.validate(instance=given, schema=tool.input_schema)
        return await tool.handler(given)
    except jsonschema.ValidationError as e:
        return said(f"Input validation error: {e.message}", error=True)
    except Exception as e:  # noqa: BLE001 - said to the model, as the SDK does
        return said(str(e) or type(e).__name__, error=True)
