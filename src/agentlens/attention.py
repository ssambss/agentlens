"""How much the sessions agentlens runs call on you, measured: the measures screen (M).

Always on, and only on this PC: ~/.agentlens/attention.jsonl, one line an event, added to as you
work. Past TRIM_BYTES it's cut back to the last KEEP_DAYS days, so last week stays. It's the
baseline that ways of being called less are judged against, so no setting turns it off.

Only the sessions agentlens runs count (goal leads and goal sessions too): a session open in a
terminal or an editor isn't in it.

What it measures, for today and this week next to last week:
- interruptions: each time it called you (a bell and a toast, or one ring for a batch), per hour
  agentlens was open. Open time comes from a line every BEAT_SECONDS while it's open.
- response time: from a session starting to need you to your first answer to it.
- autopilot: the turns it answered, and how often you corrected one: you stopped the turn its
  answer started, wrote to the session while that turn ran, or marked the answer wrong (D, x).
- reverted approvals: of the plans you approved, the decisions you picked and the go-aheads to
  deliver, those whose commits a later commit reverted ("This reverts commit <sha>"), or that you
  marked reverted (M, x).

Other features record with one call: `ring(keys, how="batch")`, `approved(session, "decision",
what)`, `assumed(session, what)`, `changed_assumption(session, ref, what)`, or `record(kind, ...)`.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agentlens.model import AUTOPILOT
from agentlens.preferences import home, write_whole

# What a line is.
OPEN = "open"  # agentlens is open: one as it starts, then one every BEAT_SECONDS
RING = "ring"  # it called you: sessions (the panes' keys), how (bell, batch)
NEEDS = "needs"  # a session started to need you: state (a question, a plan, a permission, its turn ended)
ANSWERED = "answered"  # your first answer to it: asked (when it started to), waited (seconds)
SAID = "said"  # a message of yours to a session
PILOT = "pilot"  # autopilot answered a turn for you: ref
CORRECTED = "corrected"  # you corrected an answer of autopilot's: ref, how (stopped, wrote), answered (its time)
APPROVED = "approved"  # an approval: id, how (plan, decision, deliver), by (you, autopilot, coordinator), what
COMMIT = "commit"  # a commit a session made: sha, subject, repo
DELIVERED = "delivered"  # what a delivering command (a push, a merge) took: range, repo
REVERTED = "reverted"  # an approval whose commit a later one reverted: ref (its id), by (that commit)
MARKED = "marked"  # marked by hand: ref, as (wrong: an answer of autopilot's; reverted: an approval), on
ASSUMED = "assumed"  # an assumption a session went on with: ref, what
ASSUMPTION_CHANGED = "assumption-changed"  # you changed one: ref, what

STOPPED, WROTE, WRONG = "stopped", "wrote", "wrong"  # how you corrected autopilot
PLAN, DECISION, DELIVER = "plan", "decision", "deliver"  # what you approved
BELL, BATCH = "bell", "batch"  # how it called you

BEAT_SECONDS = 300  # how often an open agentlens says so; a longer gap (asleep, closed) isn't open time
KEEP_DAYS = 21  # past TRIM_BYTES, the log keeps this many days: last week, from the end of this one
TRIM_BYTES = 4_000_000  # a heavy day is about 100 KB
LINE_START = '{"at": "'  # how record writes each line
CHECK_DAYS = 14  # how far back the screen looks for reverts: this week and last
GIT_SECONDS = 10

RUN = uuid.uuid4().hex[:8]  # this launch of agentlens, which its lines carry

# A commit, as `git commit` reports it: "[main 1a2b3c4] The budget is off".
COMMITTED = re.compile(r"^\[[^\]\n]* ([0-9a-f]{7,40})\] (.+)$", re.MULTILINE)
# A command that delivers: a push, a merge, a pull request made or merged, a change sent for review.
DELIVERS = re.compile(r"\bgit\b(?:\s+-[Cc]\s+\S+)*\s+(?:push|merge)(?![-\w])|\bgh\s+pr\s+(?:create|merge)\b"
                      r"|\bgit\s+review\b")
COMMITS = re.compile(r"\bgit\b(?:\s+-[Cc]\s+\S+)*\s+commit\b")
RANGE = re.compile(r"\b([0-9a-f]{7,40})\.\.\.?([0-9a-f]{7,40})\b")  # "Updating 70fc49b..abc1234"
WENT_TO = re.compile(r"""(?:^|[;&|]\s*)cd\s+(?:/d\s+)?("[^"]+"|'[^']+'|[^\s;&|]+)|\bgit\s+-C\s+("[^"]+"|'[^']+'|\S+)""")
REVERTS = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
REVERT_OF = re.compile(r'^Revert "(.+)"$')


def log_path() -> Path:
    return home() / "attention.jsonl"


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat()


def record(kind: str, session: str = "", at: datetime | None = None, **fields: Any) -> dict:
    """Add an event to the log: the one call the other features make. `session`: the key of the pane
    it's in (DrivenSession.key). Returns the line as kept, its time a datetime. Never fails: without
    the log, only the measures go without it."""
    at = at or datetime.now(timezone.utc)
    event = {"at": at, "kind": kind, "run": RUN, **({"session": session} if session else {}), **fields}
    line = json.dumps({**event, "at": _iso(at)}, ensure_ascii=False, default=str)
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        if path.stat().st_size > TRIM_BYTES:
            _trim(path, at)
    except OSError:
        pass
    return event


def _trim(path: Path, now: datetime) -> None:
    """Keep the last KEEP_DAYS days; if that's still most of TRIM_BYTES, the newest half of them."""
    cutoff = _iso(now - timedelta(days=KEEP_DAYS))[:19]  # to the second, as every line starts
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines()
             if not ln.startswith(LINE_START) or ln[len(LINE_START):len(LINE_START) + 19] >= cutoff]
    if sum(map(len, lines)) > TRIM_BYTES * 3 // 4:
        lines = lines[len(lines) // 2:]
    write_whole(path, "\n".join(lines) + "\n")


def load(path: Path | None = None) -> list[dict]:
    """The log, oldest first, each event's time a datetime. A line it can't read is left out."""
    try:
        lines = (path or log_path()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            event = json.loads(line)
            event["at"] = datetime.fromisoformat(event["at"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if isinstance(event.get("kind"), str):
            events.append(event)
    events.sort(key=lambda e: e["at"])  # lines written late (a delivery found at its turn's end) go in place
    return events


# The one-line calls ---------------------------------------------------------------------------------

def ring(sessions: Iterable[str], how: str = BELL, at: datetime | None = None) -> None:
    """It called you: one interruption, for one session or a batch of them (their panes' keys)."""
    record(RING, sessions=list(sessions), how=how, at=at)


def _about(session: Any) -> dict:
    """What the M screen shows a line by: the session's title and where it is."""
    where = " · ".join(dict.fromkeys(p for p in (getattr(session, "worktree", ""), Path(session.cwd).name) if p))
    return {"title": getattr(session, "title", "") or "", "where": where}


def approved(session: Any, how: str, what: str = "", by: str = "you", at: datetime | None = None) -> str:
    """You approved something in a session agentlens runs (a DrivenSession): a plan, a decision you picked,
    a go-ahead to deliver. The commits the session makes after it are its own, until your next message to
    the session or its next approval. Returns its ref, for a mark by hand."""
    ref = uuid.uuid4().hex[:12]
    record(APPROVED, session.key, at=at, id=ref, how=how, by=by, what=what[:200], cwd=session.cwd,
           **_about(session))
    return ref


def assumed(session: Any, what: str, at: datetime | None = None) -> str:
    """A session went on with an assumption, to be flagged to you rather than asked. Returns its ref."""
    ref = uuid.uuid4().hex[:12]
    record(ASSUMED, session.key, at=at, ref=ref, what=what[:200], **_about(session))
    return ref


def changed_assumption(session: Any, ref: str, what: str = "", at: datetime | None = None) -> None:
    """You changed an assumption a session went on with (`ref`, as assumed gave it)."""
    record(ASSUMPTION_CHANGED, session.key, at=at, ref=ref, what=what[:200])


def pilot_ref(session_id: str, at: datetime) -> str:
    """An answer of autopilot's, as the D list and the log both know it."""
    return f"{session_id}@{_iso(at)}"


def mark(ref: str, as_: str, on: bool, answered: datetime | None = None) -> None:
    """Mark an answer of autopilot's wrong, or an approval reverted, by hand (on), or take that back."""
    record(MARKED, ref=ref, **{"as": as_}, on=on, **({"answered": _iso(answered)} if answered else {}))


def marks(events: Iterable[dict], as_: str) -> dict[str, bool]:
    """What you last marked each one, by ref."""
    return {e.get("ref", ""): bool(e.get("on")) for e in events if e["kind"] == MARKED and e.get("as") == as_}


# A session's events ----------------------------------------------------------------------------------

class Tracker:
    """What one session agentlens runs puts in the log, told by the session (driver.DrivenSession) as it
    goes: its state changing, your messages and answers, autopilot's, the tools Claude runs, turns ending."""

    def __init__(self, session: Any, needs_you: Iterable[str] = (), starting: str = "") -> None:
        self.session = session
        self.needs_you, self.starting = frozenset(needs_you), starting  # its states that need you; its first
        self.asked: datetime | None = None  # it needs you since then, and you haven't answered
        self.turn_by = ""  # who sent the message that started the turn under way: you, autopilot, ...
        self.turn_at: datetime | None = None
        self.pilot: tuple[str, datetime] | None = None  # the answer of autopilot's whose turn is under way
        self.delivered = False  # the turn under way has delivered: its go-ahead is recorded
        self._bash: dict[str, str] = {}  # Bash commands Claude is running, by call: their output comes later

    def _record(self, kind: str, at: datetime | None = None, **fields: Any) -> dict:
        return record(kind, self.session.key, at=at, **fields)

    def moved(self, before: str, after: str, at: datetime) -> None:
        """Its state changed. A session that has just started is ready, not waiting on an answer."""
        needs = self.needs_you
        if after in needs and before not in needs and before != self.starting:
            self.asked = at
            self._record(NEEDS, at=at, state=after)
        elif after not in needs:
            self.asked = None  # it went on without you: another session's message, the coordinator, closed

    def _yours(self, at: datetime) -> None:
        if self.asked is not None:
            self._record(ANSWERED, at=at, asked=_iso(self.asked), waited=(at - self.asked).total_seconds())
            self.asked = None

    def sent(self, by: str, at: datetime, busy: bool) -> None:
        """A message went to it: yours (by ""), autopilot's or the coordinator's. `busy`: Claude was working,
        so it goes in during the turn under way rather than starting one."""
        if not by:
            self._yours(at)
            self._record(SAID, at=at)
            if busy and self.pilot is not None:
                self._corrected(WROTE, at)
        if not busy:  # it starts a turn: autopilot's answer starts the one it answered with
            self.turn_by, self.turn_at, self.delivered = by or "you", at, False
            self.pilot = self.pilot if by == AUTOPILOT else None

    def piloted(self, session_id: str, at: datetime) -> None:
        """Autopilot answers the turn that ended, with the message that starts the next one."""
        self.pilot = (pilot_ref(session_id, at), at)
        self._record(PILOT, at=at, ref=self.pilot[0], **_about(self.session))

    def answered(self, at: datetime | None = None) -> None:
        """You answered its request: a permission, a question, a plan."""
        self._yours(at or datetime.now(timezone.utc))

    def approved_plan(self) -> None:
        now = datetime.now(timezone.utc)
        self._yours(now)
        approved(self.session, PLAN, at=now)

    def stopped(self) -> None:
        """You stopped the turn under way."""
        now = datetime.now(timezone.utc)
        self._yours(now)
        if self.pilot is not None:
            self._corrected(STOPPED, now)

    def _corrected(self, how: str, at: datetime) -> None:
        ref, answered_at = self.pilot  # type: ignore[misc]
        self._record(CORRECTED, at=at, ref=ref, how=how, answered=_iso(answered_at))

    def turn_ended(self) -> None:
        self.pilot, self.turn_by, self.turn_at = None, "", None

    def tool_called(self, call: str, name: str, tool_input: dict) -> None:
        command = tool_input.get("command") if name == "Bash" else None
        if isinstance(command, str) and (COMMITS.search(command) or DELIVERS.search(command)):
            self._bash[call] = command

    def tool_result(self, call: str, output: str, failed: bool) -> None:
        """A commit Claude made, from what `git commit` said; a delivery, from a push or a merge."""
        command = self._bash.pop(call, None)
        if command is None:
            return
        repo = _ran_in(command, self.session.cwd)
        if COMMITS.search(command):
            for sha, subject in COMMITTED.findall(output):
                self._record(COMMIT, sha=sha, subject=subject.strip()[:200], repo=repo, cwd=self.session.cwd)
        if DELIVERS.search(command) and not failed:
            if not self.delivered and self.turn_by and self.turn_at is not None:
                self.delivered = True
                approved(self.session, DELIVER, what=" ".join(command.split()), by=self.turn_by, at=self.turn_at)
            ranges = [f"{a}..{b}" for a, b in RANGE.findall(output)]
            self._record(DELIVERED, ranges=ranges, repo=repo, cwd=self.session.cwd)


def _ran_in(command: str, cwd: str) -> str:
    """The folder a command ran its git in, as far as the command says (`cd x && ...`, `git -C x`)."""
    found = WENT_TO.search(command)
    if not found:
        return cwd
    where = (found.group(1) or found.group(2)).strip("\"'")
    if drive := re.match(r"^/([a-zA-Z])(/|$)", where):  # Git Bash's /c/Users/... in Windows
        where = f"{drive.group(1)}:/{where[3:]}" if os.name == "nt" else where
    path = Path(where).expanduser()
    if not path.is_absolute():
        path = Path(cwd) / path
    return str(path)


# Counting ---------------------------------------------------------------------------------------------

@dataclass
class Measures:
    """What one period's log says."""

    open_seconds: float = 0.0
    rings: int = 0
    asked: int = 0  # times a session started to need you
    waits: list[float] = field(default_factory=list)  # seconds to your first answer, of those you answered
    piloted: int = 0
    stopped: int = 0
    wrote: int = 0
    wrong: int = 0
    corrected: int = 0  # answers you corrected any of the three ways
    approvals: int = 0
    reverted: int = 0
    assumed: int = 0
    assumptions_changed: int = 0

    @property
    def per_hour(self) -> float | None:
        return self.rings / (self.open_seconds / 3600) if self.open_seconds >= 60 else None

    @property
    def median_wait(self) -> float | None:
        return statistics.median(self.waits) if self.waits else None

    @property
    def slowest_wait(self) -> float | None:
        return max(self.waits) if self.waits else None


def _within(at: datetime | str | None, start: datetime, end: datetime) -> bool:
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            return False
    return at is not None and start <= at < end


def open_spans(events: Iterable[dict], now: datetime | None = None) -> list[tuple[datetime, datetime]]:
    """When agentlens was open: each launch's lines, where no more than two beats apart, joined; launches
    open at once count once. This launch is open until `now`."""
    by_run: dict[str, list[datetime]] = {}
    for e in events:
        if e["kind"] == OPEN:
            by_run.setdefault(str(e.get("run")), []).append(e["at"])
    if now is not None and RUN in by_run:
        by_run[RUN].append(now)
    spans = []
    for times in by_run.values():
        times.sort()
        spans += [(a, b) for a, b in zip(times, times[1:]) if (b - a).total_seconds() <= 2 * BEAT_SECONDS]
    spans.sort()
    joined: list[tuple[datetime, datetime]] = []
    for a, b in spans:
        if joined and a <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(b, joined[-1][1]))
        else:
            joined.append((a, b))
    return joined


def measure(events: list[dict], start: datetime, end: datetime, now: datetime | None = None) -> Measures:
    """The measures for [start, end), with this launch open until `now`. An answer's corrections count in
    the period it answered in, an approval's revert in the period it was given in, a response in the period
    it was asked in."""
    m = Measures()
    m.open_seconds = sum(max(0.0, (min(b, end) - max(a, start)).total_seconds())
                         for a, b in open_spans(events, now))
    corrections: dict[str, set[str]] = {}  # ref -> how
    found: set[str] = set()  # approvals a later commit reverted (find_reverts)
    for e in events:
        kind, at = e["kind"], e["at"]
        if kind == REVERTED:
            found.add(str(e.get("ref")))
        elif kind == CORRECTED and _within(e.get("answered"), start, end):
            corrections.setdefault(str(e.get("ref")), set()).add(str(e.get("how")))
        elif kind == ANSWERED and _within(e.get("asked"), start, end):
            m.waits.append(float(e.get("waited") or 0.0))
        if not start <= at < end:
            continue
        if kind == RING:
            m.rings += 1
        elif kind == NEEDS:
            m.asked += 1
        elif kind == PILOT:
            m.piloted += 1
        elif kind == ASSUMED:
            m.assumed += 1
        elif kind == ASSUMPTION_CHANGED:
            m.assumptions_changed += 1
    for e in events:  # marks by hand: the last one for each answer or approval stands
        if e["kind"] == MARKED and e.get("as") == WRONG and _within(e.get("answered"), start, end):
            ref = str(e.get("ref"))
            if e.get("on"):
                corrections.setdefault(ref, set()).add(WRONG)
            else:
                corrections.get(ref, set()).discard(WRONG)
    m.stopped = sum(STOPPED in hows for hows in corrections.values())
    m.wrote = sum(WROTE in hows for hows in corrections.values())
    m.wrong = sum(WRONG in hows for hows in corrections.values())
    m.corrected = sum(bool(hows) for hows in corrections.values())
    by_hand = marks(events, REVERTED)
    for e in events:
        if e["kind"] == APPROVED and start <= e["at"] < end:
            m.approvals += 1
            ref = str(e.get("id"))
            m.reverted += by_hand.get(ref, ref in found)  # a mark by hand stands over what git says
    return m


def periods(now: datetime) -> list[tuple[str, datetime, datetime]]:
    """Today, this week and last week, in your own time zone. A week starts on Monday."""
    local = now.astimezone()
    today = local.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    return [("Today", today, today + timedelta(days=1)), ("This week", monday, monday + timedelta(days=7)),
            ("Last week", monday - timedelta(days=7), monday)]


# Approvals and their commits ----------------------------------------------------------------------------

@dataclass
class Approval:
    """An approval, with the commits it let in."""

    event: dict
    commits: list[tuple[str, str, str]] = field(default_factory=list)  # sha, subject, repo
    ranges: list[tuple[str, str]] = field(default_factory=list)  # a delivery's "a..b", repo
    repos: list[str] = field(default_factory=list)  # where to look, best first

    @property
    def id(self) -> str:
        return str(self.event.get("id"))


def approvals(events: list[dict], since: datetime | None = None) -> list[Approval]:
    """The approvals since `since`, oldest first, each with the commits its session made from it until your
    next message to that session or its next approval, and what a delivery it was the go-ahead for took."""
    found: list[Approval] = []
    open_: dict[str, Approval] = {}  # by session: the approval whose commits these are
    for e in events:
        session = str(e.get("session") or "")
        kind = e["kind"]
        if kind == APPROVED:
            open_[session] = Approval(e, repos=[str(e.get("cwd") or "")])
            if since is None or e["at"] >= since:
                found.append(open_[session])
        elif kind == SAID and session in open_ and e["at"] > open_[session].event["at"]:
            del open_[session]
        elif kind in (COMMIT, DELIVERED) and session in open_:
            approval = open_[session]
            repo = str(e.get("repo") or e.get("cwd") or "")
            approval.repos = list(dict.fromkeys([repo, str(e.get("cwd") or ""), *approval.repos]))
            if kind == COMMIT:
                approval.commits.append((str(e.get("sha")), str(e.get("subject") or ""), repo))
            else:
                approval.ranges += [(str(r), repo) for r in e.get("ranges") or []]
    return found


def _git(repo: str, *args: str) -> str | None:
    if not repo or not Path(repo).is_dir():
        return None
    try:
        # Without a console: in Windows, git would otherwise share agentlens's.
        done = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=GIT_SECONDS, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _repo_of(approval: Approval) -> str | None:
    return next((r for r in approval.repos if r and Path(r).is_dir()), None)


def find_reverts(events: list[dict], now: datetime, days: int = CHECK_DAYS) -> list[dict]:
    """Look in each repo the approvals of the last `days` days committed to for later commits that revert
    theirs: "This reverts commit <sha>", or a `Revert "<subject>"` of one (a rebase changes a commit's sha,
    not its subject). Records each newly found and returns them. Runs git: call it in a thread."""
    since = now - timedelta(days=days)
    known = {str(e.get("ref")) for e in events if e["kind"] == REVERTED}
    todo = [a for a in approvals(events, since) if a.id not in known and (a.commits or a.ranges)]
    reverts_in: dict[str, tuple[dict[str, str], dict[str, str]]] = {}  # repo -> by sha, by subject
    newly = []
    for approval in todo:
        repo = _repo_of(approval)
        if repo is None:
            continue
        if repo not in reverts_in:
            reverts_in[repo] = _reverts(repo, since)
        commits = [(sha, subject) for sha, subject, _ in approval.commits]
        for span, _ in approval.ranges:
            listed = _git(repo, "log", "--format=%H%x1f%s", span) or ""
            commits += [tuple(line.split("\x1f", 1)) for line in listed.splitlines() if "\x1f" in line]
        by_sha, by_subject = reverts_in[repo]
        hit = next((by_subject[subject] for _, subject in commits if subject and subject in by_subject), None)
        hit = hit or next((revert for sha, _ in commits for full, revert in by_sha.items()
                           if len(sha) >= 7 and (full.startswith(sha) or sha.startswith(full))), None)
        if hit:
            newly.append(record(REVERTED, approval.event.get("session", ""), ref=approval.id, by=hit))
    return newly


def _reverts(repo: str, since: datetime) -> tuple[dict[str, str], dict[str, str]]:
    """The commits in a repo since then that revert another: by the sha they revert, and by its subject."""
    listed = _git(repo, "log", "--all", f"--since={since.isoformat()}", "--grep=This reverts commit",
                  "--format=%H%x1f%s%x1f%b%x1e") or ""
    by_sha, by_subject = {}, {}
    for chunk in listed.split("\x1e"):
        parts = chunk.strip().split("\x1f")
        if len(parts) < 3:
            continue
        revert, subject, body = parts[0], parts[1], parts[2]
        for sha in REVERTS.findall(body):
            by_sha[sha] = revert
        if of := REVERT_OF.match(subject.strip()):
            by_subject[of.group(1)] = revert
    return by_sha, by_subject
