"""Handoffs: a task handed to agentlens as a brief, what's kept of it, and that it's never done twice. The board is
the coordinator's own; the sessions are stand-ins. Every task, issue and path here is made up."""

import asyncio
import json
import re
import threading
from dataclasses import asdict, fields
from pathlib import Path

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage
from conftest import common, human, write_jsonl
from conftest import text as replied
from rich.text import Text
from test_driver import FakeClaude, text, until

from agentlens import config as config_mod
from agentlens import coordinator as coordinator_mod
from agentlens import feed
from agentlens import handoffs as handoffs_mod
from agentlens import settings_file
from agentlens import tui as tui_mod
from agentlens.coordinator import HANDOFF, HANDOFF_NOTE, Coordinator
from agentlens.driver import PAUSED, WAITING, WORKING
from agentlens.live import LiveSession
from agentlens.handoffs import (
    BLOCKED, CANCELLED, CARRY_ON, DONE, FAILED, QUEUED, REVIEW, RUNNING, Brief, BriefError, HandoffError, Handoffs,
    Result,
)

RESULT = {"summary": "The parser is split.", "diff": "src/parser.py | 41 +++++", "changed_files": ["src/parser.py"],
          "checks": [{"name": "pytest", "outcome": "41 passed"}],
          "pull_request": "https://github.com/example/demo/pull/7", "open_questions": ["Drop the old name?"]}


class Agentlens:
    """One agentlens: its board and its panes, over the files every agentlens on the computer shares."""

    def __init__(self, folder, can=("claude",), used=None):
        self.folder, self.can, self.used = folder, set(can), used
        self.others_used = None  # of the other programs' windows
        self.panes: dict[str, str] = {}  # the open ones: key -> session
        self.paused: set[str] = set()
        self.launched, self.sent, self.stopped, self.closed = [], [], [], []
        self.runtimes = []  # the program each was launched in
        self.default, self.project, self.wrong = "claude", "", ""  # your settings, and what's wrong with the checkout
        self.waits: dict[str, str] = {}  # what a pane's session waits on you for
        self.opens = True
        self.board = Coordinator(
            open_task=lambda *a: None, send=lambda *a: False, alive=lambda key: key in self.panes,
            yours_since=lambda *a: False, level=lambda: "off", usage=lambda program: self.used if program == "claude" else self.others_used,
            close=lambda key, why: self.closed.append(self.panes.pop(key)),
            at_work=lambda key: key in self.panes and key not in self.paused, file=folder / "goals.json")
        self.handoffs = Handoffs(
            self.board, launch=self.launch, send=self.send, stop=self.stopped.append,
            cannot=lambda runtime: "" if runtime in self.can else f"{runtime} can't do tasks here.",
            default=lambda: self.default, project=lambda folder: self.project,
            checkout=lambda brief: self.wrong, waits=lambda key: self.waits.get(key, ""), file=folder / "handoffs.json")

    def launch(self, goal, task, session_id, more, runtime, by):
        if not self.opens:
            return ""
        key = f"pane-{len(self.launched) + 1}"
        self.launched.append((session_id, task.brief, more))
        self.runtimes.append(runtime)
        self.panes[key] = session_id
        self.board.link(key, goal, task)
        return key

    def send(self, key, text, by):
        self.paused.discard(key)
        self.sent.append((self.panes[key], text))
        return True

    def bring_back(self, session_id):
        """As at launch: a session from last time, paused in its pane, on the board again."""
        self.panes["back"] = session_id
        self.paused.add("back")
        return self.board.adopt("back", session_id)


@pytest.fixture
def lens(tmp_path):
    return Agentlens(tmp_path)


def brief(tmp_path, task_id="split-parser", **changes):
    made = {"version": 1, "task_id": task_id, "linear": "ABC-12", "repository": str(tmp_path),
            "objective": "Split the parser from the CLI.", "criteria": ["The tests pass", "The CLI works as before"],
            "constraints": ["Leave the docs"], "role": "coordinator", **changes}
    return {name: value for name, value in made.items() if value is not None}


def on_board(lens, handoff):
    goal = lens.board.goals[handoff.goal_id]
    return goal.tasks[0].status, goal.tasks[0].session_id, goal.done


# The brief -----------------------------------------------------------------------------------------


def test_a_brief_has_all_thats_needed_and_the_runtime_only_if_they_mind(tmp_path):
    made = Brief.parse(brief(tmp_path))
    assert (made.task_id, made.linear, made.role, made.runtime) == ("split-parser", "ABC-12", "coordinator", "")
    assert Brief.parse(brief(tmp_path, runtime=" Claude ", constraints=[])).runtime == "claude"
    said = made.message()
    assert said.startswith("Split the parser from the CLI.") and "ABC-12" in said
    assert "- The tests pass\n- The CLI works as before" in said and "- Leave the docs" in said


@pytest.mark.parametrize("changes, says", [
    ({"version": None}, "doesn't say its version"),
    ({"version": 2}, "takes briefs of version 1, and this one is of version 2"),
    ({"version": "1"}, "of version '1'"),
    ({"objective": None, "criteria": None}, "it has no objective; it has no criteria"),
    ({"constraints": None}, "it has no constraints (none is an empty list)"),
    ({"criteria": []}, "criteria is empty"),
    ({"criteria": "The tests pass"}, "criteria isn't a list of texts"),
    ({"criteria": ["The tests pass", " "]}, "criteria isn't a list of texts"),
    ({"objective": ["Split it"]}, "objective isn't text"),
    ({"task_id": "split parser"}, "task_id takes letters"),
    ({"task_id": "../goals"}, "task_id takes letters"),
    ({"linear": "the parser one"}, "linear is an issue's id"),
    ({"model": "opus"}, "a brief has no model"),
    ({"objective": "x" * 5000}, "objective is 5,000 characters, and 4,000 is the most"),
])
def test_a_brief_thats_incomplete_or_of_another_kind_is_turned_down_saying_why(lens, tmp_path, changes, says):
    with pytest.raises(BriefError) as error:
        lens.handoffs.submit(brief(tmp_path, **changes))
    assert says in str(error.value)
    assert not (tmp_path / "handoffs.json").exists()


@pytest.mark.parametrize("given", [None, "Split the parser", ["brief"], 3])
def test_something_that_isnt_a_brief_says_what_one_is(lens, given):
    with pytest.raises(BriefError, match="A brief is an object with a version"):
        lens.handoffs.submit(given)


def test_the_documents_brief_is_one_and_its_tables_have_every_field_and_state():
    doc = (Path(__file__).parent.parent / "docs" / "handoffs.md").read_text(encoding="utf-8")
    Brief.parse(json.loads(re.search(r"```json\n(.+?)```", doc, re.S)[1]))
    named = re.findall(r"^\| `(\w+)` \|", doc.split("## When it can't be done")[0], re.M)
    assert named == ["version", "task_id", "linear", "repository", "objective", "criteria", "constraints", "role",
                     "runtime", QUEUED, RUNNING, BLOCKED, REVIEW, DONE, CANCELLED, FAILED]
    assert set(named) == {f.name for f in fields(Brief)} | set(handoffs_mod.ON_BOARD)


# One task, from brief to done ------------------------------------------------------------------------


def test_from_brief_to_done_with_a_question_on_the_way(lens, tmp_path):
    handoffs = lens.handoffs
    handoff, new = handoffs.submit(brief(tmp_path))
    assert new and handoff.state == QUEUED and not lens.launched  # taken, not started
    assert on_board(lens, handoff) == (coordinator_mod.PLANNED, "", False)

    handoff = handoffs.dispatch("split-parser")
    session = handoff.session_id
    assert (handoff.state, handoff.runtime) == (RUNNING, "claude") and [s for s, *_ in lens.launched] == [session]
    assert lens.launched[0][1] == handoff.brief.message()
    assert on_board(lens, handoff) == (coordinator_mod.RUNNING, session, False)

    asked = handoffs.ask("split-parser", session, "Keep the old name as an alias?")
    assert handoffs.ask("split-parser", session, "Keep the old name as an alias?").number == asked.number == 1
    handoffs.ask("split-parser", session, "And warn about it?")
    handoff = handoffs.get("split-parser")
    assert (handoff.state, handoff.why) == (BLOCKED, "Keep the old name as an alias?")
    handoff = handoffs.reply("split-parser", 1, "Yes.")
    assert (handoff.state, handoff.why) == (BLOCKED, "And warn about it?")  # the next one waits
    again = handoffs.reply("split-parser", 1, "Yes.")  # sent again: it's still the first one's
    assert [q.reply for q in again.questions] == ["Yes.", ""] and len(lens.sent) == 1
    with pytest.raises(HandoffError, match="Question 1 of split-parser has been answered: Yes."):
        handoffs.reply("split-parser", 1, "No.")
    with pytest.raises(HandoffError, match="has no question 3"):
        handoffs.reply("split-parser", 3, "No.")
    handoff = handoffs.reply("split-parser", 2, "No.")
    assert handoff.state == RUNNING and [(q.text, q.reply) for q in handoff.questions] == [
        ("Keep the old name as an alias?", "Yes."), ("And warn about it?", "No.")]
    handoffs.reply("split-parser", 2, "No.")
    assert [text for to, text in lens.sent if to == session] == [
        "You asked: Keep the old name as an alias?\n\nThe answer: Yes.", "You asked: And warn about it?\n\nThe answer: No."]

    handoff = handoffs.finish("split-parser", session, RESULT)
    assert handoff.state == REVIEW and on_board(lens, handoff)[0] == coordinator_mod.RUNNING
    kept = handoffs.get("split-parser").result
    assert {**asdict(kept), "at": ""} == {**RESULT, "at": ""} and kept.at
    handoff = handoffs.accept("split-parser")
    assert handoff.state == DONE and on_board(lens, handoff) == (coordinator_mod.DONE, session, True)
    assert lens.closed == [session] and len(lens.launched) == 1
    assert handoffs.accept("split-parser").state == DONE and lens.closed == [session]


@pytest.mark.parametrize("changes, says", [
    ({"summary": ""}, "it has no summary"), ({"checks": [{"name": "pytest"}]}, "a check's outcome is missing"),
    ({"checks": "passed"}, "a check's name is missing"), ({"pull_request": "7"}, "pull_request is its address"),
    ({"changed_files": "src"}, "changed_files isn't a list"), ({"transcript": []}, "a result has no transcript"),
    ({"summary": "x" * 5000}, "4,000 is the most"),
])
def test_a_result_that_isnt_one_is_turned_down_and_the_task_goes_on(lens, tmp_path, changes, says):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    with pytest.raises(HandoffError) as error:
        lens.handoffs.finish("split-parser", session, {**RESULT, **changes})
    assert says in str(error.value) and lens.handoffs.get("split-parser").state == RUNNING


def test_the_change_keeps_its_lines_lined_up_as_git_gave_them():
    stat = "\n src/demo/lexer.py  | 2 ++\n src/demo/parser.py | 6 ++++--\n 2 files changed, 6 insertions(+), 2 deletions(-)\n"
    assert Result.parse({**RESULT, "diff": stat}).diff == stat.strip("\n")
    assert Result.parse({**RESULT, "diff": "   "}).diff == "" and Result.parse(RESULT).diff == RESULT["diff"]


def test_only_the_session_that_does_it_speaks_for_it(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    lens.handoffs.dispatch("split-parser")
    for tries in (lambda: lens.handoffs.ask("split-parser", "another", "Which?"),
                  lambda: lens.handoffs.finish("split-parser", "another", RESULT),
                  lambda: lens.handoffs.finish("split-parser", "", RESULT),
                  lambda: lens.handoffs.fail("split-parser", "another", "gone")):
        with pytest.raises(HandoffError, match="isn't the one doing"):
            tries()
    with pytest.raises(HandoffError, match="No task called other"):
        lens.handoffs.dispatch("other")


# Never twice -----------------------------------------------------------------------------------------


def test_the_same_brief_again_is_the_same_task_however_it_stands(lens, tmp_path):
    first, _ = lens.handoffs.submit(brief(tmp_path))
    again, new = lens.handoffs.submit(brief(tmp_path))
    assert not new and again.goal_id == first.goal_id
    session = lens.handoffs.dispatch("split-parser").session_id
    assert lens.handoffs.dispatch("split-parser").session_id == session
    again, new = lens.handoffs.submit(brief(tmp_path))
    assert not new and (again.state, again.session_id) == (RUNNING, session) and len(lens.launched) == 1
    with pytest.raises(HandoffError, match="already handed over, with another objective, criteria"):
        lens.handoffs.submit(brief(tmp_path, objective="Split the lexer.", criteria=["It's split"]))
    lens.handoffs.submit(brief(tmp_path, "split-lexer"))
    assert [h.brief.task_id for h in lens.handoffs.all()] == ["split-parser", "split-lexer"]
    assert len(lens.board.goals) == 2


def test_of_several_that_claim_a_task_at_once_one_starts_it(tmp_path):
    lenses = [Agentlens(tmp_path) for _ in range(6)]  # six agentlenses, over the same files
    lenses[0].handoffs.submit(brief(tmp_path))
    ready, said = threading.Barrier(len(lenses)), []

    def claim(lens):
        ready.wait()
        said.append(lens.handoffs.dispatch("split-parser").session_id)

    threads = [threading.Thread(target=claim, args=(lens,)) for lens in lenses]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert len(said) == 6 and len(set(said)) == 1  # all were told of the one session
    assert sum(len(lens.launched) for lens in lenses) == 1


def test_several_handing_over_at_once_lose_none(tmp_path):
    lenses = [Agentlens(tmp_path) for _ in range(5)]
    threads = [threading.Thread(target=lambda n=n, lens=lens: lens.handoffs.submit(brief(tmp_path, f"task-{n % 3}")))
               for n, lens in enumerate(lenses)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(h.brief.task_id for h in lenses[0].handoffs.all()) == ["task-0", "task-1", "task-2"]


def test_agentlens_restarted_while_its_done_goes_on_with_the_same_session(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    assert not after.launched and after.handoffs.get("split-parser").state == RUNNING
    goal, task = after.bring_back(session)  # its pane is back, paused
    assert task.session_id == session and after.handoffs.dispatch("split-parser").session_id == session
    after.handoffs.retry("split-parser")
    assert after.sent == [(session, CARRY_ON)] and not after.launched
    after.handoffs.retry("split-parser")  # it's at work now: nothing to do
    assert len(after.sent) == 1
    assert after.handoffs.finish("split-parser", session, RESULT).state == REVIEW


def test_a_restart_whose_pane_didnt_come_back_opens_that_session_not_another(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    after.handoffs.retry("split-parser")
    assert [(s, more) for s, _, more in after.launched] == [(session, CARRY_ON)]


def test_agentlens_gone_between_keeping_the_session_and_starting_it(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))

    def power_cut(*a):
        raise KeyboardInterrupt

    lens.handoffs.launch = power_cut
    with pytest.raises(KeyboardInterrupt):
        lens.handoffs.dispatch("split-parser")
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    kept = after.handoffs.get("split-parser")
    assert kept.state == RUNNING and kept.session_id
    assert after.handoffs.dispatch("split-parser").session_id == kept.session_id and not after.launched
    after.handoffs.retry("split-parser")  # under the id it was given, so if it did start, it's that one
    assert [s for s, *_ in after.launched] == [kept.session_id]


def test_an_answer_given_while_its_session_isnt_open_is_there_when_its_back(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    lens.handoffs.ask("split-parser", session, "Which name?")
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    assert after.handoffs.retry("split-parser").state == BLOCKED and not after.launched  # it waits on the answer
    assert after.handoffs.reply("split-parser", 1, "Lexer.").state == RUNNING
    assert not after.sent and not after.handoffs.get("split-parser").questions[0].delivered
    after.handoffs.retry("split-parser")
    assert [(s, more) for s, _, more in after.launched] == [(session, "You asked: Which name?\n\nThe answer: Lexer.")]
    assert after.handoffs.get("split-parser").questions[0].delivered
    after.handoffs.reply("split-parser", 1, "Lexer.")
    assert not after.sent  # once


def test_another_agentlens_that_cant_open_its_session_leaves_it_as_it_stands(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    other = Agentlens(tmp_path)
    other.opens = False  # the first has it open, at work
    before = (tmp_path / "handoffs.json").read_bytes()
    with pytest.raises(HandoffError, match="If it's open in a terminal or another agentlens, it goes on there"):
        other.handoffs.retry("split-parser")
    assert (tmp_path / "handoffs.json").read_bytes() == before
    assert lens.handoffs.finish("split-parser", session, RESULT).state == REVIEW


def test_one_that_failed_gets_a_new_session_on_the_program_it_had(tmp_path):
    lens = Agentlens(tmp_path, can=("claude", "other"))
    lens.handoffs.submit(brief(tmp_path, runtime="other"))
    first = lens.handoffs.dispatch("split-parser").session_id
    failed = lens.handoffs.fail("split-parser", first, "Its program crashed")
    assert (failed.state, failed.why) == (FAILED, "Its program crashed") and on_board(lens, failed)[2]
    lens.can = {"claude"}
    blocked = lens.handoffs.retry("split-parser")
    assert (blocked.state, blocked.why) == (BLOCKED, "other can't do tasks here.")  # never another instead
    assert on_board(lens, blocked) == (coordinator_mod.PLANNED, "", False)
    lens.can = {"claude", "other"}
    again = lens.handoffs.retry("split-parser")
    assert (again.state, again.runtime, again.earlier_sessions) == (RUNNING, "other", [first])
    assert again.session_id != first and len(lens.launched) == 2
    with pytest.raises(HandoffError, match="gone to another session since"):
        lens.handoffs.finish("split-parser", first, RESULT)


def test_a_result_that_comes_after_its_cancelled_is_kept_and_changes_nothing(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    cancelled = lens.handoffs.cancel("split-parser", "not needed any more")
    assert (cancelled.state, cancelled.why) == (CANCELLED, "not needed any more")
    assert lens.stopped == ["pane-1"] and lens.panes  # its turn stopped; the session is yours
    late = lens.handoffs.finish("split-parser", session, RESULT)
    assert late.state == CANCELLED and late.result is None and late.late.summary == "The parser is split."
    for tries in (lambda: lens.handoffs.ask("split-parser", session, "Still?"),
                  lambda: lens.handoffs.reply("split-parser", 1, "No."), lambda: lens.handoffs.accept("split-parser"),
                  lambda: lens.handoffs.retry("split-parser")):
        with pytest.raises(HandoffError, match="cancelled"):
            tries()
    assert lens.handoffs.dispatch("split-parser").state == CANCELLED and len(lens.launched) == 1
    assert lens.handoffs.submit(brief(tmp_path))[0].state == CANCELLED
    assert lens.handoffs.cancel("split-parser").why == "not needed any more"


# Who does it, and when it can't start -------------------------------------------------------------------


def test_the_program_is_settled_when_it_starts_and_the_one_that_hands_over_can_do_it(tmp_path):
    lens = Agentlens(tmp_path, can=("claude", "other"))
    lens.handoffs.submit(brief(tmp_path))
    assert lens.handoffs.get("split-parser").runtime == ""  # not said, so not settled
    assert lens.handoffs.dispatch("split-parser").runtime == "claude"
    lens.handoffs.default = lambda: "other"  # the default changed since
    assert lens.handoffs.retry("split-parser").runtime == "claude"
    lens.handoffs.submit(brief(tmp_path, "same-both-ways", role="claude", runtime="claude"))
    assert lens.handoffs.dispatch("same-both-ways").runtime == "claude"
    assert lens.handoffs.get("split-parser").brief.runtime == ""  # what was asked for is kept as it was


def test_one_that_cant_start_says_why_and_can_once_thats_put_right(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path, "nobody", runtime="codex"))
    assert lens.handoffs.dispatch("nobody").why == "codex can't do tasks here."
    lens.handoffs.submit(brief(tmp_path, "nowhere", repository=str(tmp_path / "gone")))
    nowhere = lens.handoffs.dispatch("nowhere")
    assert nowhere.state == BLOCKED and "There's no folder" in nowhere.why
    (tmp_path / "gone").mkdir()
    assert lens.handoffs.dispatch("nowhere").state == RUNNING
    lens.opens = False
    lens.handoffs.submit(brief(tmp_path, "unopened"))
    unopened = lens.handoffs.dispatch("unopened")
    assert (unopened.state, unopened.session_id) == (BLOCKED, "") and "couldn't open a session" in unopened.why
    lens.opens = True
    assert lens.handoffs.dispatch("unopened").state == RUNNING and lens.handoffs.get("unopened").why == ""


def test_no_more_start_at_once_than_the_coordinator_allows(lens, tmp_path):
    for n in range(coordinator_mod.AT_ONCE + 1):
        lens.handoffs.submit(brief(tmp_path, f"task-{n}"))
        last = lens.handoffs.dispatch(f"task-{n}")
    assert last.state == QUEUED and "the most at once" in last.why and len(lens.launched) == coordinator_mod.AT_ONCE
    lens.handoffs.finish("task-0", lens.handoffs.get("task-0").session_id, RESULT)
    lens.handoffs.accept("task-0")
    lens.used = 0.9
    assert "90% of the five-hour window" in lens.handoffs.dispatch(last.brief.task_id).why
    lens.used = 0.1
    assert lens.handoffs.dispatch(last.brief.task_id).state == RUNNING


# Its files -------------------------------------------------------------------------------------------------


def test_turned_on_with_nothing_handed_over_makes_no_file(lens, tmp_path):
    lens.handoffs.settle()
    assert lens.handoffs.all() == [] and list(tmp_path.iterdir()) == []


def test_goals_from_before_load_and_stay_as_they_were(tmp_path):
    before = [{"id": "old", "cwd": "D:/work/demo", "space": "demo", "mode": "plan", "lead_session_id": "lead-1",
               "tasks": [{"id": 1, "title": "Parser", "brief": "Split it.", "after": [], "status": "running",
                          "session_id": "s-1", "report": "", "in_a_row": 2, "waiting_on_lead": True}],
               "started": 1, "planned_at": "2026-10-20T09:00:00+00:00", "done": False, "asking": "Which?"}]
    file = tmp_path / "goals.json"
    file.write_text(json.dumps(before), encoding="utf-8")
    whole = [coordinator_mod._row(goal) for goal in coordinator_mod.load(file).values()]
    lens = Agentlens(tmp_path)
    lens.handoffs.settle()
    assert json.loads(file.read_text(encoding="utf-8")) == before  # not even written
    lens.handoffs.submit(brief(tmp_path))
    lens.handoffs.dispatch("split-parser")
    kept = json.loads(file.read_text(encoding="utf-8"))
    assert kept[:1] == whole and len(kept) == 2
    # What an agentlens from before this reads a goal with: the fields it knows, and no others, else it drops it.
    assert set(kept[1]) == {"id", "cwd", "space", "mode", "lead_session_id", "tasks", "started", "planned_at", "done",
                            "asking", "card", "finished", "title", "summary", "reviewed"}
    assert set(kept[1]["tasks"][0]) == {"id", "title", "brief", "after", "status", "session_id", "report", "in_a_row",
                                        "waiting_on_lead", "debate", "rounds_left", "held", "agreed"}
    assert kept[1]["tasks"][0]["status"] in ("planned", "running", "done")


def test_a_board_that_lost_its_task_gets_it_back_as_the_handoff_has_it(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    (tmp_path / "goals.json").unlink()  # or another agentlens saved its own over it
    after = Agentlens(tmp_path)
    assert not after.board.goals
    after.handoffs.settle()
    handoff = after.handoffs.get("split-parser")
    assert on_board(after, handoff) == (coordinator_mod.RUNNING, session, False) and not after.launched


def test_a_file_of_a_newer_agentlens_or_broken_is_never_written_over(lens, tmp_path):
    file = tmp_path / "handoffs.json"
    for text, says in (('{"version": 2, "handoffs": []}', "from another version"), ("{", "isn't a list of handoffs"),
                       ("[]", "isn't a list of handoffs")):
        file.write_text(text, encoding="utf-8")
        for tries in (lens.handoffs.settle, lambda: lens.handoffs.submit(brief(tmp_path))):
            with pytest.raises(HandoffError, match=says):
                tries()
        assert file.read_text(encoding="utf-8") == text
    assert not lens.board.goals


def test_one_it_cant_read_is_left_in_the_file_as_it_is(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    file = tmp_path / "handoffs.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    odd = {**data["handoffs"][0], "state": "paused", "brief": {**data["handoffs"][0]["brief"], "task_id": "odd"}}
    file.write_text(json.dumps({**data, "handoffs": [odd, *data["handoffs"]]}), encoding="utf-8")
    assert [h.brief.task_id for h in lens.handoffs.all()] == ["split-parser"]
    lens.handoffs.dispatch("split-parser")
    assert odd in json.loads(file.read_text(encoding="utf-8"))["handoffs"]
    with pytest.raises(HandoffError, match="odd was handed over to a newer agentlens"):  # so it isn't done twice
        lens.handoffs.submit(brief(tmp_path, "odd"))


def test_what_is_kept_is_the_task_and_no_conversation(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    session = lens.handoffs.dispatch("split-parser").session_id
    lens.handoffs.finish("split-parser", session, RESULT)
    (row,) = json.loads((tmp_path / "handoffs.json").read_text(encoding="utf-8"))["handoffs"]
    assert set(row) == {"brief", "goal_id", "state", "why", "runtime", "session_id", "earlier_sessions", "questions",
                        "result", "late", "submitted", "changed", "caller", "picked", "chosen_by", "turns", "last_turn",
                        "go_ahead"}
    assert handoffs_mod.TEXT_CHARS <= 4000


# In the app ---------------------------------------------------------------------------------------------------


class Claude(FakeClaude):
    """A stand-in for Claude Code that goes by the id it's started with, and ends each turn with a line."""

    @property
    def session_id(self):
        return self.options.resume or self.options.session_id

    async def connect(self):
        await self.queue.put(SystemMessage("init", {"session_id": self.session_id}))

    async def _play(self, steps):
        await self.queue.put(text("Looking into it."))
        if not self.scripts.get("slow"):
            await self.queue.put(ResultMessage("success", 10, 10, False, 1, self.session_id, total_cost_usd=0.01))


@pytest.fixture
def repo(tmp_path):
    """Where the app's tasks are done: in a repository."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def app_with(projects, scripts=None, **settings):
    from agentlens.tui import AgentlensApp

    started = []

    def factory(options):
        started.append(Claude(options, scripts or {}))
        return started[-1]

    path = config_mod.config_path()
    if not path.exists():
        config_mod.save(config_mod.Config(path=path, usage_minutes=0, cli_path="claude", **settings))
    app = AgentlensApp(provider=lambda: [], root=projects, interval=60)
    app.client_factory = factory
    return app, started


def drive(app, steps):
    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause(0.1)
            await steps(pilot)
    asyncio.run(go())


def test_off_as_it_is_until_you_turn_it_on_nothing_is_made_or_taken(projects, isolated_home):
    assert config_mod.Config().handoffs is False and config_mod.parse({"coordinator": True}).handoffs is False
    assert config_mod.parse({"handoffs": True}).handoffs is True
    app, started = app_with(projects, coordinator=True, autopilot="autonomous", decision_cards=True)
    goal = app.coordinator.new_goal(str(isolated_home), "demo", "plan", "An old goal")
    before = (isolated_home / "goals.json").read_bytes()

    async def steps(pilot):
        assert app.handoffs is None

    drive(app, steps)
    assert not list(isolated_home.glob("*handoffs*")) and not started
    assert (isolated_home / "goals.json").read_bytes() == before and goal.id


def test_it_isnt_in_an_export_and_an_import_cant_turn_it_on(tmp_path):
    exported = settings_file.export(config_mod.Config(handoffs=True), tmp_path / "export.yaml")
    said = exported.read_text(encoding="utf-8")
    assert "handoffs" not in said
    exported.write_text(said.replace("settings:", "settings:\n  handoffs: true", 1), encoding="utf-8")
    assert "handoffs" not in settings_file.read(exported).changes(config_mod.Config())


def test_a_task_handed_over_gets_one_session_that_comes_back_as_the_same_after_a_restart(projects, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)], autopilot="autonomous",
                            default_mode="acceptEdits", coordinator=True, goals_not_sessions=True)
    kept = {}

    async def first(pilot):
        app.handoffs.submit(brief(repo))
        await pilot.pause(0.1)
        assert not started  # a brief coming in starts nothing
        handoff = app.handoffs.dispatch("split-parser")
        kept["session"] = handoff.session_id
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)  # its turn's end is yours: autopilot doesn't answer it
        assert started[0].options.session_id == worker.session_id == handoff.session_id
        assert started[0].options.permission_mode == "acceptEdits" and worker.cwd == str(repo)
        assert started[0].sent[0].startswith("Split the parser from the CLI.") and started[0].sent[0].endswith(HANDOFF_NOTE)
        assert worker.events[0].tag == HANDOFF and feed.SENDERS[HANDOFF][0] == "Handed over"
        assert coordinator_mod.said_by_it(started[0].sent[0]) == (HANDOFF, handoff.brief.message())
        assert app.coordinator.label(worker.key) == "handed over · split-parser"
        assert app.goal_views() == [] and app.on_wall(worker.key)  # no coordinator's entry, nor hidden as a goal's task
        assert app.handoffs.dispatch("split-parser").session_id == handoff.session_id and len(app.driven) == 1
        await until(pilot, lambda: config_mod.load().driven_sessions)

    drive(app, first)
    write_jsonl(projects / "repo" / f"{kept['session']}.jsonl",
                common([human(0, "Split it"), replied(1)], kept["session"], cwd=str(repo)))
    app, started = app_with(projects)

    async def after(pilot):
        (worker,) = app.driven.values()
        assert worker.state == PAUSED and app.coordinator.label(worker.key) == "handed over · split-parser"
        assert app.handoffs.submit(brief(repo))[1] is False and not started
        assert app.handoffs.dispatch("split-parser").session_id == kept["session"] and not started
        app.handoffs.retry("split-parser")
        await until(pilot, lambda: started and started[0].sent)
        assert started[0].options.resume == kept["session"] and started[0].sent[0].startswith(CARRY_ON)
        assert list(app.driven.values()) == [worker]

    drive(app, after)


def test_a_session_whose_pane_you_closed_is_opened_again_not_a_second(projects, repo, tmp_path):
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)])

    async def steps(pilot):
        app.handoffs.submit(brief(tmp_path))
        session = app.handoffs.dispatch("split-parser").session_id
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)
        write_jsonl(projects / "repo" / f"{session}.jsonl", common([human(0), replied(1)], session, cwd=str(tmp_path)))
        app._close_driven(worker)
        await until(pilot, lambda: not app.driven)
        assert app.handoffs.get("split-parser").state == RUNNING
        app.handoffs.retry("split-parser")
        await until(pilot, lambda: len(started) == 2 and started[1].sent)
        assert started[1].options.resume == session

    drive(app, steps)


def test_a_session_open_somewhere_else_isnt_opened_here_too(projects, repo, tmp_path):
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)])

    async def steps(pilot):
        handoff, _ = app.handoffs.submit(brief(tmp_path))
        session = app.handoffs.dispatch("split-parser").session_id
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)
        app._close_driven(worker)
        await until(pilot, lambda: not app.driven)
        app._monitored = [LiveSession("w", session, "repo", "", "interactive", WORKING, None, "")]
        with pytest.raises(HandoffError, match="couldn't be opened here"):
            app.handoffs.retry("split-parser")
        assert len(started) == 1 and not app.driven and app.handoffs.get("split-parser").state == RUNNING

    drive(app, steps)


def test_cancelling_stops_its_turn_and_leaves_its_session_with_you(projects, repo, tmp_path):
    app, started = app_with(projects, {"slow": True}, handoffs=True, handoff_projects=[str(tmp_path)])
    stopped = []

    async def steps(pilot):
        app.handoffs.submit(brief(tmp_path))
        app.handoffs.dispatch("split-parser")
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WORKING and started[0].sent)

        async def interrupt():
            stopped.append(True)

        worker.interrupt = interrupt
        app.handoffs.cancel("split-parser")
        await until(pilot, lambda: stopped)
        assert worker.key in app.driven

    drive(app, steps)


def test_turned_off_its_sessions_are_yours_and_back_on_nothing_starts(projects, repo, tmp_path, isolated_home):
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)])

    async def steps(pilot):
        app.handoffs.submit(brief(tmp_path))
        app.handoffs.submit(brief(tmp_path, "queued"))
        app.handoffs.dispatch("split-parser")
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)
        file = isolated_home / "handoffs.json"
        before = file.read_bytes()
        app.change_setting("handoffs", False)
        await pilot.pause(0.1)
        assert app.handoffs is None and list(app.driven.values()) == [worker] and file.read_bytes() == before
        app.change_setting("handoffs", True)
        await pilot.pause(0.2)
        assert [(h.brief.task_id, h.state) for h in app.handoffs.all()] == [("split-parser", RUNNING), ("queued", QUEUED)]
        assert len(started) == 1 and file.read_bytes() == before

    drive(app, steps)
    app, started = app_with(projects)  # nor does agentlens starting

    async def again(pilot):
        assert app.handoffs.get("queued").state == QUEUED and not started

    drive(app, again)


def border(app, key):
    """A pane's bottom border, as it reads."""
    return Text.from_markup(app.query_one(f"#s-{key}", tui_mod.SessionPane).border_subtitle).plain


def test_turned_off_its_session_shows_as_yours_not_a_coordinators_and_after_a_restart_too(projects, tmp_path):
    """Off, agentlens no longer reads which goals are handed over. Its goal has no lead all the same: so no task of a
    coordinator's on its border, no coordinator in the spaces list, and on the wall with goals, not sessions on."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)], coordinator=True,
                            goals_not_sessions=True)
    kept = {}

    async def first(pilot):
        app.handoffs.submit(brief(repo))
        kept["session"] = app.handoffs.dispatch("split-parser").session_id
        (worker,) = app.driven.values()
        await until(pilot, lambda: worker.state == WAITING)
        app.action_refresh()
        await pilot.pause(0.1)
        assert border(app, worker.key).endswith(" · handed over · split-parser")
        app.change_setting("handoffs", False)
        app.action_refresh()
        await pilot.pause(0.1)
        assert app.coordinator.label(worker.key) == "" and "coordinator" not in border(app, worker.key)
        assert app.goal_views() == [] and app.on_wall(worker.key, tui_mod.ALL)
        await until(pilot, lambda: config_mod.load().driven_sessions)

    drive(app, first)
    write_jsonl(projects / "repo" / f"{kept['session']}.jsonl",
                common([human(0, "Split it"), replied(1)], kept["session"], cwd=str(repo)))
    app, started = app_with(projects)

    async def after(pilot):
        (worker,) = app.driven.values()
        assert worker.state == PAUSED and not app.config.handoffs and not started
        assert app.coordinator.label(worker.key) == "" and "coordinator" not in border(app, worker.key)
        assert app.goal_views() == [] and app.on_wall(worker.key, tui_mod.ALL)

    drive(app, after)


def test_a_file_it_cant_read_says_so_and_the_wall_opens(projects, isolated_home):
    app, _ = app_with(projects, handoffs=True)
    file = isolated_home / "handoffs.json"
    file.write_text('{"version": 9, "handoffs": []}', encoding="utf-8")

    async def steps(pilot):
        assert any(n.title == "Can't read the tasks handed over" for n in app._notifications)
        with pytest.raises(HandoffError, match="another version"):
            app.handoffs.submit(brief(isolated_home))

    drive(app, steps)
    assert json.loads(file.read_text(encoding="utf-8"))["version"] == 9


def test_codex_cant_do_one_unless_agentlens_runs_its_sessions_and_is_never_swapped_for_another(projects, repo, tmp_path):
    app, started = app_with(projects, handoffs=True, handoff_projects=[str(tmp_path)])

    async def steps(pilot):
        app.handoffs.submit(brief(tmp_path, runtime="codex"))
        handoff = app.handoffs.dispatch("split-parser")
        assert (handoff.state, handoff.runtime) == (BLOCKED, "")
        assert handoff.why.startswith("Codex can't do a task here. agentlens only reads Codex's sessions.")
        assert not started and not app.driven

    drive(app, steps)
