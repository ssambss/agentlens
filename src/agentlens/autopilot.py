"""Experimental: autopilot, for the sessions agentlens runs. When one finishes a turn, a model reads
Claude's reply with the session before it and says what you would. Balanced only gives the
go-aheads. Autonomous runs the session for you, through checking and delivering the work, and leaves
you the big decisions. Anything it doesn't answer it leaves for you, with a line on what it needs.

Through your own `claude` (Sonnet), with no tools, so it can't read or change anything: it only answers. It
runs in an empty folder of its own, so no project's CLAUDE.md or memory comes with what it reads.
A Codex session is read by your own `codex` instead, never by Claude (agentlens.asking): the same question,
with Codex where it says Claude.
When Claude is only waiting on work it started in the session, such as a test run in the
background, it answers nothing and the session doesn't call you: the work brings Claude back by
itself. The session checks that some of that work is still going (agentlens.background): with none,
the turn is yours, and so is one where nothing comes back for a while once the work has ended.
A CI run, a deploy or another session's work doesn't bring Claude back, so it never waits on those.
Questions, permission prompts and plans come in the middle of a turn, as requests the pane
answers, so it never sees them: those are always yours.

What it decided is kept in ~/.agentlens/autopilot.jsonl, for the list of what it answered for you
(D), with when you last opened that list in autopilot-seen.json.

With decision cards on (agentlens.decisions), a turn it leaves you whose reply has no card gets one
from the same call: its answer has the card's fields too (CARD_SCHEMA). Nothing more is sent for it.

With learning on (agentlens.learned), the rules it learned from the answers you marked wrong come with
each check, those for the session's repository and every session's (LEARNED). They only ever leave more
to you: it's told to answer by its own rules, as if there were none of yours, and to say which of yours are
about a go-ahead and whether each holds (RULES_SCHEMA). A go-ahead one of them holds for, or that it can't
tell, is yours; nothing it says of them turns a turn it leaves you into a go-ahead (parse).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from agentlens import asking, decisions, providers
from agentlens.model import APPROVED, AUTOPILOT, DECLINED, SENT_BACK, Event
from agentlens.preferences import home, write_whole
from agentlens.terminal import claude_env

# off, then what each level answers for you, as the settings and the p key say it.
LEVELS = {
    "off": "Off",
    "balanced": "Balanced: it gives the go-aheads",
    "autonomous": "Autonomous: all but the big decisions",
}
SESSION_NAME = "agentlens autopilot"  # how its runs show in `claude agents`, so the wall leaves them off
# Sonnet at medium effort: on sample turns it was faster than Haiku (3 seconds a check against 8,
# the slowest 5 against 39), and steadier in what it said.
MODEL = "sonnet"
EFFORT = "medium"
CODEX_EFFORT = "low"  # a Codex session's check, on Codex's own default model
# Its answers in a row before one is yours anyway, in case a session is going round in circles.
# Autonomous runs whole tasks, which can take many turns.
IN_A_ROW = {"balanced": 5, "autonomous": 12}
TIMEOUT = 120
CHARS = 2000  # of each of your messages
REPLY_CHARS = 8000  # of Claude's reply this turn, from its end
# The session before this turn: its first turn, which says what you set out to do, then as many of the
# newest as fit. With only your last few messages, a session that only talked things over read as work
# done and not yet delivered.
EARLIER_CHARS = 24_000
EARLIER_REPLY_CHARS = 1500  # of what Claude said in each earlier turn, its start and its end
TOOLS = 15  # of the tools Claude ran in a turn, the last ones: what it changed, committed or pushed
TOOL_CHARS = 120  # of each
KEPT = 500  # decisions the log keeps, the newest
TRIM_BYTES = 400_000  # past this, the log is cut back to KEPT

# With its message, so Claude knows you didn't type it. The transcript keeps it, which is how
# agentlens tells its messages from yours there (said_by_it): keep this wording.
NOTE = ("(agentlens's autopilot sent this for the user, who didn't type it. If something needs the user's own "
        "decision, say so and stop: they'll read it.)")
# The notes it sent with before, which transcripts still have: while it was called panopsis.
EARLIER_NOTES = (NOTE.replace("agentlens's", "panopsis's", 1),)

SYSTEM = ("You stand in for a developer who runs several Claude Code sessions at once. One of them has just "
          "finished its turn. Decide whether the developer needs to read it, or whether you can answer it "
          "for them, and with what.")

RULES = {
    "balanced": (
        "Continue only when the reply stops to ask whether to go on with what the developer already asked "
        "for, or stops partway through it, and going on needs no choice from them. Send a go-ahead."),
    "autonomous": (
        "You run this session for the developer. Keep the work they asked for moving until it's done, checked "
        "and delivered, and leave them only the big decisions. Continue when the reply asks whether to go on, "
        "stops partway, or asks something you can answer. Where it gives options, take the one Claude "
        "recommends, or the sensible default, if it fits what the developer asked for and can be changed "
        "later. Say yes to small follow-ups Claude proposes that serve what they asked for, and to small "
        "changes it made along the way that it thinks are right and that fit what they asked for. Say yes to "
        "cleanups of things the work made that can be redone, like temporary files, build output or leftover "
        "folders and worktrees.\n"
        "When the reply asks the developer to try, look at or test something, and doesn't say it has checked "
        "that itself, have it check what it can first. It can run the code or its tests, or drive the app "
        "headlessly and read the output as text, never as screenshots or images, which break the session. "
        "Then it should say what's left that only the developer can judge. Ask this only once: if you've "
        "already asked, it's theirs.\n"
        "When code changes they asked for are done and checked but not yet delivered, and their messages "
        "don't say otherwise, have it deliver them with a plain go-ahead and no verdict on the work: the "
        "repo's own skills and rules tell Claude how. Where changes need someone's review (a pull request, a Gerrit change), sending them for "
        "review is as far as you go: approving, submitting or merging them is the developer's."),
}

ALWAYS_YOURS = {
    "balanced": """Always leave it for the developer when:
- the work they asked for is done, or the reply reports results for them to look at
- it asks them to try, test or check something by hand
- it's stuck, keeps failing, or isn't sure what they meant
- going on would push, merge, release, deploy or delete, or do anything others see or that can't be undone
- it asks about them: how something went for them, what they think or prefer, or how they want things \
done from now on; or they're talking ideas over rather than having work done
- the reply is cut off, or you aren't sure""",
    "autonomous": """Leave it for the developer only when:
- it needs a big design decision, one that's hard to undo later: how the system is built, what's stored \
and in what format, interfaces others rely on; or a change that goes against what they asked for, or \
takes the work well beyond it
- it asks about them: how something went for them, what they think or prefer, or how they want things \
done from now on; or they're talking ideas over rather than having work done
- going on would release, deploy, publish a package, force-push or rewrite history others have, approve \
or submit a change that needs someone's review, or delete or overwrite what can't easily be got back: \
their own files, uncommitted work, branches with unmerged commits, data
- only they can do it or decide it: their own money, purchases or plans; something outside the session, \
like restarting an app, signing in or a device in their hands; or how something looks or feels, once \
Claude has checked what it can
- the work they asked for is done, checked and delivered: pushed, or sent for review (or has nothing to \
deliver)
- they asked a question rather than for work, and the reply answers it: if it offers to do more, that's \
theirs to take up
- it's stuck: going round in circles, or still failing after you've answered it
- it isn't sure what they meant, or you'd be guessing at what they want
- the reply is cut off""",
}

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["continue", "ask", "wait"]},
        "message": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["action", "message", "reason"],
}

# Its answer with a decision card, for a reply that has none: given when it leaves the turn to you.
CARD_SCHEMA = {**SCHEMA, "properties": {**SCHEMA["properties"], "card": {
    "type": "object",
    "properties": {"question": {"type": "string"}, **decisions.FIELDS},
    "required": ["question", "goal", "happened", "options", "recommended", "why", "undo", "urgent"],
}}}

CARD_ASK = """With "ask", when Claude's reply asks the developer something or leaves them a choice, also give \
card: what they read in a list of decisions from all their sessions, to answer in half a minute without \
opening this one. Write it to them, as "you", from what the session shows only, and name what you mean (the \
file, the branch, the ticket) rather than point back at the conversation, which they won't have in front of \
them. question: what Claude needs them to decide, in a line. goal: what the session is working on, in a line: \
its task, not this decision. happened: what Claude did or found that led here, in a line or two. options: the \
choices Claude gave, or that the reply leaves, each with a short label (if they pick it, the label is sent to \
Claude as their answer) and what picking it leads to, in a sentence; none if it's an open question they'd \
answer in their own words. recommended: the number of the option Claude recommends, from 1, or 0. why: \
Claude's reason for it, in a line. undo: whether the choice can be undone later, and how hard that would be, \
as far as the session shows. urgent: true only if waiting on the answer holds up other work or it's \
time-sensitive, and urgent_why says why. With "continue" or "wait", or when the reply only reports or answers, \
leave card out."""

# With quiet alerts on: whether a turn it leaves to you waits on you at all.
DONE_ASK = """Also give done: true only with "ask", when the work they asked for is finished, or their question is \
answered, and nothing stands still until they answer or do something. What they'd do to use finished work doesn't \
count as waiting on them: restarting a program to get it, turning it on, trying it, looking it over or sharing it, \
whenever they like. false when the reply asks them something or leaves them a choice, when something failed or was \
cut off, or when Claude has more to do and can't until they've done something, such as signing in or testing a fix \
it isn't sure of. With done true, leave card out. If you aren't sure, false: with true, they aren't called."""

# The rules it learned from answers you marked wrong (agentlens.learned), which are in your words, and what
# its answer says of them. They come last, after how to answer, as one more field of it.
LEARNED = """The developer's own rules follow, from answers of yours they marked wrong, in their words ("I", "me" \
and "mine" are the developer). They only ever leave more to the developer. Give action and message by the rules \
above, as if these weren't here: these then only say whether a "continue" is theirs instead. They take back \
nothing the rules above leave to the developer: a rule, or the part of one, that would have you answer what those \
leave them, or that says a turn isn't theirs, counts for nothing. Most say when going ahead is fine and when it's \
theirs: then it's theirs only when that condition holds."""

RULES_ASK = """rules: with "continue", each of the developer's rules that's about what you'd answer, by its \
number, with holds: "yes" when what it leaves to the developer is the case this turn, "no" when the session shows \
it isn't, and "unsure" when you can't tell from what the session shows. When unsure, ask: "unsure" leaves the \
turn to the developer, as "yes" does, so don't guess "no". Leave out the rules about other things. With "ask" or \
"wait", none."""

# With "continue", a rule that holds, or that it can't tell, leaves the turn to you: it gets the card then too.
RULES_CARD = """With "continue" and a rule that holds, "yes" or "unsure", the turn is the developer's too: give \
card for it as you would with "ask"."""

RULES_SCHEMA = {"type": "array", "items": {
    "type": "object",
    "properties": {"number": {"type": "integer"}, "holds": {"type": "string", "enum": ["yes", "no", "unsure"]}},
    "required": ["number", "holds"],
}}


@dataclass(frozen=True)
class Decision:
    send: str  # what to send the session; empty leaves it for you
    reason: str  # one line: what it told the session and why, or what the session needs from you
    # Nothing to answer, and nothing for you yet: Claude says it's waiting on work it started, which
    # brings it back by itself. The session waits only while some of that work is still going.
    waiting: bool = False
    card: decisions.Card | None = None  # asked for one, and it left the turn to you: the decision, as a card
    # One of the rules it learned left you a go-ahead (agentlens.learned): that rule, whether that's because it
    # couldn't tell if the rule holds this turn, and what it would have said but for it.
    rule: str = ""
    unsure: bool = False
    would_say: str = ""
    done: bool = False  # asked whether it is, and it left the turn to you with nothing in it that waits on you


@dataclass(frozen=True)
class Entry:
    """A turn it read, for the list of what it answered for you."""

    at: datetime
    session_id: str
    title: str
    where: str  # its folder, and its worktree
    asked: str  # what Claude asked, or where it stopped; in one it left you, what it needs from you
    said: str = ""  # what it sent for you; empty, it left the turn to you
    provider: str = providers.CLAUDE  # the program the session runs in, which is also who read it


def log_path() -> Path:
    return home() / "autopilot.jsonl"


def seen_path() -> Path:
    return home() / "autopilot-seen.json"


def workdir() -> Path:
    """An empty folder of its own to run `claude` in. In the folder agentlens was started from, it got
    that project's CLAUDE.md and memory, and answered for a session elsewhere from what those said."""
    path = home() / "autopilot"
    path.mkdir(parents=True, exist_ok=True)
    return path


def record(entry: Entry, path: Path | None = None) -> None:
    """Add a decision to the log; past TRIM_BYTES, keep only the newest KEPT."""
    path = path or log_path()
    line = json.dumps({**asdict(entry), "at": entry.at.isoformat()}, ensure_ascii=False)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        if path.stat().st_size > TRIM_BYTES:
            kept = path.read_text(encoding="utf-8").splitlines()[-KEPT:]
            write_whole(path, "\n".join(kept) + "\n")
    except OSError:
        pass  # only the list of its answers goes without it


def load(path: Path | None = None) -> list[Entry]:
    """The newest KEPT decisions, oldest first. A line it can't read is left out."""
    path = path or log_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines[-KEPT:]:
        try:
            data = json.loads(line)
            entries.append(Entry(datetime.fromisoformat(data["at"]), str(data.get("session_id") or ""),
                                 str(data.get("title") or ""), str(data.get("where") or ""),
                                 str(data.get("asked") or ""), str(data.get("said") or ""),
                                 # One from before it was kept: by what the session goes by.
                                 str(data.get("provider") or providers.of(str(data.get("session_id") or "")))))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return entries


def load_seen(path: Path | None = None) -> datetime | None:
    """When you last had the list of its answers open; None if never."""
    try:
        return datetime.fromisoformat(json.loads((path or seen_path()).read_text(encoding="utf-8"))["seen"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def save_seen(at: datetime, path: Path | None = None) -> None:
    path = path or seen_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"seen": at.isoformat()}), encoding="utf-8")
    except OSError:
        pass  # only so a restart remembers


def said_by_it(text: str) -> str | None:
    """A message in a transcript as autopilot sent it, without its note; None if you sent it."""
    body = text.rstrip()
    note = next((note for note in (NOTE, *EARLIER_NOTES) if body.endswith(note)), None)
    return body[:-len(note)].rstrip() if note else None


def _clip(text: str, chars: int) -> str:
    """`text`, or its start and its end with what's between left out."""
    text = text.strip()
    if len(text) <= chars:
        return text
    head = chars // 3
    return f"{text[:head].rstrip()} [...] {text[len(text) - (chars - head):].lstrip()}"


def _turns(events: list[Event]) -> list[list[Event]]:
    """The session in turns, each from one of your messages to the next. What came before the first is one too."""
    turns: list[list[Event]] = []
    for e in events:
        if e.kind == "you" or not turns:
            turns.append([])
        turns[-1].append(e)
    return turns


def _you(e: Event) -> str:
    return ("You (autopilot): " if e.tag == AUTOPILOT else "You: ") + _clip(e.detail or e.text, CHARS)


def called(text: str, speaker: str) -> str:
    """Our own words for a check, with whoever replies in the session where they say Claude."""
    return text if speaker == "Claude" else text.replace("Claude Code", speaker).replace("Claude", speaker)


def _ran(turn: list[Event], speaker: str) -> str:
    tools = [e.text[:TOOL_CHARS] for e in turn if e.kind == "tool"]
    if not tools:
        return ""
    before = f"({len(tools) - TOOLS} more before) " if len(tools) > TOOLS else ""
    return f"{speaker} ran: " + before + "; ".join(tools[-TOOLS:])


def _answered(e: Event) -> str:
    said = _clip(e.detail or e.text, 600)
    if e.tag == APPROVED:
        return "You approved the plan"
    if e.tag == SENT_BACK:
        return f"You sent the plan back: {said}"
    if e.tag == DECLINED:
        return "You didn't answer" + (f": {said}" if said else "")
    return f"You answered: {said}"


def _turn(turn: list[Event], speaker: str) -> str:
    """An earlier turn as autopilot reads it: your message, the tools Claude ran, what it asked you and
    what you answered, and what it said."""
    lines = [_you(turn[0])] if turn[0].kind == "you" else []
    if ran := _ran(turn, speaker):
        lines.append(ran)
    for e in turn:
        if e.kind == "question":
            lines.append(f"{speaker} asked you: " + _clip(e.detail or e.text, 600))
        elif e.kind == "plan":
            lines.append(f"{speaker}'s plan: " + _clip(e.detail or e.text, 1000))
        elif e.kind == "answer":
            lines.append(_answered(e))
    said = "\n\n".join(e.detail or e.text for e in turn if e.kind == "claude" and e.tag != "command")
    if said.strip():
        lines.append(f"{speaker}: " + _clip(said, EARLIER_REPLY_CHARS))
    return "\n".join(lines)


def earlier(events: list[Event], speaker: str = "Claude") -> str:
    """The session before this turn, oldest first: its first turn, then as many of the newest as fit in
    EARLIER_CHARS, saying how many were left out between."""
    turns = [text for turn in _turns(events) if (text := _turn(turn, speaker))]
    if not turns:
        return ""
    first, rest = turns[0], turns[1:]
    kept: list[str] = []
    size = len(first)
    for text in reversed(rest):
        if size + len(text) > EARLIER_CHARS:
            break
        kept.append(text)
        size += len(text)
    gap = [f"({len(rest) - len(kept)} turns left out)"] if len(kept) < len(rest) else []
    return "\n\n".join([first, *gap, *reversed(kept)])


def prompt(level: str, title: str, events: list[Event], reply: str, card: bool = False,
           learned: Sequence[str] = (), done: bool = False, speaker: str = "Claude") -> str:
    """`events`: the session's, oldest first, to the end of this turn; `reply`: what Claude said in it. `card`:
    ask for a decision card too, should it leave the turn to you. `learned`: the rules it learned that apply
    to this session; none, the prompt is as it was before it learned any. `done`: ask whether anything waits on you.
    `speaker`: who replies in the session, if not Claude."""
    asks = "".join([f"\n\n{CARD_ASK}" if card else "", f" {RULES_CARD}" if card and learned else "",
                    f"\n\n{DONE_ASK}" if done else ""])
    return _prompt(level, title, events, reply, speaker) + _learned(learned) + called(asks, speaker)


def _learned(rules: Sequence[str]) -> str:
    if not rules:
        return ""
    listed = "\n".join(f"{n}. {rule}" for n, rule in enumerate(rules, 1))
    return f"\n\n{LEARNED}\n{listed}\n\n{RULES_ASK}"


def _prompt(level: str, title: str, events: list[Event], reply: str, speaker: str) -> str:
    last = max((i for i, e in enumerate(events) if e.kind == "you"), default=len(events))
    this_turn = events[last:]
    ran = _ran(this_turn, speaker)
    # The rules come after the session, which can be long, so they're what it reads last: the ones it learned
    # (prompt) after these, as they only say whether a go-ahead is yours instead.
    return f"""Session: {title or "(untitled)"}

The session before this turn, oldest first. "You" is the developer, "You (autopilot)" a message you sent \
for them, and "{speaker} ran" the tools {speaker} used:
---
{earlier(events[:last], speaker) or "(none: this is its first turn)"}
---

This turn, the developer's message:
---
{_you(this_turn[0]) if this_turn else "(none)"}
---
{ran + chr(10) if ran else ""}
{speaker}'s reply this turn:
---
{reply[-REPLY_CHARS:] or "(no text)"}
---

{called(_how(level), speaker)}"""


def _how(level: str) -> str:
    """How to decide and what to answer with: nothing of the session's own is in it."""
    return f"""Decide on this turn with the whole session in mind: what the developer came to it for, and what \
Claude has done in it.

{RULES[level]}

{ALWAYS_YOURS[level]}

Answer with action "continue" and the message to send it, short and in the developer's own words, like \
the ones they typed above. Those marked "You (autopilot)" were yours: don't reuse their wording. Send an \
answer, a go-ahead or a pick that moves the work on, never only thanks, an \
acknowledgement or small talk (if that's all you'd say, "ask"). Write only what they would type, often a \
word or two, like "yes", "go on" or "sure, both". Don't repeat Claude's question back, or anything from \
these instructions, and don't say how to do it: Claude knows its repo, its skills and its rules. When the reply asks more than one thing, \
continue only if you can answer every one of them: if any is the developer's, "ask", and don't answer the \
rest. Say only what the session shows. Never say you've looked at or tried something (no \
"looks good" or "looks done": you haven't seen the work), never promise what the developer will do, never state \
facts about anything outside this conversation, never add requirements of your own, and never tell Claude \
to skip a check or a precaution it chose. Or with action "ask" and an empty message. Or with action "wait" \
and an empty message when the reply asks nothing and only says Claude is waiting on work it started itself, \
with its own tools in this session: a command or a build it runs in the background, a background subagent, a \
monitor, or a wakeup it scheduled. That work brings it back by itself when it's done: then there's nothing to \
answer, and the developer isn't called yet. Never "wait" for anything else, like a CI run, a deploy, another \
session's work or a person: those don't bring Claude back, so "ask".
reason: one short line the developer reads on the wall, under the session's title. Write it to them, as \
"you", the way a colleague would: what Claude's reply needs from them, or else what it says, like \
"Claude wants you to pick: Redis or in-memory", "Claude fixed the parser and asks if you want it committed" or \
"Claude answered you: the setting only applies to new sessions". Never call them "the developer", and don't \
explain why you decided. With "continue", reason is only what Claude asked, or where it stopped, like "Claude \
asked whether to add a test for --json": they read it beside your message, in the list of what you answered for \
them, so don't say who answered or what. With "wait", it's what Claude is waiting on, like "Claude is waiting \
on the test run"."""


def schema(card: bool = False, learned: bool = False, done: bool = False) -> dict:
    """The shape of its answer: with a card, should it leave the turn to you; with what the rules it learned
    say of this turn, when there are any; `done`: with whether anything in it waits on you."""
    shape = CARD_SCHEMA if card else SCHEMA
    if done:
        shape = {**shape, "properties": {**shape["properties"], "done": {"type": "boolean"}},
                 "required": [*shape["required"], "done"]}
    if not learned:
        return shape
    return {**shape, "properties": {**shape["properties"], "rules": RULES_SCHEMA},
            "required": [*shape["required"], "rules"]}


def command(claude: str, card: bool = False, learned: bool = False, done: bool = False) -> list[str]:
    return [claude, "-p", "--no-session-persistence", "-n", SESSION_NAME, "--model", MODEL, "--effort", EFFORT,
            "--tools", "", "--strict-mcp-config", "--system-prompt", SYSTEM, "--output-format", "json",
            "--json-schema", json.dumps(schema(card, learned, done))]


def held(said: object, learned: Sequence[str]) -> tuple[str, bool]:
    """The rule of `learned` its answer says leaves a go-ahead to you, and whether that's because it couldn't tell
    if it holds; ("", False) for none. One that holds goes before one it's unsure of."""
    entries = [e for e in said if isinstance(e, dict)] if isinstance(said, list) else []
    for holds in ("yes", "unsure"):
        for e in entries:
            number = e.get("number")
            if e.get("holds") == holds and isinstance(number, int) and 1 <= number <= len(learned):
                return learned[number - 1], holds == "unsure"
    return "", False


def parse(output: str, learned: Sequence[str] = ()) -> Decision:
    """Its answer, as `claude -p` prints it (read)."""
    result = json.loads(output)
    if not isinstance(result, dict) or result.get("is_error") or result.get("subtype") != "success":
        detail = result.get("result") if isinstance(result, dict) else None
        raise RuntimeError(str(detail or "claude didn't answer"))
    answer = result.get("structured_output")
    if not isinstance(answer, dict):
        raise RuntimeError("claude's answer wasn't the shape asked for")
    return read(answer, learned)


def read(answer: dict, learned: Sequence[str] = ()) -> Decision:
    """What it answered. With the rules it learned, `learned`: a go-ahead one of them holds for, or that it can't
    tell, is yours. Nothing they say turns a turn it leaves you, or one it waits on, into a go-ahead."""
    action = answer.get("action")
    reason = " ".join(str(answer.get("reason") or "").split())
    message = str(answer.get("message") or "").strip() if action == "continue" else ""
    rule, unsure = held(answer.get("rules"), learned) if message else ("", False)
    yours = action == "ask" or bool(rule)
    card = decisions.from_fields(answer.get("card"), decisions.AUTOPILOT) if yours else None
    if rule:
        return Decision("", reason, card=card, rule=rule, unsure=unsure, would_say=message)
    done = action == "ask" and card is None and answer.get("done") is True
    return Decision(message, reason, waiting=action == "wait", card=card, done=done)


def decide(level: str, title: str, events: list[Event], reply: str, cli_path: str | None = None,
           timeout: int = TIMEOUT, card: bool = False, learned: Sequence[str] = (), done: bool = False,
           provider: str = providers.CLAUDE) -> Decision:
    """Ask the program the session runs in (`provider`), your own `claude` (Sonnet) or `codex`, with no tools, what
    you'd say to this reply. Never another: with that one missing, it raises. Blocking: run it in a thread.
    `cli_path`: that program, if not the one found.
    `card`: ask for a decision card too, should it leave the turn to you. `learned`: the rules it learned
    that apply to this session, which can only leave it more to you. `done`: ask whether anything waits on you."""
    if provider == providers.CODEX:
        speaker = providers.get(provider).speaker
        answer = asking.codex(prompt(level, title, events, reply, card, list(learned), done, speaker),
                              schema(card, bool(learned), done), system=called(SYSTEM, speaker), program=cli_path,
                              effort=CODEX_EFFORT, timeout=timeout, cwd=workdir())
        if not isinstance(answer, dict):
            raise RuntimeError("codex's answer wasn't the shape asked for")
        return read(answer, list(learned))
    if provider != providers.CLAUDE:
        raise RuntimeError(f"it can't ask {providers.get(provider).name} yet")
    claude = cli_path or shutil.which("claude")
    if not claude:
        raise RuntimeError("`claude` CLI not found on PATH")
    learned = list(learned)
    try:
        ran = subprocess.run(command(claude, card, bool(learned), done),
                             input=prompt(level, title, events, reply, card, learned, done),
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                             env=claude_env(), cwd=workdir())
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"no answer in {timeout} seconds") from None
    if not ran.stdout.strip():
        raise RuntimeError(ran.stderr.strip()[-300:] or f"claude exited with {ran.returncode}")
    return parse(ran.stdout, learned)
