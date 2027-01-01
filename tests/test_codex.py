"""Reading Codex's sessions (agentlens.adapters.codex), from made-up records and a stand-in for its program."""

from datetime import timedelta

import pytest
from codex_records import (
    CWD, NOW, FakeServer, changed, conversation, entry, program, ran, said, thread, turn, you,
)

from agentlens import autopilot, coordinator, live, providers
from agentlens.adapters import codex as codex_mod
from agentlens.adapters.codex import AppServer, Codex, CodexError, Refused, reading
from agentlens.model import (
    AUTOPILOT,
    AWAY,
    MODEL,
    TURN_APPROVAL,
    TURN_ENDED,
    TURN_FAILED,
    TURN_NONE,
    TURN_QUESTION,
    TURN_STOPPED,
    TURN_WORKING,
    WAITING_ON_YOU,
)

M = timedelta(minutes=1)


def kinds(found):
    return [event.kind for event in found.feed]


# What a session becomes ---------------------------------------------------------------------


def test_a_codex_session_reads_as_agentlens_has_every_other():
    began = NOW - 10 * M
    found = reading(
        thread("t-1", began, NOW, name="Fix the build", model="gpt-5.5-codex"),
        [turn("a", began, NOW)],
        [entry(you("fix the build\nand the tests", "D:\\shot.png"), "a", began),
         entry({"type": "reasoning", "id": "r", "summary": ["thinking"], "content": []}, "a", began + M),
         entry(ran("cmake --build build", 1, "error: no such target\nmore"), "a", began + 2 * M),
         entry(changed(f"{CWD}\\src\\main.cpp", 41), "a", began + 3 * M),
         entry({"type": "mcpToolCall", "id": "m", "server": "docs", "tool": "search", "status": "completed",
                "arguments": {}}, "a", began + 4 * M),
         entry(said("**Done.** It builds."), "a", NOW)])
    session = found.session
    assert (session.id, session.provider) == ("codex-t-1", "codex")
    assert (session.project, session.title, session.name, session.cwd) == ("demo", "Fix the build", "Fix the build", CWD)
    assert (session.entrypoint, session.version, session.main.last_model) == ("vscode", "0.178.0", "gpt-5.5-codex")
    assert (session.start, session.end) == (began, NOW)
    assert kinds(found) == ["you", "tool", "error", "tool", "tool", "claude"]  # its reasoning isn't for reading
    assert [event.text for event in found.feed][1:5] == [
        "Shell: cmake --build build", "error: no such target", "Edit: src/main.cpp", "docs.search"]
    assert found.feed[0].detail.endswith("fix the build\nand the tests") and "image" in found.feed[0].detail.lower()
    assert found.feed[1].at == began + 2 * M
    assert dict(session.main.tool_calls) == {"Shell": 1, "Edit": 1, "docs.search": 1}
    (change,) = session.main.files_changed.values()
    assert (change.path, change.line, change.edits) == (f"{CWD}\\src\\main.cpp", 41, 1)
    assert session.human_prompts == [began]
    assert (found.turn, found.turn_at, found.error) == (TURN_ENDED, NOW, "")


@pytest.mark.parametrize("last, status, expected", [
    ({"status": "completed"}, None, (TURN_ENDED, "")),
    ({"status": "interrupted"}, None, (TURN_STOPPED, "")),
    ({"status": "failed", "error": {"message": "The model is overloaded\nretry"}}, None,
     (TURN_FAILED, "The model is overloaded")),
    ({"status": "failed", "error": None}, None, (TURN_FAILED, "")),
    ({"status": "inProgress", "ended": None}, None, (TURN_WORKING, "")),
    ({"status": "interrupted", "ended": None}, None, (TURN_WORKING, "")),  # as a second Codex has one under way
    ({"status": "paused"}, None, (TURN_NONE, "")),  # a state of a newer Codex
    # Should Codex ever say what a session is doing, that goes first.
    ({"status": "inProgress", "ended": None}, {"type": "active", "activeFlags": ["waitingOnApproval"]},
     (TURN_APPROVAL, "")),
    ({"status": "inProgress", "ended": None}, {"type": "active", "activeFlags": ["waitingOnUserInput"]},
     (TURN_QUESTION, "")),
    ({"status": "inProgress", "ended": None}, {"type": "active", "activeFlags": []}, (TURN_WORKING, "")),
    ({"status": "completed"}, {"type": "idle"}, (TURN_ENDED, "")),
    ({"status": "completed"}, {"type": "somethingNew"}, (TURN_ENDED, "")),
])
def test_how_its_newest_turn_stands(last, status, expected):
    ended = last.pop("ended", NOW)
    record = thread("t-1", NOW - 5 * M, NOW, **({"status": status} if status else {}))
    found = reading(record, [turn("old", NOW - 9 * M, NOW - 8 * M, "failed"), turn("a", NOW - 5 * M, ended, **last)], [])
    assert (found.turn, found.error) == expected


@pytest.mark.parametrize("status", ["inProgress", "interrupted"])
def test_a_turn_no_codex_running_now_could_be_at_was_cut_off(status):
    began, asked = NOW - 5 * M, []
    found = reading(thread("t-1", began, NOW), [turn("a", began, None, status)], [],
                    lambda at: bool(asked.append(at)))
    assert (found.turn, found.turn_at, asked) == (TURN_STOPPED, NOW, [began])
    assert live.from_reading(found, now=NOW, watching=began).state == live.IDLE


def test_missing_fields_and_records_of_a_newer_codex_are_left_out_not_fatal():
    found = reading({"id": "t-1"}, [{}, {"id": "a", "items": None}, "junk"], [
        "junk", {}, {"item": None}, {"item": {"type": "somethingNew", "text": "?"}}, {"item": {"type": "userMessage"}},
        {"item": {"type": "fileChange"}}, {"item": {"type": "fileChange", "changes": ["junk", {}, {"path": "a.py"}]}},
        {"item": {"type": "commandExecution"}}, {"item": {"type": "mcpToolCall"}}, {"item": {"type": "agentMessage"}},
        {"item": {"type": "agentMessage", "text": "hello"}, "startedAtMs": "soon"}])
    assert (found.session.title, found.session.project, found.session.main.last_model) == ("(untitled)", "", "")
    assert kinds(found) == ["you", "tool", "tool", "tool", "claude"]
    assert found.turn == TURN_NONE
    shown = live.from_reading(found, now=NOW, watching=NOW)
    assert (shown.state, shown.context_tokens, shown.model) == (live.IDLE, None, "")  # unknown, never made up


@pytest.mark.parametrize("note, tag", [(autopilot.NOTE, AUTOPILOT), (coordinator.NOTE, coordinator.COORDINATOR)])
def test_a_message_agentlens_sent_there_is_read_as_its_own(note, tag):
    found = reading(thread("thr-1", NOW), [turn("t1", NOW, NOW, items=[you(f"Go on.\n\n{note}")])])
    (event,) = found.feed
    assert (event.kind, event.text, event.tag) == ("you", "Go on.", tag)


def test_what_you_didnt_allow_and_files_it_deleted():
    found = reading(thread("t-1", NOW), [turn("a", NOW)], [
        entry(ran("rm -rf build", None, status="declined"), "a", NOW),
        entry(changed("D:\\work\\demo\\old.cpp", kind="delete"), "a", NOW),
        entry(changed("D:\\work\\demo\\new.cpp", kind="add"), "a", NOW),
        entry(changed("D:\\work\\demo\\main.cpp", status="declined"), "a", NOW)])
    assert [event.text for event in found.feed] == [
        "Shell: rm -rf build", "You didn't allow it", "Delete: old.cpp", "Write: new.cpp", "Edit: main.cpp",
        "You didn't allow it"]
    assert [change.path for change in found.session.main.files_changed.values()] == ["D:\\work\\demo\\new.cpp"]


def test_its_time_is_its_turns_and_your_waits_between_them():
    hours = timedelta(hours=1)
    found = reading(thread("t-1", NOW - 9 * hours, NOW), [
        turn("a", NOW - 9 * hours, NOW - 8 * hours), turn("b", NOW - 7 * hours, NOW - 6 * hours),
        turn("c", NOW - hours, NOW)], [])
    assert [(span.kind, span.minutes) for span in found.session.main.spans] == [
        (MODEL, 60), (WAITING_ON_YOU, 60), (MODEL, 60), (AWAY, 300), (MODEL, 60)]


# How the wall shows one ----------------------------------------------------------------------


@pytest.mark.parametrize("status, ended, quiet, expected", [
    ("completed", 1, 0, live.WAITING),  # it ended its turn while you watched
    ("completed", -1, 0, live.IDLE),  # before agentlens was open: it may be days done with
    ("failed", 1, 0, live.WAITING),
    ("failed", -1, 0, live.IDLE),
    ("interrupted", 1, 0, live.IDLE),  # you stopped it yourself
    ("inProgress", None, 0, live.WORKING),
    ("inProgress", None, 90, live.IDLE),  # nothing saved of it for that long: it was cut off
])
def test_only_a_turn_that_ends_while_you_watch_waits_on_you(status, ended, quiet, expected):
    watching = NOW - 10 * M
    at = None if ended is None else watching + ended * M
    updated = at or NOW - quiet * M
    found = reading(thread("t-1", NOW - 200 * M, updated), [turn("a", NOW - 200 * M, at, status)], [])
    assert live.from_reading(found, now=NOW, watching=watching).state == expected


def test_a_session_that_waits_on_an_approval_or_an_answer_needs_you():
    for flag, state in (("waitingOnApproval", live.PERMISSION), ("waitingOnUserInput", live.QUESTION)):
        record = thread("t-1", NOW - M, NOW, status={"type": "active", "activeFlags": [flag]})
        found = reading(record, [turn("a", NOW - M, None, "inProgress")], [])
        assert live.from_reading(found, now=NOW, watching=NOW - 5 * M).state == state


# Reading them all ----------------------------------------------------------------------------


def test_only_what_changed_is_read_again():
    server = FakeServer()
    conversation(server, "t-1", NOW - 30 * M)
    conversation(server, "t-2", NOW - 20 * M)
    codex = Codex("codex", connect=server)
    assert [r.session.id for r in codex.recent(NOW - timedelta(days=1))] == ["codex-t-2", "codex-t-1"]
    assert server.commands == [["codex", "app-server"]]
    server.asked.clear()
    codex.recent(NOW - timedelta(days=1))
    assert [method for method, _ in server.asked] == ["thread/list"] * 2  # the sessions, and their subagents
    server.asked.clear()
    conversation(server, "t-1", NOW, reply="More.")
    latest = codex.recent(NOW - timedelta(days=1))[0]
    assert latest.session.id == "codex-t-1" and latest.feed[-1].text == "More."
    assert {params["threadId"] for method, params in server.asked if method != "thread/list"} == {"t-1"}


def test_one_under_way_is_read_each_time():
    server = FakeServer()
    conversation(server, "t-1", NOW, open_turn=True)
    codex = Codex("codex", connect=server)
    assert codex.recent(NOW - timedelta(days=1))[0].turn == TURN_WORKING
    record, turns, entries = server.threads["t-1"]
    server.threads["t-1"] = (record, [turn("turn-1", NOW - 5 * M, NOW)], entries)  # the same second as before
    assert codex.recent(NOW - timedelta(days=1))[0].turn == TURN_ENDED


def test_the_wall_gets_the_past_day_and_history_as_far_back_as_asked():
    server = FakeServer()
    for days in range(5):
        conversation(server, f"t-{days}", NOW - timedelta(days=days))
    codex = Codex("codex", connect=server)
    assert [r.session.id for r in codex.recent(NOW - timedelta(days=1))] == ["codex-t-0", "codex-t-1"]
    assert [s.id for s in codex.sessions(NOW - timedelta(days=3))] == [f"codex-t-{n}" for n in range(4)]
    assert len(list(codex.sessions())) == 5


def test_every_page_of_them_is_read(monkeypatch):
    monkeypatch.setattr(codex_mod, "PAGE", 2)
    server = FakeServer()
    for n in range(5):
        conversation(server, f"t-{n}", NOW - n * M)
    turns = [turn(f"turn-{n}", NOW - (50 - n) * M, NOW - (50 - n) * M, items=[you(f"number {n}")]) for n in range(5)]
    server.add(thread("long", NOW - 60 * M, NOW + M), turns)
    sessions = {s.id: s for s in Codex("codex", connect=server).sessions()}
    assert len(sessions) == 6 and len(sessions["codex-long"].human_prompts) == 5


def test_one_it_cant_give_or_lays_out_anew_leaves_the_others(monkeypatch):
    server = FakeServer()
    conversation(server, "t-1", NOW)
    conversation(server, "t-2", NOW - M)
    conversation(server, "t-3", NOW - 2 * M)
    server.refuses.add("t-1")
    server.threads["t-2"][2].append({"item": {"type": "fileChange", "changes": 7}})  # not a list any more
    codex = Codex("codex", connect=server)
    assert [r.session.id for r in codex.recent(NOW - timedelta(days=1))] == ["codex-t-3"]


@pytest.mark.parametrize("answer", [{}, {"data": 7}, {"data": {"t-1": {}}}, {"data": ["junk", {}, {"id": ""}]}])
def test_an_answer_laid_out_anew_is_no_sessions_not_a_crash(answer):
    server = FakeServer()
    server.call = lambda method, params: answer
    codex = Codex("codex", connect=server)
    assert codex.recent(NOW) == [] and list(codex.sessions()) == []


# Its program ---------------------------------------------------------------------------------


def test_it_asks_only_to_read():
    server = FakeServer()
    conversation(server, "t-1", NOW)
    codex = Codex("codex", connect=server)
    codex.recent(NOW - timedelta(days=1))
    list(codex.sessions())
    assert {method for method, _ in server.asked} == {"thread/list", "thread/turns/list", "thread/items/list"}


def test_the_app_server_answers_between_what_it_tells_everyone(tmp_path):
    server = AppServer(program(tmp_path))
    try:
        assert server.call("thread/list", {"limit": 1}) == {"data": [], "nextCursor": None}
        process = server._process
        with pytest.raises(Refused, match="Codex couldn't do thread/other: no such method"):
            server.call("thread/other", {})
        assert server.call("thread/list", {"limit": 1})["data"] == [] and server._process is process  # still the one
        process.kill()
        process.wait()
        assert server.call("thread/list", {"limit": 1})["data"] == []  # stopped by something else: started again
        process = server._process
    finally:
        server.close()
    assert process.wait(5) is not None  # it doesn't stay behind
    with pytest.raises(CodexError):
        server.call("thread/list", {"limit": 1})


def test_a_codex_that_breaks_says_why_and_one_that_hangs_is_given_up_on(tmp_path):
    with pytest.raises(CodexError, match="Codex stopped: error: your config.toml has a mistake in it"):
        AppServer(program(tmp_path, "broken")).call("thread/list", {})
    with pytest.raises(CodexError, match="Codex stopped: thread panicked"):
        AppServer(program(tmp_path, "stops")).call("thread/list", {})
    silent = AppServer(program(tmp_path, "silent"), answer_seconds=1)
    with pytest.raises(CodexError, match="didn't answer within 1 seconds"):
        silent.call("thread/list", {})
    assert silent._process is None
    with pytest.raises(CodexError, match="Couldn't start Codex"):
        AppServer([str(tmp_path / "not-there.exe"), "app-server"]).call("thread/list", {})


def test_no_codex_says_where_it_was_looked_for(monkeypatch):
    monkeypatch.setattr(codex_mod, "find_codex", lambda: None)
    with pytest.raises(CodexError, match="isn't installed where agentlens looks"):
        Codex().recent(NOW)


def test_closed_it_starts_nothing_more():
    server = FakeServer()
    codex = Codex("codex", connect=server)
    codex.close()
    with pytest.raises(CodexError):
        codex.recent(NOW)
    assert server.commands == []


def test_two_providers_sessions_with_the_same_id_stay_two():
    assert providers.key(providers.CLAUDE, "same") == "same"  # as agentlens has always had them
    assert providers.key(providers.CODEX, "same") == "codex-same"
    for provider in (providers.CLAUDE, providers.CODEX):
        assert providers.native_id(provider, providers.key(provider, "same")) == "same"


CHAT = "C:\\Users\\someone\\Documents\\Codex\\2026-10-20\\fix-the-bu"


@pytest.mark.parametrize("cwd, chat", [
    (CHAT, True),
    (CHAT + "\\", True),
    ("/Users/someone/Documents/Codex/2026-10-20/fix-the-bu", True),
    (CWD, False),  # a folder of yours
    ("D:\\work\\Codex\\demo", False),  # a project that happens to be called Codex
    ("D:\\backups\\2026-10-20\\demo", False),  # a day's folder, not Codex's
    ("C:\\Users\\someone\\Documents\\Codex\\2026-10-20", False),  # the day itself
    ("", False),
])
def test_a_chat_outside_a_project_is_told_by_the_folder_codex_made_for_it(cwd, chat):
    assert codex_mod.chat_folder(cwd) == chat


def test_chats_outside_a_project_share_one_place_and_a_folder_of_yours_keeps_its_name():
    found = reading(thread("t-1", NOW, cwd=CHAT), [turn("a", NOW, NOW)], [])
    assert (found.session.project, found.place, found.session.cwd) == (codex_mod.CHATS, "Codex chats", CHAT)
    assert live.from_reading(found, now=NOW, watching=NOW).repo == "Codex chats"
    mine = reading(thread("t-2", NOW), [turn("a", NOW, NOW)], [])
    assert (mine.session.project, mine.place) == ("demo", "")
    assert live.from_reading(mine, now=NOW, watching=NOW).repo == ""


def test_the_effort_is_the_one_codex_has_for_the_session_and_a_change_shows():
    server = FakeServer()
    conversation(server, "t-1", NOW, model="gpt-5.5-codex", reasoningEffort="medium")
    conversation(server, "t-2", NOW, model="gpt-5.5-codex", reasoningEffort=None)
    conversation(server, "t-3", NOW, model="gpt-5.5-codex")  # a Codex that doesn't give it
    source = Codex("codex", connect=server)

    def efforts():
        found = [live.from_reading(r, now=NOW, watching=NOW) for r in source.recent(NOW - timedelta(days=1))]
        return {s.session_id: s.effort for s in found}

    assert efforts() == {"codex-t-1": "medium", "codex-t-2": "", "codex-t-3": ""}
    server.threads["t-1"][0]["reasoningEffort"] = "high"  # nothing else of it changed
    assert efforts()["codex-t-1"] == "high"
