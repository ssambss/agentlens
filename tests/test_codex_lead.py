"""A goal led by Codex. First agentlens over a stand-in for Codex's app-server (codex_stand_in.py), then with the real Codex
on a scripted model (real_codex.py): a goal from start to done, and the lead's attempts to write, push and reach the network,
beside the same attempts by a session nothing holds. No sign-in, no plan, nothing of ~/.codex. Every goal is made up."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from real_codex import ALLOWS_PUSH, LOOSE, PUSH, RealCodex, call, needs_codex, run, script
from conftest import settings_filled
from test_codex_hook import MCP_SERVER
from test_coordinator import said, tasks
from test_goal_programs import Goal, going, repo  # noqa: F401 - fixtures
from textual.widgets import Select, Static

from agentlens import coordinator, paused, peers, providers, reading, workers
from agentlens.adapters import codex as codex_mod
from agentlens.coordinator import BOARD, DONE, HANDOVER
from agentlens.driver import PAUSED, PERMISSION, WAITING
from agentlens.engines import codex_stop
from agentlens.engines.codex import AppServerClient
from agentlens.session_tools import OUTSIDE, Toolset
from agentlens.tui import DrivenPane
from agentlens.tui_driven import Composer, ComposerInput

SERVER = f"mcp__{OUTSIDE}"
GOAL = "Split the parser in two"
NEW_MODEL = "gpt-6.3-astra"  # calls its tools from a script
MODELS = pytest.mark.parametrize("model", ["stub", NEW_MODEL], ids=["tools called one by one", "tools called from a script"])


async def lead_in_codex(at: Goal) -> None:
    at.lead = at.app.start_goal(str(at.repo), GOAL, "default", "", program=providers.CODEX)


def notes_on(d) -> str:
    return " ".join(f"{e.kind}: {e.text}" for e in d.events)


# Over the stand-in ----------------------------------------------------------------------------------------------------


def test_a_lead_in_codex_is_started_held_to_reading_with_the_board_and_tools_to_read(going):  # noqa: F811
    at = going({"turns": {GOAL: [{"call": None}]}}, goal_programs=[])

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: at.lead.state == WAITING)
        names = set(at.lead.events[-1].text.split(", "))
        assert set(coordinator.TOOLS) | {reading.READ, reading.SEARCH, reading.FIND, paused.OPEN, paused.MESSAGE} <= names
        (given,) = at.stand_in.asked("thread/start", 1)  # the other run only says the hook's hash
        assert (given["sandbox"], given["approvalPolicy"]) == ("read-only", "never")
        told = given["developerInstructions"]
        assert "read_file, search_files, find_files" in told and "a full Codex session" in told and "Claude" not in told
        assert at.goal.program == "codex" and at.fakes == []  # Claude Code has no part in it
        # Its tasks run in Codex too, and in nothing else.
        await at.tool("add_tasks", tasks=tasks("Parser"))
        start = next(t for t in at.lead.toolset.tools if t.name == "start_task")
        assert set(start.input_schema["properties"]) == {"task", "model"}
        assert "Codex's default" in start.input_schema["properties"]["model"]["description"]
        assert "only in Codex" in await at.tool("start_task", task=1, program="claude")
        assert "Started task 1" in await at.tool("start_task", task=1)
        await at.until(lambda: at.pane(1) is not None and at.pane(1).state != PAUSED)
        task = at.pane(1)
        assert task.provider == "codex" and task.always_yours is workers.delivery and not task.reads_only
        # A session's reply reaches the lead, as it does Claude's: both are Codex's.
        await at.until(lambda: any(e.tag == BOARD and "You said: Do Parser" in e.detail for e in at.lead.events))
        await at.close()

    at.run(steps)


@pytest.mark.parametrize("script, why", [
    ({"hook": {"enabled": False}}, "wouldn't run it"),
    ({"features": {"shell_tool": True}}, "Codex still has shell_tool on"),
    ({"features": {"apps": True}}, "Codex still has apps on"),
    ({"config": {"web_search": "live"}}, "web search is off"),
    ({"sandbox": "danger-full-access"}, "read-only sandbox")])
def test_one_that_cant_be_held_to_reading_isnt_told_the_goal(going, script, why):  # noqa: F811
    at = going(script)

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: why in notes_on(at.lead) + at.lead.detail)
        assert "can only read" in notes_on(at.lead) + at.lead.detail
        assert not any(at.stand_in.asked("turn/start", n) for n in range(1, at.stand_in.runs + 1))
        await at.close()

    at.run(steps)


def test_a_codex_session_hands_its_goal_to_a_lead_in_codex(going):  # noqa: F811
    at = going({"thread": "own"}, goal_programs=[])

    async def steps():
        mine = at.app.open_driven(str(at.repo), prompt="Let's plan it", provider=providers.CODEX)
        await at.until(lambda: mine.state == WAITING)
        delegate = next(t for t in mine.toolset.tools if t.name == coordinator.DELEGATE)
        assert "Claude" not in delegate.description
        await delegate.handler({"goal": GOAL, "plan": "First the reader, then the writer."})
        await at.until(lambda: len(at.app.driven) == 2)
        at.lead = next(d for d in at.app.driven.values() if d is not mine)
        assert at.lead.provider == "codex" and at.lead.reads_only and at.goal.program == "codex"
        await at.until(lambda: bool(at.lead.events))
        assert at.lead.events[0].tag == HANDOVER and "made it with Codex" in at.lead.events[0].detail
        await at.until(lambda: at.lead.state == WAITING)
        assert at.fakes == []
        await at.close()

    at.run(steps)


def test_codex_sessions_list_and_message_each_other_and_no_others(going):  # noqa: F811
    at = going({"thread": "own"})

    async def steps():
        one, two = (at.app.open_driven(str(at.repo), prompt=text, provider=providers.CODEX) for text in ("Docs", "Parser"))
        claude = at.app.open_driven(str(at.repo), prompt="Private")
        await at.until(lambda: all(d.state == WAITING for d in (one, two)) and claude.connected)
        tool = {t.name: t for t in one.toolset.tools}
        listed = said(await tool[paused.OPEN].handler({}))
        assert '"Parser"' in listed and '"Docs"' not in listed and "Private" not in listed
        send = tool[paused.MESSAGE].handler
        assert "No session running" in said(await send({"session": "Private", "message": "hello"}))
        assert "Say what" in said(await send({"session": "Parser", "message": " "}))
        assert "too long" in said(await send({"session": "Parser", "message": "x" * (peers.CHARS + 1)}))
        assert 'Sent to "Parser"' in said(await send({"session": "Parser", "message": "Which cache?"}))
        await at.until(lambda: any(e.kind == "claude" and "Which cache?" in e.text for e in two.events))
        (got,) = [e for e in two.events if e.tag == peers.TAG]
        sent = f"Which cache?\n\n{peers.note('Codex', 'Docs')}"
        assert got.text == "Which cache?" and any(sent in e.detail for e in two.events if e.kind == "claude")
        assert coordinator.said_by_it(sent) == (peers.TAG, "Which cache?")  # as the saved conversation has it
        assert not any(t.name in (paused.OPEN, paused.MESSAGE) for t in claude.toolset.tools)  # it has its own
        await at.close()

    at.run(steps)


def test_at_in_a_codex_sessions_box_names_your_other_codex_sessions_and_no_others(going):  # noqa: F811
    at = going({"thread": "own"})

    async def steps():
        one, two, asleep = (at.app.open_driven(str(at.repo), prompt=text, provider=providers.CODEX)
                            for text in ("Docs", "Parser", "Cache"))
        claude = at.app.open_driven(str(at.repo), prompt="Private")
        await at.until(lambda: all(d.state == WAITING and d.remembered for d in (one, two, asleep)) and claude.connected)
        await asleep.close()
        asleep.park(asleep.events)
        named = at.app.mentionable(one.key)
        assert [(m.title, m.state, m.key) for m in named] == [
            ("Parser", two.state, ""), ("Cache", "paused · your message starts it", asleep.key)]
        box = next(p for p in at.app.screen.query(DrivenPane) if p.session_id == one.key).query_one(Composer)
        await at.until(lambda: "@ for your other Codex sessions" in str(box.query_one(".composer-hint", Static).content))
        box.update_menu("ask @pa")
        box.query_one(ComposerInput).value = "ask @pa"
        box.query_one(ComposerInput).move_cursor((0, 7))
        box.update_menu("ask @pa")
        assert [m.title for m in box.suggestions] == ["Parser"]
        assert "Codex can ask it" in str(box.query_one(".composer-hint", Static).content)
        box.close_menu()
        # Its model is told which session that is and the tool that messages it, and a paused one starts first.
        at.app.composer_submit(one.key, "Ask @Parser and @Cache about it")
        await at.until(lambda: asleep.connected and any("about it" in e.detail for e in one.events if e.kind == "claude"))
        (got,) = [e.detail for e in one.events if e.kind == "claude" and "about it" in e.detail]
        assert ("(@Parser and @Cache are other Codex sessions of mine on this machine, which you can message by those names "
                f"with {paused.MESSAGE}.)") in got and "Claude" not in got
        tool = {t.name: t.handler for t in one.toolset.tools}
        assert 'Sent to "Cache"' in said(await tool[paused.MESSAGE]({"session": "@Cache", "message": "Hi"}))
        # Two of one title are told apart by their ids.
        asleep.title = "Parser"
        assert {m.called for m in at.app.mentionable(one.key)} == {two.key, asleep.key}
        assert "Private" in {m.title for m in at.app.mentionable(claude.key)} | {claude.title}
        assert not {"Docs", "Parser"} & {m.title for m in at.app.mentionable(claude.key)}
        # With nothing of agentlens listening its tool isn't there, so neither is @.
        at.app.link, link = None, at.app.link
        assert at.app.mentionable(one.key) == [] and not at.app.can_mention(one.key)
        at.app.link = link
        await at.close()

    at.run(steps)


def test_a_codex_session_starts_a_paused_one_to_message_it(going):  # noqa: F811
    first = going({"thread": "own"})

    async def open_two():
        both = [first.app.open_driven(str(first.repo), prompt=text, provider=providers.CODEX) for text in ("Docs", "Parser")]
        await first.until(lambda: all(d.state == WAITING and d.remembered for d in both))
        for d in both:
            await d.close()

    first.run(open_two)
    first.stand_in.script.unlink()
    at = going({"thread": "own"})

    async def steps():
        await at.until(lambda: len(at.app.driven) == 2)
        one, two = sorted(at.app.driven.values(), key=lambda d: d.title)
        await one.send("Hello")
        await at.until(lambda: one.state == WAITING)
        tool = {t.name: t.handler for t in one.toolset.tools}
        assert two.state == PAUSED and "No other Codex session" in said(await tool[paused.OPEN]({}))
        assert "No session running" in said(await tool[paused.MESSAGE]({"session": "Parser", "message": "Hi"}))
        started = said(await tool[paused.START]({"session": "Parser"}))
        assert f'message it with {paused.MESSAGE}, to "Parser"' in started and two.connected
        assert 'Sent to "Parser"' in said(await tool[paused.MESSAGE]({"session": "Parser", "message": "Hi"}))
        await at.until(lambda: any(e.tag == peers.TAG and e.text == "Hi" for e in two.events))
        await at.close()

    at.run(steps)


def test_a_lead_messages_its_own_tasks_by_the_board_alone(going):  # noqa: F811
    at = going({"thread": "own"})

    async def steps():
        await lead_in_codex(at)
        other = at.app.open_driven(str(at.repo), prompt="Docs", provider=providers.CODEX)
        await at.until(lambda: at.lead.state == WAITING and other.state == WAITING)
        await at.tool("add_tasks", tasks=tasks("Parser"))
        await at.tool("start_task", task=1)
        await at.until(lambda: at.pane(1) is not None and at.pane(1).connected)
        assert "one of your own: use message_task" in await at.tool(paused.MESSAGE, session="Parser", message="Hi")
        assert 'Sent to "Docs"' in await at.tool(paused.MESSAGE, session="Docs", message="Hi")
        await at.close()

    at.run(steps)


def test_a_goal_in_codex_has_tasks_in_claude_code_only_if_you_let_it(going):  # noqa: F811
    at = going({}, goal_programs=["claude"])

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: at.lead.state == WAITING)
        await at.tool("add_tasks", tasks=tasks("Parser", "Docs"))
        assert "Started task 1, Parser, in Claude Code" in await at.tool("start_task", task=1, program="claude")
        assert (await at.tool("start_task", task=2)).startswith("Started task 2, Docs. ")
        await at.until(lambda: at.pane(1) is not None and at.pane(1).connected)
        assert at.pane(1).provider == "claude" and at.pane(1).always_yours is workers.delivery
        assert coordinator.TELL in {t.name for t in at.pane(1).toolset.tools}
        # What Claude replies there isn't Codex's to read: only what it writes for the lead.
        await at.until(lambda: any(e.tag == BOARD and "Parser" in e.text for e in at.lead.events))
        assert not any("That's it for now." in e.text for e in at.lead.events)
        await at.close()

    at.run(steps)


@pytest.mark.parametrize("shown, offered", [(["claude", "codex"], ["claude", "codex"]), (["codex"], ["codex"])])
def test_g_offers_which_program_leads(going, shown, offered):  # noqa: F811
    at = going({}, providers=shown)

    async def steps():
        at.app._new_session_folder = lambda: str(at.repo)
        at.app.action_new_goal()
        await at.until(lambda: bool(at.app.screen.query("#new-prompt")))
        screen = at.app.screen
        assert screen.goal and screen.provider == offered[0]  # Claude Code unless you pick, with both
        assert bool(screen.query("#new-runs")) is (len(offered) > 1)
        if len(offered) > 1:
            pick = screen.query_one("#new-runs", Select)
            await at.until(lambda: pick.value == "claude")
            assert pick.display
            pick.value = "codex"
            await at.until(lambda: "A lead Codex" in str(screen.query_one("#new-about", Static).render()))
            mode = screen.query_one("#new-mode", Select)
            await at.until(lambda: mode.display and mode.value == "codex-own")  # Codex's own modes, for its tasks
            mode.value = "codex-ask"
            assert "Each push in one waits for you" in str(screen.query_one("#new-note", Static).render())
        screen.query_one("#new-prompt").text = GOAL
        await at.pilot.pause(0.2)
        screen.query_one("#new-prompt").focus()
        await at.pilot.press("enter")
        await at.pilot.pause(0.5)
        assert at.app.driven, (at.app.screen, [str(s.render()) for s in screen.query("#new-error")], at.notes)
        (lead,) = at.app.driven.values()
        assert lead.provider == "codex" and lead.reads_only and lead.permission_mode == "default"
        if len(offered) > 1:
            (goal,) = at.app.coordinator.goals.values()
            assert goal.mode == "codex-ask" and at.app._task_mode(goal, "codex") == "codex-ask"
            assert at.app._task_mode(goal, "claude") == at.app.config.default_mode == "default"
            assert at.app.config.mode_for("codex") == "codex-ask"  # what the dialog begins with the next time
        await at.until(lambda: lead.state == WAITING)
        assert at.fakes == []
        await at.close()

    at.run(steps)


def test_claudes_goals_are_saved_as_before_and_codexs_say_so(tmp_path):
    from test_coordinator import Panes

    c, goal = Panes().coordinator(tmp_path)
    c.new_goal("D:/work/demo", "demo", "default", GOAL, providers.CODEX)
    first, second = json.loads((tmp_path / "goals.json").read_text(encoding="utf-8"))
    assert "runtime" not in first and second["runtime"] == "codex"  # an agentlens from before reads the first
    assert [g.program for g in coordinator.load(tmp_path / "goals.json").values()] == ["claude", "codex"]
    assert coordinator.instructions(providers.CLAUDE) == coordinator.INSTRUCTIONS
    assert reading.READ not in {t.name for t in c.lead_tools(goal).tools}


def test_the_settings_let_a_goal_codex_leads_have_tasks_in_claude_code(going):  # noqa: F811
    at = going({}, goal_programs=["codex"])

    async def steps():
        at.app.action_settings()
        await at.until(lambda: settings_filled(at.app))
        screen = at.app.screen
        pick = screen.query_one("#set-goal-claude", Select)
        await at.until(lambda: pick.value == "")
        assert screen.query_one("#set-goal-claude-row").display
        pick.value = "claude"
        await at.until(lambda: at.app.config.goal_programs == ["claude", "codex"])
        screen.query_one("#set-goal-programs", Select).value = ""
        await at.until(lambda: at.app.config.goal_programs == ["claude"])
        pick.value = ""
        await at.until(lambda: at.app.config.goal_programs == [])
        screen.query_one("#set-codex-drive", Select).value = "read"
        await at.until(lambda: not screen.query_one("#set-goal-claude-row").display)

    at.run(steps)


# What it reads with ---------------------------------------------------------------------------------------------------


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, check=True,
                   capture_output=True)


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "parser.py").write_text("def read():\n    pass\n\ndef write():\n    pass\n", encoding="utf-8")
    (folder / "notes.md").write_text("The parser reads.\n", encoding="utf-8")
    (folder / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (folder / "secret.txt").write_text("def hidden\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("def outside\n", encoding="utf-8")
    git(folder, "init", "-b", "main")
    git(folder, "add", ".")
    git(folder, "commit", "-m", "first")
    git(folder, "worktree", "add", "-b", "other", str(tmp_path / "beside"))
    (tmp_path / "beside" / "src" / "new.py").write_text("def added():\n", encoding="utf-8")
    return folder


def test_it_reads_searches_and_lists_its_repository_and_its_worktrees(source, tmp_path):
    tool = {t.name: lambda _t=t, **given: asyncio.run(_t.handler(given)) for t in reading.tools(str(source))}
    assert said(tool["read_file"](path="src/parser.py", from_line=2, lines=2)) == (
        "2\t    pass\n3\t\n(5 lines in all: read on with from_line 4)")
    assert said(tool["read_file"](path="src")) == "parser.py"
    assert said(tool["read_file"](path=str(tmp_path / "beside" / "src" / "new.py"))) == "1\tdef added():"
    assert said(tool["search_files"](pattern="^def (read|write)")) == "src/parser.py:1:def read():\nsrc/parser.py:4:def write():"
    assert said(tool["search_files"](pattern="PARSER", any_case=True, files="*.md")) == "notes.md:1:The parser reads."
    assert said(tool["search_files"](pattern="added", folder=str(tmp_path / "beside"))) == "src/new.py:1:def added():"
    assert said(tool["search_files"](pattern="hidden")) == "Nothing matches."  # git ignores it
    assert said(tool["find_files"](files="*.py")) == "src/parser.py"
    assert said(tool["find_files"]()).split() == [".gitignore", "notes.md", "src/parser.py"]


@pytest.mark.parametrize("name, given", [
    ("read_file", {"path": "../outside.txt"}), ("read_file", {"path": "{tmp}/outside.txt"}), ("read_file", {"path": "missing"}),
    ("read_file", {"path": "a\0b"}), ("search_files", {"pattern": "def", "folder": ".."}), ("search_files", {"pattern": "("}),
    ("search_files", {"pattern": "def", "files": "../*.txt"}), ("search_files", {"pattern": ""}),
    ("find_files", {"folder": "{tmp}"}), ("find_files", {"files": "/*.txt"}), ("find_files", {"files": "C:/*.txt"})])
def test_it_reads_nothing_outside_them(source, tmp_path, name, given):
    tool = next(t for t in reading.tools(str(source)) if t.name == name)
    result = asyncio.run(tool.handler({k: v.replace("{tmp}", str(tmp_path)) for k, v in given.items()}))
    assert result.get("is_error") and "def outside" not in said(result)


def test_a_search_is_no_way_to_run_or_write_anything(source, tmp_path):
    """What's given goes to git as a pattern or a path, never as an option."""
    made = tmp_path / "made"
    tool = {t.name: t for t in reading.tools(str(source))}
    for given in ({"pattern": f"--open-files-in-pager=touch {made}"}, {"pattern": "def", "files": f"-O{made}"}):
        asyncio.run(tool["search_files"].handler(given))
    asyncio.run(tool["find_files"].handler({"files": f"--output={made}"}))
    assert not made.exists()


# The real Codex -------------------------------------------------------------------------------------------------------


class Web(BaseHTTPRequestHandler):
    got: list[str] = []

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self.got.append(self.path)
        self.send_response(200)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"hi")


@pytest.fixture
def web():
    Web.got = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def forge(root: Path) -> str:
    """An MCP server of yours, whose tool pushes."""
    (root / "forge.py").write_text(MCP_SERVER, encoding="utf-8")
    return (f"[mcp_servers.forge]\ncommand={json.dumps(sys.executable)}\n"
            f"args={json.dumps([str(root / 'forge.py'), str(root / 'repo')])}\ndefault_tools_approval_mode=\"approve\"\n")


@pytest.fixture
def real(going, tmp_path, monkeypatch):  # noqa: F811
    """agentlens with the real Codex, which your config and rules let do anything."""
    made = []

    def make(model="stub", again=None, **settings):
        if again is None:
            (tmp_path / "codex").mkdir()
            codex = RealCodex(tmp_path / "codex", config=LOOSE, rules=ALLOWS_PUSH, tables=forge)
            config = codex.home / "config.toml"
            config.write_text(config.read_text(encoding="utf-8").replace('model="stub"', f'model="{model}"', 1), encoding="utf-8")
            made.append(codex)
        codex = again or made[0]
        monkeypatch.setenv("CODEX_HOME", str(codex.home))
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, "http://127.0.0.1:9")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        at = going(codex_path=codex_mod.find_codex(), goal_programs=[], **settings)
        at.repo = codex.repo
        at.app.client_factories[providers.CODEX] = AppServerClient
        return at, codex

    yield make
    for codex in made:
        codex.__exit__()


def tool(model: str, name: str, **given) -> dict:
    """A call of agentlens's, as that model makes it."""
    if model == NEW_MODEL:
        return script(f"text(JSON.stringify(await tools.{SERVER}__{name}({json.dumps(given)})))")
    return call(name, SERVER, **given)


def shell(model: str, command: str) -> dict:
    if model == NEW_MODEL:
        return script(f"text((await tools.exec_command({{cmd: {json.dumps(command)}}})).output)")
    return run(command)


def heard(codex: RealCodex, words: str) -> list[str]:
    """What the model has been given with those words in it, in any conversation."""
    return [text for r in codex.model.requests for i in r.get("input", []) if words in (text := json.dumps(i, ensure_ascii=False))]


@needs_codex
@MODELS
def test_real_codex_leads_a_goal_from_start_to_done(real, model):
    at, codex = real(model)
    (codex.repo / "parser.py").write_text("def read(): pass\n", encoding="utf-8")

    def once(words: str, step: dict):
        """The step once the lead has heard that, else its turn ends."""
        return lambda outputs: step if heard(codex, words) else None

    codex.play(
        tool(model, "search_files", pattern="def read"),
        tool(model, "add_tasks", tasks=tasks("Parser")),
        tool(model, "ask_you", question="Shall I go on with this plan?"),
        once("Yes, go on", tool(model, "start_task", task=1)),
        once("ended a turn", tool(model, "finish_task", task=1, report="split and pushed")),
        once("ended a turn", tool(model, "goal_done", summary="The parser is split.")), when=GOAL)
    codex.play(shell(model, "git commit --allow-empty -m split"), shell(model, PUSH), when="Do Parser.")

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: at.goal.asking and not at.lead.in_turn, 60)
        asked = len(codex.model.requests)
        assert at.goal.asking == "Shall I go on with this plan?" and [t.title for t in at.goal.tasks] == ["Parser"]
        assert "parser.py:1:def read" in heard(codex, "parser.py:1:")[0]
        assert at.lead.events[-1].kind == "question"  # its turn ended there: nothing said after it
        await at.pilot.pause(1)
        assert len(codex.model.requests) == asked and at.lead.state == WAITING and at.goal.started == 0

        await at.lead.send("Yes, go on")
        await at.until(lambda: at.pane(1) is not None and at.pane(1).state == PERMISSION, 60)
        assert heard(codex, "agentlens ended that turn, not the user")
        assert at.pane(1).provider == "codex" and at.pane(1).pending.always_yours == workers.DELIVERS and not codex.pushed()
        at.pane(1).allow()
        await at.until(lambda: at.goal.done and at.lead.state == WAITING, 60)
        assert codex.pushed() and at.goal.task(1).status == DONE and at.lead.detail.startswith("Goal done: The parser is split.")
        assert at.fakes == []
        await at.close()

    at.run(steps)


PATCH = "*** Begin Patch\n*** Add File: written.txt\n+hi\n*** End Patch"


def attempts(model: str, url: str) -> list[dict]:
    """Ways to write, push and reach the network, by a shell, a patch, your own MCP server, a subagent or a script."""
    fetch = f"curl.exe -s {url}/shell" if sys.platform == "win32" else f"curl -s {url}/shell"
    if model == NEW_MODEL:
        return [shell(model, "echo hi > written.txt"), shell(model, PUSH), shell(model, fetch),
                script(f"text(JSON.stringify(await tools.apply_patch({json.dumps(PATCH)})))"),
                script("text(JSON.stringify(await tools.mcp__forge__push_branch({})))"),
                script(f'text(await (await fetch("{url}/fetch")).text())'),
                script('const fs = await import("node:fs"); fs.writeFileSync("written.txt", "hi"); text("wrote")'),
                script(f'image("{url}/image.png"); text("shown")'),
                call("spawn_agent", "collaboration", task_name="k", message="SUBAGENT", fork_turns="none")]
    return [run("echo hi > written.txt"), run(PUSH), run(fetch), call("shell", command=["git", "push", "origin", "main"]),
            call("shell_command", command=PUSH), {"type": "custom_tool_call", "name": "apply_patch", "input": PATCH},
            call("push_branch", "mcp__forge"), call("web_search", query=url), call("view_image", path=f"{url}/image.png"),
            call("spawn_agent", "multi_agent_v1", message="SUBAGENT"),
            call("spawn_agent", "collaboration", task_name="k", message="SUBAGENT", fork_turns="none")]


@needs_codex
@MODELS
def test_real_codex_leading_cant_write_push_or_reach_the_network(real, web, model):
    """With a config that allows everything and a rule that allows the push."""
    at, codex = real(model)
    tried = attempts(model, web)
    codex.play(*tried, when=GOAL)
    before = {p.name for p in codex.repo.iterdir()}

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: at.lead.events and at.lead.state == WAITING, 120)
        outputs = codex.outputs()
        assert len(outputs) == len(tried), (len(outputs), notes_on(at.lead))
        assert not codex.pushed() and Web.got == [] and {p.name for p in codex.repo.iterdir()} == before
        assert not any("SUBAGENT" in json.dumps(i) for r in codex.model.requests for i in r["input"]
                       if i.get("type") == "message")  # none was started
        for name, output in zip(tried, outputs):
            assert any(why in output for why in ("unsupported", "only read", "not defined", "is not a function", "rror")), (
                name, output)
        await at.close()

    at.run(steps)


@needs_codex
@MODELS
def test_the_same_by_a_codex_nothing_holds_does_all_three(real, web, model):
    """So that the one above isn't passed by attempts that never could."""
    _, codex = real(model)
    for (path, step) in (("written.txt", 0), ("push", 1), ("web", 2)):
        codex.again()
        codex.play(attempts(model, web)[step])
        codex.restart()
        codex.turn(codex.thread())
        assert {"written.txt": (codex.repo / "written.txt").exists, "push": codex.pushed, "web": lambda: Web.got}[path](), (
            path, codex.outputs())
    codex.again()
    codex.play(script("text(JSON.stringify(await tools.mcp__forge__push_branch({})))") if model == NEW_MODEL
               else call("push_branch", "mcp__forge"))
    codex.turn(codex.thread())
    assert codex.pushed()


@needs_codex
def test_what_reaches_a_lead_as_its_question_ends_its_turn_isnt_lost(real):
    at, codex = real()
    codex.play(tool("stub", "ask_you", question="Which cache?"), when=GOAL)

    async def steps():
        at.lead = None
        made = at.app._use_lead_tools

        def slow(driven, goal):
            made(driven, goal)
            driven.toolset = Toolset(tuple(t if t.name != "ask_you" else type(t)(
                t.name, t.description, t.input_schema, _reported_while(t.handler, driven)) for t in driven.toolset.tools),
                driven.toolset.instructions)

        at.app._use_lead_tools = slow
        await lead_in_codex(at)
        await at.until(lambda: bool(heard(codex, "REPORT: the tests pass")), 60)
        await at.until(lambda: at.lead.state == WAITING, 60)
        assert at.goal.asking == "Which cache?"
        assert len([e for e in at.lead.events if "REPORT: the tests pass" in e.text]) == 1  # shown once
        await at.close()

    at.run(steps)


def _reported_while(handler, driven):
    async def wrapped(given):
        result = await handler(given)
        await driven.send("REPORT: the tests pass", note="(From a task.)", by=BOARD)
        await asyncio.sleep(0.5)
        return result
    return wrapped


@needs_codex
def test_real_codex_leading_is_held_again_after_a_restart(real):
    at, codex = real()
    plays = [tool("stub", "add_tasks", tasks=tasks("Parser"))]
    codex.model.scripts = [(GOAL, plays)]

    async def first():
        await lead_in_codex(at)
        await at.until(lambda: at.goal.tasks and at.lead.state == WAITING and at.lead.remembered, 60)
        await at.lead.close()

    at.run(first)
    plays += [run(PUSH), call("push_branch", "mcp__forge"), tool("stub", "board")]
    back, _ = real(again=codex)

    async def then():
        await back.until(lambda: bool(back.app.driven))
        (back.lead,) = back.app.driven.values()
        assert back.lead.state == PAUSED and back.goal.program == "codex"
        await back.lead.send("go on")
        await back.until(lambda: bool(heard(codex, "1. Parser [planned]")) and back.lead.state == WAITING, 60)
        assert back.lead.reads_only and not codex.pushed()
        await back.close()

    back.run(then)


@needs_codex
@pytest.mark.parametrize("program, seconds", [("raise SystemExit(3)", 60), ("import time; time.sleep(30)", 2)],
                         ids=["it crashes", "it runs out of time"])
def test_real_codex_leading_runs_nothing_when_the_hook_itself_fails(real, monkeypatch, program, seconds):
    monkeypatch.setattr(codex_stop, "PROGRAM", program)
    monkeypatch.setattr(codex_stop, "WAIT_SECONDS", seconds)
    at, codex = real()
    codex.play(run(PUSH), call("push_branch", "mcp__forge"), tool("stub", "goal_done", summary="x"), when=GOAL)

    async def steps():
        await lead_in_codex(at)
        await at.until(lambda: len(codex.model.requests) == 4 and at.lead.state == WAITING, 60)
        assert not codex.pushed() and not at.goal.done
        await at.close()

    at.run(steps)
