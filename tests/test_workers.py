"""Who does a task handed over, what stops for you on the way, and how it's answered, reviewed and tried again. The
record is agentlens's own and its sessions are stand-ins; the app, with a stand-in for Claude Code, is in
test_workers_app. Every task, issue and path here is made up."""

import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from test_handoffs import RESULT, Agentlens, brief

from agentlens import config as config_mod
from agentlens import coordinator as coordinator_mod
from agentlens import handoff_cards, providers, tasks, workers
from agentlens import handoffs as handoffs_mod
from agentlens.handoffs import (
    BLOCKED, CALLER, CANCELLED, CARRY_ON, DONE, IN_ITS_SESSION, QUEUED, REVIEW, REVIEWED, RUNNING, USER, HandoffError,
    UsersToAnswer,
)
from agentlens.workers import BRIEF, DEFAULT, PICKED, PROJECT, Driver

# A Codex that agentlens could run: what its adapter would say once it has one.
CAPABLE = replace(providers.PROVIDERS["codex"], can=providers.PROVIDERS["codex"].can | set(workers.NEEDS))


@pytest.fixture
def lens(tmp_path):
    return Agentlens(tmp_path, can=("claude", "codex"))


# Which program does it ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("picked, asked, project, says", [
    ("", None, "", ("claude", DEFAULT)), ("", None, "codex", ("codex", PROJECT)),
    ("", "claude", "codex", ("claude", BRIEF)), ("", "codex", "", ("codex", BRIEF)),
    ("codex", "claude", "", ("codex", PICKED)), ("claude", "codex", "codex", ("claude", PICKED))])
def test_the_task_says_first_then_its_project_then_your_default(lens, tmp_path, picked, asked, project, says):
    lens.project = project
    handoff, _ = lens.handoffs.submit(brief(tmp_path, runtime=asked))
    lens.handoffs.pick("split-parser", picked)
    choice = lens.handoffs.choice(handoff.brief, lens.handoffs.get("split-parser"))
    assert (choice.runtime, choice.by, choice.in_the_way) == (*says, "")
    handoff = lens.handoffs.dispatch("split-parser")
    assert (handoff.runtime, handoff.chosen_by) == says and lens.runtimes == [says[0]]


def test_your_pick_for_a_task_is_for_that_one_and_taken_back_its_as_before(lens, tmp_path):
    lens.can = {"claude"}
    for task_id in ("split-parser", "split-lexer"):
        lens.handoffs.submit(brief(tmp_path, task_id, runtime="codex"))
        assert lens.handoffs.dispatch(task_id).state == BLOCKED
    assert lens.handoffs.pick("split-parser", "claude").state == BLOCKED  # picking starts nothing
    assert lens.handoffs.dispatch("split-parser").runtime == "claude"
    assert lens.handoffs.choice(lens.handoffs.get("split-lexer").brief).runtime == "codex"
    with pytest.raises(HandoffError, match="has a session in claude already, and a task never has two"):
        lens.handoffs.pick("split-parser", "codex")
    lens.handoffs.fail("split-parser", lens.handoffs.get("split-parser").session_id, "It got stuck.")
    handoff = lens.handoffs.pick("split-parser", "")  # it only had that program as you'd picked it
    assert (handoff.picked, handoff.runtime) == ("", "")
    assert lens.handoffs.choice(handoff.brief, handoff) == workers.Choice("codex", BRIEF, "codex can't do tasks here.")
    assert lens.handoffs.retry("split-parser").state == BLOCKED and lens.runtimes == ["claude"]


def test_a_task_keeps_its_program_whatever_your_settings_say_later(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path))
    first = lens.handoffs.dispatch("split-parser").session_id
    lens.default, lens.project = "codex", "codex"
    lens.handoffs.fail("split-parser", first, "It got stuck.")
    assert lens.handoffs.retry("split-parser").session_id != first
    assert lens.runtimes == ["claude", "claude"]
    lens.handoffs.submit(brief(tmp_path, "split-lexer"))
    assert lens.handoffs.dispatch("split-lexer").runtime == "codex"


def test_the_nearest_project_says_for_what_is_in_it(tmp_path):
    parts = tmp_path / "demo" / "parts"
    parts.mkdir(parents=True)
    picked = {str(tmp_path): "other", str(tmp_path / "demo"): "codex", "demo": "relative", str(parts / "a"): "deeper"}
    assert tasks.preferred(parts, picked) == "codex"
    assert tasks.preferred(tmp_path / "demo-2", picked) == "other"
    assert tasks.preferred(tmp_path.parent, picked) == "" == tasks.preferred(parts, {})


def test_what_the_settings_file_may_have_for_who_does_them():
    cfg = config_mod.parse({})
    assert (cfg.handoff_worker, cfg.handoff_workers) == ("claude", {})  # one program does it all, with nothing set
    cfg = config_mod.parse({"handoff_worker": " Codex ", "handoff_workers": {"D:/work/demo": "CLAUDE", "D:/b": 3, "": "x"}})
    assert (cfg.handoff_worker, cfg.handoff_workers) == ("codex", {"D:/work/demo": "claude"})
    cfg = config_mod.parse({"handoff_worker": ["codex"], "handoff_workers": ["codex"]})
    assert (cfg.handoff_worker, cfg.handoff_workers) == ("claude", {})


# One that can't ----------------------------------------------------------------------------------------------


def test_a_program_agentlens_only_reads_cant_do_a_task_and_one_given_what_it_takes_can(monkeypatch):
    drivers = {"claude": Driver(lambda *a: "pane"), "codex": Driver(lambda *a: "pane")}
    assert workers.cannot("claude", drivers) == ""
    assert workers.cannot("codex", drivers) == ("Codex can't do a task here. agentlens only reads Codex's sessions. Start "
                                                "or continue one in Codex. Or have agentlens run them, under Other programs in the "
                                                "settings.")  # though it has a driver
    assert workers.cannot("codex", drivers, lambda program: program == "codex") == ""
    assert workers.cannot("gemini", drivers) == "agentlens doesn't know a program called gemini, only claude, codex."
    for missing in workers.NEEDS:
        monkeypatch.setitem(providers.PROVIDERS, "codex", replace(CAPABLE, can=CAPABLE.can - {missing}))
        assert workers.cannot("codex", drivers).startswith("Codex can't do a task here. ")
    monkeypatch.setitem(providers.PROVIDERS, "codex", CAPABLE)
    assert workers.cannot("codex", drivers) == ""
    assert "agentlens has no way to run one" in workers.cannot("codex", {"claude": drivers["claude"]})
    assert workers.cannot("codex", {"codex": Driver(lambda *a: "pane", lambda: "It's signed out.")}) == "It's signed out."


def test_one_that_cant_waits_for_you_and_never_goes_to_another(lens, tmp_path):
    lens.can = {"claude"}
    lens.handoffs.submit(brief(tmp_path, runtime="codex"))
    for _ in range(2):
        handoff = lens.handoffs.dispatch("split-parser")
        assert (handoff.state, handoff.why, handoff.runtime) == (BLOCKED, "codex can't do tasks here.", "")
        assert lens.handoffs.waiting_on(handoff) == USER
    lens.can = {"claude", "codex"}
    lens.handoffs.tick()
    assert not lens.launched  # nor does it start by itself once it could: you try it again
    assert lens.handoffs.retry("split-parser").state == RUNNING and lens.runtimes == ["codex"]


def test_the_checkout_and_the_role_are_looked_at_before_it_starts(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path, "own", role="Worker"))
    assert "that's what whoever does the task is to it" in lens.handoffs.dispatch("own").why
    lens.handoffs.submit(brief(tmp_path))
    lens.wrong = "It isn't the checkout."
    assert lens.handoffs.dispatch("split-parser").why == "It isn't the checkout."
    assert not lens.launched
    lens.wrong = ""
    assert lens.handoffs.retry("split-parser").state == RUNNING


def test_the_checkout_is_a_repository_in_a_project_thats_listed_still(tmp_path):
    repo = tmp_path / "repo"
    (repo / "parts").mkdir(parents=True)
    made = handoffs_mod.Brief.parse(brief(repo / "parts"))
    assert "isn't in a git repository" in tasks.wrong_checkout(made, [str(repo)])
    (repo / ".git").write_text("gitdir: elsewhere", encoding="utf-8")  # as a worktree has it
    assert tasks.wrong_checkout(made, [str(repo)]) == ""
    assert "isn't in a project agentlens takes tasks for any more" in tasks.wrong_checkout(made, [])


def test_a_session_that_couldnt_be_opened_leaves_the_task_to_start_afresh(lens, tmp_path):
    lens.opens = False
    lens.handoffs.submit(brief(tmp_path))
    handoff = lens.handoffs.dispatch("split-parser")
    assert (handoff.state, handoff.session_id, handoff.runtime) == (BLOCKED, "", "")
    lens.opens, lens.default = True, "codex"
    assert lens.handoffs.retry("split-parser").runtime == "codex"


def test_one_that_waited_for_room_starts_once_there_is_some(lens, tmp_path):
    ids = [f"task-{n}" for n in range(coordinator_mod.AT_ONCE + 1)]
    for task_id in ids:
        lens.handoffs.submit(brief(tmp_path, task_id))
        lens.handoffs.dispatch(task_id)
    last = lens.handoffs.get(ids[-1])
    assert last.state == QUEUED and "the most at once" in last.why and lens.handoffs.waiting_on(last) == ""
    lens.handoffs.tick()
    assert len(lens.launched) == coordinator_mod.AT_ONCE
    lens.handoffs.cancel(ids[0])
    lens.handoffs.tick()
    assert lens.handoffs.get(ids[-1]).state == RUNNING and len(lens.launched) == coordinator_mod.AT_ONCE + 1
    lens.handoffs.tick()
    assert len(lens.launched) == coordinator_mod.AT_ONCE + 1


def test_one_that_waited_for_room_as_agentlens_closed_is_yours_to_start(lens, tmp_path):
    lens.used = 0.95
    lens.handoffs.submit(brief(tmp_path))
    assert lens.handoffs.dispatch("split-parser").state == QUEUED
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    after.handoffs.tick()
    assert not after.launched and after.handoffs.waiting_on(after.handoffs.get("split-parser")) == USER


# What's asked of whom --------------------------------------------------------------------------------------


def started(lens, tmp_path):
    lens.handoffs.submit(brief(tmp_path), caller="codex")
    return lens.handoffs.dispatch("split-parser").session_id


def test_a_question_for_you_is_yours_whatever_the_program_says(lens, tmp_path):
    session = started(lens, tmp_path)
    asked = lens.handoffs.ask("split-parser", session, "Drop Windows too?", for_user=True, options=["Drop it", "Keep it"])
    assert lens.handoffs.waiting_on(lens.handoffs.get("split-parser")) == USER
    said = tasks.answer({"op": "reply", "task_id": "split-parser", "number": 1, "text": "Drop it"}, lens.handoffs,
                        [str(tmp_path)])
    assert said["error"]["code"] == tasks.FOR_USER and "the user's to answer, in agentlens" in said["error"]["message"]
    with pytest.raises(UsersToAnswer):
        lens.handoffs.reply("split-parser", asked.number, "Drop it")
    assert not lens.sent and lens.handoffs.get("split-parser").state == BLOCKED
    handoff = lens.handoffs.reply("split-parser", 1, "Keep it", by=USER)
    assert handoff.state == RUNNING and lens.sent == [
        (session, "You asked: Drop Windows too?\n\nThe user's answer: Keep it")]
    said = tasks.answer({"op": "status", "task_id": "split-parser"}, lens.handoffs, [str(tmp_path)])["task"]["questions"]
    assert (said[0]["for_user"], said[0]["options"], said[0]["replied_by"]) == (True, ["Drop it", "Keep it"], USER)


def test_a_question_for_whoever_handed_it_over_is_theirs_and_you_can_answer_it_too(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Which name?")
    lens.handoffs.ask("split-parser", session, "And drop the old one?", for_user=True)
    assert lens.handoffs.waiting_on(lens.handoffs.get("split-parser")) == CALLER
    lens.handoffs.reply("split-parser", 1, "Lexer.", by=USER)
    assert lens.handoffs.waiting_on(lens.handoffs.get("split-parser")) == USER
    with pytest.raises(UsersToAnswer):
        lens.handoffs.reply("split-parser", 2, "Yes.")
    assert [q.replied_by for q in lens.handoffs.get("split-parser").questions] == [USER, ""]


def test_both_kinds_of_answer_given_while_it_was_closed_come_each_as_whose_it_is(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Which name?")
    lens.handoffs.ask("split-parser", session, "Drop the old one?", for_user=True)
    said = []
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    after.handoffs.reply("split-parser", 1, "Lexer.")
    after.handoffs.reply("split-parser", 2, "Yes.", by=USER)
    assert not after.sent
    after.bring_back(session)
    after.handoffs.send = lambda key, text, by: said.append((by, text)) or True
    after.handoffs.hear("split-parser")
    assert said == [(CALLER, "You asked: Which name?\n\nThe answer: Lexer."),
                    (USER, "You asked: Drop the old one?\n\nThe user's answer: Yes.")]
    after.handoffs.hear("split-parser")
    assert len(said) == 2  # once


def test_what_you_wrote_in_its_session_answers_what_it_had_asked_by_then(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Which name?")
    wrote = datetime.now(timezone.utc) + timedelta(seconds=1)
    handoff = lens.handoffs.answered_there("split-parser", wrote)
    assert handoff.state == RUNNING and (handoff.questions[0].reply, handoff.questions[0].replied_by) == (
        IN_ITS_SESSION, USER)
    assert not lens.sent  # it has that already
    lens.handoffs.ask("split-parser", session, "And this?")
    assert lens.handoffs.answered_there("split-parser", wrote - timedelta(minutes=1)).state == BLOCKED  # asked since


# What comes of it --------------------------------------------------------------------------------------------


def test_sent_back_it_goes_on_in_the_same_session_and_reports_again(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.finish("split-parser", session, RESULT)
    handoff = lens.handoffs.send_back("split-parser", "Add a test for the old name.")
    assert (handoff.state, handoff.session_id) == (RUNNING, session) and len(lens.launched) == 1
    assert lens.sent == [(session, "The user looked at your result, and wants more: Add a test for the old name.")]
    assert [(q.text, q.reply, q.replied_by) for q in handoff.questions] == [
        (REVIEWED, "Add a test for the old name.", USER)]
    with pytest.raises(HandoffError, match="it has no result to send back"):
        lens.handoffs.send_back("split-parser", "More.")
    assert lens.handoffs.finish("split-parser", session, {**RESULT, "summary": "Tested too."}).state == REVIEW
    assert lens.handoffs.accept("split-parser").result.summary == "Tested too."


def test_a_program_can_read_a_result_and_has_no_way_to_accept_it(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.finish("split-parser", session, RESULT)
    said = tasks.answer({"op": "result", "task_id": "split-parser"}, lens.handoffs, [str(tmp_path)])
    assert {k: v for k, v in said["result"].items() if k not in ("at", "after_cancelled")} == {
        **RESULT, "criteria": ["The tests pass", "The CLI works as before"], "accepted": False}  # the brief's, unsigned
    assert said["task"]["waiting_on"] == USER and session not in json.dumps(said)
    for op in ("accept", "finish", "dispatch", "retry", "pick", "approve"):
        said = tasks.answer({"op": op, "task_id": "split-parser"}, lens.handoffs, [str(tmp_path)])
        assert said["error"]["code"] == tasks.UNSUPPORTED
    assert lens.handoffs.get("split-parser").state == REVIEW


def test_checking_says_who_would_do_it_and_whats_in_the_way_and_takes_nothing(lens, tmp_path):
    def check(**changes):
        return tasks.answer({"op": "submit", "brief": brief(tmp_path, **changes), "check": True}, lens.handoffs,
                            [str(tmp_path)])

    said = check()
    assert said["check"]["selection"] == {"program": "claude", "from": DEFAULT, "in_the_way": ""}
    assert tasks.describe(said) == ("Nothing was handed over. split-parser would be done by: claude (the user's "
                                    "default).\nNothing is in the way.")
    lens.can = {"claude"}
    said = check(runtime="codex")
    assert said["check"]["selection"] == {"program": "codex", "from": BRIEF, "in_the_way": "codex can't do tasks here."}
    assert "In the way: codex can't do tasks here." in tasks.describe(said)
    assert check(objective=None)["error"]["code"] == tasks.BAD_BRIEF
    assert not (tmp_path / "handoffs.json").exists() and not lens.launched
    started(lens, tmp_path)
    assert check()["check"]["handed_over"] and "handed over already" in tasks.describe(check())


# What's always yours to allow ----------------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "git push", "git push --force origin main", "git -C ../demo push", "git -c push.default=current push",
    "GIT_DIR=x git push", "cd demo && git add . && git commit -m 'x' && git push", "git --no-pager push origin HEAD",
    '"C:/Git/bin/git.exe" push', "git merge feature", "git checkout main; git merge --ff-only feature",
    "git -C 'D:/my work' merge feature", "gh pr create --fill", "gh pr merge 7 --squash", "gh -R example/demo pr merge 7",
    "gh pr ready 7", "gh pr close 7", "gh api -X POST repos/example/demo/pulls",
    "gh api repos/example/demo/pulls -f title=x", "gh release create v1", "glab mr create", "npm publish",
    "docker push example/demo", "docker buildx build --push .", "yarn npm publish", "git subtree push --prefix docs a b",
    "git -C D:/work/demo \\\n  push origin", "bash -c 'git push'", "(cd demo; git push)", "git push>log.txt",
    "agentlens task submit brief.json", "python -m agentlens.cli task submit -"])
def test_what_sends_work_out_is_yours_each_time(command):
    assert workers.delivery("Bash", {"command": command}) and workers.delivery("PowerShell", {"command": command})


@pytest.mark.parametrize("command", [
    "git status", "git commit -m 'Split the parser'", "git merge-base HEAD main", "git log --merges", "git fetch origin",
    "git diff --stat origin/main", "gh pr view 7", "gh pr list", "gh api repos/example/demo/pulls", "gh pr diff 7",
    "gh api -X GET repos/example/demo/pulls -f state=open", "npm test", "docker build .", "pytest -k push", "ls pushes",
    "agentlens task status split-parser", "git stash list", "rg 'git' src", "git log --grep push", "git stash push",
    "git commit -m 'Then push it'", "git checkout -b push-notes", "yarn npm info demo"])
def test_what_stays_here_isnt(command):
    assert workers.delivery("Bash", {"command": command}) == ""


def test_a_long_command_is_looked_at_in_no_time():
    for command in ("git " + "-a b --cc=dd " * 20_000, "git log\n" * 20_000, "git -a " * 20_000, 'git -c "' + "a" * 100_000):
        before = time.perf_counter()
        workers.delivery("Bash", {"command": command})
        assert time.perf_counter() - before < 5  # a pattern that tries every split would take hours


def test_other_servers_tools_are_known_by_what_theyre_called():
    for tool in ("mcp__github__create_pull_request", "mcp__github__merge_pull_request", "mcp__github__push_files",
                 "mcp__claude_ai_Linear__save_issue", "mcp__linear__closeIssue", "mcp__gitlab__create_merge_request",
                 "mcp__agentlens__submit_task"):
        assert workers.delivery(tool, {}), tool
    for tool in ("mcp__github__get_pull_request", "mcp__github__list_pull_requests", "mcp__claude_ai_Linear__get_issue",
                 "mcp__linear__list_issues", "mcp__agentlens__report_task", "mcp__agentlens__ask_about_task", "Read", "Edit"):
        assert not workers.delivery(tool, {}), tool
    assert workers.delivery("Bash", None) == workers.delivery("Bash", {"command": 3}) == ""


# The cards of them ----------------------------------------------------------------------------------------------


def card(lens, task_id="split-parser", **given):
    handoff = lens.handoffs.get(task_id)
    given = {"key": lens.handoffs.key(handoff), "programs": ["claude", "codex"], **given}
    return handoff_cards.task_card(handoff, lens.handoffs, **given)


def labels(made):
    return [option.label for option in made.card.options]


def test_one_that_cant_start_is_yours_to_try_give_to_another_or_cancel(lens, tmp_path):
    lens.can = {"claude"}
    lens.handoffs.submit(brief(tmp_path, runtime="codex"), caller="codex")
    lens.handoffs.dispatch("split-parser")
    made = card(lens)
    assert labels(made) == ["Try again", "Have Claude Code do it", "Cancel the task"]
    assert made.card.happened == "codex can't do tasks here."
    assert made.card.sections == [("Done by", ["Codex, its brief asks for it"])]
    assert "ABC-12" in made.card.goal and "handed over by codex" in made.card.goal
    made.picks[1].does(lens.handoffs)
    assert lens.runtimes == ["claude"] and card(lens) is None  # it's at work
    lens.handoffs.fail("split-parser", lens.handoffs.get("split-parser").session_id, "It got stuck.")
    made = card(lens)
    assert labels(made) == ["Try again", "Take back your pick", "Cancel the task"] and "It got stuck." in made.card.happened
    made.picks[1].does(lens.handoffs)
    assert lens.handoffs.get("split-parser").state == BLOCKED and labels(card(lens))[1] == "Have Claude Code do it"
    card(lens).picks[2].does(lens.handoffs)
    assert lens.handoffs.get("split-parser").state == CANCELLED and card(lens) is None


def test_one_left_waiting_is_yours_to_start_and_one_that_starts_by_itself_has_no_card(lens, tmp_path):
    lens.used = 0.95
    lens.handoffs.submit(brief(tmp_path))
    lens.handoffs.dispatch("split-parser")
    assert card(lens) is None
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    made = card(after)
    assert labels(made)[0] == "Start it" and made.card.options[0].leads_to == (
        "a session starts on it in Claude Code, your default")
    made.picks[0].does(after.handoffs)
    assert after.handoffs.get("split-parser").state == RUNNING


def test_a_question_and_a_result_have_their_own_cards(lens, tmp_path):
    session = started(lens, tmp_path)
    lens.handoffs.ask("split-parser", session, "Drop Windows too?", for_user=True, options=["Drop it", "Keep it"])
    made = card(lens)
    assert (made.card.question, labels(made)) == ("Drop Windows too?", ["Drop it", "Keep it"])
    made.picks[1].does(lens.handoffs)
    assert lens.sent[-1][1].endswith("The user's answer: Keep it")
    lens.handoffs.ask("split-parser", session, "Which name?")
    made = card(lens)
    assert made.card.happened.startswith("It asked codex") and labels(made) == []
    made.typed(lens.handoffs, "Lexer.")
    lens.handoffs.finish("split-parser", session, {**RESULT, "changed_files": [f"src/{n}.py" for n in range(30)]})
    made = card(lens)
    sections = dict(made.card.sections)
    assert labels(made) == ["Accept", "Cancel the task"] and made.card.happened == RESULT["summary"]
    assert sections["Pull request"] == [RESULT["pull_request"]] and sections["The change"] == [RESULT["diff"]]
    assert sections["Files changed"][-1] == "and 10 more" and sections["Left open"] == ["Drop the old name?"]
    assert sections["Checks, as it reports them"] == ["pytest: 41 passed"]
    made.picks[0].does(lens.handoffs)
    assert lens.handoffs.get("split-parser").state == DONE and lens.closed == [session] and card(lens) is None


def test_one_whose_session_isnt_at_it_is_yours_to_have_carry_on(lens, tmp_path):
    session = started(lens, tmp_path)
    assert card(lens) is None
    after = Agentlens(tmp_path)
    after.handoffs.settle()
    made = card(after)
    assert labels(made) == ["Carry on", "Cancel the task"] and "isn't open here" in made.card.happened
    after.bring_back(session)
    after.waits["back"] = "Its session is paused."
    made = card(after, paused=True)
    assert "is paused" in made.card.happened
    made.picks[0].does(after.handoffs)
    assert after.sent == [(session, CARRY_ON)] and not after.launched


# What a goal's lead can let through ------------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "git push", "git push origin main", "git push -u origin HEAD", "git push --set-upstream origin worktree-parser",
    "git push origin HEAD:main 2>&1 | tail -5", "git -C ../demo push origin main", 'git -C "D:/my work" push -q origin main',
    "git fetch && git merge --ff-only origin/main && git push origin main", "cd demo && git add . && git commit -m 'x' && git push",
    "git push origin main; if ($?) { git push origin docs }", "git push \\\n  origin main", "git merge feature",
    "git push origin HEAD:refs/for/main", "git push origin HEAD:refs/for/main%topic=parser", "git review", "git review -t parser",
    "gh pr create --fill", 'gh pr create --title "Split it" --body "Two files.\n\n- Read\n- Write"', "gh pr ready 7",
    "glab mr create --fill"])
def test_a_plain_push_merge_or_pull_request_can_go_on_the_leads_word(command):
    assert workers.delivery("Bash", {"command": command}) and workers.plain("Bash", {"command": command})


@pytest.mark.parametrize("command", [
    # a force-push, however it's written
    "git push --force origin main", "git push -f", "git push -uf origin main", "git push origin main --force-with-lease",
    "git push --forc origin main", "git push origin +main", "git push origin 'main' \"--force\"", "git push origin main,--force",
    "git push \\\n --force origin main", "git push origin main && git push --force origin docs", "git push origin $ARGS",
    "git push origin main $(echo --force)", "echo --force | xargs git push origin main", "git push --mirror",
    "git -c remote.origin.mirror=true push", "GIT_CONFIG_COUNT=1 git push",
    # a branch deleted, a tag, a release, something published, or to somewhere else
    "git push origin :main", "git push -d origin main", "git push origin --delete main", "git push --tags", "git push --follow-tags",
    "git push origin v1.2.0", "git push origin tag first", "git push origin HEAD:refs/tags/first", "git push origin 1.2.0",
    "git push origin main:release/2", "git push origin gh-pages", "git push https://example.invalid/demo main",
    "git push origin main && npm publish", "git push origin main && gh release create v1", "npm publish", "docker push example/demo",
    "git push origin HEAD:refs/for/main%submit", "gh pr create --fill --repo example/other", "gh pr create -dR example/other",
    # what may need someone's review, or isn't known to be plain
    "gh pr merge 7 --squash", "gh pr merge 7 --admin", "gh pr close 7", "gh api -X POST repos/example/demo/pulls",
    "glab mr merge 7", "git subtree push --prefix docs a b", "bash -c 'git push'", "git push>log.txt",
    "agentlens task submit brief.json", "git merge feature && git push -f", 'git merge -m "$(git push -f)" feature',
    "git status", "echo hi"])
def test_whatever_else_stays_yours_whoever_leads(command):
    assert not workers.plain("Bash", {"command": command})


def test_only_a_command_can_be_plain():
    assert not workers.plain("mcp__github__create_pull_request", {}) and not workers.plain("Bash", None)
    assert not workers.plain("mcp__shell__push", {"command": "git push"}) and not workers.plain("Bash", {"command": 3})
    for command in ("git push " + "a " * 50_000 + "$", "git push" + " " * 100_000, 'gh pr create -b "' + "a " * 50_000,
                    "git push\n" * 10_000, "git push -C" + " a b" * 30_000):
        before = time.perf_counter()
        workers.plain("Bash", {"command": command})
        assert time.perf_counter() - before < 5
