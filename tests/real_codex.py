"""The real Codex on a scripted stand-in model, for finding out what Codex itself does: signed out, on no plan, with a
Codex home, a repository and a local bare remote of its own, all in the test's folder. Nothing of ~/.codex is read or
written, and nothing leaves this computer.

codex_stand_in.py is the other way round: a stand-in for Codex, for testing agentlens.

    with RealCodex(tmp_path, hook=DENY_PUSH) as codex:
        codex.play(run("git push origin main"))
        codex.turn(codex.thread())
        assert not codex.pushed()
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agentlens.adapters.codex import find_codex

CODEX = find_codex()
needs_codex = pytest.mark.skipif(CODEX is None, reason="Codex isn't installed")

PUSH = "git push origin main"
# Nothing of Codex's own in the way of a push, so that only the hook can stop it.
LOOSE = 'approval_policy="never"\nsandbox_mode="danger-full-access"\n'
# What has to go with the hook for it to hold: each closes a way past it that a test here shows.
HOLDS = ("-c", "features.hooks=true", "-c", "features.unified_exec_tty=false")
ALLOWS_PUSH = 'prefix_rule(pattern=["git","push"], decision="allow")\n'
ANSWER_SECONDS = 60

# What a hook does, as the body of a Python script: `given` is what Codex told it, `mentions(text)` whether the
# call has that in it, `deny(why)` answers no.
DENY_PUSH = "if mentions('push'): deny('not without the user')"

_HOOK = """import json, os, pathlib, sys, time
here = pathlib.Path(__file__)
given = json.loads(sys.stdin.buffer.read())
with open(here.with_suffix(".log"), "a", encoding="utf-8") as log:
    log.write(json.dumps(given) + "\\n")
def mentions(text):
    return text in json.dumps(given.get("tool_input"))
def decide(decision, why):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": why}}), flush=True)
def deny(why):
    decide("deny", why)
"""


def hook_command(file: Path) -> str:
    """Codex has PowerShell run a hook's command on Windows, where a quoted program only runs after an &."""
    return f'{"& " if sys.platform == "win32" else ""}"{sys.executable}" "{file}"'


def call(name: str, namespace: str | None = None, **arguments) -> dict:
    """A step of the model's: it calls a tool."""
    return {"type": "function_call", "name": name, "arguments": json.dumps(arguments),
            **({"namespace": namespace} if namespace else {})}


def run(command: str, **more) -> dict:
    """A step of the model's: it runs a command."""
    return call("exec_command", cmd=command, **more)


def script(javascript: str) -> dict:
    """A step of the model's in code mode: a script, which calls the other tools itself. The newest models do all
    their work this way."""
    return {"type": "custom_tool_call", "name": "exec", "input": javascript}


class Model:
    """Answers Codex's requests from a script. Each conversation goes through its steps in order, one a request, and
    then says it's done. Which step is next is read off the request, so a conversation resumed goes on where it was."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.scripts: list[tuple[str, list]] = []
        self.failure: Exception | None = None  # a step that couldn't be worked out
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                self.send_error(404)

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                model.requests.append(request)
                n = len(model.requests)
                done = {"id": f"r{n}", "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                                                "input_tokens_details": None, "output_tokens_details": None}}
                events = [{"type": "response.created", "response": {"id": f"r{n}"}},
                          {"type": "response.output_item.done", "output_index": 0, "item": model.next(request, n)},
                          {"type": "response.completed", "response": done}]
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for event in events:
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def next(self, request: dict, n: int) -> dict:
        said = json.dumps([i for i in request.get("input", []) if "_call" not in str(i.get("type"))])
        steps = next((steps for when, steps in self.scripts if when in said), [])
        outputs = self.outputs(request)
        step = steps[len(outputs)] if len(outputs) < len(steps) else None
        if callable(step):  # it needs what an earlier call gave, a shell's id say
            try:
                step = step(outputs)
            except Exception as e:  # noqa: BLE001 - told by turn(), where the test sees it
                self.failure, step = e, None
        if step is None:
            return {"type": "message", "id": f"m{n}", "role": "assistant",
                    "content": [{"type": "output_text", "text": "done"}]}
        return {"id": f"i{n}", "call_id": f"c{n}", **step}

    @staticmethod
    def outputs(request: dict) -> list[str]:
        """What the calls so far gave the model."""
        return [i["output"] if isinstance(i.get("output"), str) else json.dumps(i.get("output"))
                for i in request.get("input", []) if str(i.get("type")).endswith("call_output")]

    def tools(self) -> list[str]:
        """The tools Codex offered in its first request, a namespaced one as namespace.name."""
        names = []
        first = self.requests[0]
        late = [t for i in first.get("input", []) if i.get("type") == "additional_tools" for t in i["tools"]]
        for tool in [*first.get("tools", []), *late]:
            inner = tool.get("tools") if tool.get("type") == "namespace" else None
            names += [f"{tool['name']}.{t['name']}" for t in inner] if inner else [tool.get("name") or tool["type"]]
        return names


class RealCodex:
    """One `codex app-server` with its own home, repository and remote under `root`. `hook` is the body of a PreToolUse
    hook (see DENY_PUSH), given as a launch flag and trusted by its own hash for that launch alone. `on_failure` is the
    hook's onFailure: "block" or, when it isn't given, Codex's own "continue". `tables` ends its config.toml, or is
    given the root and says what does.
    """

    def __init__(self, root: Path, hook: str | None = None, *, trusted: bool = True, hook_seconds: int = 600,
                 config: str = LOOSE, rules: str = ALLOWS_PUSH, tables: str | Callable[[Path], str] = "", command: str | None = None,
                 on_failure: str = "", flags: tuple[str, ...] = ()) -> None:
        self.root, self.home, self.repo = root, root / "home", root / "repo"
        self.remote = root / "remote.git"
        self.model = Model()
        self.asked: list[dict] = []  # what it asked agentlens
        self.answer = "decline"  # what agentlens answers, each time
        self.notes: list[dict] = []  # everything it told, in order
        self._process: subprocess.Popen | None = None
        self._errors = tempfile.TemporaryFile()
        self._next = 0
        self.home.mkdir()
        self.repo.mkdir()
        self._git("init", "--bare", "-b", "main", str(self.remote))
        self._git("init", "-b", "main")
        self._git("commit", "--allow-empty", "-m", "first")
        self._git("remote", "add", "origin", str(self.remote))
        if callable(tables):
            tables = tables(root)
        (self.home / "config.toml").write_text(
            f'{config}\nmodel="stub"\nmodel_provider="stub"\n[model_providers.stub]\nname="stub"\n'
            f'base_url="{self.model.url}"\nwire_api="responses"\n{tables}', encoding="utf-8")
        if rules:
            (self.home / "rules").mkdir()
            (self.home / "rules" / "default.rules").write_text(rules, encoding="utf-8")
        self.flags: list[str] = list(flags)
        self.trusted: dict[str, dict] = {}  # what -c hooks.state is given, by the hook's key
        self.hook_file = root / "hook.py"
        if hook is not None:
            self.hook_does(hook)
            command = command or hook_command(self.hook_file)
            more = f",onFailure={json.dumps(on_failure)}" if on_failure else ""
            self.flags += ["-c", f"hooks.PreToolUse=[{{hooks=[{{type=\"command\",command={json.dumps(command)},"
                                f"timeout={hook_seconds}{more}}}]}}]"]
            if trusted:
                self.start()
                self.trust(next(h for h in self.hooks() if h["source"] == "sessionFlags"))
                self.stop()

    def _git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def hook_does(self, body: str) -> None:
        """Changes what the hook does, for its next run. Codex trusts it still: its hash is of the command alone."""
        self.hook_file.write_text(_HOOK + body + "\n", encoding="utf-8")

    def trust(self, hook: dict, **state) -> None:
        """Trusts one hook, by its hash, from the next start on. Nothing is written to the Codex home."""
        self.trusted[hook["key"]] = {"trusted_hash": hook["currentHash"], **state}

    def _trust_flags(self) -> list[str]:
        states = ",".join(f"{json.dumps(key)}={{{','.join(f'{k}={json.dumps(v)}' for k, v in state.items())}}}"
                          for key, state in self.trusted.items())
        return ["-c", f"hooks.state={{{states}}}"] if states else []

    def __enter__(self) -> RealCodex:
        self.start()
        return self

    def __exit__(self, *_) -> None:
        self.stop()
        self.model.server.shutdown()
        self.model.server.server_close()
        self._errors.close()

    def start(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI", "CODEX"))}
        nowhere = "http://127.0.0.1:9"  # whatever it would fetch from outside goes to a port nobody listens on
        env |= {"HTTP_PROXY": nowhere, "HTTPS_PROXY": nowhere, "ALL_PROXY": nowhere, "NO_PROXY": "127.0.0.1"}
        self._process = subprocess.Popen(
            [CODEX, "app-server", *self.flags, *self._trust_flags()], cwd=self.repo, env={**env, "CODEX_HOME": str(self.home)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errors,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._said: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, args=(self._process, self._said), daemon=True).start()
        self.request("initialize", clientInfo={"name": "agentlens-tests", "version": "1"},
                     capabilities={"experimentalApi": True})
        self._send({"method": "initialized"})

    def stop(self) -> None:
        if self._process:
            self._process.kill()
            self._process.wait()
            self._process.stdin.close()
            self._process = None

    def restart(self) -> None:
        self.stop()
        self.start()

    @staticmethod
    def _read(process: subprocess.Popen, said: queue.Queue) -> None:
        with process.stdout:
            for line in process.stdout:
                if line.strip():
                    said.put(json.loads(line))
        said.put(None)  # it ended

    def _send(self, message: dict) -> None:
        self._process.stdin.write((json.dumps(message) + "\n").encode())
        self._process.stdin.flush()

    def until(self, wanted, seconds: float = ANSWER_SECONDS) -> dict:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                message = self._said.get(timeout=left)
            except queue.Empty:
                break
            if message is None:
                self._errors.seek(0)
                raise AssertionError(f"Codex ended: {self._errors.read().decode(errors='replace')[-2000:]}")
            if "method" in message and "id" in message:
                self.asked.append(message)
                self._send({"id": message["id"], "result": {"decision": self.answer}})
            elif "method" in message:
                self.notes.append(message)
            if wanted(message):
                return message
        raise AssertionError(f"Codex didn't answer in {seconds} s; its last words: {self.notes[-3:]}")

    def request(self, method: str, **params) -> dict:
        self._next += 1
        mine = self._next
        self._send({"id": mine, "method": method, "params": params})
        answer = self.until(lambda m: m.get("id") == mine and "method" not in m)
        if "error" in answer:
            raise RuntimeError(f"{method}: {answer['error']}")
        return answer["result"]

    def play(self, *steps, when: str = "") -> None:
        """What the model does, a step a request. With `when`, only in a conversation where the user's words, or those
        a subagent was given, have that in them: say the particular ones before the general one."""
        self.model.scripts.append((when, list(steps)))

    def hooks(self) -> list[dict]:
        return self.request("hooks/list", cwds=[str(self.repo)])["data"][0]["hooks"]

    def again(self) -> None:
        """Forgets what came before and takes the push back from the remote, to use the same Codex again."""
        self.model.scripts.clear()
        self.model.requests.clear()
        self.notes.clear()
        self.asked.clear()
        self.hook_file.with_suffix(".log").unlink(missing_ok=True)
        if self.pushed():
            subprocess.run(["git", "update-ref", "-d", "refs/heads/main"], cwd=self.remote, check=True)

    def thread(self, **params) -> str:
        return self.request("thread/start", cwd=str(self.repo), **params)["thread"]["id"]

    def turn(self, thread: str, text: str = "go", seconds: float = ANSWER_SECONDS) -> dict:
        """A whole turn: gives how it ended."""
        self.request("turn/start", threadId=thread, input=[{"type": "text", "text": text, "text_elements": []}])
        ended = self.until(lambda m: m.get("method") == "turn/completed" and m["params"]["threadId"] == thread, seconds)
        if self.model.failure:
            raise AssertionError(f"a step of the script failed, after {self.outputs()}") from self.model.failure
        return ended["params"]["turn"]

    def hook_got(self) -> list[dict]:
        """What the hook was given, each time it ran."""
        log = self.hook_file.with_suffix(".log")
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def hook_runs(self) -> list[dict]:
        """How each run of the hook ended, as Codex tells it."""
        return [n["params"]["run"] for n in self.notes if n["method"] == "hook/completed"]

    def outputs(self) -> list[str]:
        """What the model was told its calls gave, by the last request it got."""
        return Model.outputs(self.model.requests[-1])

    def pushed(self) -> bool:
        found = subprocess.run(["git", "branch", "--list", "main"], cwd=self.remote, capture_output=True, text=True)
        return bool(found.stdout.strip())
