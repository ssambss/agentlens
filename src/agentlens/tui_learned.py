"""Autopilot's rules (D, then L): what it learned from the answers you marked wrong (agentlens.learned),
oldest first, each with where it applies. Enter changes the one you're on in the box below, n writes one
of your own, and delete or x deletes one. What you do here is saved to ~/.agentlens/autopilot-rules.txt
at once, and the next autopilot check goes by it.
"""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from agentlens import keys as keys_mod, learned
from agentlens.header import Header
from agentlens.frames import PacedScreen
from agentlens.keys import binding as bind
from agentlens.textbox import TextInput
from agentlens.tui_settings import tilde

ADDING = -1  # the box writes a rule of your own, rather than changing one


class LearnedScreen(PacedScreen):
    """The rules autopilot learned, to read, change and delete."""

    TITLE = "Autopilot's rules"
    SUB_TITLE = ""
    BINDINGS = [Binding("escape", "back", "Back"), bind("autopilot-rule-add", "add", "Write one"),
                bind("autopilot-rule-delete", "delete", "Delete")]
    DEFAULT_CSS = """
    #learned-head { padding: 0 1; }
    #learned-list { height: 1fr; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.rules: list[learned.Rule] = []
        self.editing: int | None = None  # the rule the box below changes, ADDING for a new one; None, it's shut

    def compose(self) -> ComposeResult:
        from agentlens.tui import KeyFooter  # the app's own footer: tui imports this module

        yield Header(show_clock=True)
        yield Static(id="learned-head")
        yield OptionList(id="learned-list")
        yield TextInput(id="learned-edit")
        yield KeyFooter()

    def on_mount(self) -> None:
        self.query_one("#learned-edit").display = False
        self.paint()
        self.query_one("#learned-list", OptionList).focus()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("add", "delete"):  # in the box, the keys type
            return self.editing is None and (action == "add" or bool(self.rules))
        return True

    def paint(self) -> None:
        on_now = self.app.config.autopilot_learns  # type: ignore[attr-defined]
        self.rules = learned.load()
        mark, answers = keys_mod.name("mark"), keys_mod.name("autopilot-log")
        head = Text()
        head.append("What autopilot learned from the answers you marked wrong\n", style="bold")
        if on_now:
            head.append("Every autopilot check gets the ones for its session: a rule with a repository is for that "
                        "one only, the rest for every session. They only ever leave more to you: one that would have "
                        "autopilot answer what it leaves you does nothing, and when it can't tell whether a rule "
                        "holds, the turn is yours. ")
        else:
            head.append("Off: autopilot's checks don't get these, and marking an answer wrong teaches it nothing. "
                        f"Learn from answers you mark wrong, in the settings ({keys_mod.name('settings')}) under "
                        "Experimental, turns it on. ")
        head.append(f"In what it answered ({answers}), {mark} on an answer, with a line on what made it yours, "
                    f"teaches it one. It keeps the newest {learned.MOST}.", style="dim")
        head.append(f"\nEnter changes the rule you're on, {keys_mod.name('autopilot-rule-add')} writes one of your own, "
                    f"{keys_mod.name('autopilot-rule-delete')} deletes it. Kept in {tilde(learned.path())}, which you "
                    "can edit too.", style="dim")
        if not self.rules:
            head.append("\nNone yet.", style="dim")
        self.query_one("#learned-head", Static).update(head)
        listing = self.query_one("#learned-list", OptionList)
        was = listing.highlighted
        listing.clear_options()
        listing.add_options([Option(self._rule(r), id=str(i)) for i, r in enumerate(self.rules)])
        listing.display = bool(self.rules)
        if self.rules:
            listing.highlighted = min(was or 0, len(self.rules) - 1)
        self.refresh_bindings()

    def _rule(self, rule: learned.Rule) -> Text:
        text = Text(rule.text)
        text.append(f"  in {rule.repo} only" if rule.repo else "  every session", style="dim")
        return text

    def _on(self) -> int | None:
        listing = self.query_one("#learned-list", OptionList)
        return listing.highlighted if self.rules and listing.highlighted is not None else None

    def _open_box(self, at: int, value: str, placeholder: str) -> None:
        self.editing = at
        box = self.query_one("#learned-edit", TextInput)
        box.placeholder, box.value = placeholder, value
        box.display = True
        box.focus()
        self.refresh_bindings()

    @on(OptionList.OptionSelected, "#learned-list")
    def _change(self, event: OptionList.OptionSelected) -> None:
        at = int(event.option.id or 0)
        self._open_box(at, self.rules[at].line, "The rule; [repository] before it for that one only. Enter saves it, "
                                                "empty deletes it, Esc leaves it as it was")

    def action_add(self) -> None:
        self._open_box(ADDING, "", "A rule of your own, like: delivering is fine for small fixes; leave it to me when "
                                   "it changes an interface. [repository] before it for that one only. Enter saves "
                                   "it, Esc doesn't")

    def action_delete(self) -> None:
        at = self._on()
        if at is not None:
            gone = self.rules[at]
            learned.change(gone, None)
            self.paint()
            self.notify(gone.line, title="Rule deleted", timeout=4)

    @on(Input.Submitted, "#learned-edit")
    def _saved(self, event: Input.Submitted) -> None:
        at, rule = self.editing, learned.parse_line(event.value)
        if at is None:
            return
        old = None if at == ADDING else self.rules[at]
        if old is not None or rule is not None:
            learned.change(old, rule)
        self._close_box()
        self.paint()
        if rule is not None:  # where it went: last if it's new
            rules = self.rules
            self.query_one("#learned-list", OptionList).highlighted = rules.index(rule) if rule in rules else None

    def _close_box(self) -> None:
        self.editing = None
        self.query_one("#learned-edit", TextInput).display = False
        self.query_one("#learned-list", OptionList).focus()
        self.refresh_bindings()

    def action_back(self) -> None:
        if self.editing is not None:
            self._close_box()
        else:
            self.app.pop_screen()
