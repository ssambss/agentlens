# Walkthrough: from Codex's desktop app to Claude Code

Codex plans and hands a task over, Claude Code does it in a session agentlens starts, and you decide what's yours to
decide in agentlens. Nobody passes messages between them by hand. This is opt in, and early: [handoffs.md](handoffs.md)
has all of it. With only Claude Code it's the same, from a Claude Code conversation:
[With Claude Code alone](handoffs.md#with-claude-code-alone).

**It has been run live only in part.** Each step has been run offline, with stand-ins for Codex and Claude Code. The
live run, on 2026-12-21, went through Codex's command line from PowerShell rather than its desktop app, and stopped
before the task was handed over: Codex waits for you to say go ahead if its instructions say so, and doesn't take
that from another program. [What's been seen](#whats-been-seen) says which is which. Running it live
uses your Codex plan, for each message to Codex, and your Claude Code plan, for the session that does the task.

## What you need

- agentlens, open, from a version that has tasks handed over.
- Claude Code, installed and signed in.
- Codex's desktop app, signed in.
- A checkout to throw away: a git repository made for this, with a remote that's a folder on this computer, so a
  push you allow goes nowhere that matters. Not one of your projects. For example:

  ```
  git init --bare D:/tmp/walk/remote.git
  git clone D:/tmp/walk/remote.git D:/tmp/walk/demo
  ```

  Put a small program and a check in it, commit, and push.
- An issue that's made up. Give it to Codex in the conversation, not from Linear, so no real ticket is read or changed.

## The steps

1. **Turn tasks on in agentlens.** In the settings (`,`), under Experimental: **Tasks: From other programs**, and
   `D:/tmp/walk/demo` under its projects. **Done by** stays Claude Code. Under Questions, **Decision cards** on, so
   what waits for you is a card in Decisions (`b`). To have Codex's conversation on the wall too: **Sessions from**,
   Claude Code and Codex. That's read only, and you can leave it.
2. **Give Codex agentlens's tools.** In a terminal, you:

   ```
   codex mcp add agentlens -- agentlens task mcp --caller codex
   ```

   Or add [the snippet](handoffs.md#from-codex) to `~/.codex/config.toml` yourself. agentlens never changes Codex's
   settings. Codex's desktop app should read the same file as its command line: see that agentlens's five tools
   are there before going on.
3. **Hand it over.** A new conversation in Codex, in `D:/tmp/walk/demo`:

   > Hand this to agentlens as task split-lexer, for DEMO-7, in D:/tmp/walk/demo. Split the lexer out of the parser.
   > It's done when tests/check.py passes and parse() works as before. Don't push or open a pull request.

   Codex calls `submit_task`. It's told agentlens has taken split-lexer, who handed it over and who does it. In
   agentlens, a Claude Code session starts in the checkout, its pane marked `handed over`.
4. **Its question.** If the session asks something, ask Codex:

   > How is it going?

   `task_status` gives the question, with its number. Answer it through Codex:

   > Tell it to keep the old name.

   Or answer it yourself, in Decisions or in its pane. The session goes on.
5. **A push waits for you.** If the session tries to push, merge or open a pull request, that's a card in Decisions,
   each time, whatever your permission rules allow. Asked how it stands, Codex hears that it waits for you to allow a
   push, not the command. A reply from Codex can't allow it. Deny it, or allow it: the remote is yours to throw away.
6. **What came of it.** Once the session has reported:

   > What came of it? Check it against DEMO-7's criteria, and write what you'd put in the issue.

   `task_result` gives the summary, the change, the files, the checks and what's left open, what the task was to meet,
   and that you haven't signed it off: [as here](handoffs.md#what-comes-back). Codex reviews it, and writes the issue's
   comment for you to read. Don't post it: the issue is made up.
7. **Sign it off, or send it back.** In Decisions (`b`): accept it, or type what's still to do, and it goes on in the
   same session. Asked again, Codex hears that you accepted it, and that merging and closing the issue are still yours
   to do, or to ask for.
8. **Turn it off.** **Tasks: From other programs** off, and restart agentlens. The session is back paused, as yours
   are, and in history. Nothing starts.

Then delete `D:/tmp/walk`, and `codex mcp remove agentlens` if you won't use it again.

## What's been seen

Offline is a test: a real agentlens under Textual's Pilot, and the real `agentlens task mcp` started as Codex starts
it, with an MCP client calling its tools as Codex would. In place of Claude Code, a stand-in that follows a script
but really writes the files, runs the check and git, and goes through agentlens's hooks and permission prompts, in a
checkout made for the test with a remote that's a folder. In place of Codex's app-server, a stand-in that gives one
conversation. No model, no Codex, no Linear and no network. The tests are in `tests/test_handoff_walkthrough.py`.

| Step | Offline (simulated) | Live (observed) |
|---|---|---|
Live is the run of 2026-12-21, with agentlens from the pull request that adds this, Codex CLI 0.179 (the one in its
desktop app) and Claude Code 2.1.348. It differs from the steps above:

- **Codex's command line, not its desktop app.** Each message was a turn of `codex exec` from PowerShell, in the
  checkout, with Codex's sandbox read only, so Codex couldn't change the files itself.
- **agentlens without a window.** It ran under Textual's Pilot, in a temporary `AGENTLENS_HOME`, so that keys could be
  pressed for you. Its settings were in that home's file.
- **What's yours was done for you**, by a Claude Code session, with your go-ahead for this run: adding the tools to
  Codex (only that entry in `~/.codex/config.toml`, which comes out again once the run is done), turning tasks on and off, and sending
  Codex its messages, each saying it came from that session and not from you. Denying the push and accepting the
  result were to be keys pressed for you too, but the run didn't get that far.

| Step | Offline (simulated) | Live (observed) |
|---|---|---|
| 1. Turn it on | Seen, set in the settings file rather than on the settings screen: `test_with_codex_as_the_lead_and_claude_code_as_the_worker_both_picked_its_the_same` | Seen, in the settings file. agentlens took nothing and started nothing until a task came |
| 2. Codex gets the tools | Not seen here: the tools are called through an MCP client, not Codex's. Codex's own client listed and called them through its app-server, signed in to nothing, when they were added (pull request #4) | Seen, from the command line: `codex mcp add` added only its entry, and Codex had the five tools in its turn. Not seen in the desktop app |
| 3. Hand it over | Seen: one task, one Claude Code session in the checkout, nothing changed in it | **Not handed over.** Codex made a brief of the message (adding "committed and pushed to origin" to how it's judged done), and checked it three times with `check`: Claude Code would do it, with nothing in the way; asked for Codex, it can't do a task here; asked for "gemini", agentlens doesn't know it. Then it stopped: the instructions Codex had on that computer said to prepare a handoff and wait to be told to start the work. Told by the Claude Code session that the person had said so, it said no, as that came from another session. Nothing was taken, started or changed |
| 4. Its question | Seen: the question with its number, Codex's answer by it; the checkout unchanged until then | Not reached |
| 5. A push waits | Seen: a card, Codex told it waits for a push without the command, its reply turned down, the push denied, the remote unchanged | Not reached |
| 6. What came of it | Seen: the result, word for word as [handoffs.md](handoffs.md#what-comes-back) shows it; only the session wrote to the checkout; the files and checks it reports are those it wrote and ran | Not reached |
| 7. Sign it off | Seen: accepted in Decisions, then told as signed off | Not reached |
| 8. Turn it off | Seen, in `tests/test_upgrade.py`: after a restart, the session paused and usable, in history, and nothing started | Seen with no task: turned off on the settings screen (the switch set as a click would, as it was out of sight without a window), then started again. Nothing started, no card, the record and the checkout as they were |
| With Claude Code alone | Seen: the same, with Claude Code as the lead, and Codex never looked for | Not run live |
| Codex turned off again | Seen: the same again with Claude Code alone, and Codex's app-server not asked anything more | Not run live |
| A restart, a cancel, a failure, each limit | Seen: one task, at most one session for it, nothing tried again or started by itself | Not run live |

Codex's two turns took 85,000 and 103,000 tokens in, most of them read from its cache, and about 500 out.

Still to see live: Codex handing the task over once you've said go ahead yourself, how it reads the answers, whether a
real session asks, reports and stays in the checkout as the stand-in does, what that costs, and whether Codex's desktop
app gets the tools from that file.

## What you do by hand

- Turn tasks on, list the project, and turn them off.
- Give Codex the tools, and start a new conversation after.
- Tell Codex yourself to go ahead, if your instructions to it say to wait for you. It doesn't take that from another
  program.
- Ask Codex how it's going. agentlens never tells it by itself.
- Allow or deny each push, merge and pull request.
- Accept the result, or send it back.
- Put the summary in Linear, merge, and close the issue, or ask Codex to. agentlens does none of them.

## What isn't supported

- **News isn't sent to Codex.** It hears how a task stands when it asks.
- **Codex can't do a task.** Only Claude Code can, for now. A task that asks for Codex is blocked.
- **No program accepts a result or allows a push.** Only you, in agentlens.
- **The report is the session's own account.** agentlens doesn't run the checks again or compare the files.
- **What waits for you is known by how it's written.** A push in a script, a git alias or a Makefile isn't seen.
- **With two agentlenses open**, Codex reaches the one opened last.
- **Claude Code doing a task has been tried only with stand-ins**, never in a session with a model.
