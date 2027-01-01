"""What holds a Codex session to reading (DrivenSession.reads_only): a goal's lead. Seen with Codex 0.180.0-alpha.5.1
(tests/test_codex_lead.py).

Codex's read-only sandbox isn't enough by itself. A rule of yours that allows a command runs it outside the sandbox, a
push too. The sandbox holds commands, not the tools of MCP servers and apps. And on Windows with no sandbox set up, it
refuses every command, reading with them. So:

- it has no shell, nor anything else of Codex's that could do something (OFF), and Codex's web search, which runs at
  OpenAI where no hook sees it, is off. Given as Codex starts, over what your config or the project's says.
- agentlens's hook (codex_stop) is asked before every tool, and lets only the session's own from agentlens run: none of
  your MCP servers', your apps', or a subagent. Those read with agentlens.reading.
- the sandbox is read-only and never asks, for whatever that leaves.

The newest models call every tool from a script, which Codex runs with no files, no network and no programs, and each
tool it calls goes past the hook. One that can't show that all this holds isn't started.
"""

from __future__ import annotations

from typing import Any

from agentlens import session_tools
from agentlens.adapters.codex import CodexError

# Codex's features that could do more than read or answer: off, those this Codex has (it won't start with one it doesn't).
OFF = ("shell_tool", "apps", "plugins", "image_generation", "view_image", "multi_agent", "multi_agent_v2", "goals",
       "memories", "browser_use", "browser_use_external", "computer_use", "in_app_browser", "tool_suggest",
       "skill_mcp_dependency_install", "sleep_tool")
NOT_SURE = "agentlens couldn't make sure that this session can only read, so it wasn't started in Codex: {why}"
NOT_YOURS = ("You can only read here, with agentlens's own tools ({server}): agentlens runs nothing else for you, {name} "
             "neither.")
HOW = {"sandbox": "read-only", "approvalPolicy": "never"}  # what its thread is started and resumed with


async def _features(client: Any) -> dict[str, bool]:
    data = (await client.request("experimentalFeature/list", {"limit": 500})).get("data") or []
    return {str(f.get("name")): f.get("enabled") is True for f in data if isinstance(f, dict)}


async def flags(client: Any) -> list[str]:
    """What Codex is started with, asked of one running already."""
    has = await _features(client)
    return ["-c", 'web_search="disabled"', *(part for name in OFF if name in has for part in ("-c", f"features.{name}=false"))]


async def check(client: Any, cwd: str) -> None:
    """Raises, saying why, unless Codex says it has none of that."""
    has = await _features(client)
    if on := [name for name in OFF if has.get(name)]:
        raise CodexError(NOT_SURE.format(why=f"Codex still has {', '.join(on)} on."))
    if "shell_tool" not in has:
        raise CodexError(NOT_SURE.format(why="this Codex doesn't say whether it has a shell."))
    config = (await client.request("config/read", {"includeLayers": False, "cwd": cwd})).get("config")
    if not isinstance(config, dict) or config.get("web_search") != "disabled":
        raise CodexError(NOT_SURE.format(why="Codex doesn't say that its web search is off."))


def check_thread(result: dict) -> None:
    """The same, of the session it started or resumed."""
    sandbox = result.get("sandbox") if isinstance(result.get("sandbox"), dict) else {}
    if (sandbox.get("type"), bool(sandbox.get("networkAccess")), result.get("approvalPolicy")) != ("readOnly", False, "never"):
        raise CodexError(NOT_SURE.format(why="Codex didn't start it in its read-only sandbox."))


def may_run(toolset: session_tools.Toolset | None, name: str) -> str:
    """Why a tool may not run, empty if it may: only agentlens's own for this session do."""
    own = {f"mcp__{session_tools.OUTSIDE}__{t.name}" for t in toolset.tools} if toolset is not None else set()
    return "" if name in own else NOT_YOURS.format(server=session_tools.OUTSIDE, name=name or "that")


__all__ = ["HOW", "NOT_SURE", "OFF", "check", "check_thread", "flags", "may_run"]
