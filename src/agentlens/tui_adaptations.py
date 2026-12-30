"""Your adaptations (settings, Adaptations): what the sessions agentlens runs are told because of how you work, each
with why it's there (agentlens.adaptations). Space switches one on or off, Enter changes it, n writes one and x deletes
one. What you do here is saved at once.

What agentlens noticed by itself (agentlens.noticing) comes first, as suggestions with the messages that led to them:
space accepts one as it is, Enter lets you change it first, x dismisses it for good.

The list has only what and why, a line each, and for a suggestion one moment of yours that shows it. d shows the one you're on in full, below it.
"""

from __future__ import annotations

import re
from dataclasses import replace

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import adaptations, noticing, providers
from agentlens.adaptations import Adaptation
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.noticing import Noticed
from agentlens.textbox import TextInput


def _first(text: str) -> str:
    """Its first sentence: the list cuts it to a line."""
    return re.split(r"(?<=[.:?!])\s", text, maxsplit=1)[0]


class AdaptationsScreen(PacedScreen):
    TITLE = "Your adaptations"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "back", "Back"), bind("adaptation-switch", "switch", "Accept, on or off"),
                bind("adaptation-details", "details", "Details"),
                bind("adaptation-add", "add", "Write one"), bind("adaptation-delete", "delete", "Dismiss, delete")]
    DEFAULT_CSS = """
    #adaptations-head { padding: 0 1; }
    #adaptations-list { height: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    #adaptations-list > .option-list--option-highlighted, #adaptations-list:focus > .option-list--option-highlighted {
        color: $foreground; background: $primary 20%; text-style: none; }
    #adaptations-list > .option-list--option-disabled { color: $primary; }
    #adaptations-details { height: auto; max-height: 60%; border-top: solid $primary; padding: 0 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.listed: list[Adaptation] = []
        self.suggested: list[Noticed] = []  # listed before them
        self.accepting: Noticed | None = None  # the one the boxes are to accept, once you've changed it
        self.broken = ""  # why the file can't be read
        self.editing = False
        self.details = False  # whether the one you're on shows in full
        self.old: Adaptation | None = None  # the one the boxes change; None, they write a new one

    def compose(self) -> ComposeResult:
        from agentlens.tui import KeyFooter  # the app's own footer: tui imports this module

        yield Header(show_clock=True)
        yield Static(id="adaptations-head")
        yield OptionList(id="adaptations-list")
        with VerticalScroll(id="adaptations-details"):
            yield Static(id="adaptations-full")
        yield TextInput(id="adaptations-text", placeholder="What sessions should do, like: say first what I'll be able "
                                                           "to do when it's done")
        yield TextInput(id="adaptations-why", placeholder="Why, for you (sessions aren't told). Enter saves both, Esc "
                                                          "doesn't")
        yield KeyFooter()

    def on_mount(self) -> None:
        self._boxes(False)
        self.paint()
        self.query_one("#adaptations-list", OptionList).focus()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("add", "switch", "delete", "details"):  # in the boxes, the keys type
            return not self.editing and not self.broken and (action == "add" or bool(self.suggested or self.listed))
        return True

    def paint(self) -> None:
        try:
            self.listed, self.broken = adaptations.load(), ""
        except adaptations.Unreadable as e:
            self.listed, self.broken = [], str(e)
        record = noticing.load()
        self.suggested = [] if self.broken else [n for n in record.noticed if n.state == noticing.NEW]
        self.query_one("#adaptations-head", Static).update(self._head(record))
        listing = self.query_one("#adaptations-list", OptionList)
        was = self._at()
        listing.clear_options()
        rows = [self._row("", n.what or n.adaptation, n.why or n.insight, n.like) for n in self.suggested]
        rows += [self._row("on" if a.on else "off", a.name or a.text, a.why) for a in self.listed]
        options = [Option(text, id=str(i)) for i, text in enumerate(rows)]
        if self.suggested:
            options.insert(len(self.suggested), Option(self._heading("In use" if self.listed else ""), disabled=True))
            options.insert(0, Option(self._heading("Suggested"), disabled=True))
        listing.add_options(options)
        listing.display = bool(rows)
        if rows:
            listing.highlighted = listing.get_option_index(str(min(was or 0, len(rows) - 1)))
        self._paint_details()
        self.refresh_bindings()

    def _head(self, record: noticing.Record) -> Text:
        if self.broken:
            return Text(f"{self.broken} Fix it in the file: nothing is changed here until then.", style="bold")
        head = Text("What your sessions are told because of how you work. Enter changes the one you're on.", style="dim")
        if not self.listed and not self.suggested:
            head.append(" None yet.")
        for provider in self.app.config.providers if self.app.config.notice else ():
            if failed := record.failed.get(provider):
                head.append(f"\nLooking for suggestions in {providers.get(provider).name} failed: {failed}")
        return head

    @staticmethod
    def _heading(text: str) -> Text:
        return Text(text, style="bold")

    @staticmethod
    def _row(state: str, what: str, why: str, like: str = "") -> Text:
        """What and why, a line each, and for a suggestion a moment that shows it: the rest is a key away."""
        text = Text(f"{state:<5}", style="dim" if state == "off" else "bold")
        text.append(_first(what), style="not bold dim" if state == "off" else "bold")
        text.append(f"\n     {_first(why) or 'No reason given'}\n", style="not bold")
        if like:
            first, _, then = like.partition(" → ")
            text.append(f"     Like: {first}\n", style="not bold dim")
            if then:
                text.append(f"     Then: {then}\n", style="not bold dim")
        return text

    def _paint_details(self) -> None:
        """The one you're on in full, while you want to see it."""
        n, a = self._suggested_on(), self._on()
        box = self.query_one("#adaptations-details", VerticalScroll)
        box.display = self.details and not self.editing and (n is not None or a is not None)
        if box.display:
            self.query_one("#adaptations-full", Static).update(self._full(n) if n else self._own(a))
            box.scroll_home(animate=False)

    @staticmethod
    def _part(text: Text, label: str, body: str) -> None:
        text.append(f"{label}\n", style="bold")
        text.append(f"{body}\n\n")

    def _own(self, a: Adaptation) -> Text:
        text = Text()
        self._part(text, "Sessions are told", a.text)
        self._part(text, "Why", a.why or "No reason given")
        return text

    def _full(self, n: Noticed) -> Text:
        text = Text()
        self._part(text, "Why", n.insight)
        self._part(text, "Ask yourself before you send" if n.cases else "What you could do", n.tip)
        self._part(text, "Sessions would be told", n.adaptation)
        said = providers.get(n.provider).name
        for case in n.cases:
            text.append(f"From {said}, {case.at}\n", style="bold")
            for label, words in (("You began", case.first), ("Got it moving", case.turn), ("Better start", case.better)):
                text.append(f"{label}: ", style="dim")
                text.append(f"{words}\n")
            text.append("\n")
        if n.quotes:
            text.append("Worked at once\n" if n.cases else f"What you wrote in {said}\n", style="bold")
            for quote in n.quotes:
                text.append(f"{quote.at}  ", style="dim")
                text.append(f"{quote.text}\n")
        return text

    def _at(self) -> int | None:
        """Which one you're on: the suggestions, then your adaptations."""
        listing = self.query_one("#adaptations-list", OptionList)
        if listing.highlighted is None:
            return None
        found = listing.get_option_at_index(listing.highlighted).id
        return int(found) if found is not None else None

    @on(OptionList.OptionHighlighted, "#adaptations-list")
    def _moved(self) -> None:
        self._paint_details()

    def action_details(self) -> None:
        self.details = not self.details
        self._paint_details()

    def _on(self) -> Adaptation | None:
        at = -1 if (at := self._at()) is None else at - len(self.suggested)
        return self.listed[at] if 0 <= at < len(self.listed) else None

    def _suggested_on(self) -> Noticed | None:
        at = self._at()
        return self.suggested[at] if at is not None and at < len(self.suggested) else None

    @staticmethod
    def _offered(n: Noticed) -> Adaptation:
        return Adaptation(n.adaptation, n.why or n.insight, name=n.what)

    def _accept(self, n: Noticed, a: Adaptation) -> bool:
        if not self._change(None, a):
            return False
        self._settle(n, noticing.ACCEPTED)
        self.notify("Sessions are told from when their program next starts.", title="Adaptation added", timeout=4)
        return True

    def _settle(self, n: Noticed, state: str) -> None:
        try:
            noticing.settle(n, state)
        except OSError as e:
            self.notify(str(e), title="Not saved", severity="warning")
        self.paint()

    def _change(self, old: Adaptation | None, now: Adaptation | None) -> bool:
        try:
            adaptations.change(old, now)
        except (OSError, ValueError) as e:
            self.notify(str(e), title="Not saved", severity="warning")
            return False
        self.paint()
        return True

    def action_switch(self) -> None:
        if (n := self._suggested_on()) is not None:
            self._accept(n, self._offered(n))
        elif (a := self._on()) is not None:
            self._change(a, replace(a, on=not a.on))

    def action_delete(self) -> None:
        if (n := self._suggested_on()) is not None:
            self._settle(n, noticing.DISMISSED)
            self.notify("It won't be suggested again.", title="Suggestion dismissed", timeout=4)
        elif (a := self._on()) is not None and self._change(a, None):
            self.notify(a.name or _first(a.text), title="Adaptation deleted", timeout=4)

    def action_add(self) -> None:
        self._open(None)

    @on(OptionList.OptionSelected, "#adaptations-list")
    def _picked(self) -> None:
        if (n := self._suggested_on()) is not None:
            self._open(self._offered(n), n)
        else:
            self._open(self._on())

    def _open(self, a: Adaptation | None, accepting: Noticed | None = None) -> None:
        self.old, self.accepting = None if accepting else a, accepting
        self.query_one("#adaptations-text", TextInput).value = a.text if a else ""
        self.query_one("#adaptations-why", TextInput).value = a.why if a else ""
        self._boxes(True)
        self.query_one("#adaptations-text", TextInput).focus()

    def _boxes(self, shown: bool) -> None:
        self.editing = shown
        for box in self.query(TextInput):
            box.display = shown
        if self.is_mounted:
            self._paint_details()
        self.refresh_bindings()

    @on(Input.Submitted, "#adaptations-text")
    def _on_to_why(self) -> None:
        self.query_one("#adaptations-why", TextInput).focus()

    @on(Input.Submitted, "#adaptations-why")
    def _saved(self) -> None:
        text = " ".join(self.query_one("#adaptations-text", TextInput).value.split())
        why = " ".join(self.query_one("#adaptations-why", TextInput).value.split())
        if not text:
            self.notify("Say what sessions should do, or press Esc.", timeout=4)
            self.query_one("#adaptations-text", TextInput).focus()
            return
        was = self._offered(self.accepting) if self.accepting else self.old
        # Its few words go with the text they were for: change that, and the start of yours stands in.
        now = Adaptation(text, why, was.on if was else True, was.name if was and was.text == text else "")
        if self._accept(self.accepting, now) if self.accepting else self._change(self.old, now):
            self._close()

    def _close(self) -> None:
        self._boxes(False)
        self.query_one("#adaptations-list", OptionList).focus()

    def action_back(self) -> None:
        if self.editing:
            self._close()
        else:
            self.app.pop_screen()
