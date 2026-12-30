"""Experimental: autopilot learns from the answers you mark wrong, as short rules you can read and edit.

When you mark one of its answers wrong in the list of what it answered (D, x), you can add a line on
what made that one yours, like "it changed what's stored". Claude turns that case (what Claude asked,
what autopilot answered, your line) into one short rule that keeps the condition ("delivering is fine
for small fixes; leave it to me when it changes a data format"), merged with the ones there are, and
every autopilot check then gets the rules for its session in its prompt.

They only ever leave more to you (agentlens.autopilot): a check is told to decide by autopilot's own
rules first, and yours can only turn a go-ahead into a turn of yours. One that would loosen those counts
for nothing, and when it can't tell whether a rule's condition holds, the turn is yours.

They're kept in ~/.agentlens/autopilot-rules.txt, one a line: "[name] rule" is for the repository of
that folder name only, any other line for every session. You can edit that file, or see, change and
delete them in agentlens (D, then L).

Only with "Learn from answers you mark wrong" on in the settings (Experimental): off, autopilot's
prompt is as it was and nothing is learned. Only answers you mark wrong with a line teach it: not
turns you stop, nor messages you write while one runs. Taking a mark back leaves the rule.

Learning sends the case to Claude, through your own `claude` (Sonnet, no tools), and the rules go
with every autopilot check: what you mark in one session shapes its answers in others. A case from a Codex
session goes to your `codex` instead. The rules themselves are yours, whichever program a session runs in: one
for every session goes with Claude Code's checks and Codex's alike. Only one from a Codex session that names its
repository stays with that repository, as its name says what you work on there.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from agentlens import asking, attention, autopilot, providers
from agentlens.config import repo_name
from agentlens.preferences import home, write_whole
from agentlens.terminal import claude_env

MOST = 20  # rules kept: past this, the oldest go
RULE_CHARS = 300  # of each: one with its condition, merged with others, can take a couple of lines
CASE_CHARS = 1500  # of what Claude asked, what autopilot said and your line, each
TIMEOUT = 120
EVERYWHERE = ("everywhere", "all", "*")  # a line's [name] that means every session, as you might write it
SCOPED = re.compile(r"^\[([^\]]*)\]\s*(.*)$")
BULLET = re.compile(r"^[-*]\s+")

HEADER = f"""\
# What autopilot learned from the answers you marked wrong in agentlens (D, x with a line), one rule a line.
# A line that starts with [name] is for the repository of that folder name only; any other is for every session.
# They only ever leave more to you: one that would have autopilot answer what it leaves you does nothing, and
# when it can't tell whether a rule's condition holds, the turn is yours.
# With "Learn from answers you mark wrong" on (settings, Experimental), each autopilot check gets the ones for
# its session. Change or delete any here, or in agentlens (D, then L). It keeps the newest {MOST}, and writes
# this file again when it learns one, so lines starting with # are only these notes.
"""

SYSTEM = ("You keep the short rules a developer's autopilot follows when it answers their Claude Code sessions "
          "for them.")

SCHEMA = {
    "type": "object",
    "properties": {
        "rule": {"type": "string"},
        "scope": {"type": "string", "enum": ["repo", "everywhere"]},
        "replaces": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["rule", "scope", "replaces"],
}


@dataclass(frozen=True)
class Rule:
    text: str
    repo: str = ""  # the folder name of the repository it's for; empty, every session

    @property
    def line(self) -> str:
        """As the file and the list write it."""
        return f"[{self.repo}] {self.text}" if self.repo else self.text

    def applies(self, repo: str) -> bool:
        return not self.repo or self.repo.lower() == repo.lower()


@dataclass(frozen=True)
class Case:
    """An answer of autopilot's you marked wrong, with your line on what made it yours."""

    asked: str  # what Claude asked, or where it stopped, as the list of its answers says it
    said: str  # what autopilot answered
    why: str  # your line: what made this one yours
    title: str = ""  # the session's
    repo: str = ""  # its repository's folder name
    provider: str = providers.CLAUDE  # the program the session runs in, which writes the rule


@dataclass(frozen=True)
class Learned:
    rule: Rule
    replaced: list[Rule]  # the rules it took the place of
    dropped: list[Rule]  # the oldest, gone to keep the list to MOST
    rules: list[Rule]  # all of them now, oldest first


def path() -> Path:
    return home() / "autopilot-rules.txt"


def parse_line(line: str) -> Rule | None:
    """A rule as a line of the file or the list's box writes it; None for a note, or nothing."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    repo = ""
    if found := SCOPED.match(line):
        repo, line = found.group(1).strip(), found.group(2)
        repo = "" if repo.lower() in EVERYWHERE else repo
    text = " ".join(BULLET.sub("", line.strip()).split())[:RULE_CHARS]
    return Rule(text, repo) if text else None


def load(file: Path | None = None) -> list[Rule]:
    """The rules, oldest first."""
    try:
        lines = (file or path()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rules: list[Rule] = []
    for line in lines:
        rule = parse_line(line)
        if rule is not None and rule not in rules:
            rules.append(rule)
    return rules


def save(rules: list[Rule], file: Path | None = None) -> None:
    file = file or path()
    file.parent.mkdir(parents=True, exist_ok=True)
    kept = list(dict.fromkeys(rules))[-MOST:]
    write_whole(file, HEADER + "\n" + "".join(f"{r.line}\n" for r in kept))


def repo_of_where(where: str) -> str:
    """The repository in where an answer was, as the list of its answers has it: "worktree · repo"."""
    return where.split(" · ")[-1].strip()


def why_marked(events: list[dict]) -> dict[str, str]:
    """Your line on what made each answer you marked wrong yours, by its ref, from the attention log."""
    lines: dict[str, str] = {}
    for e in events:
        if e["kind"] == attention.MARKED and e.get("as") == attention.WRONG:
            lines[str(e.get("ref") or "")] = str(e.get("why") or "") if e.get("on") else ""
    return lines


def for_session(cwd: str, file: Path | None = None) -> list[str]:
    """The rules for a session in this folder: every session's, and its repository's."""
    repo = repo_name(cwd)
    return [r.text for r in load(file) if r.applies(repo)]


def prompt(case: Case, rules: list[Rule]) -> str:
    speaker = providers.get(case.provider).speaker
    listed = "\n".join(f"{i}. {r.text}" + ("" if not r.repo else f"  (only in {r.repo})")
                       for i, r in enumerate(rules, 1)) or "(none yet)"
    return f"""Autopilot answers the turns of the developer's {providers.get(case.provider).name} sessions for them \
when it can, and leaves \
them the rest. It answered one they wanted to decide themselves, so they marked that answer wrong, with a line on \
what made this one theirs. Turn that into one short rule for next time, in the developer's own words and voice \
("I", "me", "mine").

Keep the condition. Going ahead with this kind of thing is often fine, and what made this one theirs is what to \
look for next time. Say what's still fine and when to leave it to them, like "delivering is fine for small fixes; \
leave it to me when it changes a data format or an interface" or "picking a test helper is fine; leave it to me \
when it adds a dependency". Only when their line says this kind of thing is always theirs, make it plain, like \
"pushes in this repo are always mine".

A rule can only leave more to the developer. Never write one that has autopilot answer what it would leave to \
them, or that says something isn't theirs. If their line says what autopilot should have answered instead, write \
when to leave it to them.

The answer they marked wrong:
Session: {case.title or "(untitled)"}, in the repository {case.repo or "(unknown)"}
What {speaker} asked, or where it stopped: {autopilot._clip(case.asked, CASE_CHARS) or "(not recorded)"}
What autopilot answered for them: {autopilot._clip(case.said, CASE_CHARS)}
What made this one the developer's, in their words: {autopilot._clip(case.why, CASE_CHARS) or "(they didn't say)"}

The rules autopilot has now, numbered:
{listed}

rule: the rule, as short as the examples: one line, two dozen words at most, never more than {RULE_CHARS} \
characters. Say it of the kind of step autopilot answered (delivering, pushing, picking between options), not of \
this session's task, so it fits the next case like this one in other work too. Word the condition so autopilot \
can tell from a session whether it holds; no broader than what the developer said, and nothing they didn't.
scope: "repo" when it's about this repository or the work in it, "everywhere" when it's about how the developer \
works in any session.
replaces: the numbers of the rules above that yours says again or takes in. Yours takes their place, so word it to \
keep everything they leave to the developer, each condition with it: merged, they leave the developer no less. \
Keep the list short: with {MOST} rules there already, merge yours with the closest. Empty when none of them is \
about the same thing."""


def command(claude: str) -> list[str]:
    # Autopilot's session name, so the wall leaves these runs off too.
    return [claude, "-p", "--no-session-persistence", "-n", autopilot.SESSION_NAME, "--model", autopilot.MODEL,
            "--effort", autopilot.EFFORT, "--tools", "", "--strict-mcp-config", "--system-prompt", SYSTEM,
            "--output-format", "json", "--json-schema", json.dumps(SCHEMA)]


def parse(output: str, rules: list[Rule], repo: str) -> tuple[Rule, list[Rule]]:
    """Claude's answer: the new rule, and the rules of `rules` it takes the place of."""
    result = json.loads(output)
    if not isinstance(result, dict) or result.get("is_error") or result.get("subtype") != "success":
        detail = result.get("result") if isinstance(result, dict) else None
        raise RuntimeError(str(detail or "claude didn't answer"))
    answer = result.get("structured_output")
    if not isinstance(answer, dict):
        raise RuntimeError("claude's answer wasn't the shape asked for")
    return read(answer, rules, repo)


def read(answer: dict, rules: list[Rule], repo: str) -> tuple[Rule, list[Rule]]:
    text = " ".join(str(answer.get("rule") or "").split())[:RULE_CHARS]
    if not text:
        raise RuntimeError("it gave no rule")
    rule = Rule(text, repo if answer.get("scope") == "repo" and repo else "")
    numbers = answer.get("replaces") if isinstance(answer.get("replaces"), list) else []
    replaced = [rules[n - 1] for n in dict.fromkeys(numbers) if isinstance(n, int) and 1 <= n <= len(rules)]
    return rule, replaced


def merge(now: list[Rule], rule: Rule, replaced: list[Rule]) -> Learned:
    """The rules with `rule` in place of `replaced`, newest last, kept to MOST. `now` is read again after
    Claude answered: a rule you changed or deleted meanwhile stays as you left it."""
    kept = [r for r in now if r not in replaced and r != rule] + [rule]
    return Learned(rule, [r for r in replaced if r in now], kept[:-MOST], kept[-MOST:])


_learning = threading.Lock()  # one at a time, so two cases marked together both land


def _from_codex(case: Case, program: str | None, timeout: int, rules: list[Rule]) -> tuple[Rule, list[Rule]]:
    """The rule from a case in a Codex session, by your `codex`, and those it takes the place of. For every session if
    it says so, Claude Code's too, unless it names the repository: then it's for that one alone."""
    from agentlens.noticing import names_a_project

    answer = asking.codex(prompt(case, rules), SCHEMA, system=autopilot.called(SYSTEM, "Codex"), program=program,
                          effort=autopilot.CODEX_EFFORT, timeout=timeout, cwd=autopilot.workdir())
    if not isinstance(answer, dict):
        raise RuntimeError("codex's answer wasn't the shape asked for")
    rule, replaced = read(answer, rules, case.repo)
    if not rule.repo and case.repo and names_a_project(rule.text, [case.repo]):
        return Rule(rule.text, case.repo), [r for r in replaced if r.repo]  # every session's stay for the others
    return rule, replaced


def learn(case: Case, cli_path: str | None = None, timeout: int = TIMEOUT, file: Path | None = None) -> Learned:
    """Turn a case into a rule, merged with the ones there are, and save them. `cli_path`: the program its session
    runs in, if not the one found. It's given the rules for that session only. Blocking: run it in a thread."""
    if case.provider == providers.CODEX:
        with _learning:
            rules = [r for r in load(file) if r.applies(case.repo)]
            rule, replaced = _from_codex(case, cli_path, timeout, rules)
            learned = merge(load(file), rule, replaced)
            save(learned.rules, file)
            return learned
    if case.provider != providers.CLAUDE:
        raise RuntimeError(f"it can't ask {providers.get(case.provider).name} yet")
    claude = cli_path or shutil.which("claude")
    if not claude:
        raise RuntimeError("`claude` CLI not found on PATH")
    with _learning:
        rules = [r for r in load(file) if r.applies(case.repo)]
        try:
            done = subprocess.run(command(claude), input=prompt(case, rules), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, env=claude_env(),
                                  cwd=autopilot.workdir())
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"no answer in {timeout} seconds") from None
        if not done.stdout.strip():
            raise RuntimeError(done.stderr.strip()[-300:] or f"claude exited with {done.returncode}")
        rule, replaced = parse(done.stdout, rules, case.repo)
        learned = merge(load(file), rule, replaced)
        save(learned.rules, file)
        return learned


def change(old: Rule | None, new: Rule | None, file: Path | None = None) -> list[Rule]:
    """Put `new` in place of `old`, where it was: `new` None deletes it, `old` None adds one. The rules now."""
    rules = load(file)
    if new == old:
        return rules
    if old in rules:
        at = rules.index(old)
        rules[at:at + 1] = [] if new is None or new in rules else [new]  # one it says again: that one stays
    elif new is not None and new not in rules:
        rules.append(new)  # one you added
    save(rules, file)
    return load(file)
