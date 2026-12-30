"""Experimental: decision cards, for the sessions agentlens runs.

Every question a session puts to you becomes a card you can answer in half a minute without opening
the session: which session it is and what it's working on, what happened, the options and what each
leads to, a recommendation, and whether the choice can be undone. The decisions screen (b) lists the open ones,
oldest first, and a pick there goes to the session as your answer.

Cards come from:
- a session's reply: with the setting on, each session agentlens runs is told in its system prompt
  (INSTRUCTION) to end a reply that leaves you a decision with a card, in a plain-markdown shape that
  reads well in its pane and that parse() reads;
- a goal's lead: its ask_you tool takes a card's fields (FIELDS);
- autopilot: when it leaves a turn to you and the reply has no card, the same call fills one in;
- a question, plan or permission prompt waiting on you: from what it carries (from_request).

A card can be urgent: waiting on it holds up other work, or it's time-sensitive. Whoever writes it says so.

Other kinds of entry can join the list: a source gives cards of a kind of its own (KINDS names it on the
screen), with an `answer` of their own when a pick does something other than tell the session, and `sections`
when it has lists to show (a goal's summary, agentlens.goal_wall).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

DECISION = "decision"
# Each kind of entry the decisions screen lists, by the word its cards start with there.
KINDS = {DECISION: "Decision"}

# Who wrote a card.
CLAUDE = "claude"  # the session, in its reply
COORDINATOR = "coordinator"  # a goal's lead, with ask_you
AUTOPILOT = "autopilot"  # autopilot, from the reply, when it left the turn to you
REQUEST = "request"  # agentlens, from a question, plan or permission prompt waiting on you

OPTIONS = 9  # the most a card has: a number key picks each
QUESTION_CHARS = 600
LINE_CHARS = 300  # of each of its other lines
HAPPENED_CHARS = 600


@dataclass
class Option:
    label: str  # what picking it sends the session, as your answer
    leads_to: str = ""


@dataclass
class Card:
    question: str  # what's to decide
    goal: str = ""  # what the session is working on, as its writer says
    happened: str = ""  # what led to it
    options: list[Option] = field(default_factory=list)
    recommended: int = 0  # the option recommended, from 1; 0: none
    why: str = ""  # the recommendation, in its writer's words
    undo: str = ""  # whether the choice can be undone, and how hard that would be
    urgent: bool = False  # waiting on it holds up other work, or it's time-sensitive
    urgent_why: str = ""
    by: str = CLAUDE
    kind: str = DECISION
    # For a kind of entry with more to say, after what happened: lists under a heading each, one item a line (a goal's
    # summary: what was delivered, what's left to check).
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    # Where the screen lists it: the session's pane (Enter opens it), what the wall calls that, and since when.
    key: str = ""
    asked: str = ""  # what you asked the session first, for a card that doesn't say what it's working on
    title: str = ""
    at: datetime | None = None
    # For a kind of entry whose answer isn't a message to its session: what a pick does, given the option's
    # number (0 for an answer you typed) and the answer. None: agentlens sends the answer to the session.
    answer: Callable[[int, str], None] | None = field(default=None, compare=False, repr=False)

    @property
    def id(self) -> str:
        """Which card it is, as the list is drawn again."""
        return f"{self.kind}:{self.key}:{self.at.isoformat() if self.at else ''}"

    def fields(self) -> dict:
        """What its writer gave, to keep (a lead's, in goals.json): from_fields reads it back."""
        return {"question": self.question, "goal": self.goal, "happened": self.happened,
                "options": [{"label": o.label, "leads_to": o.leads_to} for o in self.options],
                "recommended": self.recommended, "why": self.why, "undo": self.undo, "urgent": self.urgent,
                "urgent_why": self.urgent_why, "at": self.at.isoformat() if self.at else ""}


# The card's shape in a reply, which INSTRUCTION gives and parse() reads: keep the two in step.
INSTRUCTION = """The user runs several Claude Code sessions at once in agentlens, and answers what they ask \
from a list of decisions, often without this conversation in front of them. So when you need the user to \
decide something before you go on, end your reply with the decision as a card in exactly this shape, so they \
can answer it in half a minute on its own:

**Decision:** the question, in one line
**Working on:** what this session is working on, in a line: its task, not this decision
**What happened:** what you did or found that led here, in a line or two
**Options:**
1. **A short name for the first option**: what picking it leads to, in a sentence
2. **A short name for the second option**: what picking it leads to, in a sentence
**Recommendation:** the number of the option you recommend, and why, in a line
**Can be undone:** whether the choice can be undone later, and how hard that would be
**Urgent:** yes, and why

The card is read on its own, among cards from all their sessions: name what you mean (the file, the branch, \
the ticket) rather than point back at this conversation, and keep each part to the length it says. Leave the \
Urgent line out unless waiting on the answer holds up other work or it's time-sensitive. One decision a card: \
if you need more, ask the one that comes first. An option's name is what the user's answer says if they pick \
it, so keep it short and plain. With no options to offer, leave the Options lines out: they type their answer. \
A reply that asks them nothing has no card. When you ask with AskUserQuestion instead, put what this session is \
working on and what happened in the question, briefly, and in each option's description what it leads to and \
whether it can be undone; add "(Recommended)" to the label of the one you recommend."""

# With quiet alerts on too: a reply without a card is taken as done.
QUIET = """The user is called only for a reply that ends with a card. So when you can't go on until they do something \
themselves, such as sign in or restart an app, put that as the card too, with no options. A reply with no card says \
you're done and nothing waits on them."""

# A goal's lead gives these with ask_you, and autopilot when it writes one: the card as the decisions screen shows it.
FIELDS = {
    "goal": {"type": "string", "description": "What it's working on, in a line: the goal or the task, not this "
                                              "decision"},
    "happened": {"type": "string", "description": "What happened that led to this question, in a line or two"},
    "options": {"type": "array", "description": f"The choices, if it's a pick, at most {OPTIONS}: none if they "
                "type their answer", "items": {
                    "type": "object", "required": ["label", "leads_to"],
                    "properties": {"label": {"type": "string", "description": "A short name for it: their answer "
                                                                              "says this if they pick it"},
                                   "leads_to": {"type": "string", "description": "What picking it leads to, in "
                                                                                 "a sentence"}}}},
    "recommended": {"type": "integer", "description": "The number of the option you recommend, from 1; 0 for none"},
    "why": {"type": "string", "description": "Why you recommend it, in a line"},
    "undo": {"type": "string", "description": "Whether the choice can be undone later, and how hard that would be"},
    "urgent": {"type": "boolean", "description": "True only if waiting on the answer holds up other work, or "
                                                "it's time-sensitive"},
    "urgent_why": {"type": "string", "description": "Why it's urgent, if it is"},
}


def _plain(text: object, chars: int = LINE_CHARS) -> str:
    """One line of text, without the markdown that marks a field: bold, and the spaces it took."""
    line = " ".join(str(text or "").replace("**", "").replace("__", "").split())
    return line if len(line) <= chars else line[:chars - 1].rstrip() + "…"


def _number(value: object, top: int) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return n if 1 <= n <= top else 0


def from_fields(fields: object, by: str) -> Card | None:
    """A card from its fields, as a lead's ask_you or autopilot gives them (or Card.fields kept them). None
    without a question."""
    if not isinstance(fields, dict):
        return None
    question = _plain(fields.get("question"), QUESTION_CHARS)
    if not question:
        return None
    options = [Option(_plain(o.get("label"), 120), _plain(o.get("leads_to")))
               for o in fields.get("options") or [] if isinstance(o, dict) and _plain(o.get("label"))][:OPTIONS]
    try:
        at = datetime.fromisoformat(str(fields.get("at") or "")) if fields.get("at") else None
    except ValueError:
        at = None
    urgent = fields.get("urgent") is True
    return Card(question, goal=_plain(fields.get("goal")), happened=_plain(fields.get("happened"), HAPPENED_CHARS),
                options=options, recommended=_number(fields.get("recommended"), len(options)),
                why=_plain(fields.get("why")), undo=_plain(fields.get("undo")), urgent=urgent,
                urgent_why=_plain(fields.get("urgent_why")) if urgent else "", by=by, at=at)


# Reading a card out of a reply ---------------------------------------------------------------------

# A field's first line: "**Decision:** Which cache?", "**Decision**: ...", "Decision: ...", or as a heading.
_FIELD = re.compile(r"^\s*(?:#+\s*)?(?:\*\*|__)?(?P<label>[A-Za-z][A-Za-z ]{0,30}?)"
                    r"(?:\s*:\s*(?:\*\*|__)?|(?:\*\*|__)\s*:)\s*(?P<rest>.*)$")
_OPTION = re.compile(r"^\s*(?:(?P<n>\d+)[.)]|[-*])\s+(?P<rest>.+)$")
_LABELS = {"decision": "question", "working on": "goal", "goal": "goal", "what happened": "happened",
           "options": "options", "recommendation": "why", "recommended": "why", "can be undone": "undo",
           "undo": "undo", "urgent": "urgent"}
_ENDS = re.compile(r"^\s*(?:#|---|\*\*\*|___)")  # a heading or a rule after the card: no part of it


def _option(text: str) -> Option:
    """An option line's name and what it leads to: "**Redis**: shared by workers", "Redis - shared"."""
    text = text.strip()
    bold = re.match(r"^(\*\*|__)(?P<label>.+?)\1\s*(?P<rest>.*)$", text)
    if bold:
        label, rest = bold["label"], bold["rest"]
    else:
        label, rest = next(((a, b) for sep in (" — ", " – ", " - ", ": ") if sep in text
                            for a, b in [text.split(sep, 1)]), (text, ""))
    label = label.strip().rstrip(":.").strip()
    rest = rest.lstrip(" :—–-").strip()
    return Option(_plain(label, 120), _plain(rest))


def _recommended(text: str, options: list[Option]) -> int:
    """The option a recommendation names: by its number near the start, else by its name."""
    head = re.match(r"^\D{0,20}?(\d+)\b", text)
    if head and (n := _number(head[1], len(options))):
        return n
    lowered = text.casefold()
    found = [(lowered.find(o.label.casefold()), i) for i, o in enumerate(options, start=1)
             if o.label and o.label.casefold() in lowered]
    return min(found)[1] if found else 0


def _field(line: str) -> tuple[str | None, str]:
    """A card's field a line starts: its name here (question, goal...) and the rest of the line. None for a
    line that isn't one; "" for a field of another name."""
    m = _FIELD.match(line)
    if m is None:
        return None, ""
    return _LABELS.get(m["label"].strip().casefold(), ""), m["rest"]


def parse(reply: str) -> Card | None:
    """The decision card a reply ends with, as INSTRUCTION gives its shape; None if it has none. A field
    can run on over lines; a heading, a rule or a field of another name after it ends the card (another
    list that ends replies, say). A "Decision:" line with none of the card's other fields after it is
    only a word in the reply."""
    lines = str(reply or "").splitlines()
    start = next((i for i in range(len(lines) - 1, -1, -1) if _field(lines[i])[0] == "question"), None)
    if start is None:
        return None
    parts: dict[str, list[str]] = {}
    options: list[Option] = []
    current = ""
    for line in lines[start:]:
        name, rest = _field(line)
        if name == "" or name is None and _ENDS.match(line):
            break  # what follows isn't the card's
        if name:
            current = name
            parts.setdefault(name, []).append(rest)
        elif not line.strip():
            continue
        elif current == "options" and (o := _OPTION.match(line)):
            options.append(_option(o["rest"]))
        elif current == "options" and options:
            options[-1].leads_to = _plain(f"{options[-1].leads_to} {line}")
        elif current:
            parts.setdefault(current, []).append(line)
    question = _plain(" ".join(parts.get("question", [])), QUESTION_CHARS)
    if not question or len(parts) < 2:
        return None
    options = options[:OPTIONS]
    why = _plain(" ".join(parts.get("why", [])))
    urgent_text = _plain(" ".join(parts.get("urgent", [])))
    urgent = bool(re.match(r"^(yes|true|urgent)\b", urgent_text, re.IGNORECASE))
    return Card(question, goal=_plain(" ".join(parts.get("goal", []))),
                happened=_plain(" ".join(parts.get("happened", [])), HAPPENED_CHARS), options=options,
                recommended=_recommended(why, options) if why else 0, why=why,
                undo=_plain(" ".join(parts.get("undo", []))), urgent=urgent,
                urgent_why=re.sub(r"^(yes|true|urgent)\b[\s,;:.—–-]*", "", urgent_text, flags=re.IGNORECASE)
                if urgent else "", by=CLAUDE)


# From a request waiting on you -----------------------------------------------------------------------

RECOMMENDED = re.compile(r"\s*\(recommended\)\s*", re.IGNORECASE)  # how Claude Code marks one in a question

# What each pick does to a permission prompt or a plan, in the order the pane numbers them.
PERMISSION_OPTIONS = [Option("Allow", "it runs, and Claude goes on"),
                      Option("Allow, and don't ask again", "it runs, and calls like it won't ask again"),
                      Option("Deny", "Claude is told no; type a reason instead to say why")]
# The same for one your rules can't give (driver.PendingRequest.always_yours), whose second pick changes none.
EACH_TIME_OPTIONS = [PERMISSION_OPTIONS[0], Option("Allow", "the same as 1: it asks each time, whatever your rules allow"),
                     PERMISSION_OPTIONS[2]]
PLAN_OPTIONS = [Option("Approve and start", "Claude starts the work as the plan says"),
                Option("Keep planning", "Claude goes on planning; type what to change instead to say what")]


def asks(reply: str) -> bool:
    """Whether a reply without a card still seems to ask something, by its last paragraphs. Only a guess, for a turn
    that nothing else has read: taken as asking, it calls you, as it always did."""
    prose = re.sub(r"```.*?(?:```|$)|`[^`]*`|https?://[^ )>]+", "", reply, flags=re.DOTALL)
    paragraphs = [p for p in prose.split("\n\n") if p.strip()]
    return any("?" in p for p in paragraphs[-3:])


def last_said(reply: str, chars: int = HAPPENED_CHARS) -> str:
    """What Claude said last before it stopped to ask: its reply's last paragraph."""
    paragraphs = [p for p in re.split(r"\n\s*\n", str(reply or "")) if p.strip()]
    return _plain(paragraphs[-1], chars) if paragraphs else ""


def from_request(pending, happened: str = "") -> Card | None:
    """A question, plan or permission prompt waiting on you, from what it carries (driver.PendingRequest): the
    question and its options as Claude gave them, the one it recommends, and `happened`, what Claude said
    before it asked. None once it has nothing left to ask."""
    if pending is None:
        return None
    if pending.kind == "question":
        q = pending.current_question
        if q is None:
            return None
        options, recommended = [], 0
        for o in [o for o in q.get("options") or [] if isinstance(o, dict)][:OPTIONS]:
            label = str(o.get("label") or "")
            if RECOMMENDED.search(label) and not recommended:
                recommended = len(options) + 1
            options.append(Option(_plain(RECOMMENDED.sub(" ", label), 120), _plain(o.get("description"))))
        total = len(pending.questions)
        of = f" (question {len(pending.answers) + 1} of {total})" if total > 1 else ""
        # A pick sends the label as Claude gave it: Claude Code answers with that. The one Claude recommends is
        # marked, with no reason: the question doesn't carry one.
        return Card(_plain(q.get("question"), QUESTION_CHARS) + of, happened=happened, options=options,
                    recommended=recommended, by=REQUEST)
    if pending.kind == "plan":
        plan = str(pending.tool_input.get("plan") or "")
        heading = next((line.lstrip("# ").strip() for line in plan.splitlines() if line.strip()), "")
        return Card("Approve Claude's plan?", happened=_plain(f"Claude planned: {heading}" if heading else happened),
                    options=list(PLAN_OPTIONS), by=REQUEST)
    what = f"{pending.tool_name}: {pending.summary}" if pending.summary else pending.tool_name
    options = EACH_TIME_OPTIONS if getattr(pending, "always_yours", "") else PERMISSION_OPTIONS
    return Card(f"Allow {_plain(what, 200)}?", happened=happened, options=list(options), by=REQUEST)
