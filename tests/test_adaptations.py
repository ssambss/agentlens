"""Your adaptations: kept on this computer, told to the sessions agentlens runs, and changed on their screen."""

import asyncio

import pytest
from test_driver import app_with_session, done, started, text, until

from agentlens import adaptations, config, coordinator, journey
from agentlens.adaptations import Adaptation
from agentlens.textbox import MessageBox
from agentlens.tui import AdaptationsScreen

SAY_FIRST = Adaptation("Say first what I'll be able to do.", "I say it late.")


def test_there_are_none_until_you_add_one_and_only_those_on_are_told(isolated_home):
    assert adaptations.load() == [] and adaptations.instruction() == ""
    off = Adaptation("Ask about costs.", on=False)
    adaptations.change(None, SAY_FIRST)
    adaptations.change(None, off)
    assert adaptations.load() == [SAY_FIRST, off]
    told = adaptations.instruction()
    assert SAY_FIRST.text in told and SAY_FIRST.why not in told and off.text not in told
    adaptations.change(SAY_FIRST, None)
    assert adaptations.load() == [off] and adaptations.instruction() == ""


def test_a_file_with_a_mistake_in_it_is_never_written_over(isolated_home):
    adaptations.path().parent.mkdir(parents=True, exist_ok=True)
    for broken in ("- text: [unclosed", "text: not a list"):
        adaptations.path().write_text(broken, encoding="utf-8")
        with pytest.raises(adaptations.Unreadable):
            adaptations.change(None, SAY_FIRST)
        assert adaptations.path().read_text(encoding="utf-8") == broken and adaptations.instruction() == ""


def test_there_is_a_limit_and_an_export_of_the_settings_leaves_them_out(isolated_home):
    for n in range(adaptations.MOST):
        adaptations.change(None, Adaptation(f"Rule {n}"))
    with pytest.raises(ValueError):
        adaptations.change(None, SAY_FIRST)
    assert len(adaptations.load()) == adaptations.MOST and "adaptations" not in config.PORTABLE


def test_a_session_is_told_them_last_a_coordinator_too_but_not_its_tasks(projects, tmp_path, isolated_home):
    app, folder, fakes = app_with_session(projects, tmp_path, {"hi": [text("Hello."), done()]})
    app.config.journey = True
    adaptations.change(None, SAY_FIRST)

    async def go():
        async with app.run_test(size=(160, 44)) as pilot:
            driven = await started(app, pilot, folder, prompt="hi")
            assert driven.instructions() == [journey.INSTRUCTION, adaptations.instruction()]
            assert SAY_FIRST.text in fakes[0].options.system_prompt["append"]
            app.config.journey = False  # they don't need the journey
            assert driven.instructions() == [adaptations.instruction()]
            goal = coordinator.Goal("g", str(folder), "", "default")
            app.coordinator.role = lambda key: (goal, None)  # a coordinator talks to you
            assert app._adaptation_instructions(driven) == [adaptations.instruction()]
            app.coordinator.role = lambda key: (goal, "task")  # what does its tasks talks to it
            assert app._adaptation_instructions(driven) == []

    asyncio.run(go())


def test_the_screen_writes_switches_changes_and_deletes_one(projects, tmp_path, isolated_home):
    app, _, _ = app_with_session(projects, tmp_path, {})

    async def go():
        async with app.run_test(size=(140, 40)) as pilot:
            app.push_screen(AdaptationsScreen())
            await until(pilot, lambda: isinstance(app.screen, AdaptationsScreen))
            await pilot.press("n")
            await pilot.press(*"be x", "tab", *"why n", "tab", "x", "enter")  # the screen's keys type in the boxes
            await until(pilot, lambda: adaptations.load() == [Adaptation("be x", "why n", name="x")])
            await pilot.press("space")
            await until(pilot, lambda: adaptations.load() == [Adaptation("be x", "why n", False, "x")])
            await pilot.press("e")
            box = app.screen.query_one("#adaptations-text", MessageBox)
            box.value = "y" * (adaptations.CHARS + 1)  # too long is said, not cut
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app.screen.editing and adaptations.load()[0].text == "be x"
            box.value = "long words " * 40  # all of it shows, not a line of it
            await until(pilot, lambda: box.size.height >= 4)
            box.value = "be y"
            await pilot.press("enter")
            await until(pilot, lambda: adaptations.load() == [Adaptation("be y", "why n", False, "x")])
            await pilot.press("n", "z", "escape")  # Esc shuts the boxes and saves nothing
            await pilot.pause(0.1)
            assert isinstance(app.screen, AdaptationsScreen) and len(adaptations.load()) == 1
            await pilot.press("x")
            await until(pilot, lambda: adaptations.load() == [])
            await pilot.press("escape")
            await until(pilot, lambda: not isinstance(app.screen, AdaptationsScreen))

    asyncio.run(go())
