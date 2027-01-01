"""The few messages of MCP that agentlens's own servers speak (agentlens.tasks_mcp, agentlens.session_tools): what a
message asks for, and how an answer is put (https://modelcontextprotocol.io/specification)."""

from __future__ import annotations

from typing import Any

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # the newest first: what's said if it's another


def asked(message: Any) -> tuple[str, Any, dict] | dict | None:
    """What a message asks: its method, its id and what it gives. Or the answer, to one that isn't a request; None for
    one that takes none."""
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        if isinstance(message, dict) and "method" not in message and "id" in message:
            return None  # an answer, and these servers ask nothing
        return error(None, -32600, "That isn't a request.")
    if "id" not in message:
        return None  # a notification
    return message["method"], message["id"], message["params"] if isinstance(message.get("params"), dict) else {}


def opened(params: dict, instructions: str = "") -> dict:
    """What initialize gives back."""
    from agentlens import version

    wanted = params.get("protocolVersion")
    return {"protocolVersion": wanted if wanted in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
            "serverInfo": {"name": "agentlens", "title": "agentlens", "version": version.number()},
            **({"instructions": instructions} if instructions else {})}


def result(number: Any, given: dict) -> dict:
    return {"jsonrpc": "2.0", "id": number, "result": given}


def error(number: Any, code: int, why: str) -> dict:
    return {"jsonrpc": "2.0", "id": number, "error": {"code": code, "message": why}}
