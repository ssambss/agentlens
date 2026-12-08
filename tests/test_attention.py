"""The attention log and its measures (M): what's recorded as sessions run, how it's counted, the screen
and its marks. No real CLI; git only in a temporary repo of the test's own."""

import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage
from conftest import plain
from test_autopilot import by_autopilot, fake_check
from test_driver import app_with_session, done, make, settle, started, text, until
from test_keys import footer_keys

from agentlens import attention, tui as tui_mod
from agentlens.attention import (ANSWERED, APPROVED, COMMIT, CORRECTED, DELIVERED, MARKED, NEEDS, OPEN, PILOT, RING,
                                 SAID)
from agentlens.autopilot import Decision
from agentlens.driver import APPROVAL, WAITING, WORKING
from agentlens.tui_attention import AttentionScreen, delivering, duration, summary, table

T0 = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)  # a Wednesday
DAY = (T0 - timedelta(hours=1), T0 + timedelta(hours=23))


def ev(kind, minutes=0.0, run="r1", **fields):
    return {"at": T0 + timedelta(minutes=minutes), "kind": kind, "run": run, **fields}


def kinds(events, *wanted):
    return [e for e in events if e["kind"] in wanted]


# Counting -----------------------------------------------------------------------------------------

def test_open_time_joins_the_beats_and_counts_two_launches_at_once_once():
    beat = attention.BEAT_SECONDS / 60
    events = [ev(OPEN, 0), ev(OPEN, beat), ev(OPEN, 2 * beat),  # 10 minutes open
              ev(OPEN, 2 * beat + 60), ev(OPEN, 3 * beat + 60),  # asleep an hour between: not open then
              ev(OPEN, 0, run="r2"), ev(OPEN, beat, run="r2")]  # another launch at the same time
    m = attention.measure(events, *DAY)
    assert m.open_seconds == 3 * attention.BEAT_SECONDS
    # Up to the last beat of a past launch, and for this one up to now.
    now = T0 + timedelta(minutes=2)
    assert attention.measure([ev(OPEN, 0, run=attention.RUN)], *DAY, now=now).open_seconds == 120


def test_interruptions_are_rings_per_hour_open_and_a_batch_is_one():
    beat = attention.BEAT_SECONDS / 60
    events = [ev(OPEN, i * beat) for i in range(13)]  # an hour
    events += [ev(RING, 5, sessions=["d-a"], how="bell"), ev(RING, 7, sessions=["d-b"], how="bell"),
               ev(RING, 9, sessions=["d-a", "d-b", "d-c"], how="batch")]
    m = attention.measure(events, *DAY)
    assert (m.rings, m.per_hour) == (3, 3.0)
    assert attention.measure([ev(RING, 5)], *DAY).per_hour is None  # never open long enough to say


def test_lines_of_a_kind_it_no_longer_writes_are_skipped_and_the_rest_still_count():
    """Assume and flag wrote "assumed" and "assumption-changed" lines; a log from then measures as it would without."""
    events = [ev(RING, 5, sessions=["d-a"], how="bell"), ev(PILOT, 6, ref="p"),
              ev("assumed", 7, ref="a", what="kept the cache in memory"), ev("assumption-changed", 8, ref="a")]
    m = attention.measure(events, *DAY)
    assert (m.rings, m.piloted) == (1, 1)
    assert not hasattr(m, "assumed") and not hasattr(attention, "assumed")
    shown = plain(table(events, T0 + timedelta(hours=1)))  # M's table, with those lines in the log
    assert "Assumptions" not in shown and "Interruptions" in shown


def test_response_time_is_from_when_it_asked_to_your_first_answer():
    asked = lambda minutes: (T0 + timedelta(minutes=minutes)).isoformat()  # noqa: E731
    events = [ev(NEEDS, 0, session="d-a"), ev(ANSWERED, 1, session="d-a", asked=asked(0), waited=60),
              ev(NEEDS, 2, session="d-b"), ev(ANSWERED, 12, session="d-b", asked=asked(2), waited=600),
              ev(NEEDS, 3, session="d-a"), ev(ANSWERED, 5, session="d-a", asked=asked(3), waited=120),
              ev(NEEDS, 20, session="d-c")]  # not answered yet
    m = attention.measure(events, *DAY)
    assert (m.asked, len(m.waits), m.median_wait, m.slowest_wait) == (4, 3, 120, 600)
    # Asked yesterday and answered today counts yesterday: when batched, from when it was asked.
    late = [ev(NEEDS, -24 * 60), ev(ANSWERED, 5, asked=asked(-24 * 60), waited=86_700)]
    assert attention.measure(late, *DAY).waits == []


def test_autopilot_corrections_are_counted_each_way_and_once_an_answer():
    answered = (T0 + timedelta(minutes=1)).isoformat()
    events = [ev(PILOT, 1, ref="a1"), ev(PILOT, 2, ref="a2"), ev(PILOT, 3, ref="a3"), ev(PILOT, 4, ref="a4"),
              ev(CORRECTED, 1.5, ref="a1", how="wrote", answered=answered),
              ev(CORRECTED, 1.6, ref="a1", how="stopped", answered=answered),
              ev(CORRECTED, 2.5, ref="a2", how="stopped", answered=(T0 + timedelta(minutes=2)).isoformat()),
              ev(MARKED, 9, ref="a3", **{"as": "wrong"}, on=True, answered=(T0 + timedelta(minutes=3)).isoformat()),
              ev(MARKED, 9, ref="a4", **{"as": "wrong"}, on=True, answered=(T0 + timedelta(minutes=4)).isoformat()),
              ev(MARKED, 10, ref="a4", **{"as": "wrong"}, on=False, answered=(T0 + timedelta(minutes=4)).isoformat())]
    m = attention.measure(events, *DAY)
    assert (m.piloted, m.stopped, m.wrote, m.wrong, m.corrected) == (4, 2, 1, 1, 3)
    # A correction counts with its answer: tomorrow's mark on today's answer is today's.
    tomorrow = (DAY[1], DAY[1] + timedelta(days=1))
    assert attention.measure(events, *tomorrow).wrong == 0


def test_an_approval_is_reverted_when_git_says_so_unless_you_marked_otherwise():
    events = [ev(APPROVED, 0, id="p1"), ev(APPROVED, 1, id="p2"), ev(APPROVED, 2, id="p3"),
              ev(attention.REVERTED, 50, ref="p1", by="abc1234"), ev(attention.REVERTED, 50, ref="p2", by="def5678"),
              ev(MARKED, 60, ref="p2", **{"as": "reverted"}, on=False),  # not really: you said so
              ev(MARKED, 60, ref="p3", **{"as": "reverted"}, on=True)]  # reverted some way git doesn't show
    m = attention.measure(events, *DAY)
    assert (m.approvals, m.reverted) == (3, 2)


def test_the_periods_are_the_last_7_days_and_the_7_before_whatever_day_it_is():
    for now in (T0, T0 + timedelta(days=5, hours=3)):  # a Wednesday, a Monday
        (last, l0, l1), (before, b0, b1) = attention.periods(now)
        assert (last, before) == ("Last 7 days", "7 days before")
        assert l1 == now and b1 == l0 and (l1 - l0) == (b1 - b0) == timedelta(days=7)


def test_an_approvals_commits_are_those_up_to_your_next_message_or_its_next_approval():
    events = [ev(APPROVED, 0, session="d-a", id="plan", how="plan", cwd="R"),
              ev(COMMIT, 1, session="d-a", sha="aaaaaaa", subject="One", repo="R"),
              ev(COMMIT, 1, session="d-b", sha="bbbbbbb", subject="Elsewhere", repo="R"),  # another session's
              ev(COMMIT, 2, session="d-a", sha="ccccccc", subject="Two", repo="R"),
              ev(SAID, 3, session="d-a"),  # your next message: what comes after is that one's
              ev(COMMIT, 4, session="d-a", sha="ddddddd", subject="Unasked", repo="R"),
              # A go-ahead to deliver is recorded at its turn's end, timed at the message that started it.
              ev(SAID, 5, session="d-a"), ev(APPROVED, 5, session="d-a", id="go", how="deliver", cwd="R"),
              ev(COMMIT, 6, session="d-a", sha="eeeeeee", subject="Three", repo="R"),
              ev(DELIVERED, 7, session="d-a", ranges=["aaaaaaa..eeeeeee"], repo="R")]
    found = {a.id: a for a in attention.approvals(sorted(events, key=lambda e: e["at"]))}
    assert [sha for sha, _, _ in found["plan"].commits] == ["aaaaaaa", "ccccccc"]
    assert [sha for sha, _, _ in found["go"].commits] == ["eeeeeee"]
    assert found["go"].ranges == [("aaaaaaa..eeeeeee", "R")]


def test_the_log_is_kept_whole_lines_and_cut_back_to_the_last_weeks(isolated_home, monkeypatch):
    attention.record(OPEN, at=T0 - timedelta(days=40))
    attention.ring(["d-a"], at=T0)
    attention.record(OPEN, at=T0 + timedelta(minutes=1))
    lines = attention.log_path().read_text(encoding="utf-8").splitlines()
    assert all(line.startswith(attention.LINE_START) for line in lines) and json.loads(lines[1])["sessions"] == ["d-a"]
    assert [e["kind"] for e in attention.load()] == [OPEN, RING, OPEN]
    monkeypatch.setattr(attention, "TRIM_BYTES", 10)
    attention.record(OPEN, at=T0 + timedelta(minutes=2))
    # Past the limit even so: the newest half of the last KEEP_DAYS days.
    assert [e["at"] for e in attention.load()] == [T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)]
    monkeypatch.setattr(attention, "TRIM_BYTES", 200)  # three of these lines are more, two well under
    attention.log_path().unlink()
    for at in (T0 - timedelta(days=40), T0 - timedelta(days=10), T0):
        attention.record(OPEN, at=at)
    assert [e["at"] for e in attention.load()] == [T0 - timedelta(days=10), T0]  # the last KEEP_DAYS days


# Finding reverts ------------------------------------------------------------------------------------

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "commit.gpgsign", "false")
    return folder


def commit(repo, name, subject):
    (repo / name).write_text(subject, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", subject)
    return git(repo, "rev-parse", "--short", "HEAD")


def test_reverts_are_found_by_the_sha_reverted_or_a_rebased_commits_subject(isolated_home, repo):
    now = datetime.now(timezone.utc)
    commit(repo, "a.txt", "Start")
    first = commit(repo, "b.txt", "The parser keeps comments")
    second = commit(repo, "c.txt", "The wall shows the time")
    kept = commit(repo, "d.txt", "Nothing reverts this")
    git(repo, "revert", "--no-edit", first)
    # A rebase gives a commit a new sha: its revert names that one, and only the subject is the same.
    git(repo, "checkout", "-q", "-b", "rebased", second + "~1")
    git(repo, "cherry-pick", second)
    git(repo, "revert", "--no-edit", "HEAD")
    git(repo, "checkout", "-q", "main")
    for ref, (sha, subject) in {"p1": (first, "The parser keeps comments"),
                                "p2": (second, "The wall shows the time"),
                                "p3": (kept, "Nothing reverts this")}.items():
        attention.record(APPROVED, "d-" + ref, at=now - timedelta(hours=1), id=ref, how="plan", cwd=str(repo))
        attention.record(COMMIT, "d-" + ref, at=now - timedelta(minutes=50), sha=sha, subject=subject, repo=str(repo))
    found = attention.find_reverts(attention.load(), now)
    assert sorted(e["ref"] for e in found) == ["p1", "p2"]
    assert attention.find_reverts(attention.load(), now) == []  # found once, and kept
    assert attention.measure(attention.load(), now - timedelta(days=1), now + timedelta(days=1)).reverted == 2


def test_a_delivery_reverted_is_found_through_the_range_it_took(isolated_home, repo):
    now = datetime.now(timezone.utc)
    base = commit(repo, "a.txt", "Start")
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "b.txt", "Delivered then regretted")
    tip = commit(repo, "c.txt", "Delivered and kept")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "work")
    git(repo, "revert", "--no-edit", "HEAD~1")
    attention.record(APPROVED, "d-a", at=now - timedelta(hours=1), id="go", how="deliver", cwd=str(repo))
    attention.record(DELIVERED, "d-a", at=now - timedelta(minutes=59), ranges=[f"{base}..{tip}"], repo=str(repo))
    assert [e["ref"] for e in attention.find_reverts(attention.load(), now)] == ["go"]


# What a session records -------------------------------------------------------------------------------

def bash(call, command):
    return AssistantMessage([ToolUseBlock(call, "Bash", {"command": command})], "claude-opus-5-5")


def output(call, said, is_error=False):
    return UserMessage([ToolResultBlock(call, said, is_error=is_error)])


def test_a_session_records_when_it_needs_you_and_your_first_answer(isolated_home):
    async def go():
        d, _ = make({"hi": [text("Which one?"), done()], "the first": [text("Done."), done()]})
        await d.start("hi")
        await settle(lambda: d.state == WAITING and d.events[-1].text == "Which one?")
        await asyncio.sleep(0.05)
        await d.send("the first")
        await settle(lambda: d.state == WAITING and d.events[-1].text == "Done.")
        await d.close()
    asyncio.run(go())
    events = attention.load()
    # Ready as it started isn't needing you; the turn that ended is, until you answered it.
    assert [e["state"] for e in kinds(events, NEEDS)] == [WAITING, WAITING]
    [answer] = kinds(events, ANSWERED)
    assert answer["waited"] >= 0.05 and len(kinds(events, SAID)) == 2


def test_stopping_or_writing_to_autopilots_turn_corrects_its_answer(isolated_home):
    decide, _ = fake_check(Decision("go on", "Claude asked whether to go on"))
    scripts = {"go": [text("Next?"), done()],
               by_autopilot("go on"): [("pause", 0.3), text("Went on."), done()],
               "not that way": [text("Changed course."), done()]}

    async def go():
        d, _ = make(scripts, autopilot="balanced", decide=decide)
        await d.start("go")
        await settle(lambda: d.state == WORKING and d.events[-1].text == "go on")
        await d.send("not that way")  # while its turn runs
        await d.interrupt()
        await settle(lambda: d.state != WORKING, steps=500)
        await d.close()
    asyncio.run(go())
    events = attention.load()
    [pilot] = kinds(events, PILOT)
    assert sorted(e["how"] for e in kinds(events, CORRECTED)) == ["stopped", "wrote"]
    assert {e["ref"] for e in kinds(events, CORRECTED)} == {pilot["ref"]}
    m = attention.measure(events, pilot["at"] - timedelta(hours=1), pilot["at"] + timedelta(hours=1))
    assert (m.piloted, m.stopped, m.wrote, m.corrected) == (1, 1, 1, 1)


def test_a_plan_you_approve_and_a_go_ahead_to_deliver_are_approvals_with_their_commits(isolated_home):
    plan = {"plan": "## Split the parser"}
    scripts = {"split it": [("ask", "ExitPlanMode", plan), bash("c1", "git add -A && git commit -m 'Split'"),
                            output("c1", "[split 1a2b3c4] The parser is split in two\n 2 files changed"),
                            text("Committed. Shall I merge it?"), done()],
               "yes, merge": [bash("c2", "git merge --ff-only split"),
                              output("c2", "Updating 70fc49b..1a2b3c4\nFast-forward"), text("Merged."), done()]}

    async def go():
        d, _ = make(scripts)
        await d.start("split it")
        await settle(lambda: d.state == APPROVAL)
        d.approve_plan()
        await settle(lambda: d.state == WAITING and d.events[-1].text == "Committed. Shall I merge it?")
        await d.send("yes, merge")
        await settle(lambda: d.state == WAITING and d.events[-1].text == "Merged.")
        await d.close()
    asyncio.run(go())
    events = attention.load()
    assert [(e["how"], e["by"]) for e in kinds(events, APPROVED)] == [("plan", "you"), ("deliver", "you")]
    [plan_approval, go_ahead] = attention.approvals(events)
    assert plan_approval.commits == [("1a2b3c4", "The parser is split in two", "D:/work/demo")]
    assert go_ahead.ranges == [("70fc49b..1a2b3c4", "D:/work/demo")]
    assert go_ahead.event["what"] == "git merge --ff-only split"


def test_a_failed_push_and_a_turn_claude_started_itself_are_no_go_ahead(isolated_home):
    d, _ = make({})
    d.handle(bash("c1", "git push origin main"))  # nobody's message started this turn
    d.handle(output("c1", "To github.com:x/y\n   70fc49b..1a2b3c4  main -> main"))
    d.attention.sent("", T0, busy=False)
    d.handle(bash("c2", "git push"))
    d.handle(output("c2", "rejected", is_error=True))
    assert kinds(attention.load(), APPROVED) == []


# The screens ------------------------------------------------------------------------------------------

def head(screen):
    """The measures screen above its list of approvals, as it reads."""
    return plain(screen.query_one("#attention-head").content)


def row(table, label):
    """A measure's values in the table (T), by column: the last 7 days, the 7 before."""
    line = next(ln for ln in table.splitlines() if ln.startswith(label))
    return line[len(label):].split()


def said(summary, topic):
    """A line of the summary, the topic left off, its wrapping joined."""
    lines = summary.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(topic))
    end = next((i for i in range(start + 1, len(lines)) if not lines[i].startswith(" ")), len(lines))
    return " ".join(" ".join(lines[start:end])[len(topic):].split())


async def details(pilot):
    """T: every measure and approval."""
    await pilot.press("t")
    await pilot.pause(0.1)


def test_x_in_d_marks_an_answer_wrong_and_m_counts_it(projects, tmp_path, isolated_home):
    app, folder, _ = app_with_session(projects, tmp_path, {
        "go": [text("Fixed parser.py. Should I go on with cli.py?"), done()],
        by_autopilot("Yes, go on."): [text("All fixed."), done()]})
    app.decide, _ = fake_check(Decision("Yes, go on.", "Claude asked whether to go on with cli.py"),
                               Decision("", "Claude fixed all of it"))

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            app.config.autopilot = "balanced"
            await started(app, pilot, folder, "go")
            await until(pilot, lambda: len(app.pilot_log) == 2)
            await pilot.press("D")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.AutopilotScreen))
            await pilot.press("x")
            await pilot.pause(0.1)
            answers = app.screen.query_one("#pilot-answers")
            assert "✗ you marked this wrong" in answers.get_option_at_index(0).prompt.plain
            assert "x marks the answer you're on wrong" in app.screen.query_one("#pilot-head").content.plain
            await pilot.press("escape", "M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen))
            assert said(head(app.screen), "Autopilot").startswith("it answered 1 turn for you, and you corrected 1")
            await details(pilot)
            table = head(app.screen)
            assert row(table, "Autopilot answered")[:2] == ["1", "0"]
            assert row(table, "  you marked it wrong")[:2] == ["1", "0"]
            assert row(table, "  you stopped its turn")[:2] == ["0", "0"]
            assert "Kept on this PC only" in table
            await pilot.press("escape", "D", "x")  # taken back
            await pilot.pause(0.1)
            assert "marked this wrong" not in app.screen.query_one("#pilot-answers").get_option_at_index(0).prompt.plain
            await pilot.press("escape", "M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen))
            assert "you corrected none" in said(head(app.screen), "Autopilot")

    asyncio.run(go())


def test_m_lists_the_approvals_and_x_marks_one_reverted(projects, tmp_path, isolated_home):
    now = datetime.now(timezone.utc)
    attention.record(APPROVED, "d-a", at=now - timedelta(minutes=5), id="p1", how="plan", by="you",
                     title="Split the parser", where="agentlens", cwd=str(tmp_path))
    attention.record(COMMIT, "d-a", at=now - timedelta(minutes=4), sha="1a2b3c4", subject="Split", repo=str(tmp_path))
    app, _, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen) and not app.screen.checking)
            # The summary lists only the approvals reverted: none yet.
            listing = app.screen.query_one("#attention-approvals")
            assert not listing.display and "x" not in footer_keys(app).values()
            assert said(head(app.screen), "Approvals") == "1 plan, option or push approved, none reverted since"
            await details(pilot)  # every approval
            assert listing.display and listing.border_title == "Approvals, newest first"
            shown = listing.get_option_at_index(0).prompt.plain
            assert "You approved a plan" in shown and "Split the parser" in shown and "1 commit" in shown
            assert not shown.startswith("✗") and row(head(app.screen), "Approvals")[:2] == ["1", "0"]
            assert row(head(app.screen), "  reverted")[:2] == ["0", "0"]
            await pilot.press("x")
            await pilot.pause(0.1)
            assert listing.get_option_at_index(0).prompt.plain.startswith("✗")
            assert "you marked it reverted" in listing.get_option_at_index(0).prompt.plain
            assert row(head(app.screen), "  reverted")[:2] == ["1", "0"]
            await details(pilot)  # back to the summary, which lists it now
            assert listing.display and listing.border_title == "Reverted approvals, newest first"
            assert "Split the parser" in listing.get_option_at_index(0).prompt.plain
            assert said(head(app.screen), "Approvals") == "1 plan, option or push approved, 1 reverted since"
            await pilot.press("x")  # it wasn't, after all
            await pilot.pause(0.1)
            assert not listing.display and said(head(app.screen), "Approvals").endswith("none reverted since")

    asyncio.run(go())


def test_enter_on_an_approval_opens_its_session_if_its_still_open(projects, tmp_path, isolated_home):
    app, folder, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            driven = await started(app, pilot, folder)
            now = datetime.now(timezone.utc)
            for ref, key, title, minutes in (("gone", "d-gone", "Closed since", 9),
                                             ("here", driven.key, "Still open", 5)):
                attention.record(APPROVED, key, at=now - timedelta(minutes=minutes), id=ref, how="plan", by="you",
                                 title=title, cwd=str(tmp_path))
                attention.record(attention.REVERTED, key, ref=ref, by="abc1234")
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen) and not app.screen.checking)
            await pilot.press("down", "enter")  # the older one, in a session closed since
            await pilot.pause(0.1)
            assert isinstance(app.screen, AttentionScreen)
            assert any(n.title == "Closed since" and "isn't open here now" in n.message for n in app._notifications)
            await pilot.press("up", "enter")
            await until(pilot, lambda: isinstance(app.screen, tui_mod.ZoomScreen))
            assert app.screen.session_id == driven.key

    asyncio.run(go())


def test_each_measure_says_what_it_counts_beside_it():
    shown = plain(table([], T0))
    assert shown.splitlines()[0].split() == ["Last", "7", "days", "7", "days", "before", "What", "it", "counts"]
    labels = ["Open", "Interruptions", "  an hour", "Response time, median", "  slowest", "  answered",
              "Autopilot answered", "  you stopped its turn", "  you wrote while it ran", "  you marked it wrong",
              "Approvals", "  reverted"]
    for label in labels:
        assert len(row(shown, label)) > 2, label  # two weeks' values, then words saying what it counts
    counts = lambda label: " ".join(row(shown, label)[2:])  # noqa: E731
    assert "a batch is one" in counts("Interruptions") and "not while your PC slept" in counts("Open")
    assert "went on without you" in counts("  answered")


def beats(start_minutes, hours_open):
    """agentlens open that long from then: its lines, one a beat."""
    beat = attention.BEAT_SECONDS / 60
    return [ev(OPEN, start_minutes + i * beat) for i in range(int(hours_open * 60 / beat) + 1)]


def test_the_summary_compares_the_last_7_days_with_the_7_before_and_says_which_way():
    week = 7 * 24 * 60  # in minutes
    now = T0 + timedelta(minutes=2 * week)
    asked = lambda minutes: (T0 + timedelta(minutes=minutes)).isoformat()  # noqa: E731
    events = beats(60, 2) + beats(week + 60, 2)  # two hours open each week
    events += [ev(RING, 70 + i) for i in range(8)] + [ev(RING, week + 70 + i) for i in range(2)]  # 4, then 1 an hour
    events += [ev(ANSWERED, 100 + i, asked=asked(90), waited=600) for i in range(3)]
    events += [ev(ANSWERED, week + 100 + i, asked=asked(week + 90), waited=w) for i, w in enumerate((60, 120, 180))]
    events += [ev(PILOT, 110, ref="a"), ev(PILOT, 111, ref="b")]
    events += [ev(PILOT, week + 110 + i, ref=f"p{i}") for i in range(4)]
    events += [ev(CORRECTED, week + 112, ref="p0", how="stopped", answered=asked(week + 110))]
    events += [ev(APPROVED, 120, id="o1")] + [ev(APPROVED, week + 120 + i, id=f"n{i}") for i in range(3)]
    events += [ev(attention.REVERTED, week + 200, ref="n1", by="abc1234")]
    shown = plain(summary(events, now))
    assert "too little to compare" not in shown
    assert said(shown, "Calls") == ("agentlens called you 1.0 times an hour it was open (2 in 2.0 h), less often than "
                                    "the 7 days before (4.0)")
    assert said(shown, "Your answers") == ("you answered sessions that needed you in 2m 00s, the median of 3, faster "
                                           "than the 7 days before (10m 00s)")
    assert said(shown, "Autopilot") == ("it answered 4 turns for you, and you corrected 1; the 7 days before, 0 of 2 "
                                        "D lists its answers")
    assert said(shown, "Approvals") == ("3 plans, options or pushes approved, 1 reverted since; the 7 days before, "
                                        "0 of 1")
    # Within a fifth of the week before reads as about the same; checking for reverts says so.
    events += [ev(RING, week + 80 + i) for i in range(5)] + [ev(ANSWERED, week + 105, asked=asked(week + 90),
                                                                waited=w) for w in (590, 600, 610, 620)]
    shown = plain(summary(events, now, checking=True))
    assert "about as often as the 7 days before (4.0)" in said(shown, "Calls")
    assert "about as fast as the 7 days before" in said(shown, "Your answers")
    assert said(shown, "Approvals").endswith("looking for reverts in your repos…")


def test_with_too_little_to_go_on_the_summary_says_so_rather_than_show_a_number():
    now = T0 + timedelta(hours=1)
    asked = (T0 + timedelta(minutes=10)).isoformat()
    events = beats(0, 0.1) + [ev(NEEDS, 10), ev(ANSWERED, 12, asked=asked, waited=120)]
    shown = plain(summary(events, now))
    assert shown.splitlines()[0].strip() == ("agentlens was open 0 min the 7 days before: too little to compare "
                                             "with yet.")
    assert said(shown, "Calls") == ("agentlens was open 5 min in the last 7 days: too little to say how often it "
                                    "calls you")
    assert said(shown, "Your answers") == ("a session needed you 1 time and you answered 1: too few to say how fast "
                                           "you answer")
    assert said(shown, "Autopilot") == "it didn't answer for you in the last 7 days"
    assert said(shown, "Approvals") == "none in the last 7 days"
    assert said(plain(summary([], now)), "Your answers") == "no session needed you in the last 7 days"


def test_m_says_what_its_list_is_and_whose_each_approval_was(projects, tmp_path, isolated_home):
    """The list is the approvals, not autopilot's answers; each says who gave it, in which session, and what it let
    through: the option picked, or of a delivering command only its pushes and merges."""
    now = datetime.now(timezone.utc)
    attention.record(APPROVED, "d-a", at=now - timedelta(minutes=9), id="d1", how="decision", by="you",
                     what="Keep it", title="Permission prompts", where="agentlens", cwd=str(tmp_path))
    attention.record(APPROVED, "d-b", at=now - timedelta(minutes=5), id="g1", how="deliver", by="coordinator",
                     what="git rebase attention-load 2>&1 | tail -1 && cd ../attention-load && "
                          "git merge --ff-only card-layout 2>&1 | tail -1 && git log --oneline -1",
                     title="Clearer decision cards", where="card-layout · agentlens", cwd=str(tmp_path))
    app, _, _ = app_with_session(projects, tmp_path)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen) and not app.screen.checking)
            assert "t shows every measure and every approval" in head(app.screen)
            await details(pilot)
            about = " ".join(head(app.screen).split())
            assert "Approvals of the last 14 days" in about and "from you, autopilot or the coordinator" in about
            assert "Autopilot's other answers are in D" in about and "t goes back to the summary" in about
            assert "x marks the one you're on reverted, or not" in about
            listing = app.screen.query_one("#attention-approvals")
            assert "Approvals" in str(listing.border_title)
            go_ahead, picked = (listing.get_option_at_index(i).prompt.plain for i in (0, 1))
            assert "The coordinator gave the go-ahead to deliver  in Clearer decision cards" in go_ahead
            assert "ran: git merge --ff-only card-layout" in go_ahead and "rebase" not in go_ahead
            assert "You picked an option on a decision card  in Permission prompts" in picked
            assert "picked: Keep it" in picked

    asyncio.run(go())


def test_of_a_delivering_command_only_its_pushes_and_merges_show():
    assert delivering("git merge --ff-only quiet && git push origin main 2>&1 | tail -3 && git log -1") == \
        "git merge --ff-only quiet; git push origin main"
    assert delivering("cd ../x; git -C ../y push > /dev/null") == "git -C ../y push"
    assert delivering("gh pr create --fill") == "gh pr create --fill"
    assert delivering("git status && git log --oneline -1 && git rebas") == \
        "git status && git log --oneline -1 && git rebas"  # cut short when recorded: the whole of it


def test_a_ring_for_a_session_agentlens_runs_is_an_interruption(projects, tmp_path, isolated_home):
    app, folder, _ = app_with_session(projects, tmp_path, {"slow": [("pause", 0.5), text("Done."), done()]})
    app.bell = lambda: None

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            slow = await started(app, pilot, folder, "slow")
            other = await started(app, pilot, folder)  # where you are when the slow one ends its turn
            app._focus_key(other.key)
            await until(pilot, lambda: slow.state == WAITING and slow.events[-1].text == "Done.")
            await until(pilot, lambda: slow.key in app._alerts)
            [rang] = kinds(attention.load(), RING)
            assert rang["sessions"] == [slow.key] and rang["how"] == "bell"
            assert kinds(attention.load(), OPEN)  # agentlens is open: counted from its launch
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, AttentionScreen))
            assert "too little to say how often it calls you" in said(head(app.screen), "Calls")  # open for seconds
            await details(pilot)
            assert row(head(app.screen), "Interruptions")[:2] == ["1", "0"]

    asyncio.run(go())


def test_durations_read_short():
    assert [duration(s) for s in (None, 42, 200, 3 * 3600 + 5 * 60)] == ["-", "42s", "3m 20s", "3h 05m"]
