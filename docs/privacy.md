# What leaves your machine

agentlens reads your sessions on your machine. The sessions you start in it are your own
`claude`, sending what any Claude Code session sends. Besides those, through your own
`claude` CLI:

- **The usage meter** runs Claude Code's `/usage` every few minutes while Claude Code is at
  work on your PC, which asks Anthropic how much of your plan's limits you've used. Nothing
  from your sessions is sent, but each run is a short Claude Code session, and it counts
  wherever your sessions are counted. While nothing runs it doesn't ask. Turn it off in the
  settings.
- **Autopilot**, in a session you've turned it on for, sends Claude's reply when a turn
  ends, the session before it and its title, to Sonnet: your messages, Claude's replies
  (shortened), and the tools it ran (one short line each). It sends the session's start and
  as much of its end as fits in about 24,000 characters. That's conversation text, the
  session's own, which it sent when it ran. Off unless you turn it on. With
  [decision cards](guide.md#decision-cards) on, the same check is also asked to write a card for a
  turn it leaves you: nothing more is sent for it. A Codex session's goes to OpenAI instead,
  through your own `codex`, and never to Claude.
- **Autopilot learning from the answers you mark wrong** sends, for each answer you mark
  wrong with a line, what Claude asked (autopilot's one-line summary), what autopilot said,
  your line, the session's title and its repository's name, with the rules you have, to Sonnet,
  to write a rule. The rules then go with every autopilot check, in every session they apply
  to, so a mark in one session shapes the answers in others. An answer in a Codex session is sent
  through your own `codex` instead. The rule it writes, a line and nothing of the conversation, goes
  with Claude's checks too, in the sessions it's for; one that names its repository is for that
  repository alone. Off unless you turn it on.
- **Decision cards** add a few paragraphs to what the sessions agentlens runs are told, on
  top of Claude Code's own system prompt: the card's shape. Nothing else is sent. Off unless
  you turn it on.
- **The journey** adds some more on top of that prompt: the blocks' shapes. The screen reads the
  session's transcript on your machine, and nothing is sent unless you ask it for a summary. Off unless you turn it on.
- **The coordinator**'s lead and its sessions are sessions like the others. What agentlens
  passes between them is the sessions' own replies. Off unless you turn it on.
- **Goals, not sessions** adds a few paragraphs to what a goal's lead is told, on top of
  Claude Code's own system prompt, and the goal's summary is kept on your machine. Nothing
  else is sent. Off unless you turn it on.

[Codex's sessions](guide.md#codexs-sessions), if you pick them, are read on your machine, and
agentlens sends nothing of them to Claude or anywhere else, but for what autopilot and the
weekly look ask your own `codex`, if you turn those on, and your own other machines, if you list any and show Codex's
sessions there. With a monthly budget set, the files Codex keeps of its sessions are read for what each reply used, and
priced on your machine. The `codex` it runs for that is OpenAI's own program, and may
contact OpenAI by itself. It does when the usage meter checks, every few minutes: it asks OpenAI how much of
your plan's limits is used, with nothing of your sessions and no turn started. A Codex session
agentlens runs is Codex's own: what you type into it goes to Codex, which sends it to OpenAI as it does from its own app. Off unless you turn it on.

[A goal's tasks in Codex](guide.md#a-goals-tasks-in-codex), if you let them run there: the brief and the messages the
goal's lead writes for such a task go to OpenAI, through your own `codex`, and what the task's session writes to the lead
goes to Claude. Neither gets the other's conversation. Off unless you turn it on.

[A goal Codex leads](guide.md#a-goal-codex-leads): what the lead reads in your repository and what its tasks' sessions reply
go to OpenAI, through your own `codex`, and nothing of it to Claude, unless you let it have tasks in Claude Code. Then what the
lead writes for such a task goes to Anthropic, and what that task's session writes to the lead goes to OpenAI. Your Codex
sessions can message each other, which stays with Codex.

[Sessions asking another program](guide.md#sessions-asking-another-program): what a session writes to another program's
session goes to that program's company, as what you type into it does, and the reply goes back to the first one's. Only
those messages, only in the projects you list. The session brought in runs in the same folder and reads what it needs there.
Off unless you turn it on.

[Tasks from other programs](handoffs.md) are kept on your machine. The session that does one sends what any
of your sessions does, and what the program that handed it over reads of it goes where its own conversation does.
agentlens asks no model anything else for them. Off unless you turn it on.

And to [your other machines](guide.md#your-other-machines), if you list any, through `ssh`, and
from them if they list this one: what each one's wall shows (its sessions, their
conversations as far back as its panes have them, the files they changed, their
subagents, and each one's part in a goal its coordinator leads: the goal's name and, for its
lead, its tasks), its plan usage reading, and what its sessions cost this month. What you type
into a session there goes there, as does a session you start there: its folder, first
message and the images pasted with it, mode and model. Nothing of it goes anywhere else. None unless you list
a machine.
