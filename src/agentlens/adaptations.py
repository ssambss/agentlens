"""Experimental: how agentlens adapts to you, as short instructions of your own that you can read, switch and change.

Each one comes from how you work with agents ("you tend to say late what the end result should be"), and tells the
sessions agentlens runs what to do about it ("say first what they'll be able to do when it's done"). They're personal:
agentlens comes with none, they're kept on this computer only, and an export of the settings leaves them out. Nothing
is added without you: you write one, ask a session to, or accept one agentlens suggests (agentlens.noticing). Each keeps
why it's there, so you can tell when it has done its job and take it out.

They're in ~/.agentlens/adaptations.yaml, and in the settings under Adaptations. A session is told the ones that are on
as its program next starts, a coordinator's lead too, but not the sessions that do its tasks or a task handed over: what
they do comes to you through the one that gave it to them.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from agentlens.preferences import home, write_whole

MOST = 12  # each one is read with every message, and a long list is followed worse
CHARS = 1000
HEADER = "# How agentlens adapts to you: what the sessions it runs are told, and why. Yours to change.\n"
INTRO = ("What this user has found works for them, from their own way of working. Follow these too. Where one differs "
         "from an instruction above, go by the one here:")


@dataclass(frozen=True)
class Adaptation:
    text: str  # what sessions are told
    why: str = ""  # what it's there for, for you: sessions aren't told
    on: bool = True
    name: str = ""  # what it does in a few words, for the list; empty, the start of the text stands in


class Unreadable(ValueError):
    """The file has a mistake in it: it's left as it is rather than written over."""


def path() -> Path:
    return home() / "adaptations.yaml"


def _line(value: object) -> str:
    return " ".join(str(value or "").split())[:CHARS]


def load(file: Path | None = None) -> list[Adaptation]:
    file = file or path()
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise Unreadable(f"{file.name} can't be read: {' '.join(str(e).split())[:200]}") from e
    if data is None:
        return []
    if not isinstance(data, list):
        raise Unreadable(f"{file.name} isn't a list of adaptations.")
    found = [Adaptation(_line(d.get("text")), _line(d.get("why")), d.get("on") is not False,
                        _line(d.get("name")))
             for d in data if isinstance(d, dict)]
    return [a for a in found if a.text]


def save(all_of_them: list[Adaptation], file: Path | None = None) -> None:
    file = file or path()
    file.parent.mkdir(parents=True, exist_ok=True)
    write_whole(file, HEADER + yaml.safe_dump([asdict(a) for a in all_of_them], allow_unicode=True, sort_keys=False,
                                              width=100))


def change(old: Adaptation | None, now: Adaptation | None, file: Path | None = None) -> None:
    """Put `now` in the place of `old`: without `old` it's a new one, without `now` the old one goes."""
    listed = load(file)  # as the file is now: another agentlens, or you, may have changed it
    if old in listed:
        at = listed.index(old)
        listed[at:at + 1] = [now] if now is not None else []
    elif now is not None:
        if len(listed) >= MOST:
            raise ValueError(f"{MOST} is the most there can be: delete one first.")
        listed.append(now)
    save(listed, file)


def instruction(file: Path | None = None) -> str:
    """What a session is told; "" with none on, or a file that can't be read."""
    try:
        told = [a.text for a in load(file) if a.on][:MOST]
    except Unreadable:
        return ""
    return "\n\n".join([INTRO, *(f"- {text}" for text in told)]) if told else ""
