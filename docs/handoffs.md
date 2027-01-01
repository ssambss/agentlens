# Tasks handed over as briefs

Experimental, early, and off. Another program on this computer, such as Codex, can hand agentlens a task for
another session to do, and come back to it: ask how it stands, read its result, answer what it's blocked on, or
cancel it. agentlens keeps what was asked for, who does it, what they asked and were told, and what came of it.
Either side can come back to the task later, or after a restart, without the other's conversation, and sending
the same brief twice never has it done twice.

A task's session starts as the task comes in, in the folder its brief names, with [the program you've
picked](#who-does-it). What's yours to decide [waits for you](#what-waits-for-you), and so does its result:
agentlens merges nothing, and changes nothing in Linear.

One program is enough: [Claude Code alone](#with-claude-code-alone) can hand a task over and do it. With Codex as
well, [Codex can hand it over](#from-codex) and Claude Code do it, or [the other way round](#when-codex-does-it), by settings alone, and
[a walkthrough](handoffs-walkthrough.md) takes you through that from Codex's desktop app.

**Claude Code has done a task in a real session once**, in the walkthrough, which went through Codex's command line.
**Codex has done one with its real model**, in [one small run](#when-codex-does-it). Its hooks failing, other rules and
approvals, and restarts have been tried only on a stand-in for its model, with the real program. Everything else has been
tried with stand-ins. To see the program's side of it without one,
[try it with a simulated worker](#try-it-with-a-simulated-worker).

## Turn it on

In the settings (`,`), under Other programs: **Tasks: From other programs**, and the projects it's for. A project is
a folder, and what's in it counts too. With none listed, every task is turned down. Listing one is your go-ahead
for a session to start there on each task that comes in, with the project's own settings and hooks for the program
that does it, as any session there has.

In `~/.agentlens/config.yaml` those are, with [who does them](#who-does-it) and [how far one goes without
you](#what-it-uses-and-how-far-it-goes-without-you), which you can leave out:

```yaml
handoffs: true
handoff_projects:
- D:/work/demo
handoff_worker: claude
handoff_workers:
  D:/work/demo: claude
handoff_turns: 10
```

They're this computer's alone. Export leaves them all out, an import can't set them, and neither do the coordinator
or autopilot being on turn it on. Nothing in a project can: agentlens reads only your own settings, whatever a
project's `.codex/config.toml` sets up.

Off, agentlens takes no tasks, the tools below aren't there, and nothing about them is listened for or looked at.
(agentlens already listens on 127.0.0.1 for [your other machines](guide.md#your-other-machines), whether this
is on or not. Tasks come in through that, so nothing else listens.)

**Turned off later, nothing more starts**: no new task, none that waited for room, no other try. What's there
stays. The sessions are open still, and yours; the record is as it was. A push that waits on you waits still, and
in a session that's running a push goes on stopping for you. Once that session is started again, by a restart of
agentlens say, it's one like any other, and your own permission rules say. Turned back on, nothing starts by itself:
each task that hasn't is a card in Decisions.

## Upgrading

Upgrading changes nothing until you turn tasks on: no setup to go through, no new shortcuts or changed ones, no look
for Codex or another program, nothing new running or listening, and your sessions, history, coordinator and goals as
they were. Two people who share a checkout each have their own settings, in their own `~/.agentlens`, so one turning
tasks on changes nothing for the other.

To try it, turn it on and list a project, [as above](#turn-it-on). To stop, turn **Tasks: From other programs** off
again, or set `handoffs: false`, and restart agentlens if you like. Its sessions are back paused, as all of yours are,
and you can type to them or read them in history. A task that waited for room doesn't start, nor does any other.
`handoffs.json` stays, unread while it's off, and so do the handed-over goals on the board.

This is a release gate: before a release, `pytest -m release_gate` passes. It starts two people on one checkout from
the settings, goals and history an earlier version wrote, with its coordinator on, has one of them turn tasks on and
then off again, and checks all of the above (`tests/test_upgrade.py`).

## Who does it

One program can do it all. With nothing more set, Claude Code does every task, whoever hands it over, Claude Code
too. Otherwise the first of these that says one:

1. **The task**: your pick for it, made on its card in Decisions (`b`), or else the `runtime` its brief asks for.
2. **The project**: your pick for the one its folder is in, under **In a project**. The nearest, if one is in another.
3. **Your default**: **Done by**, in the settings.

Both settings are under Other programs, once tasks are on. Taking a pick back, or setting a project to **As above**,
leaves it to the next one. A task that has a session keeps the program of that, so a later change is for the next
task, and another try goes to the same program.

**A task never goes to another program by itself.** Before it starts, agentlens looks at the folder (it's there, in
a project you've listed still, in a git repository), at the role, and at the program: agentlens knows it, can run it,
and it's installed. If something's in the way, the task is `blocked` and says what. Its card in Decisions is where
you try again, have another program that can do it, or cancel.

Codex can do one [once agentlens runs its sessions](#when-codex-does-it). Until then a task that asks for it is blocked,
saying so.

To see who would do a task, and what's in the way, before handing it over: `agentlens task submit --check`, or
`submit_task` with `check`. Nothing is taken or started. The settings say it too, for what you've picked.

## What waits for you

- **A push, a merge, a pull request**, and other ways to send work out (a release, publishing a package), each time,
  even where your permission rules allow them, in every permission mode. You allow or deny each in the session's
  pane, or in Decisions with decision cards on. There's no "always allow" for those. Handing the task on to another
  stops too, and so does a change to a Linear issue.
- **Any other permission** your permission mode and rules have it ask for, as in any session.
- **What its session says only you can decide**: more than the brief asks for, a change to it, or what can't easily
  be undone. That's a card in Decisions. A reply from the program that handed the task over is turned down
  (`for_user`).
- **Its result**: accept it in Decisions, or type what's still to do, and it goes on in the same session. Only you
  can: no tool or command accepts one. Accepting closes the session, unless you've written in it, and does nothing
  else.
- **One that can't start, failed or stopped**, to try again, have carry on, or cancel.

Any other question is for the program that handed the task over, which hears of it when it asks how the task stands.
You can answer it first, in Decisions or in the session's pane. A program's answer reaches the session marked as from
that program, and yours as yours, so the first is never taken for your approval. Autopilot answers none of them.

**What stops is known by how it's written**, in Claude Code and Codex alike. A command in a script, a git alias or a Makefile isn't seen as a push.
The session is told not to do those either, but that's for the model to follow: a token that can't push is the
only sure way.

## When Codex does it

Under Other programs, set **Sessions from** to one with Codex in it and **Codex's sessions** to *Run here too*. Then pick
Codex under **Done by**, or for one project. Without that, Claude Code does every task, as before.

Its session is a pane as Claude Code's is: it starts on the brief, asks, reports and gives up with the same three tools,
and goes on in the same session after a restart. Its model is your Codex's own, and it starts in the mode you've picked
under *New in Codex*: as your Codex is set up, unless you pick another.

**A push waits for you there too**, with your Codex's approvals at "never", a rule that allows it, or its automatic reviewer
on. Codex has no such stop itself, so agentlens gives it a hook that runs before every tool and asks agentlens. Yes lets that
one call through, and answers Codex's own question about it, if it has one. Codex's automatic reviewer can still turn
it down after your yes. A reason you type with a no reaches Codex with it.

- **If the hook itself fails**, crashes, runs out of time or can't reach agentlens, Codex blocks the call.
- **The hook is agentlens's own, and trusted for that one run of Codex**, by its exact hash. Nothing is written to `~/.codex`,
  and no other hook is trusted. Its whole program is in the command that Codex hashes, so no file in a project can change it.
- **It's checked before the brief is sent**, each time Codex starts for a task: Codex has to say itself that the hook is
  trusted and on. If it doesn't, the task is `blocked` and says why, and nothing has been asked of Codex.
- **No other hook may run before Codex's tools.** One can change a command after agentlens has looked at it, so with one of
  yours on, trusted and set for `PreToolUse`, Codex isn't given the task. Turn it off in Codex, or have Claude Code do it.
- **Codex has no interactive terminals in a task**, as what's typed into an open one reaches no hook.
- **Each tool call takes a little longer**, as the hook is a program that starts each time.

What it doesn't cover: a push hidden in a script, an alias or a Makefile, as with Claude Code. A session that changes
Python itself or agentlens, with no sandbox to keep it from that. And the session opened in Codex's own app, or here with
tasks turned off: that has no hook, and your Codex's rules say. A call of an MCP server of yours that Codex itself wants
approved is still turned down here, as in any Codex pane, after your yes too.

This goes by what Codex 0.180 does, and OpenAI doesn't document all of it. An update that changes it should have tasks
blocked rather than let through, and `tests/test_codex_hook.py` and `tests/test_codex_tasks.py` ask the Codex you have.

**Tried once with a real model**, on 2027-01-01: Codex 0.180 alpha on Windows, signed in, its automatic reviewer on, in a
repository made for it with a folder as its remote. It asked about the one thing the brief left open and ended its turn. Its
push waited. After a no it left the push, tried no way around it and said so in its report. Sent back with a go-ahead, it
pushed after a yes, which Codex's reviewer looked at next and let through. Given something more that couldn't be done, it
gave up and said why. What agentlens said it used was what Codex counted, the cached part and the reviewer's replies too.
One run shows that it can go so, not that it always does. The reviewer turning a push down after your yes wasn't seen.

Your own instructions to Codex hold in a task too. If your `AGENTS.md` says that only you start work, say, Codex may wait for
you to write to it in its pane.

## What its session does

It gets the brief as its first message, once, and three tools of its own beside its program's: `ask_about_task`,
`report_task` and `give_up_task`. What it asks and reports is kept in the task's record, so whoever handed the task
over can read it without the conversation. A report has a summary, the size and shape of the change (`git diff
--stat`), the files changed, each check it ran and how that came out, the pull request if there is one, and what's
left open. **That's the session's own account**: agentlens doesn't run the checks again or compare the files.

Its pane is on the wall like any other, marked `handed over`. Type in it whenever you like: that answers what it had
asked. A turn that ends with neither a question nor a report waits for you.

## What it uses, and how far it goes without you

**Its turns** are counted by agentlens: each time its session ends one, counted once however often that's told
(each turn's end has an id), and kept in `handoffs.json`, so the count holds after a restart. Only its
own sessions' turns count, a try after one that failed too: never those of the program that handed it over, even if
that's Claude Code as well.

**What its replies used** is what its program reported, in its sessions' transcripts on this computer, its
subagents' with them: by model, the tokens in, read from the cache, written to it, and out. A reply is counted once,
though a transcript writes it more than once and a resumed or forked session repeats it. What isn't known says
unknown, and is never taken for none: a count a reply didn't give, a session whose transcript isn't here (not written
yet, deleted, on another machine), or a program agentlens can't read that of. Codex's comes from the files it keeps of its
sessions, which it doesn't document: one laid out in another way is unknown.

You'll find both in the task's status (`usage`, for whoever asks), under **Tasks handed over** in Usage (`U`), and on
the cards of its result and of one that has had its turns. They're apart from **your plan's usage**, at the top of
Usage as before: a task's counts are never a share of that, which is all you run in that program, and nothing is
priced. Asking how a task stands reads its record and those files: no model is asked, and no turn is taken.

**Without you** (`handoff_turns`), under Other programs, is off unless you pick a number of turns. Once a task's
sessions have had that many since you last had it go on, nothing more starts for it by itself: an answer from the
program that handed it over is kept for it, and one that waited for room waits on. For whoever asks it's `blocked` then,
saying why, and waits on you. Its card in Decisions lets it go on, with as many again and what was kept, or cancels
it. Whatever you do yourself to have it go on counts as that too: your answer to it, sending its result back, trying
it again or having it carry on, typing in its pane. A turn its session starts by itself, as work it left going in the
background finishes, isn't stopped: it's counted.

**A plan's window is its own program's.** The coordinator's limit of 80% goes by the five-hour window of the program
that does the task: Claude Code's holds up only Claude Code's tasks, and Codex's only Codex's. One agentlens doesn't know
holds up nothing.

## With Claude Code alone

Nothing else needs to be installed or set. A session of yours plans the work, as the lead, and hands a task over;
another session, which agentlens starts, does it. Give Claude Code agentlens's tools once, under another name than the
ones agentlens gives its own sessions:

```
claude mcp add agentlens-tasks -- agentlens task mcp --caller claude
```

A conversation has the tools it started with, so start a new one after that. Then, in it, as you would with Codex
[below](#from-codex): hand the task over, ask how it's going, answer it, read what came of it. Or use
[the commands](#from-a-terminal-or-a-script) from a terminal. Either way, the task is done in a session of its own,
with [what waits for you](#what-waits-for-you) as it is for any task, and no coordinator of agentlens's is started for
it: the session that handed it over is the lead.

## From Codex

Codex hands the task over, and Claude Code does it. Codex's sessions can show on the wall too, read only (`providers` in
the settings), but needn't: agentlens reads its sessions only if you've picked them, and runs them only if you've set that.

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
| submit_task | Hands over a [brief](#a-brief), which starts it, and says how it stands. It doesn't wait for it |
| task_status | Its state, who it waits on, who does it, its questions with their numbers, whether its result is in, and what it has used |
| task_result | The summary, the change, the files changed, the checks, the pull request, open questions |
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

[The walkthrough](handoffs-walkthrough.md) has the whole of it, step by step, with what was seen offline and what's
still to be seen live.

## From a terminal or a script

The same five, with no Codex needed:

```
agentlens task submit --check brief.json
agentlens task submit brief.json
agentlens task status split-parser
agentlens task reply split-parser 1 "Yes, keep it."
agentlens task result split-parser
agentlens task cancel split-parser --why "Not needed any more"
```

`submit -` reads the brief from stdin. With `--check` it only says who would do it. `--json` gives all of the answer,
and the exit code is 1 if it couldn't be done. `--caller NAME` says which program asks. In Codex, use the tools: the commands Codex runs are in its sandbox,
which by default has no network.

**A reply names the question it answers**, by its number. So an answer sent again, after an error say, can't land
on the next question: the same one is fine, and another is turned down.

**Who asks, what they are to the task, and who does it are three things**, and none is read from another. `caller`
is the program that handed it over, as its setup says (`--caller`). `role` is what it is to the task, and is in the
brief. Who does it is [settled by agentlens](#who-does-it), as the brief's `runtime` asks if it names a program. So a
program can ask for its own kind as the worker, or for another. `caller` is a label, not a login: any program that
runs as you can give any name, and nothing is decided by it.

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
| `role` | What whoever hands it over is to the task, such as `coordinator`. Not which program it is, and not `worker`: that's whoever does it |
| `runtime` | The program that should do it, `claude` (Claude Code) or `codex`. Leave it out if it doesn't matter, and your settings say |

All but `runtime` are needed. The tool for Codex fills in `version`. A brief that lacks one, has a field that isn't
listed or is of another version is turned down, with everything that's wrong with it. A text can be 4,000 characters:
it's context for the task, not a conversation.

## How a task stands

| State | What it means | On the coordinator's board |
|---|---|---|
| `queued` | Taken, and not started. Over a limit, it says which, and starts once there's room | planned |
| `running` | Its session has it | running |
| `blocked` | It asked something, it waits on you for something else, such as a push, or it can't start: it says what or why | running, or planned before it has a session |
| `awaiting_review` | Its result is in, for you to accept or send back | running |
| `done` | You accepted the result | done |
| `cancelled` | It's not wanted any more. A result that still comes is kept beside, and changes nothing | done |
| `failed` | Its session can't go on | done |

- **Who it waits on** is said apart from the state: you, or whoever handed it over. What it waits on you for is said
  in words ("to allow a push"), without the command.
- **A task starts as it comes in, and only then.** agentlens starting, or the setting going back on, starts nothing.
  Handing one over starts no lead, either: the goal a task is in has none.
- **The program that does it** is settled as it first starts, and kept apart from what the brief asked for.
- **Its session's id is kept before it starts**, and Claude Code starts under that id. Codex gives its session an id of
  its own, which is kept before the brief is sent. So whatever stops in between, it goes on in that session. A new one is only started for a task that failed.
- **The limits are the coordinator's**: three sessions at once, and none past 80% of the five-hour window of the
  program that does it. One that isn't accepted yet counts, as its session is open. A task over a limit starts
  once there's room, while agentlens stays open. After a restart it's yours to start. With [Without
  you](#what-it-uses-and-how-far-it-goes-without-you) set, there's that too.
- **After a restart** its session is back in its pane, paused, as all of yours are. You have it carry on in Decisions,
  or by typing to it.
- **With several agentlenses open**, programs reach the one opened last. A task whose session is in another goes on
  there, and an answer given here reaches it there.

## What comes back

`task_result`, or `agentlens task result`, once its session has reported. This one is from the scenario in
[the walkthrough](handoffs-walkthrough.md): a test runs it offline, and checks that what comes back is this, word for
word (`tests/test_handoff_walkthrough.py`).

```text
split-lexer is awaiting_review. Its result:
The lexer is split out of the parser, and the old name stays as an alias.
The change:
 src/demo/lexer.py  | 2 ++
 src/demo/parser.py | 6 ++++--
 2 files changed, 6 insertions(+), 2 deletions(-)
Files changed:
- src/demo/lexer.py
- src/demo/parser.py
Checks:
- tests/check.py: 2 passed
Open questions:
- Not pushed: the user didn't allow it.
It was to meet:
- tests/check.py passes
- parse() works as before
That's its session's own account: agentlens didn't run the checks again or compare the files.
Sign-off: the user hasn't accepted this yet. They accept it or send it back in agentlens. Until they do, it isn't to be merged, and the issue isn't to be closed or marked done.
```

It reads as it is: for Codex to review against what the task was to meet, and in the Linear issue if you have Codex
put it there (agentlens doesn't). Whether you've signed it off is in it. Until you accept it in Decisions, it says
it isn't to be merged and the issue isn't to be closed. Once you have, it says that merging and closing are still yours
to do, or to ask for. Codex's tools are told the same. With `--json` there's all of it, with `criteria` and
`accepted`.

## Where it's kept

A task handed over is a task on the coordinator's board, in a goal of its own with no lead, in
`~/.agentlens/goals.json` as any goal is. What the board has no place for is in `~/.agentlens/handoffs.json`,
made with the first brief. That file is written first and the board follows it, so there's one answer to how a
task stands. Several agentlenses on one computer take turns with it.

A project taken off the list in the settings keeps its tasks, and they can't be asked after until it's back, nor
started. One with a session goes on.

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
| `unsupported` | agentlens doesn't know what's asked |
| `no_result` | There's no result yet |
| `for_user` | The question is for the user, in agentlens, and no program can answer it |
| `refused` | It doesn't go with how the task stands: another brief under an id that's taken, a reply to a question that has another one, or a task that's over |

Asking the same again is always safe: the same brief is the same task, and the same reply or cancel changes nothing.

## Try it with a simulated worker

From a checkout of agentlens, with nothing of yours in it, no Claude Code and no model:

```
python tests/simulated_worker.py
```

It opens a stand-in for agentlens in a folder of its own, and prints the commands to type in another terminal and
the lines to give Codex. Its worker asks one question, and reports once that's answered. Trying it from Codex uses
your Codex plan, as any conversation does.

The code is `src/agentlens/handoffs.py` (the brief and the record, its turns and their limit), `workers.py` (who does
it, and what stops for you), `handoff_cards.py` (the cards in Decisions), `tasks.py` (asking, and agentlens's answers),
`tasks_mcp.py` (the tools) and `metrics.py` (what its replies used).
