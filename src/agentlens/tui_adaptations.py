"""Your adaptations (settings, Adaptations): what the sessions agentlens runs are told because of how you work, each
with why it's there (agentlens.adaptations). Space switches one on or off, Enter changes it, n writes one and x deletes
one. What you do here is saved at once.

What agentlens noticed by itself (agentlens.noticing) comes first, as suggestions with the messages that led to them:
space accepts one as it is, Enter lets you change it first, x dismisses it for good.
"""

from __future__ import annotations

from dataclasses import replace

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import adaptations, keys as keys_mod, noticing, providers
from agentlens.adaptations import Adaptation
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.noticing import Noticed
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
        self.suggested: list[Noticed] = []  # listed before them
        self.accepting: Noticed | None = None  # the one the boxes are to accept, once you've changed it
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
            return not self.editing and not self.broken and (action == "add" or bool(self.suggested or self.listed))
        return True

    def paint(self) -> None:
        try:
            self.listed, self.broken = adaptations.load(), ""
        except adaptations.Unreadable as e:
            self.listed, self.broken = [], str(e)
        record = noticing.load()
        self.suggested = [] if self.broken else [n for n in record.noticed if n.state == noticing.NEW]
        head = Text("How agentlens adapts to you\n", style="bold")
        head.append("What the sessions it runs are told because of how you work, and why. They're yours alone: "
                    "agentlens comes with none, adds none without you, and an export of the settings leaves them out. A "
                    "session gets a change when its program next starts.", style="dim")
        head.append(f"\n{keys_mod.name('adaptation-switch')} switches the one you're on, Enter changes it, "
                    f"{keys_mod.name('adaptation-add')} writes one, {keys_mod.name('adaptation-delete')} deletes it. "
                    f"Kept in {tilde(adaptations.path())}.", style="dim")
        if self.suggested:
            head.append(f"\nSuggestions come first. {keys_mod.name('adaptation-switch')} accepts the one you're on, Enter "
                        f"lets you change it first, {keys_mod.name('adaptation-delete')} dismisses it for good. No "
                        "session is told about one until you accept it.")
        head.append(f"\n{self._looks(record)}", style="dim")
        if self.broken:
            head.append(f"\n{self.broken} Fix it in the file: nothing is changed here until then.", style="bold")
        elif not self.listed and not self.suggested:
            head.append("\nNone yet.", style="dim")
        self.query_one("#adaptations-head", Static).update(head)
        listing = self.query_one("#adaptations-list", OptionList)
        was = listing.highlighted
        listing.clear_options()
        rows = [*map(self._suggestion, self.suggested), *map(self._shown, self.listed)]
        listing.add_options([Option(text, id=str(i)) for i, text in enumerate(rows)])
        listing.display = bool(rows)
        if rows:
            listing.highlighted = min(was or 0, len(rows) - 1)
        self.refresh_bindings()

    def _looks(self, record: noticing.Record) -> str:
        """When agentlens last looked for suggestions, and what stopped it."""
        config = self.app.config
        if not config.notice:
            return "agentlens isn't looking for suggestions: that's next to Adaptations in the settings."
        said = []
        for provider in config.providers:
            looked, failed = record.looked.get(provider), record.failed.get(provider)
            tried = record.tried.get(provider)
            when = (f"last read {looked[:10]}" if looked else "too few messages from you yet, or being read now"
                    if tried and not failed else "not read yet")
            said.append(f"{providers.get(provider).name}: {when}" + (f" (the last try failed: {failed})" if failed else ""))
        return "Looking for suggestions about once a week. " + "; ".join(said) + "."

    @staticmethod
    def _suggestion(n: Noticed) -> Text:
        text = Text("[suggested]  ", style="bold")
        text.append(n.insight)
        if n.cases:
            return AdaptationsScreen._lesson(text, n)
        text.append(f"\n      You could: {n.tip}\n      Sessions would be told: {n.adaptation}", style="not bold")
        text.append(f"\n      From what you wrote in {providers.get(n.provider).name}:", style="not bold dim")
        for quote in n.quotes:
            text.append(f"\n        {quote.at}  “{quote.text}”", style="not bold dim")
        text.append("\n")
        return text

    @staticmethod
    def _lesson(text: Text, n: Noticed) -> Text:
        """One on how you frame things: your first wording, the one that got it moving, and a better first one."""
        text.append(f"\n      Before you send, ask yourself: {n.tip}", style="bold")
        text.append(f"\n      Sessions would be told: {n.adaptation}", style="not bold")
        text.append(f"\n      From what you wrote in {providers.get(n.provider).name}:", style="not bold dim")
        for case in n.cases:
            text.append(f"\n        {case.at}  You began: “{case.first}”", style="not bold dim")
            text.append(f"\n          What got it moving: “{case.turn}”", style="not bold dim")
            text.append(f"\n          It could have begun: {case.better}", style="not bold")
        for quote in n.quotes:
            text.append(f"\n        {quote.at}  Worked at once: “{quote.text}”", style="not bold dim")
        text.append("\n")
        return text

    @staticmethod
    def _shown(a: Adaptation) -> Text:
        text = Text("[on]  " if a.on else "[off] ", style="bold" if a.on else "dim")
        text.append(a.text, style="not bold" if a.on else "dim")
        text.append(f"\n      Why: {a.why or 'not said'}\n", style="not bold dim")
        return text

    def _on(self) -> Adaptation | None:
        at = self.query_one("#adaptations-list", OptionList).highlighted
        at = -1 if at is None else at - len(self.suggested)
        return self.listed[at] if 0 <= at < len(self.listed) else None

    def _suggested_on(self) -> Noticed | None:
        at = self.query_one("#adaptations-list", OptionList).highlighted
        return self.suggested[at] if at is not None and at < len(self.suggested) else None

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
            self._accept(n, Adaptation(n.adaptation, n.insight))
        elif (a := self._on()) is not None:
            self._change(a, replace(a, on=not a.on))

    def action_delete(self) -> None:
        if (n := self._suggested_on()) is not None:
            self._settle(n, noticing.DISMISSED)
            self.notify("It won't be suggested again.", title="Suggestion dismissed", timeout=4)
        elif (a := self._on()) is not None and self._change(a, None):
            self.notify(a.text, title="Adaptation deleted", timeout=4)

    def action_add(self) -> None:
        self._open(None)

    @on(OptionList.OptionSelected, "#adaptations-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        if (n := self._suggested_on()) is not None:
            self._open(Adaptation(n.adaptation, n.insight), n)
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
        now = Adaptation(text, why, self.old.on if self.old else True)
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
