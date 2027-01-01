"""What an MCP server of yours asks for through Codex (mcpServer/elicitation/request), in agentlens's terms.

Codex asks three ways with it. Before a server's tool runs, where your approvals say so, it asks whether it may: that's a
permission, as for a command. A server can ask for details itself, as a form with a few plain fields: those are questions. Or
it asks you to open a page, as for signing in: you open it, and say when you've done it.
"""

from __future__ import annotations

from typing import Any

LEAVE_OUT = "Leave it out"  # the answer to a field you needn't fill in
YES, NO = "Yes", "No"


def approves(params: dict) -> tuple[str, str, dict] | None:
    """The server, tool and arguments of a tool call it asks you to allow; None if it asks something else."""
    meta = params.get("_meta")
    if not isinstance(meta, dict) or meta.get("codex_approval_kind") != "mcp_tool_call":
        return None
    given = meta.get("tool_params")
    return (str(params.get("serverName") or "mcp"), str(meta.get("tool_name") or "a tool"),
            given if isinstance(given, dict) else {})


def may_persist(params: dict) -> bool:
    """Whether its yes can hold for the rest of the session."""
    meta = params.get("_meta")
    offered = meta.get("persist") if isinstance(meta, dict) else None
    return offered == "session" or isinstance(offered, list) and "session" in offered


def _options(field: dict) -> dict[str, Any]:
    """What a field can be, by what you pick: empty if you type it."""
    if field.get("type") == "boolean":
        return {YES: True, NO: False}
    titled = field.get("oneOf") or field.get("anyOf")
    if isinstance(titled, list):
        return {str(o.get("title") or o["const"]): o["const"] for o in titled if isinstance(o, dict) and "const" in o}
    values = field.get("enum")
    if not isinstance(values, list):
        return {}
    names = field.get("enumNames")
    names = names if isinstance(names, list) and len(names) == len(values) else values
    return {str(name): value for name, value in zip(names, values, strict=True)}


class Form:
    """A server's form, as questions for you and your answers as it wants them."""

    def __init__(self, params: dict) -> None:
        schema = params.get("requestedSchema")
        schema = schema if isinstance(schema, dict) else {}
        fields = schema.get("properties")
        self.fields: dict[str, dict] = {str(k): v for k, v in fields.items() if isinstance(v, dict)} \
            if isinstance(fields, dict) else {}
        needed = schema.get("required")
        self.needed = set(map(str, needed)) if isinstance(needed, list) else set()
        self.message = str(params.get("message") or "").strip()
        self._asked: dict[str, str] = {}  # a question's text -> its field

    def questions(self, wrong: dict[str, str] | None = None) -> dict:
        """As Claude Code's AskUserQuestion gives them. `wrong`: only those fields, each with what was wrong."""
        self._asked, asked = {}, []
        for name, field in self.fields.items():
            if wrong is not None and name not in wrong:
                continue
            title = str(field.get("title") or name)
            about = str(field.get("description") or "").strip()
            text = " · ".join(filter(None, ((wrong or {}).get(name), title, about)))
            if not asked and self.message:
                text = f"{self.message} {text}"
            while text in self._asked:  # your answers go by the question's text
                text += f" ({name})"
            self._asked[text] = name
            many = isinstance(field.get("items"), dict)
            options = list(_options(field["items"] if many else field))
            if many:
                text += " (several: type them with a comma between)"
                self._asked = {text if name == n else t: n for t, n in self._asked.items()}
            shown = [{"label": label, "description": ""} for label in options]
            if name not in self.needed:
                shown.append({"label": LEAVE_OUT, "description": ""})
            asked.append({"question": text, "header": title, "options": shown, "multiSelect": False})
        return {"questions": asked}

    def content(self, answers: dict[str, str]) -> tuple[dict, dict[str, str]]:
        """Your answers, by field, and what's wrong with those it couldn't take."""
        given: dict[str, Any] = {}
        wrong: dict[str, str] = {}
        for text, name in self._asked.items():
            said, field = str(answers.get(text) or "").strip(), self.fields[name]
            if said == LEAVE_OUT and name not in self.needed:
                continue
            try:
                given[name] = _value(field, said)
            except ValueError as e:
                wrong[name] = str(e)
        return given, wrong


def _value(field: dict, said: str) -> Any:
    if isinstance(field.get("items"), dict):
        return [_picked(_options(field["items"]), part.strip()) for part in said.split(",") if part.strip()]
    if options := _options(field):
        return _picked(options, said)
    if field.get("type") in ("number", "integer"):
        try:
            return int(said) if field["type"] == "integer" else float(said)
        except ValueError:
            raise ValueError("That has to be a number") from None
    return said


def _picked(options: dict[str, Any], said: str) -> Any:
    for label, value in options.items():
        if said.lower() in (label.lower(), str(value).lower()):
            return value
    raise ValueError(f"“{said}” isn't one of them")
