"""UI for sessions agentlens runs itself: a pane you can type into, the
card that shows a pending approval / question / plan, and the new-session dialog."""

from __future__ import annotations

import os
import re
import string
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Group, RenderableType
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, DirectoryTree, Label, OptionList, Select, Static, TextArea, Tree

from agentlens import keys as keys_mod, providers
from agentlens.commands import Catalog, Choice, Suggestion
from agentlens.driver import (
    APPROVAL,
    ENDED,
    FAILED,
    PAUSED,
    PERMISSION,
    PERMISSION_MODES,
    folder_trust,
    is_home,
    QUESTION,
    STARTING,
    WORKING,
    DrivenSession,
    PendingRequest,
)
from agentlens.feed import Framed, Palette
from agentlens.frames import PacedScreen
from agentlens.live import INSTALL, LiveSession
from agentlens.model import Event
from agentlens.selectable import Selectable
from agentlens.textbox import MessageBox, TextInput

MODE_LABELS = providers.get(providers.CLAUDE).modes

# The model a new session starts on unless you pick another: whichever Claude Code starts on itself.
DEFAULT_MODEL = "default"
# Until a session has said which models Claude Code offers, the names it always takes.
FALLBACK_MODELS = [Choice("opus", "Opus"), Choice("sonnet", "Sonnet"), Choice("haiku", "Haiku")]


def model_options(models: list[Choice], provider: str = providers.CLAUDE) -> list[tuple[str, str]]:
    """The new-session dialog's models: Claude Code's list, as a session last gave it
    (`Sonnet 5.5 · Most efficient for simpler tasks`), and its default. Another program's, as it last said."""
    options = [(" · ".join(filter(None, (m.label or m.value, m.description))), m.value)
               for m in models or (FALLBACK_MODELS if provider == providers.CLAUDE else [])]
    if all(value != DEFAULT_MODEL for _, value in options):
        options.insert(0, (f"Default model, as {providers.get(provider).name} picks it", DEFAULT_MODEL))
    return options


def as_live(d: DrivenSession, now: datetime) -> LiveSession:
    """Present a driven session to the wall like any other session."""
    feed = list(d.events)
    if d.partial.strip():
        first = next((ln for ln in d.partial.splitlines() if ln.strip()), "")
        feed.append(Event(now, "claude", first[:240], d.partial, writing=True))
    return LiveSession(
        name=d.name,
        session_id=d.key,
        project=Path(d.cwd).name or d.cwd,
        title=d.title,
        kind="agentlens",
        state=d.state,
        since=d.since,
        detail=d.detail,
        feed=feed,
        started=d.started,
        worktree=d.worktree,
        cwd=d.cwd,
        model=d.running_model,
        effort=d.running_effort,
        effort_at=d.effort_at,
        context_tokens=d.context_tokens,
        context_window=d.context_window,
        provider=d.provider,
        repo=providers.get(d.provider).place(d.cwd),
    )


@dataclass
class NotHereYet:
    """A session of another program's that the wall reads and agentlens doesn't run, though it can: what its pane's box
    shows, as a DrivenSession's does. The session runs here from your first message (AgentlensApp.continue_here)."""

    key: str
    provider: str
    images: list = field(default_factory=list)  # pasted into its box, to go with that message
    state: str = PAUSED
    detail: str = ""
    error: str | None = None
    pending: PendingRequest | None = None
    catalog: Catalog | None = None
    autopilot: str = "off"
    own_autopilot: bool = False
    on_turn_end: Callable | None = None
    turn_started: datetime | None = None
    tokens: int = 0
    connected: bool = False

    @property
    def session_id(self) -> str:
        return self.key


def _program(d) -> tuple[str, str, bool]:
    """Its program's name, who speaks in it, and whether it's Claude Code."""
    runs_in = providers.get(getattr(d, "provider", providers.CLAUDE))
    return runs_in.name, runs_in.speaker, runs_in.id == providers.CLAUDE


def request_card(d: DrivenSession, palette: Palette) -> RenderableType | None:
    p = d.pending
    program, speaker, claude_code = _program(d)
    if p is None and not claude_code:
        new = keys_mod.name("new-session")
        if d.state == FAILED:
            return Text(f"✗ {d.error}\nPress {new} for a new session.", style=palette.error)
        if d.state == ENDED:
            return Text(f"This session has ended. It's in {program}, to continue there or from History.", style="dim")
        if d.state == PAUSED and d.error:
            return Text.assemble((f"✗ {d.error}\n", palette.error),
                                 (f"The conversation is kept: type to continue it here, or open it in {program}.",
                                  "dim"))
        return None
    if p is None:
        claude, new = keys_mod.name("claude-code"), keys_mod.name("new-session")
        if d.state in (FAILED, PAUSED) and getattr(d, "program_missing", False):  # c and n would need it too
            then = f"{new} starts a session" if d.state == FAILED else "type to continue this one"
            return Text(f"✗ {d.error}\nInstall Claude Code ({INSTALL}), or put the path of your claude in settings "
                        f"({keys_mod.name('settings')}), under Sessions. Then {then}.", style=palette.error)
        if d.state == FAILED:
            return Text(f"✗ {d.error}\nPress {claude} to open it in Claude Code, or {new} for a new session.",
                        style=palette.error)
        if d.state == ENDED:
            return Text(f"This session has ended. Press {claude} to open it in Claude Code.", style="dim")
        if d.state == PAUSED and d.error:
            return Text.assemble((f"✗ {d.error}\n", palette.error),
                                 (f"The conversation is kept: type to continue it here, or press {claude} to open "
                                  "it in Claude Code.", "dim"))
        return None
    keys = Text(style="dim")
    if p.kind == "permission":
        head = Text.assemble((f"{speaker} wants to use ", "bold"), (p.tool_name, f"bold {palette.you}"))
        body = Text(p.summary or "", style=palette.tool)
        if p.always_yours:
            body.append(f"\nA task handed over asks for {p.always_yours} each time, whatever your rules allow.",
                        style="dim")
            keys.append("1 allow · 3 deny · or type a reason and Enter to deny")
        else:
            keys.append("1 allow · 2 allow and don't ask again · 3 deny · or type a reason and Enter to deny")
        parts: list[RenderableType] = [head, body, keys]
    elif p.kind == "question":
        q = p.current_question or {}
        head = Text(str(q.get("question", f"{speaker} has a question")), style="bold")
        options = Text()
        for i, option in enumerate(q.get("options") or [], start=1):
            if not isinstance(option, dict):
                continue
            options.append(f"{i}  ", style=f"bold {palette.you}")
            options.append(str(option.get("label", "")), style="bold")
            if option.get("description"):
                options.append(f"  {option['description']}", style="dim")
            options.append("\n")
        remaining = len(p.questions) - len(p.answers)
        more = f" · question {len(p.answers) + 1} of {len(p.questions)}" if len(p.questions) > 1 else ""
        keys.append(f"press a number, or type your own answer and Enter{more}")
        if remaining <= 0:
            return None
        parts = [head, options, keys]
    else:  # plan: it runs longer than the card is tall, so it's in the conversation, all of it zoomed in
        head = Text.assemble((f"{speaker}'s plan is ready for review", "bold"),
                             (" · it's above, in the conversation", "dim"))
        keys.append("1 approve and start · 3 keep planning (type what to change and Enter)")
        parts = [head, keys]
    return Framed(Group(*parts), (0, 1), f"on {palette.card}")


# The line above the box while Claude works on your message: Claude Code's own spinner, what it's
# doing, for how long, and the tokens it has written, which keep climbing while it writes a long
# file or thinks, so you can tell it's getting on even with tool calls hidden.
SPINNER = "·✢*✶✻✽✻✶*✢"
SPIN_SECONDS = 0.12
ACTIVE = {STARTING, WORKING}


def elapsed(seconds: float) -> str:
    """How long a turn has run, counting the seconds: `12s`, `1m 04s`, `1h 02m`."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def token_count(n: int) -> str:
    return str(n) if n < 1000 else f"{n / 1000:.1f}k"


def activity_line(d: DrivenSession, at: datetime, frame: int, palette: Palette, typing: bool = False,
                  width: int = 0) -> Text:
    """`✻ Running Bash: npm test (1m 04s · ↓ 1.2k tokens · x stops it)`. To fit `width`, what
    it's doing is cut, so the time and tokens stay in view."""
    doing = d.detail.rstrip("…") or "working"
    doing = doing[0].upper() + doing[1:] + ("" if ": " in doing else "…")
    facts = [elapsed((at - (d.turn_started or d.since)).total_seconds())]
    if d.tokens:
        facts.append(f"↓ {token_count(d.tokens)} tokens")
    if d.state == WORKING and d.connected:
        stop = keys_mod.name("interrupt")
        facts.append(f"Esc, then {stop} stops it" if typing else f"{stop} stops it")
    tail = Text(f" ({' · '.join(facts)})", style="dim")
    what = Text(doing, style=palette.claude)
    if width:
        what.truncate(max(8, width - 2 - tail.cell_len), overflow="ellipsis")
    return Text.assemble((SPINNER[frame % len(SPINNER)] + " ", f"bold {palette.claude}"), what, tail,
                         no_wrap=True, overflow="ellipsis")


def own_autopilot(d: DrivenSession) -> str | None:
    """The session's own autopilot level, set with p; None when it follows your setting."""
    return d.autopilot if d.own_autopilot else None


def pilot_label(d: DrivenSession, own: str = ", this pane") -> str:
    """Autopilot on a pane: its level, and `own` when it's this session's, set with p, rather than your
    setting's. Nothing when it's off, as your setting is."""
    if d.autopilot == "off" and not d.own_autopilot:
        return ""
    return f"autopilot {d.autopilot}{own if d.own_autopilot else ''}"


def placeholder(d: DrivenSession) -> str:
    if d.state == PERMISSION:
        return "Type a reason to deny, or press Esc and 1/2/3"
    if d.state == QUESTION:
        return "Type your own answer…"
    if d.state == APPROVAL:
        return "What should change in the plan?"
    program, speaker, _ = _program(d)
    if d.state == STARTING:
        return f"Starting {program}…"
    if d.state == PAUSED:
        return "Type to continue this session…  (Enter to send, Esc to leave the box)"
    if d.state in (ENDED, FAILED):
        return "Session closed"
    pilot = pilot_label(d, " for this pane") if d.on_turn_end is None else ""  # the coordinator's: not autopilot's
    pilot = f"{pilot}, {keys_mod.name('autopilot')} changes it · " if pilot else ""
    if d.state == WORKING:
        return f"Message {speaker}… it reads this at its next step  ({pilot}Enter to send, Esc to leave the box)"
    return f"Message {speaker}…  ({pilot}Enter to send, Esc to leave the box)"


class ImageInput(MessageBox):
    """A box a message is typed in, with images to go with it: Alt+V (or Ctrl+V, where the
    terminal lets it through) pastes an image from the clipboard, and Backspace in the empty
    box takes the last one off."""

    def paste_image(self, otherwise: Callable[[], None] | None = None) -> None:
        raise NotImplementedError

    def drop_image(self) -> bool:
        raise NotImplementedError

    async def _on_key(self, event) -> None:
        if event.key == "alt+v":
            event.stop()
            event.prevent_default()
            self.paste_image()
            return
        if event.key == "backspace" and not self.value and self.drop_image():
            event.stop()
            event.prevent_default()
            return
        await super()._on_key(event)

    def action_paste(self) -> None:
        # Ctrl+V: an image on the clipboard goes with your message, else paste text as usual.
        self.paste_image(otherwise=super().action_paste)


class ComposerInput(ImageInput):
    """With the box empty and a request pending, digits answer the request instead of typing.
    While the command menu is open, the arrows, Tab, Enter and Esc work the menu."""

    MENU_KEYS = {"up", "down", "pageup", "pagedown", "tab", "enter", "escape"}

    def __init__(self, key: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.session_key = key

    def paste_image(self, otherwise: Callable[[], None] | None = None) -> None:
        self.app.paste_image(self.session_key, otherwise)  # type: ignore[attr-defined]

    def drop_image(self) -> bool:
        return self.app.drop_image(self.session_key)  # type: ignore[attr-defined]

    async def _on_key(self, event) -> None:
        if event.character and event.character.isdigit() and not self.value:
            if self.app.driven_has_request(self.session_key):  # type: ignore[attr-defined]
                event.stop()
                event.prevent_default()
                self.app.answer_request(self.session_key, int(event.character))  # type: ignore[attr-defined]
                return
        composer = self.parent
        if event.key in self.MENU_KEYS and isinstance(composer, Composer) and composer.menu_open:
            event.stop()
            event.prevent_default()
            composer.menu_key(event.key)
            return
        self.app.wrote(self.session_key)  # type: ignore[attr-defined]
        await super()._on_key(event)


class FirstMessageInput(ImageInput):
    """The new-session dialog's first message: images pasted here go with it."""

    def paste_image(self, otherwise: Callable[[], None] | None = None) -> None:
        self.screen.paste_image(otherwise)  # type: ignore[attr-defined]

    def drop_image(self) -> bool:
        return self.screen.drop_image()  # type: ignore[attr-defined]


def images_line(images: list) -> Text:
    line = Text()
    for n, image in enumerate(images, start=1):
        line.append(f"[Image #{n}]", style="bold")
        line.append(f" {image.size}  ", style="dim")
    line.append("· Backspace in an empty box removes the last", style="dim")
    return line


class CommandMenu(OptionList, can_focus=False):
    """Claude Code's slash commands matching what you've typed, or your other sessions after an @.
    The box keeps the focus."""


def default_hint(claude_code: bool = True, quiet: bool = False, others: str = "") -> Text:
    """Under the box: what to type, with your key for the keys list. Another program's has its own
    commands. `others`: that program's name, where @ has its other sessions. `quiet`: quiet
    alerts are on, so it can go in front."""
    typed = "Type / for Claude Code's commands, @ for your other sessions" if claude_code else \
        f"Type / for commands{f', @ for your other {others} sessions' if others else ''}"
    return Text(f"{typed} · Shift+Enter starts a new line · Esc leaves the box; then "
                f"{keys_mod.name('show-keys')} lists every key · Alt+V pastes an image"
                f"{' · Alt+Z puts it in front' if quiet else ''}", style="dim")


MENU_HINT = "↑↓ choose · Tab fills it in · Enter runs it · Esc closes the list"


def mention_hint(speaker: str = "Claude") -> str:
    return f"↑↓ choose · Tab or Enter puts it in · Esc closes the list · {speaker} can ask it or tell it for you"


# Your other sessions -------------------------------------------------------------------------
# Claude Code lets Claude message your other sessions on this machine, by the name each has there.
# A session's name is its folder's with two characters after it unless it's been given one, so @
# lists them by what agentlens calls them, and puts in the name Claude Code knows them by. Another
# program's sessions message each other with the tool agentlens gives them (agentlens.peers), which takes the title.

@dataclass(frozen=True)
class Mention:
    name: str  # Claude Code's name for it, which a message to it goes by; another program's: its title
    title: str  # what the wall calls it
    where: str  # its project, and worktree
    state: str
    key: str = ""  # one paused here, by its pane: Claude Code doesn't list it, so a message naming it starts it
    called: str = ""  # its id, where another has its title too: what tells them apart to the tool that messages it

    @property
    def text(self) -> str:
        """As Claude Code writes a mention: in quotes, a name with more than letters, digits, - and _."""
        return f"@{self.name}" if PLAIN_NAME.fullmatch(self.name) else f'@"{self.name}"'


PLAIN_NAME = re.compile(r"[A-Za-z0-9_-]+")
MENTION_AT = re.compile(r'(?:^|\s)@([^\s@"]*)$')  # an @ you're typing a name after


def mention_at(line: str) -> str | None:
    """What you've typed of a session's name, if the line up to the cursor ends in a mention."""
    m = MENTION_AT.search(line)
    return m[1] if m else None


def suggest_mentions(sessions: Iterable[Mention], typed: str) -> list[Mention]:
    """The sessions what you've typed after the @ could be: a title or name starting with it, then
    one with a word that does, then one with it anywhere, each in the wall's order."""
    q = typed.lower()

    def rank(m: Mention) -> int | None:
        names = (m.title.lower(), m.name.lower())
        if any(n.startswith(q) for n in names):
            return 0
        if any(w.startswith(q) for n in names for w in re.split(r"[^a-z0-9]+", n)):
            return 1
        return 2 if any(q in n for n in (*names, m.where.lower())) else None

    ranked = [(r, i, m) for i, m in enumerate(sessions) if (r := rank(m)) is not None]
    return [m for _, _, m in sorted(ranked, key=lambda rim: rim[:2])]


def mentions_in(text: str, sessions: Iterable[Mention]) -> list[Mention]:
    """The sessions a message names, as @ puts them in, or as you'd type them."""
    return [m for m in sessions if re.search(re.escape(m.text) + r"(?![\w-])", text)]


def mention_note(mentions: list[Mention], program: str = "Claude Code", tool: str = "") -> str:
    """`program`: the one they all run in. `tool`: what its model messages them with, if not its own way.
    What Claude is told with your message about the sessions it names. Typed in Claude Code's own
    box, a mention comes with a note saying which session it is; sent through the SDK, it's only
    text, and Claude can take @"Shared links" for a placeholder."""
    if not mentions:
        return ""
    names = " and ".join(m.text + (f" (id {m.called})" if m.called else "") for m in mentions)
    by = f" with {tool}" if tool else ""
    if len(mentions) == 1:
        return f"({names} is another of my {program} sessions on this machine, which you can message by that name{by}.)"
    return f"({names} are other {program} sessions of mine on this machine, which you can message by those names{by}.)"


def mention_line(m: Mention, width: int, max_width: int) -> Text:
    """`Shared links   tubeless · shared-links · waiting on you`, and the name Claude Code knows it by
    when that isn't its title."""
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(m.title, style="bold")
    line.append(" " * max(2, width - len(m.title)))
    about = [m.where, m.state] if m.name == m.title else [m.name, m.where, m.state]
    line.append(" · ".join(part for part in about if part), style="dim")
    if max_width > 0:
        line.truncate(max_width, overflow="ellipsis")
    return line


def menu_left(s: Suggestion) -> tuple[str, str]:
    """The name column: `/model` and its argument hint, or an argument's value."""
    if s.choice is not None:
        return s.choice.value, ""
    hint = s.command.hint if len(s.command.hint) <= 24 else s.command.hint[:23] + "…"
    return f"/{s.command.name}", f" {hint}" if hint else ""


def menu_line(s: Suggestion, width: int, max_width: int) -> Text:
    """`/model <model>   Set the AI model for Claude Code`, or for an argument `opus   Opus 5.5 · ...`.
    One line each, cut to fit: skills' descriptions run to paragraphs."""
    name, hint = menu_left(s)
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(name, style="bold")
    line.append(hint, style="dim")
    line.append(" " * max(2, width - len(name) - len(hint)))
    if s.choice is not None:
        about = " · ".join(part for part in (s.choice.label, s.choice.description) if part)
    else:
        about = s.command.description
    if about:
        line.append(about.splitlines()[0], style="dim")
    if max_width > 0:
        line.truncate(max_width, overflow="ellipsis")
    return line


def command_hint(catalog: Catalog, text: str) -> Text | None:
    """Under the box while you type a command's argument: what it takes, as Claude Code says."""
    if not text.startswith("/") or " " not in text:
        return None
    command = catalog.find(text[1:].split(" ", 1)[0])
    if command is None:
        return None
    hint = Text(f"/{command.name}", style="bold")
    if command.hint:
        hint.append(f" {command.hint}")
    if command.description:
        hint.append(f"  {command.description.splitlines()[0]}", style="dim")
    hint.no_wrap, hint.overflow = True, "ellipsis"
    return hint


class Composer(Vertical):
    """Request card plus the input box for one driven session, the line that shows Claude working
    on your message, and the command menu that opens when you type / (Claude Code's own commands,
    as in its terminal)."""

    BINDINGS = [Binding("escape", "leave", "Leave box", show=False)]
    MENU_ROWS = 50  # the list scrolls; its height is set in CSS

    def __init__(self, key: str, **kwargs) -> None:
        super().__init__(classes="composer", **kwargs)
        self.key = key
        self._card_key: tuple | None = None
        self._images: list = []  # the pasted images the line above the box shows
        self.suggestions: list[Suggestion | Mention] = []  # the menu's: commands, or sessions after an @
        self._blocked = False  # a request is pending: the box answers it, so no menu
        self._driven: DrivenSession | None = None
        self._palette = Palette()
        self._spinner = None  # turns the activity line while Claude works
        self._hint = default_hint()  # the line under the box

    def compose(self) -> ComposeResult:
        yield Selectable(classes="request")  # so you can copy from a plan, or click its links
        yield Static(classes="composer-status")  # shown while Claude works (the composer's .working)
        yield Static(classes="composer-images")
        yield ComposerInput(self.key, classes="composer-input")
        yield CommandMenu(classes="command-menu", compact=True, markup=False)
        self._hint = self._plain_hint()
        yield Static(self._hint, classes="composer-hint")

    def _plain_hint(self) -> Text:
        typeable = getattr(self.app, "typeable", None)
        driven = typeable(self.key) if typeable is not None else None
        quiet = getattr(self.app, "quiet", None)
        provider = getattr(driven, "provider", providers.CLAUDE)
        names = getattr(self.app, "can_mention", None)
        return default_hint(provider == providers.CLAUDE, quiet=quiet is not None and quiet(),
                            others=providers.get(provider).name if names is not None and names(self.key) else "")

    def on_mount(self) -> None:
        self.query_one(CommandMenu).display = False
        self.query_one(".composer-images", Static).display = False

    def show(self, d: DrivenSession, palette: Palette) -> None:
        try:
            card = self.query_one(".request", Selectable)
            box = self.query_one(ComposerInput)
            images = self.query_one(".composer-images", Static)
        except Exception:  # noqa: BLE001 - not composed yet
            return
        if d.images != self._images:
            self._images = list(d.images)
            images.display = bool(d.images)
            images.update(images_line(d.images))
        # This runs on every streamed word; only rebuild the card when what it shows changes.
        p = d.pending
        card_key = (p, len(p.answers) if p else 0, d.state, d.error, palette, keys_mod.name("claude-code"),
                    keys_mod.name("new-session"))  # the keys it names
        if card_key != self._card_key:
            self._card_key = card_key
            rendered = request_card(d, palette)
            card.display = rendered is not None
            if rendered is not None:
                card.show(rendered)
        box.placeholder = placeholder(d)
        box.disabled = d.state in (ENDED, FAILED, STARTING)
        blocked = d.pending is not None or box.disabled
        if blocked != self._blocked:
            self._blocked = blocked
            self.update_menu(box.value)
        self._driven, self._palette = d, palette
        working = d.state in ACTIVE
        if working != self.has_class("working"):
            self.set_class(working, "working")
            if self._spinner is None:
                self._spinner = self.set_interval(SPIN_SECONDS, self._spin, pause=True)
            if working:
                self._spin()  # at once, with the message you just sent
                self._spinner.resume()
            else:
                self._spinner.pause()

    def _spin(self) -> None:
        d = self._driven
        try:
            if d is None or not self.screen.is_current:
                return  # under the zoomed-in view, say: nothing to draw
            status = self.query_one(".composer-status", Static)
            box = self.query_one(ComposerInput)
        except Exception:  # noqa: BLE001 - being removed
            return
        line = activity_line(d, now(), int(time.monotonic() / SPIN_SECONDS), self._palette, typing=box.has_focus,
                             width=self.content_region.width)
        status.update(line, layout=False)  # one line, always: no need to lay out the screen again

    # The command menu ----------------------------------------------------------------------

    @property
    def menu_open(self) -> bool:
        return bool(self.suggestions)

    def _catalog(self) -> Catalog:
        return self.app.command_catalog(self.key)  # type: ignore[attr-defined]

    def _sessions(self) -> list[Mention]:
        return self.app.mentionable(self.key)  # type: ignore[attr-defined]

    @on(TextArea.Changed)
    def _changed(self, event: TextArea.Changed) -> None:
        self.update_menu(event.text_area.text)

    def update_menu(self, text: str) -> None:
        try:
            menu = self.query_one(CommandMenu)
            box = self.query_one(ComposerInput)
        except Exception:  # noqa: BLE001 - not composed yet
            return
        catalog = self._catalog()
        commands = [] if self._blocked else catalog.suggest(text)[:self.MENU_ROWS]
        typed = None if self._blocked or commands else mention_at(self._line_to_cursor(box))
        mentions = [] if typed is None else suggest_mentions(self._sessions(), typed)[:self.MENU_ROWS]
        self.suggestions = [*commands, *mentions]
        menu.display = bool(self.suggestions)
        room = self.content_region.width - 2  # the list's scrollbar
        if commands:
            width = min(32, max(sum(map(len, menu_left(s))) for s in commands) + 2, max(12, room // 2))
            menu.set_options([menu_line(s, width, room) for s in commands])
            menu.highlighted = 0
            self._show_hint(Text(MENU_HINT, style="dim"))
        elif mentions:
            width = min(40, max(len(m.title) for m in mentions) + 2, max(12, room // 2))
            menu.set_options([mention_line(m, width, room) for m in mentions])
            menu.highlighted = 0
            speaker = providers.get(providers.of(self.key) if self._driven is None else self._driven.provider).speaker
            self._show_hint(Text(mention_hint(speaker), style="dim"))
        else:
            if menu.option_count:
                menu.clear_options()
            self._show_hint(command_hint(catalog, text) or self._plain_hint())

    @staticmethod
    def _line_to_cursor(box: ComposerInput) -> str:
        row, column = box.cursor_location
        return box.document.get_line(row)[:column]

    def _show_hint(self, hint: Text) -> None:
        # This runs on every key you type. A new hint lays the screen out again, in case it wraps
        # differently; the same one, as while you type a message, leaves it be.
        if hint != self._hint:
            self._hint = hint
            self.query_one(".composer-hint", Static).update(hint)

    def close_menu(self) -> None:
        self.suggestions = []
        self.query_one(CommandMenu).display = False
        self._show_hint(self._plain_hint())

    def menu_key(self, key: str) -> None:
        menu = self.query_one(CommandMenu)
        if key == "up":
            menu.action_cursor_up()
        elif key == "down":
            menu.action_cursor_down()
        elif key == "pageup":
            menu.action_page_up()
        elif key == "pagedown":
            menu.action_page_down()
        elif key == "escape":
            self.close_menu()
        else:
            self.accept(run=key == "enter")

    def accept(self, run: bool) -> None:
        """Tab fills the highlighted command in; Enter runs it, unless it needs an argument,
        in which case it's filled in and the menu offers the argument's values if there are any."""
        if not self.suggestions:
            return
        index = self.query_one(CommandMenu).highlighted or 0
        s = self.suggestions[min(index, len(self.suggestions) - 1)]
        box = self.query_one(ComposerInput)
        if isinstance(s, Mention):  # part of a sentence, so Enter puts it in too, and you go on typing
            row, column = box.cursor_location
            typed = mention_at(self._line_to_cursor(box)) or ""
            box.replace(f"{s.text} ", (row, column - len(typed) - 1), (row, column), maintain_selection_offset=False)
            return  # TextArea.Changed closes the menu: the @ is behind you
        if s.choice is None and (not run or s.command.needs_argument):
            box.value = s.text + " "
            return  # TextArea.Changed reopens the menu with the argument's values, if any
        if not run:
            box.value = s.text
            return
        box.value = ""
        self.close_menu()
        self.app.composer_submit(self.key, s.text)  # type: ignore[attr-defined]

    @on(OptionList.OptionSelected)
    def _clicked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.query_one(CommandMenu).highlighted = event.option_index
        self.accept(run=True)
        self.focus_input()

    def focus_input(self) -> None:
        box = self.query_one(ComposerInput)
        if not box.disabled:
            box.focus()

    def action_leave(self) -> None:
        parent = self.parent
        while parent is not None and not getattr(parent, "can_focus", False):
            parent = parent.parent
        if parent is not None:
            parent.focus()
        elif hasattr(self.screen, "action_focus_conversation"):
            self.screen.action_focus_conversation()  # zoomed in: the conversation, where → reaches the files
        else:
            self.screen.set_focus(None)

    @on(MessageBox.Submitted)
    def _submitted(self, event: MessageBox.Submitted) -> None:
        text = event.value
        event.box.value = ""
        self.app.wrote(self.key)  # type: ignore[attr-defined]
        self.app.composer_submit(self.key, text)  # type: ignore[attr-defined]


class NewSessionScreen(PacedScreen, ModalScreen[dict | None]):
    """Start a session agentlens runs itself: folder, first message, permission mode, model. Or a goal
    for the coordinator, whose lead starts with the goal as its first message; with `both`, you pick
    which at the top (Ctrl+G switches), starting on `goal`. `models`: the ones Claude Code offers.
    `machine`: another of yours, whose agentlens starts the session in a folder there: a session only,
    and its folder isn't looked for here. `runs`: the programs it can run a session in (agentlens.providers), the
    first to begin with; with more than one, you pick. `leads`: the same, for a goal's lead. `modes`: the mode each of
    them but Claude Code begins with (Config.mode_for); `others`: the models each has said it offers."""

    BINDINGS = [Binding("escape", "cancel", "Cancel"),
                Binding("ctrl+g", "switch_kind", "Session or goal", show=False, priority=True)]

    def __init__(self, folder: str, mode: str, space: Callable[[str, str, bool], str] | None = None,
                 goal: bool = False, both: bool = False, models: list[Choice] | None = None,
                 machine: str = "", runs: list[str] | None = None, leads: list[str] | None = None,
                 modes: dict[str, str] | None = None, others: dict[str, list[Choice]] | None = None) -> None:
        super().__init__()
        self.runs = list(runs or [providers.CLAUDE])
        self.leads = list(leads or [providers.CLAUDE])
        self.folder, self.mode = folder, mode if mode in PERMISSION_MODES else "default"
        self.offered = {providers.CLAUDE: models or [], **(others or {})}
        self.modes = {**(modes or {}), providers.CLAUDE: self.mode}
        self.machine = machine
        # The space a session (or a goal's lead, the bool) started in this folder, with this first message, goes in.
        self.space = None if machine else space
        self.images: list = []  # pasted into the first message's box, to go with it
        # A goal for the coordinator: its first message is the goal, and the mode its sessions'. Its lead runs here.
        self.goal = goal and not machine
        self.provider = self._programs[0]
        self.both = both and not machine  # it starts either, and says which at the top
        self._shown_modes = [mode for _, mode in self._modes()]

    def compose(self) -> ComposeResult:
        with Vertical(id="new-dialog"):
            yield Label(self._title(), id="new-title")
            yield Static(self._about(), id="new-about")
            if self.both:
                yield Select([("A session", "session"), ("A goal, for the coordinator", "goal")],
                             value="goal" if self.goal else "session", allow_blank=False, id="new-kind")
            if max(len(self.runs), len(self.leads)) > 1:
                runs = Select(self._program_options(), value=self.provider, allow_blank=False, id="new-runs")
                runs.display = len(self._programs) > 1
                yield runs
            with Horizontal(id="new-folder-row"):
                yield TextInput(self.folder, placeholder=f"Folder on {self.machine}" if self.machine
                                else "Folder to work in", id="new-folder")
                if not self.machine:  # its folders are there
                    yield Button("Browse…", id="new-browse")
            # The folder isn't always the space's: in a space you made, it goes in that space wherever it works.
            yield Static(self._space_line(self.folder, ""), id="new-space")
            mode = Select(self._modes(), value=self._mode(), allow_blank=False, id="new-mode")
            mode.display = self._picks_mode
            yield mode
            # Always its program's default to begin with: a model you picked once is for that session.
            model = Select(model_options(self.offered.get(self.provider, []), self.provider), value=DEFAULT_MODEL,
                           allow_blank=False, id="new-model")
            model.display = not self.goal and self._picks  # a goal's lead starts on the default; its sessions on
            yield model  # what it gives them
            yield Static(self._note(self.folder), id="new-note")
            yield FirstMessageInput(placeholder=self._placeholder(), id="new-prompt")
            yield Static(id="new-images")
            yield Static(id="new-error")

    @property
    def _picks(self) -> bool:
        """Whether you pick how its program starts a session: its mode and its model."""
        return self._claude_code or not providers.get(self.provider, runs=True).missing(providers.PICK)

    @property
    def _picks_mode(self) -> bool:
        """A goal's is for the sessions it starts in its lead's program."""
        return self._claude_code or self._picks and bool(providers.get(self.provider).modes)

    def _modes(self) -> list[tuple[str, str]]:
        # Another program without any still needs one for the picker, which doesn't show then.
        return [(label, mode) for mode, label in (providers.get(self.provider).modes or MODE_LABELS).items()]

    def _mode(self) -> str:
        """What the picker begins with for the program picked: what you last picked for it here."""
        offered = [mode for _, mode in self._modes()]
        return self.modes[self.provider] if self.modes.get(self.provider) in offered else offered[0]

    def offer_models(self, models: list[Choice], provider: str = providers.CLAUDE) -> None:
        """A newer list from a program, come while the dialog is open: a model you've picked stays picked."""
        self.offered[provider] = models
        if provider == self.provider:
            self.call_after_refresh(self._show_models)  # it may come before the pickers are all there

    def _show_models(self) -> None:
        options = model_options(self.offered.get(self.provider, []), self.provider)
        for select in self.query("#new-model").results(Select):
            picked = select.value
            select.set_options(options)
            select.value = picked if any(value == picked for _, value in options) else DEFAULT_MODEL

    def _title(self) -> Text:
        if self.machine:
            return Text(f"New session on {self.machine}", style="bold")
        return Text("New goal" if self.goal else "New session", style="bold")

    @property
    def _programs(self) -> list[str]:
        return self.leads if self.goal else self.runs

    def _program_options(self) -> list[tuple[str, str]]:
        return [(f"{'Led by' if self.goal else 'Runs in'} {providers.get(p).name}", p) for p in self._programs]

    @property
    def _claude_code(self) -> bool:
        return self.provider == providers.CLAUDE

    def _about(self) -> Text:
        if self.goal:
            about = (f"A lead {providers.get(self.provider).speaker} plans it in this folder, starts a session for each part and "
                     "keeps them going. "
                     "It reads the repository but changes nothing itself. Experimental.")
        elif self.machine:
            about = (f"agentlens on {self.machine} runs your own {providers.get(self.provider).name} there, in this folder of that machine's, "
                     "typeable right here.")
        elif not self._claude_code:
            about = f"Runs your own {providers.get(self.provider).name} in this folder, typeable right here. Experimental."
        else:
            about = "Runs your own Claude Code in this folder, typeable right here."
        if self.both:
            about += f" Ctrl+G: {'a session' if self.goal else 'a goal'} instead."
        return Text(about, style="dim")

    def _note(self, folder: str) -> Text:
        if self.goal and not self._claude_code:
            mode = "The mode is for the sessions it starts." if self._picks_mode else (
                "Its sessions' approvals and sandbox are as you've set them up in "
                f"{providers.get(self.provider).name}.")
            return Text(f"{mode} Each push in one waits for you.", style="dim")
        if self.machine or not self._claude_code:
            return Text("")  # what this machine's Claude Code trusts says nothing of that one's, or of Codex
        return Text("The mode is for the sessions it starts.", style="dim") if self.goal else folder_note(folder)

    def _placeholder(self) -> str:
        if self.goal:
            return "What should get done? Enter to start, Shift+Enter for a new line"
        return "First message (optional, Alt+V pastes an image), Enter to start, Shift+Enter for a new line"

    def action_switch_kind(self) -> None:
        if self.both:
            self.query_one("#new-kind", Select).value = "session" if self.goal else "goal"

    @on(Select.Changed, "#new-kind")
    def _kind_changed(self, event: Select.Changed) -> None:
        if (event.value == "goal") == self.goal:
            return
        self.goal = event.value == "goal"
        if self.provider not in self._programs:
            self.provider = self._programs[0]
        for runs in self.query("#new-runs").results(Select):
            with runs.prevent(Select.Changed):
                runs.set_options(self._program_options())
                runs.value = self.provider
            runs.display = len(self._programs) > 1
        self._show_program()
        self.query_one("#new-prompt", MessageBox).placeholder = self._placeholder()
        self.query_one("#new-error", Static).update("")
        self._show_space()

    @on(Select.Changed, "#new-runs")
    def _runs_changed(self, event: Select.Changed) -> None:
        if event.value != self.provider:
            self.provider = str(event.value)
            self._show_program()

    def _show_program(self) -> None:
        """What the dialog says and offers, for a goal or a session, and for the program it runs in."""
        self.query_one("#new-title", Label).update(self._title())
        self.query_one("#new-about", Static).update(self._about())
        self.query_one("#new-note", Static).update(self._note(self._folder()))
        mode = self.query_one("#new-mode", Select)
        if [value for _, value in self._modes()] != self._shown_modes:
            self._shown_modes = [value for _, value in self._modes()]
            with mode.prevent(Select.Changed):
                mode.set_options(self._modes())
                mode.value = self._mode()
        mode.display = self._picks_mode
        self._show_models()
        self.query_one("#new-model", Select).display = not self.goal and self._picks

    @on(Select.Changed, "#new-mode")
    def _mode_changed(self, event: Select.Changed) -> None:
        if event.value in self._shown_modes:
            self.modes[self.provider] = str(event.value)  # kept while you look at another program

    def _folder(self) -> str:
        return self.query_one("#new-folder", TextInput).value.strip().strip('"')

    def on_mount(self) -> None:
        self.query_one("#new-prompt", MessageBox).focus()
        self._show_images()

    def paste_image(self, otherwise: Callable[[], None] | None = None) -> None:
        self.app.paste_image_onto(self.images, otherwise, then=self._show_images)  # type: ignore[attr-defined]

    def drop_image(self) -> bool:
        if not self.images:
            return False
        self.images.pop()
        self._show_images()
        return True

    def _show_images(self) -> None:
        line = self.query_one("#new-images", Static)
        line.display = bool(self.images)
        line.update(images_line(self.images))

    @on(TextInput.Changed, "#new-folder")
    def _folder_changed(self, event: TextInput.Changed) -> None:
        self.query_one("#new-note", Static).update(self._note(event.value.strip().strip('"')))
        self._show_space()

    @on(TextArea.Changed, "#new-prompt")
    def _show_space(self) -> None:
        prompt = self.query_one("#new-prompt", MessageBox).value
        self.query_one("#new-space", Static).update(self._space_line(self._folder(), prompt))

    def _space_line(self, folder: str, prompt: str) -> Text:
        name = self.space(folder, prompt, self.goal) if self.space else ""
        return Text.assemble("Opens in the ", (name, "bold"), " space") if name else Text("")

    @on(Button.Pressed, "#new-browse")
    def _browse(self) -> None:
        box = self.query_one("#new-folder", TextInput)

        def picked(folder: str | None) -> None:
            if folder:
                box.value = folder
                self.query_one("#new-error", Static).update("")
            self.query_one("#new-prompt", MessageBox).focus()

        self.app.push_screen(FolderPickerScreen(box.value.strip().strip('"')), picked)

    @on(TextInput.Submitted)
    @on(MessageBox.Submitted)
    def _start(self) -> None:
        folder = self._folder()
        if self.machine:
            if not folder:
                self.query_one("#new-error", Static).update(Text(f"Say which folder on {self.machine}.", style="red"))
                self.query_one("#new-folder", TextInput).focus()
                return
            model = str(self.query_one("#new-model", Select).value)
            self.dismiss({  # its path as typed: that machine's, which this one's Path would rewrite
                "cwd": folder, "prompt": self.query_one("#new-prompt", MessageBox).value, "images": list(self.images),
                "mode": self.query_one("#new-mode", Select).value,
                "model": None if model == DEFAULT_MODEL else model, "goal": False, "provider": self.provider,
            })
            return
        if not folder or not Path(folder).is_dir():
            self.query_one("#new-error", Static).update(Text(f"No such folder: {folder}", style="red"))
            self.query_one("#new-folder", TextInput).focus()
            return
        if self.goal and not self.query_one("#new-prompt", MessageBox).value.strip():
            self.query_one("#new-error", Static).update(Text("Say what the goal is.", style="red"))
            return
        model = str(self.query_one("#new-model", Select).value)
        self.dismiss({
            "cwd": str(Path(folder)),
            "prompt": self.query_one("#new-prompt", MessageBox).value,
            "images": list(self.images),
            "mode": str(self.query_one("#new-mode", Select).value),
            "model": None if self.goal or model == DEFAULT_MODEL else model,  # None: its program's own
            "goal": self.goal,
            "provider": self.provider,
        })

    def action_cancel(self) -> None:
        self.dismiss(None)


def folder_note(folder: str) -> Text:
    """What starting a session here means for detaching it later."""
    if not folder or not Path(folder).is_dir():
        return Text("")
    if is_home(folder):
        return Text("Your home folder: fine for a quick session, but Claude Code can't take sessions here into "
                    "the background, so they can't be detached later. Use a project folder for that.",
                    style="yellow")
    if folder_trust(folder):
        return Text("Trusted in Claude Code: sessions here can be detached to the background.", style="dim")
    return Text("Not trusted in terminal Claude Code yet. Sessions work here; detaching one later asks you to "
                "trust the folder first (Ctrl+T in the detach dialog).", style="dim")


SKIPPED_FOLDERS = {"__pycache__", "node_modules", "System Volume Information"}


def nearest_folder(text: str) -> Path:
    """The folder typed, or the closest one above it that exists, or your home folder."""
    if text:
        path = Path(text).expanduser().absolute()
        for folder in (path, *path.parents):
            if folder.is_dir():
                return folder
    return Path.home()


def list_drives() -> list[str]:
    """Drive roots on Windows (C:, D: and so on); none elsewhere, where everything is under /."""
    if os.name != "nt":
        return []
    listdrives = getattr(os, "listdrives", None)  # Python 3.12+
    if listdrives is not None:
        return listdrives()
    return [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]


class FolderTree(DirectoryTree):
    """Folders only, without hidden ones; double-clicking a folder picks it."""

    class Picked(Message):
        def __init__(self, path: Path) -> None:
            super().__init__()
            self.path = path

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        return [p for p in paths
                if not p.name.startswith((".", "$")) and p.name not in SKIPPED_FOLDERS and self._safe_is_dir(p)]

    def on_click(self, event: events.Click) -> None:
        node = self.cursor_node
        if (event.chain >= 2 and node is not None and node.data is not None
                and event.style.meta.get("line") == self.cursor_line):
            event.prevent_default()  # the first click opened it; don't fold it back up
            self.post_message(self.Picked(node.data.path))


class FolderPickerScreen(PacedScreen, ModalScreen[str | None]):
    """Pick the new session's folder by clicking through folders instead of typing the path."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("backspace", "up", "Parent folder"),
    ]

    def __init__(self, start: str) -> None:
        super().__init__()
        self.start = nearest_folder(start)
        self.chosen = self.start
        self.drives = list_drives()
        if self.drives and self.start.anchor not in self.drives:
            self.drives.append(self.start.anchor)  # a network share, say

    def compose(self) -> ComposeResult:
        with Vertical(id="folder-dialog"):
            yield Label(Text("Choose a folder", style="bold"))
            yield Static(Text("Click a folder to open it, double-click to choose it. Keys: arrows, Enter opens "
                             "or closes, Backspace goes up a level.", style="dim"))
            with Horizontal(id="folder-bar"):
                yield Button("↑ Up", id="folder-up")
                yield Button("Home", id="folder-home")
                if len(self.drives) > 1:
                    yield Select([(d, d) for d in self.drives], value=self.start.anchor, allow_blank=False,
                                 id="folder-drive")
            yield FolderTree(self.start, id="folder-tree")
            yield Static(id="folder-chosen")
            with Horizontal(id="folder-buttons"):
                yield Button("Use this folder", variant="primary", id="folder-use")
                yield Button("Cancel", id="folder-cancel")

    def on_mount(self) -> None:
        self.query_one(FolderTree).focus()
        self._show(self.start)

    def _show(self, folder: Path) -> None:
        self.chosen = folder
        self.query_one("#folder-chosen", Static).update(Text.assemble(("Folder: ", "dim"), str(folder)))
        root = Path(self.query_one(FolderTree).path)
        self.query_one("#folder-up", Button).disabled = root.parent == root

    def _go(self, folder: Path) -> None:
        self.query_one(FolderTree).path = folder
        self._show(folder)
        for drive in self.query("#folder-drive").results(Select):
            if folder.anchor in self.drives and drive.value != folder.anchor:
                drive.value = folder.anchor

    @on(Tree.NodeHighlighted, "#folder-tree")
    def _highlighted(self, event: Tree.NodeHighlighted) -> None:
        if event.node.data is not None:
            self._show(event.node.data.path)

    @on(FolderTree.Picked)
    def _picked(self, event: FolderTree.Picked) -> None:
        self.dismiss(str(event.path))

    @on(Button.Pressed, "#folder-use")
    def _use(self) -> None:
        self.dismiss(str(self.chosen))

    @on(Button.Pressed, "#folder-up")
    def action_up(self) -> None:
        root = Path(self.query_one(FolderTree).path)
        if root.parent != root:
            self._go(root.parent)

    @on(Button.Pressed, "#folder-home")
    def _home(self) -> None:
        self._go(Path.home())

    @on(Select.Changed, "#folder-drive")
    def _drive(self, event: Select.Changed) -> None:
        if event.value != Path(self.query_one(FolderTree).path).anchor:
            self._go(Path(str(event.value)))

    @on(Button.Pressed, "#folder-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class DetachScreen(PacedScreen, ModalScreen[dict | None]):
    """Hand a session to the background, with an instruction for while you're away.

    Returns {"action": "detach" | "release" | "trust", "instruction": str}, or None to cancel."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+t", "trust", "Trust this folder", priority=True),
    ]

    def __init__(self, title: str, working: bool, in_git_repo: bool, cwd: str = "",
                 trust: bool | None = True, home: bool = False, program: str = "") -> None:
        """`program`: the one it runs in, if it isn't Claude Code."""
        super().__init__()
        self.program = program
        self.session_title, self.working, self.in_git_repo = title, working, in_git_repo
        self.cwd, self.trust, self.home = cwd, trust, home

    def compose(self) -> ComposeResult:
        here, attach = keys_mod.name("bring-here"), keys_mod.name("attach")
        with Vertical(id="new-dialog"):
            yield Static(Text.assemble("Detach ", (self.session_title or "this session", "bold")))
            if self.home:
                yield Static(Text(
                    "Claude Code doesn't run background sessions in your home folder, so this one can't be "
                    f"detached. You can release it instead: it stays in History, where {here} continues it here and "
                    f"{keys_mod.name('claude-code')} in Claude Code. Start sessions in a project folder to be able "
                    "to detach them.", style="yellow"))
                keys = Text()
                keys.append(" r ", style="bold reverse")
                keys.append(" release it   ")
                keys.append(" esc ", style="bold reverse")
                keys.append(" cancel")
                yield Label(keys)
                return
            explain = Text(
                "Claude Code's background service takes the session over: it keeps working even if you close "
                f"agentlens, shows on the wall as a background session (bg), {attach} attaches to it in full Claude "
                f"Code, and {here} brings it back here.", style="dim")
            if self.program:
                explain = Text(
                    f"A {self.program} of its own takes the session over: it keeps working even if you close agentlens, shows "
                    f"on the wall as a background session (bg), {attach} opens it in full {self.program}, and {here} brings "
                    "it back here. What needs your approval waits there until you do one or the other.", style="dim")
            elif self.in_git_repo:
                explain.append("\nIn a git repository, a background session may move into its own worktree "
                               "(.claude/worktrees/) before editing files.", style="dim")
            yield Static(explain)
            if self.trust is not True:
                yield Static(Text(
                    f"{self.cwd} isn't trusted in terminal Claude Code yet, and background sessions need that. "
                    "Ctrl+T opens Claude Code there: accept the trust prompt, type /exit, and detaching "
                    "continues. Enter tries anyway.", style="yellow"))
            yield TextInput("Continue where you left off." if self.working else "",
                            placeholder="What should it do while you're away? (empty: just release it)",
                            id="detach-instruction")
            yield Static(id="detach-error")

    def on_mount(self) -> None:
        for box in self.query("#detach-instruction"):
            box.focus()

    def on_key(self, event) -> None:
        if self.home and event.character == "r":
            event.stop()
            self.dismiss({"action": "release", "instruction": ""})

    @on(TextInput.Submitted)
    def _go(self, event: TextInput.Submitted) -> None:
        instruction = event.value.strip()
        self.dismiss({"action": "detach" if instruction else "release", "instruction": instruction})

    def action_trust(self) -> None:
        if self.home:
            return
        instruction = self.query_one("#detach-instruction", TextInput).value.strip()
        if not instruction:
            self.query_one("#detach-error", Static).update(
                Text("Say what it should do in the background first.", style="red"))
            return
        self.dismiss({"action": "trust", "instruction": instruction})

    def action_cancel(self) -> None:
        self.dismiss(None)


class ChoiceScreen(PacedScreen, ModalScreen[str | None]):
    """A small question with single-key answers, e.g. confirm ending a working session. A choice
    can be several keys, comma-separated like a binding's (the keys of the action that asked),
    and shows the first."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, body: str, choices: dict[str, str]) -> None:
        super().__init__()
        self.title_text, self.body, self.choices = title, body, choices  # keys -> label

    def compose(self) -> ComposeResult:
        keys = Text()
        for key, label in self.choices.items():
            keys.append(f" {keys_mod.show(key.split(',')[0])} ", style="bold reverse")
            keys.append(f" {label}   ")
        keys.append(" esc ", style="bold reverse")
        keys.append(" cancel")
        with Vertical(id="new-dialog"):
            yield Label(Text(self.title_text, style="bold"))
            yield Static(Text(self.body, style="dim"))
            yield Label(keys)

    def on_key(self, event) -> None:
        choice = next((keys for keys in self.choices if event.key in keys.split(",")), None)
        if choice is not None:
            event.stop()
            self.dismiss(choice)

    def action_cancel(self) -> None:
        self.dismiss(None)


def now() -> datetime:
    return datetime.now(timezone.utc)
