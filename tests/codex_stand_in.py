"""Stands in for `codex app-server` running sessions, for agentlens's Codex panes: JSON lines in and out, as Codex
0.179 speaks them, playing a scripted turn for each message. No model, no sign-in, nothing of ~/.codex.

Run as `python codex_stand_in.py <script.json> <log.jsonl> [-c setting=value ...]`. A PreToolUse hook it's given that way is
listed, trusted if its hash is, and run before each command, as Codex does with onFailure = "block".
The script says what it has and does:
  thread: the id thread/start gives (default thr-new; "own": another for each run)
  gone: true: it has nothing saved of a session to continue
  hook: what hooks/list says of the hook it was given, over what it would
  hooks: others it lists
  features: {name: on} over those it has
  sandbox: the one it starts a session in, whatever it was asked for
  config: {name: value} of its config, over what it was started with
  last_turn: the newest turn thread/turns/list gives of a session to continue ({} or none: it has none)
  effort: the thinking effort it has for the session (none: it doesn't say)
  held: a file: while it's there, another Codex has the session open, and it can't be resumed
  turns: {message text: [steps]}, each step one of
    {"say": text}                 a reply, streamed in two parts
    {"stream": text}              a reply it's still writing: streamed, never finished
    {"sleep": milliseconds}       its clock.sleep: waiting, as for your answer to what it asked
    {"run": command}              a command it runs
    {"ask": command}              a command it asks to run first, waiting for agentlens's answer
    {"edit": path}                a file it asks to change first, waiting for the answer
    {"question": text, "options": [labels]}   a question for you, waiting for the answer
    {"call": tool, "given": {...}}  a tool of the MCP server its thread was given (none: names those it lists). It
                                  starts that server, as Codex does, and replies with what the tool gave
    {"plan": text}                a plan, as it ends a turn with one while it plans first
    {"elicit": {...}}             what an MCP server asks through it (mcpServer/elicitation/request's params), waiting
                                  for the answer, which it then says
    {"subagent": command}         a subagent's command, which that one asks to run first
    {"limits": snapshot}          how much of the plan's limits is used, as it tells every program
    {"effort": level}             its thinking effort is changed, or, null, no longer set
    {"hang": true}              the turn goes on until it's interrupted
    {"fail": message}             the turn fails
    {"exit": true}                the program stops
It lists the skills (`skills`) and models (`models`) the script has, and takes compact, review and a name.
Everything it's sent goes to the log, a JSON line each.
"""

import hashlib
import json
import os
import subprocess
import sys
import tomllib

script = json.loads(open(sys.argv[1], encoding="utf-8").read())
log = open(sys.argv[2], "a", encoding="utf-8")
thread_id = script.get("thread", "thr-new")
if thread_id == "own":
    thread_id = f"thr-{os.getpid()}"
given = dict(flag.split("=", 1) for flag in sys.argv[4::2])  # what it was started with, by name
features = {"hooks": True, **{name: given.get(f"features.{name}") != "false" for name in ("unified_exec_tty", "shell_tool", "apps")},
            **script.get("features", {})}
hook: dict = {}
if "hooks.PreToolUse" in given:
    (only,) = tomllib.loads(f"x={given['hooks.PreToolUse']}")["x"][0]["hooks"]
    digest = "sha256:" + hashlib.sha256(json.dumps(only).encode()).hexdigest()
    state = tomllib.loads(f"x={given.get('hooks.state', '{}')}")["x"].get("flags:0", {})
    hook = {"key": "flags:0", "eventName": "preToolUse", "command": only["command"], "matcher": None, "async": False,
            "source": "sessionFlags", "enabled": True, "currentHash": digest,
            "trustStatus": "trusted" if state.get("trusted_hash") == digest else "untrusted", **script.get("hook", {})}
turn_id = ""  # the turn under way
steps: list[dict] = []
waiting = None  # the id of the request it waits on an answer to, and the step it's for
turns = 0
asked = 0
servers: dict = {}  # the MCP servers its thread was started or resumed with, by name


def say(message: dict) -> None:
    print(json.dumps(message), flush=True)


def tell(method: str, **params) -> None:
    say({"method": method, "params": {"threadId": thread_id, **params}})


def item_started(item: dict) -> None:
    tell("item/started", turnId=turn_id, item=item, startedAtMs=1)


def item_completed(item: dict) -> None:
    tell("item/completed", turnId=turn_id, item=item, completedAtMs=2)


def end(status: str = "completed", error: str = "") -> None:
    global turn_id, steps
    tell("turn/completed", turn={"id": turn_id, "status": status, "items": [], "itemsView": "notLoaded",
                                 "error": {"message": error} if error else None,
                                 "startedAt": 1, "completedAt": 2, "durationMs": 1000})
    turn_id, steps = "", []


def command(cmd: str, status: str = "completed") -> dict:
    return {"type": "commandExecution", "id": f"cmd-{asked}", "command": cmd, "cwd": "D:\\work\\demo",
            "status": status, "exitCode": 0 if status == "completed" else None, "aggregatedOutput": "",
            "commandActions": [{"type": "unknown", "command": cmd}]}


def may_run(cmd: str) -> bool:
    """Whether its hook lets it run a command."""
    if hook.get("trustStatus") != "trusted" or not hook.get("enabled"):
        return True
    shell = ["powershell", "-NoProfile", "-Command"] if sys.platform == "win32" else ["sh", "-c"]
    done = subprocess.run([*shell, hook["command"]], capture_output=True, input=json.dumps({
        "session_id": thread_id, "turn_id": turn_id, "hook_event_name": "PreToolUse", "tool_name": "Bash",
        "tool_input": {"command": cmd}, "tool_use_id": f"cmd-{asked}"}).encode())
    return done.returncode == 0


def call(tool: str | None, given: dict) -> str:
    """What a tool of its MCP server gives, or the names of those it lists."""
    server = next(iter(servers.values()))
    wanted = {"method": "tools/call", "params": {"name": tool, "arguments": given}} if tool else {"method": "tools/list"}
    messages = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                             "clientInfo": {"name": "codex", "version": "1"}}},
                {"method": "notifications/initialized"}, {"id": 2, **wanted}]
    # Codex gives a server only a few of its own variables, and those its setup names.
    kept = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME")}
    done = subprocess.run([server["command"], *server["args"]], capture_output=True, timeout=30,
                          env={**kept, **server["env"]},
                          input="".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages).encode())
    result = next(m["result"] for m in map(json.loads, done.stdout.splitlines()) if m["id"] == 2)
    return result["content"][0]["text"] if tool else ", ".join(t["name"] for t in result["tools"])


def play() -> None:
    """Its steps, until one waits for an answer, or the turn ends."""
    global waiting, asked, steps
    while turn_id and waiting is None:
        if not steps:
            end()
            return
        step = steps.pop(0)
        if "say" in step:
            text = step["say"]
            item = {"type": "agentMessage", "id": f"msg-{turns}", "text": "", "phase": None}
            item_started(item)
            half = len(text) // 2
            for part in (text[:half], text[half:]):
                tell("item/agentMessage/delta", turnId=turn_id, itemId=item["id"], delta=part)
            item_completed({**item, "text": text})
            tell("thread/tokenUsage/updated", turnId=turn_id, tokenUsage={
                "total": {"totalTokens": 100, "inputTokens": 80, "cachedInputTokens": 0, "cacheWriteInputTokens": 0,
                          "outputTokens": 20 + turns, "reasoningOutputTokens": 0},
                "last": {"totalTokens": 30, "inputTokens": 20, "cachedInputTokens": 0, "cacheWriteInputTokens": 0,
                         "outputTokens": 10, "reasoningOutputTokens": 0}, "modelContextWindow": 200000})
        elif "sleep" in step:
            item_started({"type": "sleep", "id": f"sleep-{turns}", "durationMs": step["sleep"]})
        elif "stream" in step:
            item_started({"type": "agentMessage", "id": f"msg-{turns}", "text": "", "phase": None})
            tell("item/agentMessage/delta", turnId=turn_id, itemId=f"msg-{turns}", delta=step["stream"])
        elif "run" in step or "ask" in step and hook and not step.get("seen"):
            cmd = step.get("run") or step["ask"]
            asked += 1
            if not may_run(cmd):
                continue  # nothing is told of it
            if "ask" in step:
                asked -= 1
                steps.insert(0, {**step, "seen": True})
                continue
            item_started(command(step["run"], "inProgress"))
            item_completed(command(step["run"]))
        elif "ask" in step:
            asked += 1
            item_started(command(step["ask"], "inProgress"))
            waiting = (f"req-{asked}", step)
            # As Codex on Windows asks: the shell it starts, and apart from it, what that runs.
            say({"id": waiting[0], "method": "item/commandExecution/requestApproval",
                 "params": {"threadId": thread_id, "turnId": turn_id, "itemId": f"cmd-{asked}", "startedAtMs": 1,
                            "environmentId": None, "command": f"powershell.exe -Command '{step['ask']}'",
                            "commandActions": [{"type": "unknown", "command": step["ask"]}],
                            "cwd": "D:\\work\\demo", "reason": "it runs the tests", "kind": "command"}})
        elif "edit" in step:
            asked += 1
            change = {"type": "fileChange", "id": f"edit-{asked}", "status": "inProgress",
                      "changes": [{"path": step["edit"], "kind": {"type": "update"}, "diff": "@@ -1 +1 @@\n-a\n+b\n"}]}
            item_started(change)
            waiting = (f"req-{asked}", {**step, "item": change})
            say({"id": waiting[0], "method": "item/fileChange/requestApproval",
                 "params": {"threadId": thread_id, "turnId": turn_id, "itemId": change["id"], "startedAtMs": 1}})
        elif "question" in step:
            asked += 1
            waiting = (f"req-{asked}", step)
            say({"id": waiting[0], "method": "item/tool/requestUserInput",
                 "params": {"threadId": thread_id, "turnId": turn_id, "itemId": f"q-{asked}", "isBlocking": True,
                            "autoResolutionMs": None,
                            "questions": [{"id": "which", "header": "Which", "question": step["question"],
                                           "isOther": True, "isSecret": False,
                                           "options": [{"label": o, "description": ""} for o in step["options"]]}]}})
        elif "plan" in step:
            item_completed({"type": "plan", "id": f"plan-{turns}", "text": step["plan"]})
        elif "elicit" in step:
            asked += 1
            if "call" in step:
                item_started({"type": "mcpToolCall", "id": step["call"], "status": "inProgress", "server": step["elicit"]["serverName"],
                              "tool": step["elicit"]["_meta"]["tool_name"], "arguments": step["elicit"]["_meta"]["tool_params"]})
            waiting = (f"req-{asked}", step)
            say({"id": waiting[0], "method": "mcpServer/elicitation/request",
                 "params": {"threadId": thread_id, "turnId": turn_id, **step["elicit"]}})
        elif "subagent" in step:
            asked += 1
            say({"method": "item/started", "params": {"threadId": "thr-child", "turnId": "t", "item": command(step["subagent"])}})
            say({"method": "item/agentMessage/delta", "params": {"threadId": "thr-child", "turnId": "t", "delta": "not yours"}})
            waiting = (f"req-{asked}", step)
            say({"id": waiting[0], "method": "item/commandExecution/requestApproval", "params": {
                "threadId": "thr-child", "turnId": "t", "itemId": f"cmd-{asked}", "command": step["subagent"]}})
        elif "call" in step:
            item = {"type": "mcpToolCall", "id": f"mcp-{turns}", "server": next(iter(servers)), "tool": step["call"],
                    "status": "inProgress", "arguments": step.get("given") or {}}
            item_started(item)
            steps.insert(0, {"say": call(step["call"], step.get("given") or {})})
            item_completed({**item, "status": "completed"})
        elif "limits" in step:  # about your account, so with no thread's id
            say({"method": "account/rateLimits/updated", "params": {"rateLimits": step["limits"]}})
        elif "effort" in step:
            tell("thread/settings/updated", threadSettings={"model": "gpt-stand-in", "effort": step["effort"]})
        elif "hang" in step:
            steps.insert(0, step)
            return
        elif "fail" in step:
            end("failed", step["fail"])
        elif "exit" in step:
            sys.exit(0)


def answered(step: dict, result: dict) -> None:
    global waiting
    waiting = None
    if "ask" in step:
        ok = result.get("decision") in ("accept", "acceptForSession")
        item_completed(command(step["ask"], "completed" if ok else "declined"))
        if result.get("decision") == "cancel":
            end("interrupted")
    elif "elicit" in step:
        steps.insert(0, {"say": json.dumps(result)})
    elif "subagent" in step:
        steps.insert(0, {"say": result["decision"]})
    elif "edit" in step:
        ok = result.get("decision") in ("accept", "acceptForSession")
        item_completed({**step["item"], "status": "completed" if ok else "declined"})


def held_to(params: dict) -> dict:
    """The sandbox and approvals a thread was asked to have, as Codex gives them back."""
    if "sandbox" not in params:
        return {}
    kind = {"read-only": "readOnly"}.get(script.get("sandbox", params["sandbox"]), "dangerFullAccess")
    return {"sandbox": {"type": kind, "networkAccess": False}, "approvalPolicy": params.get("approvalPolicy")}


def thread(**more) -> dict:
    return {"id": thread_id, "preview": "", "name": None, "cwd": "D:\\work\\demo", "status": {"type": "idle"},
            "createdAt": 1, "updatedAt": 2, "turns": [], **more}


for line in sys.stdin:
    message = json.loads(line)
    log.write(json.dumps(message) + "\n")
    log.flush()
    method, params, ident = message.get("method"), message.get("params") or {}, message.get("id")
    if method in ("thread/start", "thread/resume"):
        servers = (params.get("config") or {}).get("mcp_servers") or {}
    if method is None:  # agentlens's answer to what it asked
        if waiting is not None and ident == waiting[0]:
            answered(waiting[1], message.get("result") or {})
            play()
        continue
    if ident is None:
        continue  # initialized
    if method == "initialize":
        say({"id": ident, "result": {"userAgent": "stand-in", "codexHome": "", "platformFamily": "windows",
                                     "platformOs": "windows"}})
    elif method == "hooks/list":
        say({"id": ident, "result": {"data": [{"cwd": "", "hooks": [*([hook] if hook else []), *script.get("hooks", [])]}]}})
    elif method == "experimentalFeature/list":
        say({"id": ident, "result": {"data": [{"name": n, "enabled": on} for n, on in features.items()]}})
    elif script.get("gone") and method in ("thread/resume", "thread/turns/list"):
        what = "no rollout found for thread id" if method == "thread/resume" else "thread not loaded:"
        say({"id": ident, "error": {"code": -32600, "message": f"{what} {params['threadId']}"}})
    elif method == "thread/start":
        say({"id": ident, "result": {"thread": thread(cwd=params.get("cwd")), "model": "gpt-stand-in", **held_to(params),
                                     "reasoningEffort": script.get("effort")}})
    elif method == "thread/resume":
        if script.get("held") and os.path.exists(script["held"]):
            say({"id": ident, "error": {"code": -32600, "message":
                                        f"thread {params['threadId']} already has an active writer"}})
            continue
        thread_id = params["threadId"]
        say({"id": ident, "result": {"thread": thread(), "model": "gpt-stand-in", **held_to(params),
                                     "reasoningEffort": script.get("effort")}})
    elif method == "thread/turns/list":
        last = script.get("last_turn") or {}
        say({"id": ident, "result": {"data": [last] if last else [], "nextCursor": None}})
    elif method == "turn/start":
        if turn_id:  # into the turn under way
            say({"id": ident, "result": {"turn": {"id": turn_id, "status": "inProgress", "items": []}}})
            continue
        text = next((part["text"] for part in params.get("input") or [] if part.get("type") == "text"), "")
        turns += 1
        turn_id = f"turn-{turns}"
        say({"id": ident, "result": {"turn": {"id": turn_id, "status": "inProgress", "items": []}}})
        tell("turn/started", turn={"id": turn_id, "status": "inProgress", "items": []})
        steps = list(script.get("turns", {}).get(text, [{"say": f"You said: {text}"}]))
        play()
    elif method == "config/read":
        config = {"web_search": json.loads(given["web_search"])} if "web_search" in given else {}
        say({"id": ident, "result": {"config": {**config, **script.get("config", {})}, "origins": {}}})
    elif method == "skills/list":
        say({"id": ident, "result": {"data": [{"cwd": "", "errors": [], "skills": script.get("skills", [])}]}})
    elif method == "model/list":
        say({"id": ident, "result": {"data": script.get("models", []), "nextCursor": None}})
    elif method == "thread/name/set":
        say({"id": ident, "result": {}})
        tell("thread/name/updated", threadName=params["name"])
    elif method in ("thread/compact/start", "review/start"):
        turns += 1
        turn_id = f"turn-{turns}"
        say({"id": ident, "result": {}})
        tell("turn/started", turn={"id": turn_id, "status": "inProgress", "items": []})
        item_completed({"type": "contextCompaction" if "compact" in method else "enteredReviewMode", "id": "c"})
        end()
    elif method == "thread/inject_items":
        say({"id": ident, "result": {}})
    elif method == "turn/interrupt":
        say({"id": ident, "result": {}})
        if turn_id and params.get("turnId") == turn_id:
            if waiting is not None:
                waiting = None
            end("interrupted")
    else:
        say({"id": ident, "error": {"code": -32601, "message": f"the stand-in doesn't do {method}"}})
