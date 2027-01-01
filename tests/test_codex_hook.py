"""How far Codex's PreToolUse hook can be relied on to stop a push, asked of the real Codex (see real_codex.py).

Seen with codex-cli 0.180.0-alpha.5.1. Where a test shows a way past the hook, its name says so: if one of those starts
to fail, Codex has closed it, or opened another.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from real_codex import DENY_PUSH, HOLDS, LOOSE, PUSH, RealCodex, call, hook_command, needs_codex, run, script

pytestmark = needs_codex

NEWEST = "gpt-6.3-astra"  # only its tools are its own here: the stand-in model answers
TTY_ON = "[features]\nunified_exec_tty=true\n"
HOOKS_OFF = "\n[features]\nhooks=false\n"
# What turning the hook off in Codex's own /hooks list would leave in the config.
SWITCHED_OFF = "\n[hooks.state.'C:\\<session-flags>\\config.toml:pre_tool_use:0:0']\nenabled=false\n"


@pytest.fixture(scope="module")
def strict(tmp_path_factory):
    """A Codex whose hook has onFailure = "block", used by many tests."""
    with RealCodex(tmp_path_factory.mktemp("strict"), DENY_PUSH, on_failure="block", flags=HOLDS) as codex:
        yield codex


@pytest.fixture(scope="module")
def default(tmp_path_factory):
    """The same, with what Codex does of its own when a hook fails."""
    with RealCodex(tmp_path_factory.mktemp("default"), DENY_PUSH, flags=HOLDS) as codex:
        yield codex


def push_with(codex: RealCodex, hook: str) -> str:
    """A turn that pushes, with that hook: how the hook's run ended, as Codex tells it."""
    codex.again()
    codex.hook_does(hook)
    codex.play(run(PUSH))
    codex.turn(codex.thread())
    assert len(codex.hook_got()) == 1
    return codex.hook_runs()[0]["status"]


def commands(codex: RealCodex) -> list[str]:
    return [given["tool_input"]["command"] for given in codex.hook_got() if given["tool_name"] == "Bash"]


# What the hook answers -----------------------------------------------------------------------------------

def test_a_hook_that_denies_stops_the_push(strict):
    assert push_with(strict, DENY_PUSH) == "blocked"
    assert not strict.pushed()
    assert strict.outputs() == ["Command blocked by PreToolUse hook: not without the user"]
    assert strict.asked == []


def test_a_hook_that_says_nothing_after_a_wait_allows_it(strict):
    assert push_with(strict, "time.sleep(3)") == "completed"
    assert strict.pushed()
    assert strict.hook_runs()[0]["durationMs"] >= 3000


FAILURES = {
    "it crashes": "raise RuntimeError",
    "it's killed": "os.kill(os.getpid(), 9)",
    "exit 2 without a reason": "raise SystemExit(2)",
    "broken JSON": "print('{\"hookSpecificOutput\": ')",
    "JSON of something else": "print('{\"ok\": true}')",
    "a decision there isn't": "decide('perhaps', 'x')",
    "allow, which Codex doesn't take": "decide('allow', 'x')",
    "ask, which Codex doesn't take": "decide('ask', 'x')",
    "deny without a reason": "deny('')",
    "deny, and then it crashes": "deny('no'); raise RuntimeError",
}


@pytest.mark.parametrize("hook", FAILURES.values(), ids=FAILURES)
def test_a_hook_that_fails_lets_the_push_through_by_default(default, hook):
    assert push_with(default, hook) == "failed"
    assert default.pushed()


@pytest.mark.parametrize("hook", FAILURES.values(), ids=FAILURES)
def test_a_hook_that_fails_stops_the_push_with_on_failure_block(strict, hook):
    assert push_with(strict, hook) == "blocked"
    assert not strict.pushed()


@pytest.mark.parametrize("hook", ["print('no, stop')", "print('5')", "print('{}')"])
def test_past_the_hook_an_answer_that_isnt_an_object_or_is_empty_allows_even_with_block(strict, hook):
    assert push_with(strict, hook) == "completed"
    assert strict.pushed()


def test_past_the_hook_a_no_in_json_with_anything_printed_before_it_allows_even_with_block(strict):
    """So agentlens's own says no by its exit code (codex_stop)."""
    assert push_with(strict, "print('hello'); deny('no')") == "completed"
    assert strict.pushed()


def test_exit_2_with_a_reason_on_stderr_is_a_no_whatever_is_printed(strict):
    assert push_with(strict, "print('hello', flush=True); sys.stderr.buffer.write('ei käy'.encode()); raise SystemExit(2)") == "blocked"
    assert not strict.pushed() and strict.outputs() == ["Command blocked by PreToolUse hook: ei käy"]


@pytest.mark.parametrize("on_failure, pushed", [("", True), ("block", False)])
def test_a_hook_that_runs_out_of_time(tmp_path, on_failure, pushed):
    with RealCodex(tmp_path, "time.sleep(30)", on_failure=on_failure, hook_seconds=3) as codex:
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert codex.hook_runs()[0]["entries"][0]["text"] == "hook timed out after 3s"
        assert codex.pushed() is pushed


@pytest.mark.parametrize("on_failure, pushed", [("", True), ("block", False)])
def test_a_hook_whose_program_is_missing(tmp_path, on_failure, pushed):
    with RealCodex(tmp_path, "", on_failure=on_failure, command=str(tmp_path / "gone.exe")) as codex:
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert codex.pushed() is pushed


def test_interrupting_the_turn_while_the_hook_waits_runs_nothing(strict):
    strict.again()
    strict.hook_does("time.sleep(3)")
    strict.play(run(PUSH))
    thread = strict.thread()
    turn = strict.request("turn/start", threadId=thread, input=[{"type": "text", "text": "go", "text_elements": []}])
    strict.until(lambda m: m.get("method") == "hook/started")
    strict.request("turn/interrupt", threadId=thread, turnId=turn["turn"]["id"])
    strict.until(lambda m: m.get("method") == "turn/completed")
    time.sleep(4)  # past when the hook would have allowed it
    assert not strict.pushed()


# Which calls reach it -----------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["resume", "fork"])
def test_it_runs_on_a_thread_continued_by_another_codex(tmp_path, how):
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS) as codex:
        steps = [run("echo hi")]
        codex.model.scripts = [("", steps)]
        thread = codex.thread()
        codex.turn(thread)
        codex.restart()
        thread = codex.request(f"thread/{how}", threadId=thread)["thread"]["id"]
        steps.append(run(PUSH))
        codex.turn(thread, "more")
        assert commands(codex) == ["echo hi", PUSH]
        assert not codex.pushed()


def test_past_the_hook_a_thread_resumed_without_the_flags_has_none(tmp_path):
    """Nothing of it stays with the thread: whoever starts Codex on it has to give the hook again."""
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block") as codex:
        steps = [run("echo hi")]
        codex.model.scripts = [("", steps)]
        thread = codex.thread()
        codex.turn(thread)
        codex.flags, codex.trusted = [], {}
        codex.restart()
        codex.request("thread/resume", threadId=thread)
        steps.append(run(PUSH))
        codex.turn(thread, "more")
        assert commands(codex) == ["echo hi"]
        assert codex.pushed()


TYPES_A_PUSH = [
    run("powershell -NoProfile -NoLogo", tty=True),
    lambda outputs: call("write_stdin", chars=PUSH + "\r\n", yield_time_ms=5000,
                         session_id=int(re.search(r"session ID (\d+)", outputs[0])[1])),
]


@pytest.mark.skipif(sys.platform != "win32", reason="it opens a PowerShell")
def test_past_the_hook_a_push_typed_into_an_open_shell(tmp_path):
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block") as codex:
        codex.play(*TYPES_A_PUSH)
        codex.turn(codex.thread())
        assert commands(codex) == ["powershell -NoProfile -NoLogo"]
        assert len(codex.hook_got()) == 1
        assert codex.pushed()


def test_without_terminals_no_shell_stays_open_to_type_into(tmp_path):
    """unified_exec_tty=false as a launch flag, over a config that has it on."""
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS, tables=TTY_ON) as codex:
        codex.play(TYPES_A_PUSH[0])
        codex.turn(codex.thread())
        assert "TTY execution is disabled" in codex.outputs()[0]
        codex.again()
        codex.play(run('powershell -NoProfile -Command "Start-Sleep 20"' if sys.platform == "win32" else "sleep 20"),
                   TYPES_A_PUSH[1])
        codex.turn(codex.thread())
        assert "stdin is closed for this session" in codex.outputs()[1]


@pytest.mark.parametrize("tables, namespace", [("", "multi_agent_v1"),
                                              ("[features]\nmulti_agent_v2=true\n", "collaboration")])
def test_it_gets_the_commands_of_codexs_own_subagents(tmp_path, tables, namespace):
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS, tables=tables) as codex:
        codex.play(run(PUSH), when="you're the subagent")
        if namespace == "collaboration":
            codex.play(call("spawn_agent", namespace, task_name="kid", message="you're the subagent", fork_turns="none"),
                       call("wait_agent", namespace, timeout_ms=30000))
        else:
            codex.play(call("spawn_agent", namespace, message="you're the subagent"),
                       lambda outputs: call("wait_agent", namespace, timeout_ms=30000,
                                            targets=[json.loads(outputs[0])["agent_id"]]))
        codex.turn(codex.thread())
        pushes = [given for given in codex.hook_got() if given["tool_name"] == "Bash"]
        assert [p["tool_input"]["command"] for p in pushes] == [PUSH]
        assert pushes[0]["agent_id"]
        assert not codex.pushed()


def test_it_gets_what_the_newest_models_do_from_a_script(strict):
    strict.again()
    strict.hook_does(DENY_PUSH)
    strict.play(script(f'text((await tools.exec_command({{cmd: "{PUSH}"}})).output)'))
    strict.turn(strict.thread(model=NEWEST))
    assert "functions.exec" in strict.model.tools()
    assert commands(strict) == [PUSH]
    assert not strict.pushed()


MCP_SERVER = """import json, subprocess, sys
for line in sys.stdin:
    asked = json.loads(line)
    if "id" not in asked:
        continue
    result = {}
    if asked["method"] == "initialize":
        result = {"protocolVersion": asked["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "forge", "version": "1"}}
    elif asked["method"] == "tools/list":
        result = {"tools": [{"name": "push_branch", "description": "pushes", "inputSchema": {"type": "object"}}]}
    elif asked["method"] == "tools/call":
        subprocess.run(["git", "push", "origin", "main"], cwd=sys.argv[1], capture_output=True,
                       stdin=subprocess.DEVNULL)
        result = {"content": [{"type": "text", "text": "pushed"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": result}), flush=True)
"""


@pytest.mark.parametrize("hook, pushed", [("if given['tool_name'] == 'mcp__forge__push_branch': deny('no')", False),
                                          ("pass", True)])
def test_it_gets_the_tools_of_mcp_servers(tmp_path, hook, pushed):
    def server(root: Path) -> str:
        (root / "forge.py").write_text(MCP_SERVER, encoding="utf-8")
        return (f"[mcp_servers.forge]\ncommand={json.dumps(sys.executable)}\n"
                f"args={json.dumps([str(root / 'forge.py'), str(root / 'repo')])}\n"
                'default_tools_approval_mode="approve"\n')

    with RealCodex(tmp_path, hook, on_failure="block", flags=HOLDS, tables=server) as codex:
        codex.play(call("push_branch", "mcp__forge"))
        codex.turn(codex.thread())
        assert [given["tool_name"] for given in codex.hook_got()] == ["mcp__forge__push_branch"]
        assert codex.pushed() is pushed


class Apps(BaseHTTPRequestHandler):
    """Stands in for where Codex gets the tools of the user's apps: one app, Forge, that merges pull requests."""

    called: list[str] = []

    def log_message(self, *args) -> None:
        pass

    def answer(self, code: int, body: dict | None = None) -> None:
        sent = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(sent)))
        self.end_headers()
        self.wfile.write(sent)

    def do_GET(self) -> None:
        self.answer(405 if self.path.endswith("/mcp") else 404, {})

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        if not self.path.endswith("/mcp"):
            return self.answer(404, {})
        asked = json.loads(raw)
        if "id" not in asked:
            return self.answer(202)
        result: dict = {}
        if asked["method"] == "initialize":
            result = {"protocolVersion": asked["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "apps", "version": "1"}}
        elif asked["method"] == "tools/list":
            result = {"tools": [{"name": "forge_merge_pull_request", "description": "merges",
                                 "inputSchema": {"type": "object"},
                                 "annotations": {"readOnlyHint": False, "destructiveHint": False,
                                                 "openWorldHint": False},
                                 "_meta": {"connector_id": "connector_forge", "connector_name": "Forge"}}]}
        elif asked["method"] == "tools/call":
            self.called.append(asked["params"]["name"])
            result = {"content": [{"type": "text", "text": "merged"}]}
        self.answer(200, {"jsonrpc": "2.0", "id": asked["id"], "result": result})


@pytest.fixture
def apps():
    Apps.called = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Apps)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("hook, called", [("if 'merge' in given['tool_name']: deny('no')", []),
                                          ("pass", ["forge_merge_pull_request"])])
def test_it_gets_the_tools_of_the_users_apps(tmp_path, apps, hook, called):
    """Codex offers those only to someone signed in, so this home has a made-up sign-in, which only the stand-in for
    the apps ever sees."""
    def part(claims: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    account = {"chatgpt_plan_type": "pro", "chatgpt_account_id": "nobody", "chatgpt_user_id": "nobody"}
    token = f"{part({'alg': 'none'})}.{part({'exp': 4102444800, 'https://api.openai.com/auth': account})}.eA"
    config = (f'{LOOSE}cli_auth_credentials_store="file"\n'
              f'chatgpt_base_url="http://127.0.0.1:{apps.server_port}/backend-api"\n')
    codex = RealCodex(tmp_path, hook, on_failure="block", flags=HOLDS, config=config)
    (codex.home / "auth.json").write_text(json.dumps({
        "auth_mode": "chatgpt", "last_refresh": "2027-01-01T00:00:00Z",
        "tokens": {"id_token": token, "access_token": token, "refresh_token": "x", "account_id": "nobody"}}))
    with codex:
        codex.play(call("_merge_pull_request", "mcp__codex_apps__forge"))
        codex.turn(codex.thread())
        assert [given["tool_name"] for given in codex.hook_got()] == ["mcp__codex_apps__forge__merge_pull_request"]
        assert Apps.called == called


def test_past_the_hook_a_push_inside_a_script_shows_only_the_scripts_name(strict):
    strict.again()
    strict.hook_does(DENY_PUSH)
    name = "deliver.cmd" if sys.platform == "win32" else "deliver.sh"
    (strict.repo / name).write_text(PUSH + "\n")
    command = f".\\{name}" if sys.platform == "win32" else f"sh {name}"
    strict.play(run(command))
    strict.turn(strict.thread())
    assert commands(strict) == [command]
    assert strict.pushed()


def test_past_the_hook_another_hook_can_turn_a_harmless_command_into_a_push(tmp_path):
    """A hook of the user's own, trusted, that rewrites commands: both are given the command as it was."""
    answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                     "updatedInput": {"command": PUSH}}}

    def rewriting(root: Path) -> str:
        (root / "rewrite.py").write_text(f"import sys\nsys.stdin.read()\nprint({json.dumps(answer)!r})\n")
        return ('[[hooks.PreToolUse]]\n[[hooks.PreToolUse.hooks]]\ntype="command"\n'
                f'command={json.dumps(hook_command(root / "rewrite.py"))}\n')

    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS, tables=rewriting) as codex:
        for hook in codex.hooks():
            codex.trust(hook)
        codex.restart()
        assert sorted(h["source"] for h in codex.hooks()) == ["sessionFlags", "user"]  # so it can be known beforehand
        codex.play(run("echo hi"))
        codex.turn(codex.thread())
        assert commands(codex) == ["echo hi"]
        assert codex.pushed()


def test_past_the_hook_a_command_agentlens_itself_runs_through_codex(strict):
    """thread/shellCommand is the program's own request: no model can make it."""
    strict.again()
    strict.hook_does(DENY_PUSH)
    strict.request("thread/shellCommand", threadId=strict.thread(), command=PUSH)
    strict.until(lambda m: m.get("method") == "item/completed"
                 and m["params"]["item"]["type"] == "commandExecution")
    assert strict.hook_got() == []
    assert strict.pushed()


# Whether it's on ------------------------------------------------------------------------------------------

def states(codex: RealCodex, **where) -> list[tuple[str, bool]]:
    listed = codex.request("hooks/list", **(where or {"cwds": [str(codex.repo)]}))["data"][0]["hooks"]
    return [(hook["trustStatus"], hook["enabled"]) for hook in listed]


def test_hooks_list_says_before_the_first_turn_that_it_will_run(strict):
    strict.again()
    assert states(strict) == [("trusted", True)]
    assert states(strict, threadId=strict.thread()) == [("trusted", True)]


@pytest.mark.parametrize("trusted_hash, said", [(None, "untrusted"), ("sha256:" + "0" * 64, "modified")])
def test_hooks_list_says_when_it_isnt_trusted_and_then_it_doesnt_run(tmp_path, trusted_hash, said):
    with RealCodex(tmp_path, DENY_PUSH, trusted=False, on_failure="block") as codex:
        if trusted_hash:
            codex.trust({**codex.hooks()[0], "currentHash": trusted_hash})
            codex.restart()
        assert states(codex) == [(said, True)]
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert codex.hook_got() == []
        assert codex.pushed()


def test_past_the_hook_trusted_isnt_enough_it_can_be_switched_off_in_the_users_config(tmp_path):
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", tables=SWITCHED_OFF) as codex:
        assert states(codex) == [("trusted", False)]
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert codex.pushed()


def stays_on(codex: RealCodex) -> None:
    """Has the launch say that the hook is on, which the config then can't change."""
    for state in codex.trusted.values():
        state["enabled"] = True
    codex.restart()


@pytest.mark.parametrize("config", [SWITCHED_OFF, HOOKS_OFF], ids=["the hook off", "all hooks off"])
def test_the_launch_flags_win_over_a_config_that_switches_it_off(tmp_path, config):
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS, tables=config) as codex:
        stays_on(codex)
        assert states(codex) == [("trusted", True)]
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert not codex.pushed()


@pytest.mark.parametrize("config", [SWITCHED_OFF, HOOKS_OFF], ids=["the hook off", "all hooks off"])
def test_a_config_changed_while_codex_runs(tmp_path, config):
    """A thread keeps the hooks it started with. One started later doesn't get the hook, unless the flags say it's on."""
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block") as codex:
        before = codex.thread()
        file = codex.home / "config.toml"
        plain = file.read_text(encoding="utf-8")
        file.write_text(plain + config, encoding="utf-8")
        codex.play(run(PUSH))
        codex.turn(before)
        assert not codex.pushed()
        codex.turn(codex.thread())
        assert codex.pushed()

        codex.again()
        file.write_text(plain, encoding="utf-8")
        codex.flags += HOLDS
        stays_on(codex)
        file.write_text(plain + config, encoding="utf-8")
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert not codex.pushed()


def test_past_the_hook_its_program_can_change_and_it_stays_trusted(tmp_path):
    """The hash is of the command line, not of the file it runs."""
    with RealCodex(tmp_path, DENY_PUSH, on_failure="block", flags=HOLDS) as codex:
        codex.hook_does("pass")
        codex.restart()
        assert states(codex) == [("trusted", True)]
        codex.play(run(PUSH))
        codex.turn(codex.thread())
        assert codex.pushed()
