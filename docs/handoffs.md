# Tasks handed over as briefs

Experimental, early, and off. This is the record a task leaves when one session or program hands it to
agentlens for another to do: what was asked for, who does it, what they asked and were told, and what came of
it. Either side can come back to the task later, or after a restart, without the other's conversation, and
sending the same brief twice never has it done twice.

There's no way to hand one over from outside agentlens yet, and no screen for them: this is what those will
stand on. `handoffs: true` in `~/.agentlens/config.yaml` turns it on. Export leaves that out, an import can't
turn it on, and neither do the coordinator or autopilot being on.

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
| `role` | What whoever hands it over is to the task |
| `runtime` | The program that should do it. Leave it out if it doesn't matter. Only `claude` (Claude Code) can, for now |

All but `runtime` are needed. A brief that lacks one, has a field that isn't listed or is of another version is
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

`goals.json` has no new fields. An agentlens from before this opens it, shows the sessions as any of a goal's
whose lead is gone, and leaves `handoffs.json` alone. A `handoffs.json` from a newer agentlens, or one that
can't be read, is never written over.

Both stay on your computer. They hold what's above and no conversation.

The code is `src/agentlens/handoffs.py`.
