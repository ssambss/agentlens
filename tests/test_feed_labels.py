"""A bold label at the start of a line keeps its own line in a conversation, as a card's fields and a block's do."""

from rich.console import Console

from agentlens.feed import markdown


def lines(text: str) -> list[str]:
    console = Console(width=100, record=True, file=open(__import__("os").devnull, "w", encoding="utf-8"))
    console.print(markdown(text, "monokai"))
    return [line.strip() for line in console.export_text().splitlines() if line.strip()]


def test_a_decision_cards_fields_each_have_a_line():
    shown = lines("**Decision:** Build it?\n**Working on:** the game\n**What happened**: it works\n**Options:**\n"
                  "1. **Yes**: starts now\n2. **No**: waits\n**Recommendation:** 1\n**Can be undone:** yes")
    assert shown[:4] == ["Decision: Build it?", "Working on: the game", "What happened: it works", "Options:"]
    assert shown[-2:] == ["Recommendation: 1", "Can be undone: yes"] and shown[-3].endswith("No: waits")


def test_a_label_alone_on_its_line_keeps_it_and_its_text_starts_the_next():
    assert lines("**Structure**\nA cache, used by the parser.\n\n**Flow**\nopen → parse") == [
        "Structure", "A cache, used by the parser.", "Flow", "open → parse"]


def test_prose_still_flows_over_its_line_breaks():
    assert lines("It reads the\n**whole** file and\nstops there.") == ["It reads the whole file and stops there."]
