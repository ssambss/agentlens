"""What has Codex stop for you before each push and the like, in a session that does a task handed over
(DrivenSession.always_yours), and what holds a goal's lead to agentlens's own tools (codex_reads): a hook of agentlens's
own that Codex runs before every tool, and a look at whether it's in
force. What's seen of Codex here was seen with 0.180.0-alpha.5.1 (tests/test_codex_hook.py, tests/test_codex_tasks.py).

The hook asks the agentlens that runs the session (agentlens.link, "role": "stop"), which answers at once, or once you have.
Codex lets the call go on once a hook ends well, whatever it printed: its JSON for a no, too, if anything stands before it.
So this one ends well only on agentlens's own yes. Its no is exit code 2, with why on stderr, and any other end is a
failure, which `onFailure` has Codex block. A Codex that doesn't know that setting doesn't start with it.

It's given as Codex starts, with the flags that close the ways past it, and trusted by its exact hash, for that run alone:
nothing is written to ~/.codex, and no other hook is trusted. That hash is of the command, not of a file it runs. So
the command has the whole program in it, and runs Python on its own, past what a project or a virtual environment has.

`check` asks Codex itself whether all that holds. One that can't show it isn't given the task.
"""

from __future__ import annotations

import base64
import json
import sys
from typing import Any

from agentlens import session_tools_stdio
from agentlens.adapters.codex import CodexError

WAIT_SECONDS = 30 * 24 * 3600  # for your answer: Codex blocks the call after that
NOT_SURE = "agentlens couldn't make sure that a push would stop for you, so nothing was started in Codex: {why}"
NOT_LISTENING = "nothing here listens for it to ask (another program may keep agentlens from using 127.0.0.1)."

# Ends well only on agentlens's yes.
PROGRAM = f"""
import json, os, socket, sys
try:
    given = json.loads(sys.stdin.buffer.read())
    link = socket.create_connection(("127.0.0.1", int(os.environ[{session_tools_stdio.PORT!r}])), 10)
    link.settimeout(None)
    auth = {{"type": "auth", "role": {session_tools_stdio.STOP!r}, "token": os.environ[{session_tools_stdio.TOKEN!r}]}}
    link.sendall((json.dumps(auth) + "\\n" + json.dumps(given) + "\\n").encode())
    said = json.loads(link.makefile("rb").readline())
    if said["may_run"] is not True:
        sys.stderr.buffer.write(str(said["why"]).encode())
        sys.stderr.flush()
        os._exit(2)
except BaseException as e:
    print("agentlens didn't answer: " + repr(e), file=sys.stderr, flush=True)
    os._exit(1)
"""


def command() -> str:
    """The hook's command line. Codex has PowerShell run it on Windows, where a quoted program runs only after an &."""
    python = getattr(sys, "_base_executable", "") or sys.executable  # not a virtual environment's, in some project
    inline = base64.b64encode(PROGRAM.encode()).decode()
    return (f'{"& " if sys.platform == "win32" else ""}"{python}" -I -S -c '
            f"\"import base64;exec(base64.b64decode('{inline}'))\"")


def flags() -> list[str]:
    """What Codex is started with to have the hook, not trusted yet. Without terminals, no shell stays open for it to type
    a push into, which no hook would see."""
    hook = f'{{type="command",command={json.dumps(command())},timeout={WAIT_SECONDS},onFailure="block"}}'
    return ["-c", "features.hooks=true", "-c", "features.unified_exec_tty=false",
            "-c", f"hooks.PreToolUse=[{{hooks=[{hook}]}}]"]


def trust(hook: dict) -> list[str]:
    """Trusts that one hook as it is, and has it on whatever your config says."""
    state = f"{{trusted_hash={json.dumps(str(hook['currentHash']))},enabled=true}}"
    return ["-c", f"hooks.state={{{json.dumps(str(hook['key']))}={state}}}"]


async def _listed(client: Any, where: dict) -> list[dict]:
    data = (await client.request("hooks/list", where)).get("data")
    return [hook for row in data or [] if isinstance(row, dict) for hook in row.get("hooks") or [] if isinstance(hook, dict)]


def _ours(hooks: list[dict], not_sure: str) -> dict:
    """agentlens's own hook among those Codex lists: that very command, given as it started, for every tool."""
    found = [h for h in hooks if h.get("source") == "sessionFlags" and h.get("command") == command()
             and h.get("eventName") == "preToolUse" and not h.get("matcher") and not h.get("async")]
    if len(found) != 1 or not found[0].get("key") or not found[0].get("currentHash"):
        raise CodexError(not_sure.format(why="Codex doesn't list agentlens's hook."))
    return found[0]


async def find(client: Any, cwd: str, not_sure: str = NOT_SURE) -> dict:
    """The hook as Codex lists it: its key and its hash."""
    return _ours(await _listed(client, {"cwds": [cwd]}), not_sure)


async def check(client: Any, where: dict, not_sure: str = NOT_SURE, commands: bool = True) -> None:
    """Raises, saying why, unless Codex says that the hook will run and nothing gets past it. `where`: what hooks/list takes,
    the folder before there's a thread, or the thread. `not_sure`: how that's said. `commands`: what it may run goes by
    what a command says, which another hook can change, not by which tool it is."""
    hooks = await _listed(client, where)
    ours = _ours(hooks, not_sure)
    if ours.get("trustStatus") != "trusted" or ours.get("enabled") is not True:
        raise CodexError(not_sure.format(why="Codex lists agentlens's hook, and wouldn't run it "
                                             f"({ours.get('trustStatus')}, {'on' if ours.get('enabled') else 'off'})."))
    # Another that runs before a tool can change the command, and agentlens's is given it as it was.
    others = [h for h in hooks if h is not ours and h.get("eventName") == "preToolUse" and h.get("enabled") is not False
              and h.get("trustStatus") not in ("untrusted", "modified")]
    if others and commands:
        named = ", ".join(dict.fromkeys(str(h.get("sourcePath") or h.get("source") or "somewhere") for h in others))
        raise CodexError(NOT_SURE.format(why=f"Codex has another hook that runs before its tools ({named}), and one can "
                                             "change a command after agentlens has looked at it. Turn it off in Codex, or "
                                             "have another program do the task."))
    features = (await client.request("experimentalFeature/list", {"limit": 500})).get("data") or []
    on = {f.get("name"): f.get("enabled") for f in features if isinstance(f, dict)}
    if on.get("hooks") is not True or on.get("unified_exec_tty") is not False:
        raise CodexError(not_sure.format(why="Codex doesn't say that its hooks are on and its terminals off."))
