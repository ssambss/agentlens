# Tasks handed over as briefs

Experimental, early, and off. Another program on this computer, such as Codex, can hand agentlens a task for
another session to do, and come back to it: ask how it stands, read its result, answer what it's blocked on, or
cancel it. agentlens keeps what was asked for, who does it, what they asked and were told, and what came of it.
Either side can come back to the task later, or after a restart, without the other's conversation, and sending
the same brief twice never has it done twice.

**agentlens takes a task and keeps it, and doesn't start a session for one by itself yet.** It stays `queued`.
There's no screen for tasks either: agentlens tells you when one is handed over or cancelled. To see all of it
work, [try it with a simulated worker](#try-it-with-a-simulated-worker).

## Turn it on

In the settings (`,`), under Experimental: **Tasks: From other programs**, and the projects it's for. A project is
a folder, and what's in it counts too. With none listed, every task is turned down.

In `~/.agentlens/config.yaml` those are:

```yaml
handoffs: true
handoff_projects:
- D:/work/demo
```

They're this computer's alone. Export leaves both out, an import can't turn it on, and neither do the coordinator
or autopilot being on. Nothing in a project can: agentlens reads only your own settings, whatever a project's
`.codex/config.toml` sets up.

Off, agentlens takes no tasks, the tools below aren't there, and nothing about them is listened for or looked at.
(agentlens already listens on 127.0.0.1 for [your other machines](../README.md#your-other-machines), whether this
is on or not. Tasks come in through that, so nothing else listens.)

## From Codex

Codex starts `agentlens task mcp` itself, an [MCP server](https://developers.openai.com/codex/mcp) that gives it five
tools. Add it once:

```
codex mcp add agentlens -- agentlens task mcp --caller codex
```

Or put this in `~/.codex/config.toml`, with the whole path of `agentlens` if it isn't on your PATH:

```toml
[mcp_servers.agentlens]
command = "agentlens"
args = ["task", "mcp", "--caller", "codex"]
```

If you keep agentlens's files somewhere else (`AGENTLENS_HOME`), give it that too: `env = { AGENTLENS_HOME = "..." }`.
A conversation has the tools it started with, so start a new one after turning this on or adding it.

| Tool | What it does |
|---|---|
| submit_task | Hands over a [brief](#a-brief), and says how the task stands. It doesn't wait for it |
| task_status | Its state, its questions with their numbers, and whether its result is in |
| task_result | The summary, the files changed, the checks, the pull request, open questions |
| reply_to_task | Answers a question, by its number |
| cancel_task | It's not wanted any more: the work stops |

Then, in one conversation with Codex:

> Read ABC-12 in Linear and hand it to agentlens. I'm in D:/work/demo.
>
> How is it going?
>
> Tell it yes, keep the old name.
>
> What came of it?

Codex reads the issue with its own Linear tools, and makes the brief. agentlens never reads or writes Linear.

**Updates come when they're asked for, and only then.** agentlens never sends a task's news to a conversation by
itself: that isn't supported. You ask, Codex calls `task_status` or `task_result`, and the answer is in that same
conversation. Each call is one question to the agentlens that's open, and costs what any tool call in that
conversation does. No second session is started to watch the task, nothing polls between calls, and agentlens
runs no model to answer.

Claude Code can have the same tools, under another name than the ones agentlens gives its own sessions:
`claude mcp add agentlens-tasks -- agentlens task mcp --caller claude`.

## From a terminal or a script

The same five, with no Codex needed:

```
agentlens task submit brief.json
agentlens task status split-parser
agentlens task reply split-parser 1 "Yes, keep it."
agentlens task result split-parser
agentlens task cancel split-parser --why "Not needed any more"
```

`submit -` reads the brief from stdin. `--json` gives all of the answer, and the exit code is 1 if it couldn't be
done. `--caller NAME` says which program asks. In Codex, use the tools: the commands Codex runs are in its sandbox,
which by default has no network.

**A reply names the question it answers**, by its number. So an answer sent again, after an error say, can't land
on the next question: the same one is fine, and another is turned down.

**Who asks, what they are to the task, and who does it are three things**, and none is read from another. `caller`
is the program that handed it over, as its setup says (`--caller`). `role` is what it is to the task, and is in the
brief. Who does it is agentlens's to settle, as the brief's `runtime` asks if it names a program. So a program can
ask for its own kind as the worker, or for another. For now only Claude Code can do a task, so Codex can't yet.
`caller` is a label, not a login: any program that runs as you can give any name, and nothing is decided by it.

## A brief

```json
{
  "version": 1,
  "task_id": "split-parser",
  "linear": "ABC-12",
  "repository": "D:/work/demo",
  "objective": "Split the parser from the CLI.",
  "criteria": ["The tests pass", "The CLI works as before"],
  "constraints": ["Leave the docs"],
  "role": "coordinator",
  "runtime": "claude"
}
```

| Field | What it is |
|---|---|
| `version` | 1 |
| `task_id` | The task's name, from whoever hands it over: letters, digits, `.`, `_` and `-`. The same id is the same task |
| `linear` | The Linear issue it's for: its id or its address. agentlens doesn't read or change it |
| `repository` | The folder it's in on this computer |
| `objective` | What's wanted |
| `criteria` | How it's judged done, one each |
| `constraints` | What's out of scope and what was decided, one each. None is an empty list |
| `role` | What whoever hands it over is to the task, such as `coordinator`. Not which program it is |
| `runtime` | The program that should do it. Leave it out if it doesn't matter. Only `claude` (Claude Code) can, for now |

All but `runtime` are needed. The tool for Codex fills in `version`. A brief that lacks one, has a field that isn't listed or is of another version is
turned down, with everything that's wrong with it. A text can be 4,000 characters: it's context for the task,
not a conversation.

## How a task stands

| State | What it means | On the coordinator's board |
|---|---|---|
| `queued` | Taken, and not started. Over a limit, it says which | planned |
| `running` | Its session has it | running |
| `blocked` | It asked something, or it can't start: it says what or why | running, or planned before it has a session |
| `awaiting_review` | Its result is in: a summary, the files changed, the checks, the pull request, open questions | running |
| `done` | The result was accepted | done |
| `cancelled` | It's not wanted any more. A result that still comes is kept beside, and changes nothing | done |
| `failed` | Its session can't go on | done |

- **Nothing starts by itself**: not when a brief comes in, when agentlens starts, or when the setting goes back on.
  Handing one over starts no lead, either: the goal a task is in has none.
- **The program that does it** is settled when it first starts, and kept apart from what the brief asked for. A
  retry has the same one. If it can't do it, the task is blocked, and no other takes its place.
- **Its session's id is kept before it starts**, and Claude Code starts under that id. So whatever stops in
  between, a retry goes on with that session. A new one is only started for a task that failed.
- **The limits are the coordinator's**: three sessions at once, and none past 80% of your five-hour window.
- **Turned off**, the sessions that have one stay open and are yours, and the record stays as it is.

## Where it's kept

A task handed over is a task on the coordinator's board, in a goal of its own with no lead, in
`~/.agentlens/goals.json` as any goal is. What the board has no place for is in `~/.agentlens/handoffs.json`,
made with the first brief. That file is written first and the board follows it, so there's one answer to how a
task stands. Several agentlenses on one computer take turns with it.

A project taken off the list in the settings keeps its tasks, and they can't be asked after until it's back.

`goals.json` has no new fields. An agentlens from before this opens it, shows the sessions as any of a goal's
whose lead is gone, and leaves `handoffs.json` alone. A `handoffs.json` from a newer agentlens, or one that
can't be read, is never written over.

Both stay on your computer. They hold what's above and no conversation. What a program reads of a task, such as its
result, is in that program's conversation from then on, and goes where that goes: Codex's, to OpenAI.

## When it can't be done

Each says what to do about it, and with `--json` which kind it is:

| Code | When |
|---|---|
| `off` | Taking tasks is off in the settings |
| `unavailable` | agentlens isn't open here, didn't answer, or is an older version |
| `bad_brief` | The brief lacks something, has something it shouldn't, or its folder isn't there |
| `not_a_project` | Its folder isn't in a project you've listed |
| `unknown_task` | Nothing was handed over under that id. It names those that were |
| `unsupported` | The program it asks for can't do tasks here, or agentlens doesn't know what's asked |
| `no_result` | There's no result yet |
| `refused` | It doesn't go with how the task stands: another brief under an id that's taken, a reply to a question that has another one, or a task that's over |

Asking the same again is always safe: the same brief is the same task, and the same reply or cancel changes nothing.

## Try it with a simulated worker

From a checkout of agentlens, with nothing of yours in it, no Claude Code and no model:

```
python tests/simulated_worker.py
```

It opens a stand-in for agentlens in a folder of its own, and prints the commands to type in another terminal and
the lines to give Codex. Its worker starts each task, asks one question, and reports once that's answered. Trying it
from Codex uses your Codex plan, as any conversation does.

The code is `src/agentlens/handoffs.py` (the brief and the record), `tasks.py` (asking, and agentlens's answers) and
`tasks_mcp.py` (the tools).
