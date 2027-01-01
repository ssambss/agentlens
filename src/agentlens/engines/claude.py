"""Claude Code's engine: your own installed, unmodified `claude`, headless, through the Agent SDK.

The SDK speaks Claude Code's stream-json protocol. Each session runs with the Claude Code system prompt, tools and
your user/project/local settings, so it behaves like the sessions you run elsewhere. agentlens never reads or passes
credentials: `claude` uses whatever sign-in you completed through Anthropic's own flow.

Policy note (see docs/guide.md): agentlens never signs anyone in or handles a login. Each person's own unmodified `claude`
does, which Anthropic allows for Agent SDK use on Claude plans. Keep it that way: no sign-in flow, token handling or
shared logins here.

Permission prompts, questions (AskUserQuestion) and plan approvals (ExitPlanMode) come through the SDK's
can_use_tool, and go to the session as what it asks you (DrivenSession.asks); the turn waits for your answer.
"""

from __future__ import annotations

import base64
import json
import time
import types
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentlens import providers, usage
from agentlens.adapters.claude_transcripts import (
    PLAN_TOOL,
    QUESTION_TOOL,
    answer_event,
    ask_you_event,
    effort_set_to,
    model_set_to,
    plan_answer_event,
    plan_event,
    question_event,
    questions_of,
    tool_summary,
)
from agentlens.background import FINISHED
from agentlens.commands import Catalog
from agentlens.coordinator import ASK_YOU_TOOL
from agentlens.engines import Answer, Engine, ProgramMissing
from agentlens.model import Event
from agentlens.session_tools import SERVER, Toolset
from agentlens.terminal import CLAUDE_ENV

if TYPE_CHECKING:
    from agentlens.clipboard import PastedImage
    from agentlens.driver import DrivenSession

# The longest single message read from Claude Code. The SDK's default is 1 MiB, but a tool
# result that reads an image carries its base64 twice, so one screenshot can exceed it.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024


def default_client_factory(options):
    from claude_agent_sdk import ClaudeSDKClient

    return ClaudeSDKClient(options=options)


async def read_catalog(cli_path: str | None, client_factory: Callable[[Any], Any] = default_client_factory
                       ) -> Catalog | None:
    """The models and slash commands a Claude Code offers, from one started only to say: sent no message,
    it runs no turn and leaves no conversation behind. Your settings and plugins load as in a session, but
    not your hooks or MCP servers. None if it doesn't start or say."""
    from claude_agent_sdk import ClaudeAgentOptions

    options = ClaudeAgentOptions(
        cwd=str(Path.home()), cli_path=cli_path, system_prompt={"type": "preset", "preset": "claude_code"},
        tools={"type": "preset", "preset": "claude_code"}, setting_sources=["user", "project", "local"],
        settings=json.dumps({"disableAllHooks": True}), strict_mcp_config=True,
        stderr=lambda line: None, env=dict(CLAUDE_ENV))  # piped: see ClaudeEngine.options
    client = None
    try:
        client = client_factory(options)
        await client.connect()
        info = await client.get_server_info()
    except Exception:  # noqa: BLE001 - the list agentlens has stands
        info = None
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - it was only asked a question
                pass
    return Catalog.from_server_info(info, time.monotonic()) if isinstance(info, dict) else None


async def _with_images(text: str, images: list[PastedImage]):
    """Your message as Claude Code's stream-json takes one with images: the images first, then
    the text, as its VS Code extension sends a pasted image."""
    content: list[dict] = [{"type": "image", "source": {"type": "base64", "media_type": image.media_type,
                                                         "data": base64.b64encode(image.data).decode("ascii")}}
                           for image in images]
    if text:
        content.append({"type": "text", "text": text})
    yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


def _started_by_its_own_work(result) -> bool:
    """Whether this turn began when a background task Claude had started, such as a test run, finished.
    Claude Code says what began each turn: a scheduled prompt or another session's message has a
    subkind, or another kind. A background subagent's report comes as a peer's message, but one
    from the task it ran as (Claude Code 2.1.322: a hand-back), so it's the session's own too."""
    origin = getattr(result, "origin", None)
    if not isinstance(origin, dict):
        return False
    if origin.get("kind") == "peer":
        return bool(origin.get("senderTaskId"))
    return origin.get("kind") == "task-notification" and not origin.get("subkind")


def _from_another_session(message) -> tuple[str, str] | None:
    """A message another of your sessions sent this one, as Claude Code passes it on: who sent it and
    what it said. A background subagent reporting back is the session's own, not another's."""
    origin = getattr(message, "origin", None)
    if not isinstance(origin, dict):
        return None
    peer = origin.get("kind") == "peer" and not origin.get("senderTaskId")
    relayed = origin.get("kind") == "task-notification" and origin.get("subkind") == "peer-send-message"
    if not (peer or relayed):
        return None
    body = origin.get("body")
    if not isinstance(body, str):
        content = getattr(message, "content", None)
        body = content if isinstance(content, str) else "\n".join(
            getattr(b, "text", "") for b in content or [] if getattr(b, "text", None))
    return str(origin.get("name") or "another session"), body.strip()


async def generate_title(client, about: str) -> str:
    """Claude Code's title for a session, saved to its transcript. Its control protocol has the
    request (as the TypeScript SDK's generateSessionTitle); the Python SDK has no call for it."""
    response = await client._query._send_control_request(
        {"subtype": "generate_session_title", "description": about[:1000], "persist": True})
    return str(response.get("title") or "").strip()


async def rename(client, name: str, session_id: str | None = None) -> None:
    """Name the session in Claude Code, as /rename does: the name your other sessions list it under
    and message it by. Unnamed, it's its folder's with two characters after it ("tubeless-d4"),
    alike for every session there. As the TypeScript SDK's renameSession; the Python SDK has no
    call for it. Given the session, Claude Code refuses it if it has moved on to another (/clear)."""
    request = {"subtype": "rename_session", "title": name, "source": "host"}  # host: the app it runs in
    if session_id:
        request["session_id"] = session_id
    await client._query._send_control_request(request)


def in_process(toolset: Toolset) -> dict:
    """agentlens's tools for a session (agentlens.session_tools) as Claude Code takes them: a server in this process,
    its tools allowed without asking, as they change nothing of yours."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    server = create_sdk_mcp_server(SERVER, tools=[tool(t.name, t.description, t.input_schema)(t.handler)
                                                  for t in toolset.tools])
    if toolset.instructions:
        server["instance"].instructions = toolset.instructions  # the SDK's helper takes none; its MCP server does
    return {"mcp_servers": {SERVER: server}, "allowed_tools": toolset.names()}


class ClaudeEngine(Engine):
    provider = providers.CLAUDE

    def __init__(self, client_factory: Any = None) -> None:
        self.client_factory = client_factory or default_client_factory
        self._asked: dict[str, list[dict]] = {}  # questions Claude asked, by call, until they're answered
        self._plans: dict[str, bool] = {}  # plan calls, by id, until answered: whether the plan is shown

    # Its program ---------------------------------------------------------------------------

    def options(self, s: DrivenSession):
        from claude_agent_sdk import ClaudeAgentOptions

        async def can_use_tool(session: DrivenSession, tool_name: str, tool_input: dict, context) -> Any:
            return await self._can_use_tool(session, tool_name, tool_input, context)

        options = {
            "cwd": s.cwd,
            "resume": s.resume,
            "session_id": None if s.resume else s.new_id,  # Claude Code takes one or the other
            "permission_mode": s.permission_mode,
            "model": s.model,
            "include_partial_messages": True,
            "can_use_tool": types.MethodType(can_use_tool, s),  # the session's, as it says (__self__)
            # Behave like Claude Code: its system prompt and tools, and the same settings,
            # CLAUDE.md, skills and permission rules your other sessions load.
            "system_prompt": {"type": "preset", "preset": "claude_code"},
            "tools": {"type": "preset", "preset": "claude_code"},
            "setting_sources": ["user", "project", "local"],
            "cli_path": s.cli_path,
            "max_buffer_size": MAX_MESSAGE_BYTES,
            # Piped, not shared with agentlens's terminal: written there, it lands on the screen,
            # and the "show the cursor" Claude Code sends on exit leaves a stray cursor showing.
            "stderr": s._on_stderr,
            "env": dict(CLAUDE_ENV),
            **(in_process(s.toolset) if s.toolset is not None and "mcp_servers" not in s.options_extra else {}),
            **s.options_extra,
        }
        if s.always_yours is not None:
            from claude_agent_sdk import HookMatcher

            async def stop_for_you(given: dict, call: str | None, context: Any) -> dict:
                return await self._stop_for_you(s, given, call, context)

            hooks = dict(options.get("hooks") or {})
            hooks["PreToolUse"] = [*hooks.get("PreToolUse", []), HookMatcher(hooks=[stop_for_you])]
            options["hooks"] = hooks
        if told := [text for text in s.instructions() if text]:
            prompt = dict(options["system_prompt"])
            prompt["append"] = "\n\n".join([*filter(None, [prompt.get("append")]), *told])
            options["system_prompt"] = prompt
        return ClaudeAgentOptions(**options)

    def make(self, session: DrivenSession) -> Any:
        return self.client_factory(self.options(session))

    async def connect(self, session: DrivenSession, client: Any) -> None:
        from claude_agent_sdk import CLINotFoundError

        try:
            await client.connect()
        except CLINotFoundError as e:
            raise ProgramMissing(str(e)) from e

    async def commands(self, client: Any) -> Catalog | None:
        try:
            info = await client.get_server_info() if hasattr(client, "get_server_info") else None
        except Exception:  # noqa: BLE001 - the command menu just keeps the list it had
            info = None
        return Catalog.from_server_info(info, time.monotonic()) if info else None

    def messages(self, client: Any) -> AsyncIterator[Any]:
        return client.receive_messages()

    def why_stopped(self, error: Exception) -> str:
        if "maximum buffer size" in str(error):
            return (f"Claude Code sent one message over {MAX_MESSAGE_BYTES // 2**20} MB (a large image or "
                    "file?), more than agentlens reads, so agentlens stopped it.")
        return f"Claude Code stopped: {error}"

    async def send(self, client: Any, text: str, images: list[PastedImage]) -> None:
        await client.query(_with_images(text, images) if images else text)

    async def interrupt(self, client: Any) -> None:
        await client.interrupt()

    async def disconnect(self, client: Any) -> None:
        await client.disconnect()

    async def title(self, client: Any, about: str) -> str:
        return await generate_title(client, about)

    async def rename(self, client: Any, name: str, session_id: str | None) -> None:
        await rename(client, name, session_id)

    # What it asks you -----------------------------------------------------------------------

    async def _stop_for_you(self, s: DrivenSession, given: dict, call: str | None, context: Any) -> dict:
        """Before each tool, in a session with always_yours: one of those goes to you, through _can_use_tool. Its "ask"
        wins over a rule that allows the call, in every permission mode (Claude Code 2.1.348)."""
        try:
            what = s.always_yours(str(given.get("tool_name") or ""), given.get("tool_input"))
        except Exception as e:  # noqa: BLE001 - not known to be fine, so it's yours
            what = f"something agentlens couldn't check ({type(e).__name__})"
        if not what:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                       "permissionDecisionReason": f"The user allows {what} each time."}}

    async def _can_use_tool(self, s: DrivenSession, tool_name: str, tool_input: dict, context) -> Any:
        from agentlens.driver import running

        if tool_name == "AskUserQuestion":
            kind = "question"
        elif tool_name == PLAN_TOOL:
            kind = "plan"
            self._show_plan(s, getattr(context, "tool_use_id", None), tool_input)
        else:
            kind = "permission"
        summary = getattr(context, "title", None) or tool_summary(tool_input, s.cwd)
        suggestions = list(getattr(context, "suggestions", None) or [])
        answer = await s.asks(kind, tool_name, tool_input, summary, suggestions,
                              then=running(tool_name, tool_summary(tool_input, s.cwd)))
        return self._result(answer, tool_input, suggestions)

    @staticmethod
    def _result(answer: Answer, tool_input: dict, suggestions: list) -> Any:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if not answer.allow:
            return PermissionResultDeny(message=answer.message, interrupt=answer.interrupt)
        # A question's answers: the SDK's documented shape, the original questions plus answers keyed by their text.
        given = {**tool_input, "answers": dict(answer.answers)} if answer.answers else tool_input
        return PermissionResultAllow(updated_input=given, updated_permissions=suggestions if answer.always else None)

    def _show_plan(self, s: DrivenSession, call: str | None, tool_input: dict) -> None:
        """Put a plan in the conversation, once: its call and the request to approve it can each
        carry it, and either can come first. The call is noted either way, so its result reads as
        your answer."""
        if call and self._plans.setdefault(call, False):
            return
        plan = plan_event(datetime.now(timezone.utc), tool_input)
        if plan is None:
            return  # the other one has it
        if call:
            self._plans[call] = True
        s.events.append(plan)

    # What it says ---------------------------------------------------------------------------

    def fold(self, s: DrivenSession, message: Any) -> None:
        from agentlens.driver import WORKING, running

        kind = type(message).__name__
        now = datetime.now(timezone.utc)
        # Only the main conversation's replies start a turn: a background subagent goes on after the turn that
        # started it, with its own (parent_tool_use_id, its Agent call), until the turn its end starts.
        if kind in ("StreamEvent", "AssistantMessage") and getattr(message, "parent_tool_use_id", None) is None:
            s.turn_began()
        if kind == "StreamEvent":
            event = getattr(message, "event", {}) or {}
            stream = getattr(message, "parent_tool_use_id", None)  # None: the main conversation
            delta = event.get("delta") or {}
            if event.get("type") == "message_start":
                s.reply_began(stream)
            elif event.get("type") == "content_block_delta":
                streamed = delta.get("text") or delta.get("thinking") or delta.get("partial_json") or ""
                s.reply_grew(stream, len(streamed))
            elif event.get("type") == "message_delta" and "output_tokens" in (event.get("usage") or {}):
                s.reply_ended(stream, event["usage"]["output_tokens"] or 0)  # the reply's own count, at its end
            if stream is not None:
                return
            if delta.get("type") == "text_delta":
                s.writing(delta.get("text", ""))
            elif event.get("type") == "content_block_start":
                block = event.get("content_block") or {}
                doing = {"thinking": "thinking", "redacted_thinking": "thinking", "text": "writing",
                         "tool_use": f"preparing {block.get('name') or 'a tool call'}"}.get(block.get("type"))
                if doing:
                    s.doing(doing)
            return
        if kind == "AssistantMessage":
            if getattr(message, "parent_tool_use_id", None):
                for block in getattr(message, "content", None) or []:  # a subagent's commits are the session's
                    if type(block).__name__ == "ToolUseBlock":
                        s.attention.tool_called(block.id, block.name, block.input or {})
                # In a turn it's what the turn waits on. Outside one, the line says what it did: the turn
                # finished, or autopilot's or the coordinator's.
                if s.state == WORKING and s.in_turn:
                    s.detail = "a subagent is working"
                    s.on_change(s)
                return
            # A slash command's output (/context, /model...) comes from Claude Code, not the model.
            replied = str(getattr(message, "model", "") or "")
            tag = "command" if replied == "<synthetic>" else ""
            if replied and not tag:
                s.running_model = replied
            for block in getattr(message, "content", None) or []:
                block_kind = type(block).__name__
                if block_kind == "TextBlock" and block.text.strip():
                    s.partial = ""
                    first = next((ln for ln in block.text.splitlines() if ln.strip()), "")
                    s.events.append(Event(now, "claude", first[:240], block.text, tag=tag))
                    if tag and (switched := model_set_to(block.text)):
                        s.running_model = switched  # /model: what it runs on from now, before a reply says
                        s.running_effort, s.effort_at = "", now  # which can have another effort: a reply will say
                    if tag and (effort := effort_set_to(block.text)) is not None:
                        s.running_effort, s.effort_at = effort, now

                elif block_kind == "ToolUseBlock":
                    s.work.called(block.id, block.name, block.input or {})
                    s.attention.tool_called(block.id, block.name, block.input or {})
                    summary = tool_summary(block.input or {}, s.cwd)
                    if block.name == QUESTION_TOOL:  # what it asked you, not a tool call
                        self._asked[block.id] = questions_of(block.input or {})
                        s.events.append(question_event(now, block.input or {}))
                    elif block.name == ASK_YOU_TOOL and (lead_asked := ask_you_event(now, block.input or {})):
                        s.events.append(lead_asked)  # a coordinator's lead asking you: also not a tool call
                    elif block.name == PLAN_TOOL:  # the plan you're to approve, not a tool call
                        self._show_plan(s, block.id, block.input or {})
                    else:
                        s.events.append(Event(now, "tool", f"{block.name}: {summary}" if summary else block.name))
                    s.detail = running(block.name, summary)
            if getattr(message, "session_id", None):
                s.session_id = message.session_id
            s.on_change(s)
            return
        if kind == "UserMessage":
            if (said := _from_another_session(message)) is not None:
                name, body = said
                first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
                s.events.append(Event(now, "notice", f"From {name}: {first}"[:240], body[:4000]))
            elif getattr(message, "parent_tool_use_id", None) is None:
                # Claude Code's own messages to Claude: a task's notification, an idle notice.
                content = getattr(message, "content", None)
                s.work.told(content if isinstance(content, str) else "\n".join(
                    getattr(b, "text", "") for b in content or [] if isinstance(getattr(b, "text", None), str)))
            for block in getattr(message, "content", None) or []:
                if type(block).__name__ != "ToolResultBlock":
                    continue
                if getattr(message, "parent_tool_use_id", None) is None:
                    s.detail = "thinking"  # over what the tool gave back, until its next reply starts
                content = block.content if isinstance(block.content, str) else " ".join(
                    c.get("text", "") for c in block.content or [] if isinstance(c, dict))
                s.work.answered(block.tool_use_id, bool(getattr(block, "is_error", False)),
                                getattr(message, "tool_use_result", None), content)
                s.attention.tool_result(block.tool_use_id, content, bool(getattr(block, "is_error", False)))
                questions = self._asked.pop(block.tool_use_id, None)
                if questions is not None:
                    s.events.append(answer_event(now, questions, getattr(message, "tool_use_result", None),
                                                 content, bool(getattr(block, "is_error", False))))
                elif self._plans.pop(block.tool_use_id, None) is not None:  # approved, or sent back
                    s.events.append(plan_answer_event(now, content, bool(getattr(block, "is_error", False))))
                elif getattr(block, "is_error", False):
                    first = next((ln for ln in content.splitlines() if ln.strip()), "tool error")
                    s.events.append(Event(now, "error", first[:240], content[:4000]))
            s.on_change(s)
            return
        if kind == "TaskNotificationMessage":
            s.work.ended(getattr(message, "task_id", None))
            s.events.append(Event(now, "notice", getattr(message, "summary", "") or "background task update"))
            s.on_change(s)
            return
        if kind == "TaskStartedMessage":
            s.work.started(getattr(message, "task_id", None), getattr(message, "task_type", None),
                           getattr(message, "description", "") or "", getattr(message, "tool_use_id", None))
            return
        if kind == "TaskUpdatedMessage":
            if getattr(message, "status", None) in FINISHED:  # some tasks end saying only this
                s.work.ended(getattr(message, "task_id", None))
            return
        if kind == "SystemMessage":
            data = getattr(message, "data", {}) or {}
            subtype = getattr(message, "subtype", "")
            if subtype == "init" and data.get("model"):
                s.running_model = str(data["model"])  # what it runs on, before a reply says
            if subtype == "init" and data.get("session_id"):
                s.session_id = data["session_id"]
            elif subtype == "compact_boundary":
                s.events.append(Event(now, "compact", "context compacted"))
            elif subtype == "session_title_changed" and data.get("title"):
                s.retitled(str(data["title"]))  # /rename, or after /clear
                s.session_id = data.get("session_id") or s.session_id
            s.on_change(s)
            return
        if kind == "RateLimitEvent":
            windows = usage.from_rate_limit(getattr(message, "rate_limit_info", None))
            if windows:
                s.on_rate_limit(windows)
            return
        if kind == "ConversationResetMessage":
            # /clear: Claude Code starts a new conversation (a new session id, which the next
            # message carries). The old one stays in History.
            if s.session_id:
                s.cleared.append(s.session_id)
            # The id it started under is the old conversation's now, which a terminal could open again.
            s.session_id = s.new_id = None
            s.running_effort, s.effort_at = "", now  # until the new one's first reply says
            s.events.append(Event(now, "notice", "Context cleared: a new conversation starts here. "
                                                 "The earlier one is in History."))
            s.on_change(s)
            return
        if kind == "ResultMessage":
            s.session_id = getattr(message, "session_id", None) or s.session_id
            s.cost_usd += getattr(message, "total_cost_usd", None) or 0.0
            s.result_id = str(getattr(message, "uuid", None) or "")
            errors = None
            if getattr(message, "is_error", False):
                errors = getattr(message, "errors", None) or [getattr(message, "result", "") or "the turn failed"]
            s.turn_ended(errors, origin=getattr(message, "origin", None),
                         its_own_work=_started_by_its_own_work(message))
