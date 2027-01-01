"""Upgrading, a release gate: `pytest -m release_gate` passes before a release, as docs/handoffs.md says.

Two people share a checkout, each with agentlens settings of their own from the version before this one, as that
version's own code wrote them (tests/prior_version): the coordinator on, a goal of it under way, three sessions agentlens
ran, a key changed and a session read. Both start this version. One of them turns on tasks handed over and hands one
over. The other doesn't, and nothing changes for them: no prompt, the same keys, no program looked for, nothing new
listening or written, and their goal and sessions as they were. Then the first turns it off again and starts agentlens
again: their goal, sessions and history are as before, and the task that waited for room doesn't start.

A stand-in for Claude Code runs the sessions. No Claude Code, Codex or model is started, and every name and path here is
made up."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from conftest import common, human, write_jsonl
from conftest import text as replied
from test_workers_app import ASK, Try

from agentlens import config as config_mod
from agentlens import coordinator as coordinator_mod
from agentlens import keys as keys_mod
from agentlens import link, read, tasks, workers
from agentlens.adapters import codex as codex_mod
from agentlens.driver import PAUSED, WAITING
from agentlens.handoffs import BLOCKED, QUEUED

pytestmark = pytest.mark.release_gate

PRIOR = Path(__file__).parent / "prior_version"
LEAD, TASK, OWN = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                   "33333333-3333-4333-8333-333333333333")
GOAL = "a1b2c3d4"
# What the version before writes too as it runs: its link for other machines, how long turns took, your plan's usage
# and the attention log.
PRIOR_WRITES = {"link.json", "durations.json", "usage.json", "attention.jsonl"}
NEW = {"wall": "full", "handoff_projects": [], "handoff_worker": "claude", "handoff_workers": {}, "handoff_turns": 0,
       "exchanges": False, "exchange_projects": [], "goal_programs": [], "drive": [], "default_modes": {}, "journey": False, "notice": False, "quiet_alerts": False, "program_paths": {},
       "usage_provider": "claude"}  # and nothing else: the wall's meter stays Claude Code's
GONE = {"new_offers_goal"}  # n offers goals whenever they're on, as it did unless you turned that off


@pytest.fixture
def checkout(tmp_path):
    folder = tmp_path / "shared" / "demo"
    (folder / ".git").mkdir(parents=True)
    return folder


def person(tmp_path, name: str, checkout: Path) -> tuple[Path, Path]:
    """Their agentlens's files from the version before, and their Claude Code's transcripts of those sessions."""
    home, projects = tmp_path / name / ".agentlens", tmp_path / name / "projects"
    home.mkdir(parents=True)
    for file in PRIOR.iterdir():
        (home / file.name).write_text(file.read_text(encoding="utf-8").replace("SHARED-CHECKOUT", checkout.as_posix()),
                                      encoding="utf-8")
    for hours, (session, said) in enumerate([(LEAD, "Split the parser"), (TASK, "Do Parser."), (OWN, "Tidy it")]):
        transcript(projects, session, said, checkout, hours=3 - hours)
    return home, projects


def transcript(projects: Path, session: str, said: str, checkout: Path, hours: float = 0) -> None:
    """Claude Code's transcript of a session in the checkout, from that many hours ago."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours, minutes=5)
    records = common([human(0, said), replied(1, "On it.")], session, cwd=str(checkout))
    for i, record in enumerate(records):
        record["timestamp"] = (since + timedelta(minutes=i)).isoformat().replace("+00:00", "Z")
    write_jsonl(projects / "demo" / f"{session}.jsonl", records)


def files(home: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()}


class Watched:
    """What would be new for someone who hasn't turned anything on: each look for a program, a task's readiness asked,
    a connection a program makes to agentlens for tasks, and the Codex reader made."""

    def __init__(self, monkeypatch):
        self.looked, self.asked, self.connected, self.codex = [], [], [], []
        monkeypatch.setattr(codex_mod, "find_codex", lambda: self.looked.append("codex") or None)
        real_cannot, real_connect = workers.cannot, link.connect_app
        monkeypatch.setattr(workers, "cannot", lambda *a: self.asked.append(a) or real_cannot(*a))
        monkeypatch.setattr(link, "connect_app", lambda *a, **k: self.connected.append(k) or real_connect(*a, **k))

    def nothing(self) -> bool:
        return not (self.looked or self.asked or self.connected or self.codex)


def keys_of(app) -> tuple[dict[str, str], dict[str, str]]:
    """Every key the wall answers to, by what it does, as the hints name them and as Textual has them."""
    return {action: keys_mod.current(action) for action in keys_mod.ACTIONS}, dict(app._keymap)


def start(at: Try, watched: Watched) -> None:
    at.app.reader_factories["codex"] = lambda program: watched.codex.append(program)
    at.app.notify = lambda message, **kw: at.notes.append((kw.get("title", ""), str(message)))  # from the first


async def back(at: Try) -> dict:
    """Once last time's sessions are back, paused, each where it was: by session id, its pane."""
    await at.until(lambda: len(at.app.driven) == 3 and at.app._restored)
    panes = {d.session_id or d.listed_as: d for d in at.app.driven.values()}
    assert set(panes) == {LEAD, TASK, OWN} and at.fakes == []  # none of them started
    assert panes[TASK].state == panes[OWN].state == PAUSED
    goal, task = at.app.coordinator.role(panes[LEAD].key)
    assert (goal.id, task) == (GOAL, None) and at.app.coordinator.role(panes[TASK].key)[1].title == "Parser"
    assert at.app.coordinator.label(panes[LEAD].key) == "coordinator · 1 running · 0/2 done"
    return panes


async def still_usable(at: Try, panes: dict) -> None:
    """A session from before goes on when you type to it, in its own conversation."""
    at.app.composer_submit(panes[OWN].key, "Go on with the README.")
    await at.until(lambda: any(f.options.resume == OWN and f.sent == ["Go on with the README."] for f in at.fakes))


async def history(at: Try) -> list[str]:
    """The sessions History lists, by id."""
    at.app.action_history()

    def read() -> bool:
        status = at.app.screen.query("#history-status") if type(at.app.screen).__name__ == "HistoryScreen" else []
        return bool(status) and not str(status.first().content).startswith("Reading")

    await at.until(read)
    table = at.app.screen.query_one("#history")
    listed = [table.coordinate_to_cell_key((i, 0)).row_key.value for i in range(table.row_count)]
    at.app.pop_screen()
    return listed


def test_upgrading_changes_nothing_for_someone_who_doesnt_turn_tasks_on_and_turned_off_nothing_waits(
        tmp_path, checkout, monkeypatch):
    ana, ana_projects = person(tmp_path, "ana", checkout)
    ben, ben_projects = person(tmp_path, "ben", checkout)
    before = {name: files(home) for name, home in (("ana", ana), ("ben", ben))}

    # Ben starts this version, and turns nothing on.
    monkeypatch.setenv("AGENTLENS_HOME", str(ben))
    watched = Watched(monkeypatch)
    at = Try(ben_projects, checkout, monkeypatch, [], {})
    start(at, watched)

    async def bens():
        panes = await back(at)
        assert at.app.screen_stack[1:] == [] and at.notes == []  # nothing to set up, nothing to read
        assert at.app.handoffs is None and at.app.open_cards() == [] and not at.app.decisions_on()
        assert keys_of(at.app)[0]["usage"] == "u"
        await at.pilot.press("u")  # his own key, as before
        await at.until(lambda: type(at.app.screen).__name__ == "UsageScreen")
        at.app.pop_screen()
        said = at.app.query_one("#summary").content
        assert "task" not in str(said).lower() and "codex" not in str(said).lower()
        with pytest.raises(tasks.TaskError) as off:  # a program that asks gets no answer: agentlens isn't even asked
            tasks.ask("status", "codex", task_id="split-parser")
        assert off.value.code == tasks.OFF and watched.connected == []
        assert at.app._link_tasks({"type": "task", "op": "status", "task_id": "split-parser"})["error"]["code"] == \
            tasks.OFF  # one that reaches it on the connection it has for other machines is turned down
        await still_usable(at, panes)
        assert set(await history(at)) >= {LEAD, TASK, OWN}

    at.run(bens)
    assert watched.nothing()
    after = files(ben)
    assert set(after) - set(before["ben"]) <= PRIOR_WRITES  # as before: no handoffs.json, no lock for it
    assert json.loads(after["goals.json"]) == json.loads(before["ben"]["goals.json"])
    read.ReadSessions(ben / "read.json")  # read marks are kept as before: for the sessions still listed
    saved, prior = yaml.safe_load(after["config.yaml"]), yaml.safe_load(before["ben"]["config.yaml"])
    kept = {k: v for k, v in prior.items() if k not in GONE}
    assert {k: v for k, v in saved.items() if k not in NEW} == kept and {k: saved[k] for k in NEW} == NEW

    # Ana turns tasks on, for the checkout they share, and one is handed over.
    monkeypatch.setenv("AGENTLENS_HOME", str(ana))
    watched = Watched(monkeypatch)
    at = Try(ana_projects, checkout, monkeypatch, [[ASK]], {})
    start(at, watched)
    kept = {}

    async def anas():
        panes = await back(at)
        keys = keys_of(at.app)
        at.app.change_setting("handoff_projects", [str(checkout)])  # as the settings screen does
        at.app.change_setting("handoffs", True)
        assert keys_of(at.app) == keys and watched.looked == [] and watched.codex == []
        await at.ask("submit", brief={**_brief(checkout), "task_id": "split-parser"})
        await at.until(lambda: at.app.handoffs.get("split-parser").state == BLOCKED and at.waits())
        at.app.coordinator.usage = lambda program: 0.95  # the next one waits for room
        await at.ask("submit", brief={**_brief(checkout), "task_id": "next"})
        assert at.app.handoffs.get("next").state == QUEUED and at.app.handoffs.held == {"next"}
        assert at.app.coordinator.label(panes[LEAD].key) == "coordinator · 1 running · 0/2 done"  # her goal as it was
        kept["worker"] = at.task.session_id
        at.app.change_setting("handoffs", False)  # and she turns it off again
        at.app.coordinator.usage = lambda program: None
        at.app._tick_tasks()
        assert len(at.fakes) == 1 and keys_of(at.app) == keys
        await at.until(lambda: len(config_mod.load().driven_sessions) == 4)

    at.run(anas)
    transcript(ana_projects, kept["worker"], "Split the parser from the CLI.", checkout)

    # She starts agentlens again, with it off: what she had is there, and the task that waited for room doesn't start.
    at = Try(ana_projects, checkout, monkeypatch, [], {})
    start(at, watched)

    async def again():
        await at.until(lambda: len(at.app.driven) == 4 and at.app._restored)
        panes = {d.session_id or d.listed_as: d for d in at.app.driven.values()}
        assert at.app.handoffs is None and at.fakes == [] and panes[kept["worker"]].state == PAUSED
        assert at.app.coordinator.role(panes[LEAD].key)[0].id == GOAL
        assert at.app.coordinator.label(panes[LEAD].key) == "coordinator · 1 running · 0/2 done"
        for _ in range(3):
            at.app.action_refresh()
            at.app._tick_tasks()
            await at.pilot.pause(0.05)
        assert at.fakes == [] and at.app.open_cards() == []  # nothing started, nothing asked of her
        await still_usable(at, panes)
        at.app.composer_submit(panes[kept["worker"]].key, "Keep the old name, and go on.")  # the task's: hers now
        await at.until(lambda: any(f.options.resume == kept["worker"] for f in at.fakes))
        await at.until(lambda: panes[kept["worker"]].state == WAITING)
        assert set(await history(at)) >= {LEAD, TASK, OWN, kept["worker"]}
        at.app.change_setting("handoffs", True)  # on again: still nothing starts by itself
        at.app._tick_tasks()
        await at.pilot.pause(0.1)
        assert len(at.fakes) == 2 and at.app.handoffs.get("next").state == QUEUED
        assert "Start next?" in [card.question for card in at.app.open_cards()]

    at.run(again)
    prior = json.loads((PRIOR / "goals.json").read_text(encoding="utf-8"))[0]
    kept_goals = json.loads((ana / "goals.json").read_text(encoding="utf-8"))
    assert kept_goals[0] == {**prior, "cwd": checkout.as_posix()}  # hers, untouched, first, and the tasks' after it
    assert [g["id"] for g in kept_goals[1:]] == [h.goal_id for h in _handed(ana)]


def _handed(home: Path):
    from agentlens.handoffs import load
    return list(load(home / "handoffs.json")[0].values())


def _brief(checkout: Path) -> dict:
    return {"version": 1, "linear": "ABC-12", "repository": str(checkout), "objective": "Split the parser from the CLI.",
            "criteria": ["The tests pass"], "constraints": [], "role": "coordinator"}


def test_the_prior_versions_files_are_as_that_version_wrote_them():
    """What the gate starts from: no setting of this version in them, and the coordinator on."""
    prior = yaml.safe_load((PRIOR / "config.yaml").read_text(encoding="utf-8"))
    assert prior["coordinator"] is True and prior["handoffs"] is False and not set(NEW) & set(prior)
    loaded = config_mod.load(PRIOR / "config.yaml")
    assert (loaded.handoffs, loaded.handoff_projects, loaded.handoff_turns) == (False, [], 0)
    assert loaded.usage_provider == loaded.meter_provider() == "claude"  # as it was with no such setting
    assert loaded.usage_minutes == prior["usage_minutes"] == 0  # and a meter turned off stays off
    assert list(coordinator_mod.load(PRIOR / "goals.json")) == [GOAL]
    assert OWN in json.loads((PRIOR / "read.json").read_text(encoding="utf-8"))
