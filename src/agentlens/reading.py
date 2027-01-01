"""Reading a repository, as tools agentlens gives a session whose program has none that only read: a goal's lead in Codex,
which has no shell (agentlens.engines.codex_reads). Claude Code's lead has its own Read, Grep and Glob.

They read the folder the goal is in, its repository and that repository's other worktrees, where its tasks may work, and
nothing outside those: a link that leads out isn't followed. Git does the searching, so what it ignores is left out.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from agentlens.session_tools import Tool, said

READ, SEARCH, FIND = "read_file", "search_files", "find_files"
LINES = 1000  # of a file, unless it asks for fewer
CHARS = 60_000  # of all a call gives
LINE_CHARS = 1000  # of one line
MATCHES = 200
FILES = 500
FILE_BYTES = 20_000_000
SECONDS = 30  # for git to answer


class CantRead(Exception):
    """Why not, for the model."""


def _git(folder: Path, *args: str) -> subprocess.CompletedProcess:
    """`core.fsmonitor`: a program a repository can name, which git would run."""
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", *args], cwd=folder,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=SECONDS, check=False,
                              env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, **flags)
    except subprocess.TimeoutExpired:
        raise CantRead(f"That took git more than {SECONDS} seconds: narrow it down.") from None
    except OSError as e:
        raise CantRead(f"git couldn't be run: {e}") from None


def roots(cwd: str) -> list[Path]:
    """What may be read: the folder, and its repository's worktrees, if it's in one."""
    here = Path(cwd).resolve()
    found = [here]
    try:
        listed = _git(here, "worktree", "list", "--porcelain")
    except CantRead:
        return found
    for line in listed.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("worktree "):
            found.append(Path(line.removeprefix("worktree ")).resolve())
    return list(dict.fromkeys(found))


def _within(cwd: str, given: Any) -> Path:
    """The path asked for, if it may be read."""
    text = str(given or ".").strip()
    if "\0" in text:
        raise CantRead("That's no path.")
    try:
        path = (Path(cwd) / text).resolve()
    except (OSError, RuntimeError, ValueError) as e:
        raise CantRead(f"{text}: {e}") from None
    if not any(path.is_relative_to(root) for root in roots(cwd)):
        raise CantRead(f"{text} is outside this repository, and you can read only what's in it.")
    return path


def _whole(text: Any, default: int, most: int) -> int:
    try:
        return max(1, min(most, int(text)))
    except (TypeError, ValueError):
        return default


def _cut(lines: list[str], more: str) -> str:
    """The lines, as many as fit, and `more` if some didn't."""
    given, total = [], 0
    for line in lines:
        line = line if len(line) <= LINE_CHARS else line[:LINE_CHARS] + "…"
        if total + len(line) > CHARS:
            return "\n".join([*given, more])
        given.append(line)
        total += len(line) + 1
    return "\n".join(given)


def read(cwd: str, given: dict) -> str:
    path = _within(cwd, given.get("path"))
    if path.is_dir():
        names = sorted((p.name + ("/" if p.is_dir() else "") for p in path.iterdir()), key=str.casefold)
        return _cut(names, "(more not shown)") or "An empty folder."
    if not path.is_file():
        raise CantRead(f"There's no file {given.get('path')}.")
    if path.stat().st_size > FILE_BYTES:
        raise CantRead("That file is too big to read: search it instead.")
    raw = path.read_bytes()
    if b"\0" in raw[:8000]:
        raise CantRead("That file isn't text.")
    lines = raw.decode("utf-8", "replace").splitlines()
    first = _whole(given.get("from_line"), 1, max(1, len(lines)))
    shown = lines[first - 1:first - 1 + _whole(given.get("lines"), LINES, LINES)]
    numbered = [f"{n}\t{line}" for n, line in enumerate(shown, first)]
    last = first + len(shown) - 1
    rest = f"\n({len(lines)} lines in all: read on with from_line {last + 1})" if last < len(lines) else ""
    return (_cut(numbered, "(cut here: ask for fewer lines)") or "An empty file.") + rest


def _in_git(folder: Path) -> bool:
    return _git(folder, "rev-parse", "--is-inside-work-tree").stdout.strip() == b"true"


def _pattern(given: dict) -> str:
    files = str(given.get("files") or "").strip().replace("\\", "/")
    if ".." in files.split("/") or files.startswith("/") or ":" in files:
        raise CantRead(f"{files}: give a pattern inside the folder, and the folder apart.")
    return files


def _paths(given: dict) -> list[str]:
    files = _pattern(given)
    return [f":(glob){files}" if "/" in files else f":(glob)**/{files}"] if files else []


def search(cwd: str, given: dict) -> str:
    pattern = str(given.get("pattern") or "")
    if not pattern:
        raise CantRead("Say what to search for.")
    folder = _within(cwd, given.get("folder"))
    if not folder.is_dir():
        raise CantRead(f"There's no folder {given.get('folder')}.")
    where = ["--untracked"] if _in_git(folder) else ["--no-index", "--exclude-standard"]
    found = _git(folder, "grep", "-n", "-I", "-E", "--no-color", "--no-textconv", "--no-recurse-submodules",
                 *(["-i"] if given.get("any_case") else []), *where, "-e", pattern, "--", *_paths(given))
    if found.returncode > 1:
        raise CantRead(found.stderr.decode("utf-8", "replace").strip()[:500] or "git couldn't search that.")
    lines = found.stdout.decode("utf-8", "replace").splitlines()
    more = f"(more not shown, of {len(lines)} matches: narrow it down)"
    return _cut(lines[:MATCHES], more) + (f"\n{more}" if len(lines) > MATCHES else "") or "Nothing matches."


def find(cwd: str, given: dict) -> str:
    folder = _within(cwd, given.get("folder"))
    if not folder.is_dir():
        raise CantRead(f"There's no folder {given.get('folder')}.")
    if _in_git(folder):
        listed = _git(folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--deduplicate", "--",
                      *_paths(given))
        if listed.returncode:
            raise CantRead(listed.stderr.decode("utf-8", "replace").strip()[:500])
        names = sorted(n for n in listed.stdout.decode("utf-8", "replace").split("\0") if n)
    else:
        files = _pattern(given) or "**/*"
        try:
            inside = folder.glob(files if "/" in files else f"**/{files}")
            names = sorted(p.relative_to(folder).as_posix() for p in inside if p.is_file())
        except (ValueError, NotImplementedError, OSError) as e:
            raise CantRead(f"{files}: {e}") from None
    more = f"(more not shown, of {len(names)} files: narrow it down)"
    return _cut(names[:FILES], more) + (f"\n{more}" if len(names) > FILES else "") or "No files."


def tools(cwd: str) -> list[Tool]:
    def tool(name: str, about: str, properties: dict, required: list[str], run: Any) -> Tool:
        async def handler(given: dict) -> dict:
            try:
                return said(await asyncio.to_thread(run, cwd, given))
            except CantRead as e:
                return said(str(e), error=True)
            except OSError as e:
                return said(f"Couldn't read that: {e.strerror or e}", error=True)
        return Tool(name, about, {"type": "object", "properties": properties, "required": required}, handler)

    files = {"type": "string", "description": "Only files whose path matches this, such as *.py or src/**/*.ts"}
    folder = {"type": "string", "description": "The folder to look in, this repository's own if left out"}
    return [
        tool(READ, "Read a file of this repository, with its line numbers, or list a folder.",
             {"path": {"type": "string", "description": "Its path, from the repository's folder or whole"},
              "from_line": {"type": "integer", "minimum": 1, "description": "The line to start at (1)"},
              "lines": {"type": "integer", "minimum": 1, "maximum": LINES, "description": f"How many ({LINES})"}},
             ["path"], read),
        tool(SEARCH, "Search this repository's files for a regular expression (POSIX extended, as git grep -E takes it).",
             {"pattern": {"type": "string"}, "files": files, "folder": folder,
              "any_case": {"type": "boolean", "description": "Take upper and lower case as the same"}}, ["pattern"], search),
        tool(FIND, "List this repository's files, by a pattern.", {"files": files, "folder": folder}, [], find),
    ]
