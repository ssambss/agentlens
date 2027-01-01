# How it's built

```
providers/  the programs whose sessions show, each one class: what agentlens can do with its sessions, and its
            reader, its engine and how it's asked a question    (add a program here: its module, and a place in the list)
            base.py     what each fills in
            claude.py   Claude Code
            codex.py    Codex (experimental)
adapters/   read one provider's sessions into a common model, behind one Reader
            claude.py   Claude Code's conversations, whole, for the suggestions
            claude_transcripts.py  Claude Code's transcripts
            codex.py    Codex's sessions, through its own app-server (experimental)
            codex_background.py  Codex sessions left working with agentlens closed, each in an app-server of its own
model.py    sessions, agent runs, time spans
metrics.py  flat metrics per session, subagent and day; flags scripted runs; what a task handed over used
preferences.py  where agentlens keeps its files (~/.agentlens, or AGENTLENS_HOME), each written whole
live.py     open sessions + transcript tails, as live state
read.py     the sessions needing you that you've already read (~/.agentlens/read.json)
other_panes.py  other programs' sessions agentlens runs, to bring back (~/.agentlens/other-panes.json)
journey.py  how a session's work changed the project, gathered from its replies (experimental)
feed.py     how activity reads: conversation blocks, markdown, folded tool calls, questions and answers
subagent_map.py  the zoom view's map: subagents in waves, nested under who launched them
tui.py      the app
driver.py   sessions agentlens runs itself, whichever program runs them
engines/    what runs one: the same few steps for each program
            claude.py   Claude Code, through its Agent SDK
            codex.py    Codex, through its own app-server (experimental)
            codex_asks.py   what your MCP servers ask for through Codex, as permissions and questions
            codex_commands.py   the / commands a Codex pane takes, and the modes a session can start in
            codex_stop.py   the hook Codex asks agentlens by before each tool, and the check that it's in force
            codex_reads.py  what holds a goal's lead in Codex to reading
autopilot.py  a model answering a turn that has ended for you, or leaving it to you (experimental)
asking.py     one question to the program a session runs in, which alone may read what was said there
coordinator.py  a goal's board, its lead's tools and limits, and its sessions' turns going to the lead (experimental)
exchange.py  sessions of different programs handing each other work, or talking, when you ask (experimental)
handoffs.py tasks handed to agentlens as briefs, and what's kept of each (experimental, early: docs/handoffs.md)
workers.py  who does such a task, the tools its session asks and reports with, and what always stops for you
handoff_cards.py  the cards in Decisions for such tasks: to start, answer, accept, send back or let go on
tasks.py    how another program on this computer hands one over and asks after it: the app's answers, and `agentlens task`
tasks_mcp.py  the same as tools for such a program, Codex say: `agentlens task mcp`, an MCP server
budget.py   what your sessions cost this month, by each provider's own count and list prices (adapters/codex_prices.py)
paused.py   the tools a session agentlens runs has for your sessions paused here: list, read and start them
peers.py    a message from one of your sessions to another, for programs whose sessions have no tool for it (Codex's)
reading.py  the tools a goal's lead reads the repository with, where its program has none that only read (Codex)
session_tools.py  the tools agentlens gives a session it runs (the board's, paused.py's, workers.py's), described
            once: in this process for Claude Code, and for any other program through an MCP server it starts,
            session_tools_stdio.py, which reaches the agentlens running here by that session's own token
mcp_protocol.py  the few MCP messages that server and tasks_mcp.py speak
link.py     this machine's sessions for another machine's agentlens: the app's end on 127.0.0.1, and `agentlens link`
remote.py   your other machines' sessions on this wall, through ssh, and what you type into them going there
tui_driven.py  their panes, request cards, new-session dialog, the / command menu and @ for your other sessions
textbox.py  the boxes you type in: a message over lines, and a Windows text box's editing keys
terminal.py the tab's name, agentlens's icon on its window or tab, and in Windows the keys its consoles don't pass on
icon.py     the icon, drawn for each size it's shown at
tui_settings.py  the settings screen (,)
setups.py   the setups it offers: how much agentlens does for you, as one pick
tui_colors.py  the colours list there, where Enter on a colour picks another for it
version.py  which agentlens this is, from how many commits it has (hatch_build.py writes it into a build)
keys.py     the keys you can change, their presets, and which key each has now
tui_keys.py the keys list (?), where Enter on a key changes it
commands.py Claude Code's slash commands for that menu, from the session's own list
usage.py    your plans' limits, each provider's apart: Claude Code's /usage, Codex's app-server, sessions' events
config.py   app settings and spaces (~/.agentlens/config.yaml)
settings_file.py  your settings in one file, to set up agentlens on another PC, and nothing of this one
editor.py   the editors agentlens knows, and opening a file at its line or a folder in yours
store.py    agentlens's own record of past sessions (~/.agentlens/history)
crash.py    what agentlens leaves when it stops on an error (~/.agentlens/crash.log)
```

Findings and advice, early versions that are hidden and off, are in
[docs/findings-and-advice.md](findings-and-advice.md): what they do, what they send, and their code.
Tasks handed over as briefs, early and off too, are in [docs/handoffs.md](handoffs.md), with
[a walkthrough](handoffs-walkthrough.md) from Codex to Claude Code. Before a release, `pytest -m release_gate`
passes: upgrading changes nothing for someone who doesn't turn them on.

## Running the tests

```
uv run pytest                    # all of them, 8 minutes or so one after another
uv run pytest tests/test_tui.py  # one part
```

They start no real Claude Code and read none of your sessions: the ones they show are made up.
`AGENTLENS_HOME` set to an empty folder gives an agentlens you try by hand settings of its own.

## Caveat

The adapter reads Claude Code's transcript files, whose format is internal and can change
in any release. The parser skips what it doesn't understand rather than failing. Each
session it has read is kept in agentlens's own format in `~/.agentlens/history`: times,
counts, titles and file paths, never the conversation, about 6 KB a session compressed.
Sessions read before a format change keep reading the same after it, and History reaches
back past Claude Code's 30 days. A hook plugin writing events in that format
could add to the adapter later; it can't replace it, since hooks don't carry Claude's
replies or token counts.

When agentlens stops on an error, its traceback is kept in `~/.agentlens/crash.log`, as are
errors in its threads and crashes of Python's own. On Windows it can also hold a
"Windows fatal exception: code 0x8001…" line with no traceback: an exception Windows raised and
caught itself, which agentlens ran on through. One ended by another program
(`Stop-Process -Force`, `taskkill /f`) leaves nothing there, but its files are written whole,
so your goals and settings stay as they were last saved.
