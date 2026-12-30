"""Your adaptations (settings, Adaptations): what the sessions agentlens runs are told because of how you work, each
with why it's there (agentlens.adaptations). Space switches one on or off, Enter changes it, n writes one and x deletes
one. What you do here is saved at once.
"""

from __future__ import annotations

from dataclasses import replace

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import adaptations, keys as keys_mod
from agentlens.adaptations import Adaptation
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.textbox import TextInput
from agentlens.tui_settings import tilde


class AdaptationsScreen(PacedScreen):
    TITLE = "Your adaptations"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "back", "Back"), bind("adaptation-switch", "switch", "On or off"),
                bind("adaptation-add", "add", "Write one"), bind("adaptation-delete", "delete", "Delete")]
    DEFAULT_CSS = """
    #adaptations-head { padding: 0 1; }
    #adaptations-list { height: 1fr; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.listed: list[Adaptation] = []
        self.broken = ""  # why the file can't be read
        self.editing = False
        self.old: Adaptation | None = None  # the one the boxes change; None, they write a new one

    def compose(self) -> ComposeResult:
        from agentlens.tui import KeyFooter  # the app's own footer: tui imports this module

        yield Header(show_clock=True)
        yield Static(id="adaptations-head")
        yield OptionList(id="adaptations-list")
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
        if action in ("add", "switch", "delete"):  # in the boxes, the keys type
            return not self.editing and not self.broken and (action == "add" or bool(self.listed))
        return True

    def paint(self) -> None:
        try:
            self.listed, self.broken = adaptations.load(), ""
        except adaptations.Unreadable as e:
            self.listed, self.broken = [], str(e)
        head = Text("How agentlens adapts to you\n", style="bold")
        head.append("What the sessions it runs are told because of how you work, and why. They're yours alone: "
                    "agentlens comes with none, adds none by itself, and an export of the settings leaves them out. A session "
                    "gets a change when its program next starts.", style="dim")
        head.append(f"\n{keys_mod.name('adaptation-switch')} switches the one you're on, Enter changes it, "
                    f"{keys_mod.name('adaptation-add')} writes one, {keys_mod.name('adaptation-delete')} deletes it. "
                    f"Kept in {tilde(adaptations.path())}.", style="dim")
        if self.broken:
            head.append(f"\n{self.broken} Fix it in the file: nothing is changed here until then.", style="bold")
        elif not self.listed:
            head.append("\nNone yet.", style="dim")
        self.query_one("#adaptations-head", Static).update(head)
        listing = self.query_one("#adaptations-list", OptionList)
        was = listing.highlighted
        listing.clear_options()
        listing.add_options([Option(self._shown(a), id=str(i)) for i, a in enumerate(self.listed)])
        listing.display = bool(self.listed)
        if self.listed:
            listing.highlighted = min(was or 0, len(self.listed) - 1)
        self.refresh_bindings()

    @staticmethod
    def _shown(a: Adaptation) -> Text:
        text = Text("[on]  " if a.on else "[off] ", style="bold" if a.on else "dim")
        text.append(a.text, style="not bold" if a.on else "dim")
        text.append(f"\n      Why: {a.why or 'not said'}\n", style="not bold dim")
        return text

    def _on(self) -> Adaptation | None:
        at = self.query_one("#adaptations-list", OptionList).highlighted
        return self.listed[at] if self.listed and at is not None else None

    def _change(self, old: Adaptation | None, now: Adaptation | None) -> bool:
        try:
            adaptations.change(old, now)
        except (OSError, ValueError) as e:
            self.notify(str(e), title="Not saved", severity="warning")
            return False
        self.paint()
        return True

    def action_switch(self) -> None:
        if (a := self._on()) is not None:
            self._change(a, replace(a, on=not a.on))

    def action_delete(self) -> None:
        if (a := self._on()) is not None and self._change(a, None):
            self.notify(a.text, title="Adaptation deleted", timeout=4)

    def action_add(self) -> None:
        self._open(None)

    @on(OptionList.OptionSelected, "#adaptations-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self._open(self.listed[int(event.option.id or 0)])

    def _open(self, a: Adaptation | None) -> None:
        self.old = a
        self.query_one("#adaptations-text", TextInput).value = a.text if a else ""
        self.query_one("#adaptations-why", TextInput).value = a.why if a else ""
        self._boxes(True)
        self.query_one("#adaptations-text", TextInput).focus()

    def _boxes(self, shown: bool) -> None:
        self.editing = shown
        for box in self.query(TextInput):
            box.display = shown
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
        if self._change(self.old, Adaptation(text, why, self.old.on if self.old else True)):
            self._close()

    def _close(self) -> None:
        self._boxes(False)
        self.query_one("#adaptations-list", OptionList).focus()

    def action_back(self) -> None:
        if self.editing:
            self._close()
        else:
            self.app.pop_screen()
