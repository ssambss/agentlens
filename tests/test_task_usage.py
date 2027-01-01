"""What a task handed over uses, and how far it goes without you: its turns, counted once and kept; its replies' tokens
by model, as its program reported them; a limit on turns without you, with you to let it go on; and a plan's window
kept to the program it's of. The record is agentlens's own, its sessions stand-ins, and the transcripts made up here,
as every task, issue and path is. The app is in test_task_usage_app."""

import json
from datetime import datetime, timezone

import pytest
from conftest import at, human, write_jsonl
from test_handoffs import RESULT, Agentlens, brief
from test_workers import CAPABLE

from agentlens import coordinator as coordinator_mod
from agentlens import handoff_cards, metrics, providers, tasks
from agentlens import usage as usage_mod
from agentlens import config as config_mod
from agentlens.adapters import claude_transcripts
from agentlens.handoffs import BLOCKED, CALLER, QUEUED, REVIEW, RUNNING, USER, HandoffError
from agentlens.metrics import Used

LIMIT = 3


def reply(minutes, msg_id, model="claude-opus-5-5", block="ok", **counts):
    """A reply as Claude Code writes it, one record for each block, each with the reply's usage. No counts: none."""
    usage = {name: counts[short] for short, name in metrics.REPORTED.items() if short in counts}
    return {"type": "assistant", "timestamp": at(minutes), "requestId": f"req_{msg_id}",
            "message": {"id": msg_id, "model": model, "role": "assistant",
                        **({"usage": usage} if counts else {}), "content": [{"type": "text", "text": block}]}}


ALL = {"input": 10, "output": 20, "cache_read": 300, "cache_write": 40}


@pytest.fixture
def lens(tmp_path, projects):
    made = Agentlens(tmp_path, can=("claude", "codex"))
    made.limit = 0
    made.handoffs.turn_limit = lambda: made.limit
    reported = metrics.Reported(claude_transcripts.replies)

    def used(runtime, sessions):  # as the app reads them: the program's own transcripts, of its sessions alone
        if runtime != providers.CLAUDE:
            return None
        found = [claude_transcripts.transcripts_of(projects, s) for s in sessions]
        return reported.of(p for paths in found for p in paths) if all(found) else None

    made.handoffs.used = used
    return made


def started(lens, tmp_path, caller="codex", task_id="split-parser"):
    lens.handoffs.submit(brief(tmp_path, task_id), caller=caller)
    return lens.handoffs.dispatch(task_id).session_id


def turn(lens, session, n, task_id="split-parser"):
    """Its session ends a turn, as Claude Code says, under that turn's own id."""
    return lens.handoffs.turned(task_id, session, f"turn-{n}")


# What it used, as reported ------------------------------------------------------------------------------------


def test_each_reply_is_counted_once_by_model_though_its_written_more_than_once(projects):
    write_jsonl(projects / "demo" / "s-1.jsonl", [
        human(0), *[reply(1, "a", block=b, **ALL) for b in ("thinking", "text", "tool")],  # one reply, three blocks
        reply(2, "b", input=1, output=2, cache_read=3, cache_write=4),
        reply(3, "c", model="<synthetic>", **ALL)])  # Claude Code's own: an interrupt, say
    write_jsonl(projects / "demo" / "s-1" / "subagents" / "agent-x.jsonl", [
        reply(4, "d", model="claude-haiku-4-5", input=7, output=8, cache_read=0, cache_write=0)])
    write_jsonl(projects / "demo" / "s-2.jsonl", [  # forked from it: its replies again, then one of its own
        reply(1, "a", **ALL), reply(5, "e", input=100, output=200, cache_read=0, cache_write=0)])
    paths = claude_transcripts.transcripts_of(projects, "s-1") + claude_transcripts.transcripts_of(projects, "s-2")
    assert len(paths) == 3
    assert metrics.Reported(claude_transcripts.replies).of(paths) == [
        Used("claude-opus-5-5", 3, 111, 222, 303, 44), Used("claude-haiku-4-5", 1, 7, 8, 0, 0)]


def test_a_count_no_reply_gave_is_unknown_and_never_taken_for_none(projects):
    write_jsonl(projects / "demo" / "s-1.jsonl", [
        reply(1, "a", **ALL), reply(2, "b", input=1, output=2),  # from before Claude Code said what the cache did
        reply(3, "c", model="claude-haiku-4-5"), reply(4, "d", model="claude-haiku-4-5", **ALL)])
    haiku, opus = metrics.Reported(claude_transcripts.replies).of(claude_transcripts.transcripts_of(projects, "s-1"))
    assert opus == Used("claude-opus-5-5", 2, 11, 22, None, None)
    assert haiku == Used("claude-haiku-4-5", 2, None, None, None, None)
    assert opus.in_words() == ("claude-opus-5-5: 2 replies, 11 in, unknown read from the cache, unknown written to it, "
                               "22 out")
    assert metrics.by_model([("m", {"input_tokens": -1, "output_tokens": True, "cache_read_input_tokens": "3",
                                    "cache_creation_input_tokens": 2})]) == [Used("m", 1, None, None, None, 2)]


def test_a_transcript_is_read_again_only_once_it_has_changed(projects):
    read = []
    reported = metrics.Reported(lambda path: read.append(path) or claude_transcripts.replies(path))
    file = write_jsonl(projects / "demo" / "s-1.jsonl", [reply(1, "a", **ALL)])
    for _ in range(3):
        assert reported.of([file]) == [Used("claude-opus-5-5", 1, 10, 20, 300, 40)]
    with file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(reply(2, "b", **ALL)) + "\n")
    assert reported.of([file])[0].replies == 2 and len(read) == 2
    assert reported.of([projects / "gone.jsonl"]) is None and reported.of([]) is None  # none there: not known


def test_none_used_yet_is_nothing_and_a_session_whose_transcript_isnt_here_is_unknown(lens, tmp_path, projects):
    lens.handoffs.submit(brief(tmp_path))
    assert lens.handoffs.usage(lens.handoffs.get("split-parser")) == []
    session = lens.handoffs.dispatch("split-parser").session_id
    assert lens.handoffs.usage(lens.handoffs.get("split-parser")) is None  # not written yet
    write_jsonl(projects / "demo" / f"{session}.jsonl", [human(0), reply(1, "a", **ALL)])
    assert lens.handoffs.usage(lens.handoffs.get("split-parser")) == [Used("claude-opus-5-5", 1, 10, 20, 300, 40)]
    lens.handoffs.fail("split-parser", session, "It got stuck.")
    again = lens.handoffs.retry("split-parser").session_id
    assert lens.handoffs.usage(lens.handoffs.get("split-parser")) is None  # the new one hasn't written yet
    write_jsonl(projects / "demo" / f"{again}.jsonl", [reply(2, "b", input=1, output=2, cache_read=3, cache_write=4)])
    assert lens.handoffs.usage(lens.handoffs.get("split-parser")) == [Used("claude-opus-5-5", 2, 11, 22, 303, 44)]


def test_a_program_agentlens_cant_read_that_of_is_unknown(lens, tmp_path, monkeypatch):
    monkeypatch.setitem(providers.PROVIDERS, "codex", CAPABLE)
    lens.handoffs.submit(brief(tmp_path, runtime="codex"))
    handoff = lens.handoffs.dispatch("split-parser")
    assert handoff.runtime == "codex" and lens.handoffs.usage(handoff) is None
    said = tasks.view(handoff, lens.handoffs)["usage"]
    assert said == {"runtime": "codex", "sessions": 1, "turns": 0, "turns_without_user": 0, "turn_limit": None,
                    "models": None}
    assert tasks.used_in_words(said) == ("Used: 0 turns. What its replies used isn't known: agentlens can't read that "
                                         "of its sessions here.")


# Turns, counted once and kept -----------------------------------------------------------------------------------


def test_a_turn_is_counted_once_however_often_its_told_and_only_the_tasks_own(lens, tmp_path):
    session = started(lens, tmp_path)
    assert turn(lens, session, 1).turns == 1
    assert turn(lens, session, 1).turns == 1  # the same end, told again
    assert turn(lens, session, 2).turns == 2
    assert lens.handoffs.turned("split-parser", "a-lead-or-another-session", "turn-3").turns == 2
    assert lens.handoffs.turned("split-parser", "", "turn-3").turns == 2
    assert lens.handoffs.turned("split-parser", session).turns == 3  # one with no id is counted as it comes
    lens.handoffs.fail("split-parser", session, "It got stuck.")
    again = lens.handoffs.retry("split-parser").session_id
    assert lens.handoffs.turned("split-parser", session, "turn-9").turns == 3  # the one before isn't the task's now
    assert turn(lens, again, 1).turns == 4  # the next one's are, and a retry's turns count with the rest


def test_the_count_and_the_limit_hold_after_a_restart(lens, tmp_path):
    lens.limit = LIMIT
    session = started(lens, tmp_path)
    for n in range(LIMIT):
        turn(lens, session, n)
    after = Agentlens(tmp_path)
    after.handoffs.turn_limit = lambda: LIMIT
    handoff = after.handoffs.get("split-parser")
    assert (handoff.turns, handoff.last_turn) == (LIMIT, f"turn-{LIMIT - 1}")
    assert after.handoffs.paused(handoff) and after.handoffs.waiting_on(handoff) == USER
    assert after.handoffs.turned("split-parser", session, f"turn-{LIMIT - 1}").turns == LIMIT


# A limit on turns without you -----------------------------------------------------------------------------------


def test_at_the_limit_nothing_more_starts_by_itself_and_it_says_why(lens, tmp_path):
    lens.limit = 2
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Keep the old name?")
    turn(lens, session, 1)
    lens.handoffs.reply("split-parser", 1, "Keep it.")  # 1 of 2: it goes
    assert lens.sent[-1] == (session, "You asked: Keep the old name?\n\nThe answer: Keep it.")
    lens.handoffs.ask("split-parser", session, "And the tests?")
    turn(lens, session, 2)
    handoff = lens.handoffs.get("split-parser")
    assert lens.handoffs.paused(handoff)  # what codex answers is kept
    assert lens.handoffs.waiting_on(handoff) == CALLER  # who can answer it still, first
    assert lens.handoffs.turn_ended("split-parser") == (False, "asks codex: And the tests?")
    said = tasks.describe({"task": tasks.view(handoff, lens.handoffs)})
    assert "A reply to each, by its number, is kept, and reaches it once the user lets it go on." in said
    assert "\nPaused: It has had 2 turns" in said
    sent = len(lens.sent)
    handoff = lens.handoffs.reply("split-parser", 2, "Move them too.")  # kept, and not sent
    assert len(lens.sent) == sent and handoff.state == RUNNING and handoff.questions[1].delivered is False
    why = ("It has had 2 turns since the user last had it go on, and 2 is the most a task has in their settings. "
           "Nothing more starts for it by itself until they let it go on, in agentlens.")
    assert lens.handoffs.paused(handoff) == why and lens.handoffs.waiting_on(handoff) == USER
    assert lens.handoffs.turn_ended("split-parser") == (False, "has had 2 turns without you · let it go on in "
                                                               "Decisions (b)")
    said = tasks.view(handoff, lens.handoffs)
    assert (said["state"], said["why"], said["paused"], said["waiting_on"]) == (BLOCKED, why, why, USER)
    assert said["usage"]["turns_without_user"] == 2 and said["usage"]["turn_limit"] == 2
    assert "Why: It has had 2 turns since the user last had it go on" in tasks.describe({"task": said})
    lens.handoffs.tick()
    assert len(lens.sent) == sent  # nor by itself later
    handoff = lens.handoffs.go_on("split-parser")
    assert lens.sent[-1] == (session, "You asked: And the tests?\n\nThe answer: Move them too.")
    assert (handoff.go_ahead, lens.handoffs.paused(handoff)) == (2, "")


def test_a_blocker_that_comes_back_again_and_again_stops_at_the_limit(lens, tmp_path):
    """Whoever handed it over, and the session doing it, going round on one question: each answer is a turn."""
    lens.limit = LIMIT
    session = started(lens, tmp_path)
    for n in range(1, 10):
        question = lens.handoffs.ask("split-parser", session, "Which name?")
        assert lens.handoffs.ask("split-parser", session, "Which name?") == question  # the same, asked again
        turn(lens, session, n)
        turn(lens, session, n)  # and its end told twice
        lens.handoffs.reply("split-parser", question.number, "The old one.")
    handoff = lens.handoffs.get("split-parser")
    assert (handoff.turns, len(handoff.questions)) == (9, 9)
    assert len(lens.sent) == LIMIT - 1  # the answers after its last turn without you are kept
    assert lens.handoffs.paused(handoff) and len(lens.launched) == 1


def test_waiting_for_room_again_and_again_uses_nothing_and_changes_nothing(lens, tmp_path):
    lens.used, lens.limit = 0.95, LIMIT
    lens.handoffs.submit(brief(tmp_path))
    assert lens.handoffs.dispatch("split-parser").state == QUEUED
    file = tmp_path / "handoffs.json"
    before = file.read_bytes()
    for _ in range(20):
        lens.handoffs.tick()
    assert file.read_bytes() == before and not lens.launched
    lens.used = None
    lens.handoffs.tick()
    assert lens.handoffs.get("split-parser").state == RUNNING and lens.handoffs.get("split-parser").turns == 0


def test_what_you_do_yourself_lets_it_go_on_with_as_many_again(lens, tmp_path):
    lens.limit = 1
    session = started(lens, tmp_path)
    question = lens.handoffs.ask("split-parser", session, "Drop Windows too?", for_user=True)
    turn(lens, session, 1)
    assert lens.handoffs.paused(lens.handoffs.get("split-parser")) == ""  # it waits on you anyway
    handoff = lens.handoffs.reply("split-parser", question.number, "Keep it.", by=USER)
    assert handoff.go_ahead == 1 and lens.sent[-1][1].startswith("You asked: Drop Windows too?")
    turn(lens, session, 2)
    lens.handoffs.finish("split-parser", session, RESULT)
    assert lens.handoffs.paused(lens.handoffs.get("split-parser")) == ""  # its result is yours to look at
    assert lens.handoffs.send_back("split-parser", "Test it too.").go_ahead == 2
    turn(lens, session, 3)
    assert lens.handoffs.paused(lens.handoffs.get("split-parser"))
    assert lens.handoffs.answered_there("split-parser", datetime.now(timezone.utc)).go_ahead == 3  # you wrote to it
    turn(lens, session, 4)
    lens.paused.add(next(iter(lens.panes)))  # back from last time
    assert lens.handoffs.retry("split-parser").go_ahead == 4 and lens.sent[-1][1].startswith("agentlens stopped")


def test_with_no_limit_nothing_is_held_back(lens, tmp_path):
    assert config_mod.Config().handoff_turns == 0 and lens.handoffs.limit() == 0
    session = started(lens, tmp_path)
    for n in range(1, 101):
        question = lens.handoffs.ask("split-parser", session, f"Question {n}?")
        turn(lens, session, n)
        lens.handoffs.reply("split-parser", question.number, "Yes.")
    handoff = lens.handoffs.get("split-parser")
    assert len(lens.sent) == 100 and handoff.turns == 100 and lens.handoffs.paused(handoff) == ""
    assert tasks.view(handoff, lens.handoffs)["usage"]["turn_limit"] is None


def test_the_limit_is_what_the_settings_say_now(lens, tmp_path):
    session = started(lens, tmp_path)
    for n in range(5):
        turn(lens, session, n)
    handoff = lens.handoffs.get("split-parser")
    assert not lens.handoffs.paused(handoff)
    lens.limit = 5
    assert lens.handoffs.paused(handoff)
    lens.limit = 10
    assert not lens.handoffs.paused(handoff)
    lens.handoffs.turn_limit = lambda: "lots"
    assert lens.handoffs.limit() == 0


def test_over_its_cancelled_or_done(lens, tmp_path):
    lens.limit = 1
    session = started(lens, tmp_path)
    turn(lens, session, 1)
    lens.handoffs.cancel("split-parser")
    handoff = lens.handoffs.get("split-parser")
    assert lens.handoffs.paused(handoff) == "" and lens.handoffs.waiting_on(handoff) == ""
    with pytest.raises(HandoffError, match="split-parser is cancelled"):
        lens.handoffs.go_on("split-parser")


# Reading how it stands ------------------------------------------------------------------------------------------


def test_reading_how_a_task_stands_starts_nothing_and_changes_nothing(lens, tmp_path, projects):
    lens.limit = LIMIT
    session = started(lens, tmp_path)
    write_jsonl(projects / "demo" / f"{session}.jsonl", [human(0), reply(1, "a", **ALL)])
    lens.handoffs.ask("split-parser", session, "Keep the old name?")
    turn(lens, session, 1)
    file = tmp_path / "handoffs.json"
    before, launched, sent = file.read_bytes(), list(lens.launched), list(lens.sent)
    for _ in range(25):
        said = tasks.answer({"op": "status", "task_id": "split-parser"}, lens.handoffs, [str(tmp_path)])
        assert said["ok"] and said["task"]["usage"]["turns"] == 1
        assert tasks.answer({"op": "result", "task_id": "split-parser"}, lens.handoffs,
                            [str(tmp_path)])["error"]["code"] == tasks.NO_RESULT
        assert tasks.answer({"op": "submit", "brief": brief(tmp_path)}, lens.handoffs, [str(tmp_path)])["new"] is False
    assert (file.read_bytes(), lens.launched, lens.sent) == (before, launched, sent)
    assert said["task"]["usage"]["models"] == [{"model": "claude-opus-5-5", "replies": 1, "input_tokens": 10,
                                                "output_tokens": 20, "cache_read_tokens": 300,
                                                "cache_write_tokens": 40}]
    assert tasks.used_in_words(said["task"]["usage"]) == (
        "Used: 1 turn, 1 of 3 since the user last had it go on. As its program reported it, each reply once:\n"
        "- claude-opus-5-5: 1 reply, 10 in, 300 read from the cache, 40 written to it, 20 out")
    assert "plan" not in json.dumps(said["task"]["usage"])  # your plan's usage isn't the task's


# One program, on both sides ---------------------------------------------------------------------------------------


def test_a_lead_and_a_worker_both_in_claude_code_count_apart_and_need_nothing_of_another(tmp_path, projects):
    """Claude Code alone, as most have it: a session of it hands the task over, and Claude Code does it, in the same
    project. The task counts its own session's turns and replies, each once, and Claude Code's window alone is
    asked, for Claude Code."""
    asked = []
    lens = Agentlens(tmp_path, can=("claude",), used=0.5)
    lens.handoffs.quota = lambda runtime: asked.append(runtime) or (lens.used if runtime == "claude" else None)
    reported = metrics.Reported(claude_transcripts.replies)
    lens.handoffs.used = lambda runtime, sessions: reported.of(
        p for s in sessions for p in claude_transcripts.transcripts_of(projects, s))
    lens.handoffs.turn_limit = lambda: 2
    lead = "lead-session"
    write_jsonl(projects / "demo" / f"{lead}.jsonl", [human(0), reply(1, "lead-1", **ALL), reply(2, "lead-2", **ALL)])
    session = started(lens, tmp_path, caller="claude")
    write_jsonl(projects / "demo" / f"{session}.jsonl", [
        human(3), *[reply(4, "work-1", block=b, **ALL) for b in ("thinking", "text")], reply(5, "work-2", **ALL)])
    for turn_of in (lead, session, session, lead):
        lens.handoffs.turned("split-parser", turn_of, f"{turn_of}-turn")
    handoff = lens.handoffs.get("split-parser")
    assert handoff.turns == 1 and lens.handoffs.usage(handoff) == [Used("claude-opus-5-5", 2, 20, 40, 600, 80)]
    assert set(asked) == {"claude"}
    lens.used = 0.9
    lens.handoffs.submit(brief(tmp_path, "split-lexer"), caller="claude")
    assert "90% of the five-hour window is used" in lens.handoffs.dispatch("split-lexer").why  # as before


def test_the_same_window_told_by_a_lead_and_a_worker_is_one_reading():
    """Both sessions get Claude Code's rate-limit events, and say the same window: a reading of how much is used, not an
    amount to add up."""
    from types import SimpleNamespace

    event = SimpleNamespace(raw={"unifiedWindows": {"five_hour": {"utilization": 0.42, "resetsAt": 1_900_000_000}}})
    plan = usage_mod.Usage()
    assert plan.merge(usage_mod.from_rate_limit(event))  # the lead's
    assert not plan.merge(usage_mod.from_rate_limit(event))  # the worker's, the same
    assert list(plan.windows) == ["five_hour"] and plan.windows["five_hour"].used == 0.42


def test_one_programs_window_says_nothing_of_anothers(lens, tmp_path, monkeypatch):
    monkeypatch.setitem(providers.PROVIDERS, "codex", CAPABLE)
    lens.used = 0.95  # Claude Code's five-hour window, as the coordinator reads it
    lens.handoffs.submit(brief(tmp_path, "split-parser", runtime="codex"))
    lens.handoffs.submit(brief(tmp_path, "split-lexer", runtime="claude"))
    assert lens.handoffs.dispatch("split-parser").state == RUNNING
    lens.others_used = 0.9  # Codex's own holds up what Codex is to do, and only that
    lens.handoffs.submit(brief(tmp_path, "split-docs", runtime="codex"))
    assert "90% of Codex's five-hour window is used" in lens.handoffs.dispatch("split-docs").why
    lens.others_used = None
    lexer = lens.handoffs.dispatch("split-lexer")
    assert lexer.state == QUEUED and "95% of the five-hour window is used" in lexer.why
    lens.used = None  # not known: it starts, as it always has
    lens.handoffs.tick()
    assert lens.handoffs.get("split-lexer").state == RUNNING


def test_the_coordinators_own_limits_are_as_they_were(tmp_path):
    lens = Agentlens(tmp_path, used=0.85)
    lens.handoffs.turn_limit = lambda: 1
    board = lens.board
    goal = board.new_goal(str(tmp_path), "", "default", "A goal of the coordinator's")
    board.add_tasks(goal, [{"title": f"Task {n}", "brief": "Do it."} for n in range(1, 13)])
    said = board.start_task(goal, 1)
    assert said["is_error"] and "start tasks once they've answered" in said["content"][0]["text"]  # the plan first
    board.level = lambda: "autonomous"
    assert "85% of their five-hour window" in board.start_task(goal, 1)["content"][0]["text"]
    lens.used = None
    board.open_task = lambda *a: f"pane-{a[1].id}"
    board.alive = lambda key: True
    for n in range(1, coordinator_mod.AT_ONCE + 1):
        assert not board.start_task(goal, n).get("is_error")
    assert "sessions are running already" in board.start_task(goal, 4)["content"][0]["text"]
    board.alive = lambda key: False
    goal.started = coordinator_mod.PER_GOAL
    assert "the most there can be" in board.start_task(goal, 4)["content"][0]["text"]


# The cards ------------------------------------------------------------------------------------------------------------


def card(lens, task_id="split-parser"):
    handoff = lens.handoffs.get(task_id)
    return handoff_cards.task_card(handoff, lens.handoffs, key=lens.handoffs.key(handoff), programs=["claude"])


def test_one_that_has_had_its_turns_is_yours_to_let_go_on_and_says_what_it_used(lens, tmp_path, projects):
    lens.limit = 1
    session = started(lens, tmp_path)
    write_jsonl(projects / "demo" / f"{session}.jsonl", [human(0), reply(1, "a", **ALL)])
    assert card(lens) is None
    turn(lens, session, 1)
    made = card(lens)
    assert made.card.question == "Let split-parser go on?"
    assert made.card.happened == ("It has had 1 turn since you last had it go on, the most your settings give a task "
                                  "(Without you, under Other programs). Nothing more starts for it by itself: an answer "
                                  "from codex would be kept.")
    assert [(o.label, o.leads_to) for o in made.card.options] == [
        ("Let it go on", "it has 1 more turn without you; what codex answers next reaches it as before"),
        ("Cancel the task", "it's not wanted any more; a session it has stays open, yours")]
    assert made.card.sections == [("Used, as reported", [
        "1 turn, as agentlens counted them",
        "claude-opus-5-5: 1 reply, 10 in, 300 read from the cache, 40 written to it, 20 out"])]
    made.picks[0].does(lens.handoffs)
    assert card(lens) is None and lens.handoffs.get("split-parser").go_ahead == 1


def test_its_question_to_whoever_handed_it_over_says_their_answer_waits(lens, tmp_path):
    lens.limit = 1
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Keep the old name?")
    turn(lens, session, 1)
    made = card(lens)
    assert made.card.question == "Keep the old name?"
    assert made.card.happened.endswith("It has had 1 turn without you, so their answer is kept until you let it go "
                                       "on. Yours lets it.")
    made.typed(lens.handoffs, "Keep it.")
    assert lens.sent[-1][1].startswith("You asked: Keep the old name?") and card(lens) is None


def test_a_result_says_what_it_used(lens, tmp_path):
    session = started(lens, tmp_path)
    turn(lens, session, 1)
    lens.handoffs.finish("split-parser", session, RESULT)
    made = card(lens)
    assert made.card.sections[-1] == ("Used, as reported", [
        "1 turn, as agentlens counted them", "what its replies used isn't known: agentlens can't read that here"])


# The settings -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("written, read", [(None, 0), (10, 10), (0, 0), (-3, 0), (True, 0), ("10", 0), (7.9, 7)])
def test_the_turns_as_the_settings_file_may_have_them(written, read):
    assert config_mod.parse({} if written is None else {"handoff_turns": written}).handoff_turns == read


def test_older_records_have_no_turns_and_none_are_held_back(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    file = tmp_path / "handoffs.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    for name in ("turns", "last_turn", "go_ahead"):
        data["handoffs"][0].pop(name)
    file.write_text(json.dumps(data), encoding="utf-8")
    lens.limit = 1
    handoff = lens.handoffs.dispatch("split-parser")
    assert handoff.state == RUNNING and handoff.turns == 0 and not lens.handoffs.paused(handoff)

