# The guide

Everything agentlens does, and how. The [README](../README.md) is the short version;
[what leaves your machine](privacy.md) and [how it's built](development.md) have pages of their own.

- [The wall](#the-wall): the panes, [spaces and settings](#spaces-and-settings),
  [setups](#setups), [your other machines](#your-other-machines), [keys](#keys)
- [Sessions you start here](#sessions-you-start-here): typing into them, and what they can have besides:
  [autopilot](#autopilot), the [coordinator](#coordinator), [decision cards](#decision-cards), the
  [journey](#journey), [adaptations](#adaptations), [sessions asking another
  program](#sessions-asking-another-program), [quiet](#quiet-alerts) and [batched alerts](#batched-alerts),
  [measures](#measures), [goals, not sessions](#goals-not-sessions), [Codex's sessions](#codexs-sessions)
- [The command line](#command-line), and [versions and updating](#versions-and-updating)

## The wall

One pane per open session, read as a conversation: your messages on a tinted card,
Claude's replies as markdown, runs of tool calls folded into one line
(`▸ Read a.py · Edit a.py ×2 · Bash ×3`). A question Claude asked you reads as what it
asked, with its options, and then what you answered, on a card like your messages
(or that you didn't answer, and what you said instead). A plan Claude asks you to
approve reads as its replies do, all of it when you zoom in, and then that you approved
it, or said to keep planning and what to change. Panes keep their place, and the
border colour is the state: yellow needs you (heavier for a question or a plan to
approve), green working, blue waiting on its own subagents.

A session a program runs through the Agent SDK, like one another Claude's test script
started, isn't waiting on you. Claude Code records that program's messages as if you had
typed them, but agentlens can tell them apart. While the newest message came through the SDK
and agentlens doesn't run the session itself, the pane's border says `run by a program`. The
program's messages show as *A program*, not *You*, and when the session waits, it waits on
that program: blue, with no ring. Once you type into it yourself, it's yours again.

In Windows, the window agentlens is in has agentlens's icon, four panes on violet, and a
taskbar button of its own, so you can find it among your other terminals. That's
Windows' own console window or Windows Terminal's; a Windows Terminal window with other
tabs keeps the icon while agentlens is one of them. When agentlens quits, or you close its
tab, the window gets its own icon back.

Among your terminal's tabs, agentlens's is named `🟪 agentlens`, the violet square for its
icon. In Konsole the tab has the icon itself, and in iTerm2 the tab is violet, until
agentlens quits. Other terminals, and macOS and Linux, don't let a program change its tab
or window beyond its name, so there it has no icon or taskbar button of its own.

The top of the border ends with the model the session runs on, after `here` or `bg`
(`parser · repo · here · Opus 5.5`).
Beside the state, at the bottom of the border, is how full the session's context window
is (`working 4m · 42% context`). It takes the theme's warning colour at 75% and its error
colour at 90%, as the plan meter does: Claude Code compacts the conversation when it's
nearly full. It's the last model call's whole input, as Claude Code counts it, against the
model's window: 1M tokens, or 200K for models older than the 4.6 generation unless you
picked their 1M variant. Zoomed in, it's a meter with the tokens, after the model the
session runs on and its thinking effort
(`Model Opus 5.5 · xhigh   Context ███▍░░░░ 42% 420K of 1M`). That's the model
its newest reply came from, which isn't always the one asked for. After `/model`, it's the
one Claude Code says it set, straight away. A session agentlens runs that hasn't replied
yet shows the one Claude Code started it on. The effort is the one its newest reply ran at, or
the one `/effort` set since. It's left out while Claude Code hasn't said it: before the first
reply, after `/model`, `/clear` or `/effort auto` until the next one, and in sessions from
versions that don't record it. agentlens never fills it in from your settings. Subagents
have their own context windows, not counted here. Another program's sessions show the
window that program reports. If it gives only the tokens in use, you see those and no
percentage (`42K context`).

When a session starts needing you, you get a notification and a terminal bell. Its Open
button, or `j` from anywhere, takes you there; `j` again goes to the next one.

Once you've opened one, it's read: it stops counting as needing you and its border dims,
until it next does (its next turn ends, or it asks something). So the count, `j`, `f` and
the spaces list cover only what you haven't seen yet, even if you leave a session for
later. Being on its pane on the wall doesn't read it; opening it does. Which ones you've
read is kept in `~/.agentlens/read.json`, so a restart doesn't bring them back.

Enter zooms in: the whole conversation, the files the session changed (Enter opens one
in your editor at the line), and a map of its subagents: which ran, which launched which,
and which ran at the same time. Top right, on the wall and zoomed in, is your plan's
usage: the 5-hour and weekly limits and when they reset. At launch it shows the last
reading, dimmed, until Claude Code answers. In a narrow terminal it shortens, down to the
limit you're nearest. With [Codex's sessions](#codexs-sessions) on too, it's one provider's at
a time: the one you pick on the wall, the session's own zoomed in. Left of it, while
agentlens is busy in the background for more than a moment, a line says with what: reading your sessions or your
history (with how many of how many), or checking your plan usage. Its bar fills by count,
or against how long the same job took last time, kept in `~/.agentlens/durations.json`. It
never shows a time.

| Key | Does |
|---|---|
| arrows, Enter, Esc | move between panes, zoom in, go back. Zoomed in, `→` reaches the files and subagents |
| `j`, `f` | go to a session that needs you; show only those |
| `F` | show only sessions that are working, or waiting on their own subagents: not the idle, not those waiting on you |
| `z` | put this session, or its goal, in front while the others wait, and let them back; `Alt+Z` does it while you type in its box: [quiet alerts](#quiet-alerts), experimental |
| `[` `]`, `g` | previous / next space; move a session to a space |
| `E`, `y` | open the session's repo or worktree in your editor; copy Claude's last reply |
| `w` | close a session you're done with (`w` again confirms): a background one stops, one in a terminal or an editor is hidden |
| `v`, `t` | conversation or one line per event; tool calls on or off |
| `H` | history |
| `U`, `,` | usage and what's using it; settings |
| `D` | what [autopilot](#autopilot) answered for you, in every session |
| `M` | [measures](#measures): whether agentlens takes work off you, the last 7 days next to the 7 before |
| `b` | what your sessions wait on you to decide, as [decision cards](#decision-cards) to answer from the list, experimental |
| `J` | the session's [journey](#journey): how its work changed the project and what its discussions came to, experimental |
| `G` | start a goal that a lead Claude, or a lead Codex, runs across sessions: the [coordinator](#coordinator), experimental. `n` can start one too |

Drag to select text and Ctrl+C copies it, over SSH too. Links open on click: web pages in
your browser, file links like `[app.py:42](src/app.py#L42)` in your editor at that line.

agentlens copies through the terminal, which works over SSH, and straight to the clipboard
where it runs. Some terminals don't take a program's copy, GNOME Terminal among them, so the
second way matters. In Linux that's `wl-copy`, `xclip` or `xsel` if one is installed, and
otherwise agentlens's own, through X, which Wayland desktops run too. Ctrl+V in a box pastes
what's on the clipboard. Linux's terminals pass it on to agentlens (their own paste is
Ctrl+Shift+V, which works too), and Windows' paste on it themselves. Over SSH, Ctrl+V pastes
what you last copied in agentlens; the terminal's own paste pastes the rest.

The changed-files list comes from the session's Edit and Write calls, so changes made
through a shell command aren't in it. The subagent map shows that a subagent ran, not
what it did. For a long session, both cover only its recent part: the wall reads the last
4 MB of its transcript, and leaves out the subagents that finished before that.

### Spaces and settings

Each repository is a space, its worktrees folded in. Press `g` to put a session in a
space of your own, or define them in `~/.agentlens/config.yaml`:

```yaml
spaces:
  - name: TV integration
    paths: [D:/work/tv-app]                 # sessions working under these folders
    titles: [tv, chromecast]                # or with these words in their title
    sessions: [e04cd49e-...]                # or picked by hand with g
```

A session you start (`n`) in a space of your own goes in it, whatever folder it works in. In
a repository's space, even one you've moved sessions into, it goes in its own folder's space.
Sessions that come back at launch stay in their own space.

A repository's space shows while one of its sessions is open. Start a session in it (`n`, or a
goal with `G`) and it's kept in your settings: once you've closed all its sessions it stays in the
list, and `n` there starts one in its folder again. Take one out of `spaces` in the settings file
to drop it.

Under the spaces, **Coordinators** lists each [coordinator](#coordinator) with a pane on the
wall, by its goal's name (`◆ Split the parser`). Its entry shows its lead and its sessions
together, whichever spaces they're in, and they stay in those spaces too. `[` `]` and ↑ ↓
in the list reach them after the spaces. An entry goes once its lead and sessions are closed.

Everything else is on the settings screen (`,`), saved as you pick. Its topics are on the left: `↑` `↓`
go through them, `→` or Tab goes into the one you're on, and `←` comes back. The bottom explains the
setting you're on. A setting that does nothing until another is on shows once it is. The settings
open on the topic you left, until you quit agentlens.

- **Setup**: [who answers your sessions](#setups), in one pick.
- **Look and keys**: theme, colours, [how the wall is laid out](#the-walls-layout), columns, and whether the sidebar, tool calls and timestamps
  show. Seven looks are agentlens's own (Violet, Oxblood, Plum night, Ember, Deep sea,
  Aurora, Forest); there are calm, colour-blind safe and vivid presets too. Change a
  colour… lists every colour agentlens uses, like the border of the session you're on, and
  Enter on one picks another for it: one of the theme's (it follows the theme), a fixed
  one, or one you type (`#ff8800`, `orange`, `$accent`). The rest stay as the preset had
  them, and picking a preset again puts all of its colours back.
  The keys have a preset, agentlens's own or Vim's (`h` `j` `k` `l` move between panes too,
  and Space goes to a session that needs you), and a way into the keys list.
- **Sessions**: the permission mode for new sessions, your editor, which Claude Code to
  run, and how far back History (`H`) goes: the past
  week unless you pick otherwise. History lists sessions as it reads them, and `m` there
  reaches further back. It also lists sessions whose transcripts Claude Code has deleted
  (it does 30 days after a session was last active): agentlens keeps what it found in
  each session, for a year unless you pick otherwise. The [journey](#journey) of a
  session, for how its work changed the project, and your [adaptations](#adaptations) are here too.
  The editor is where changed files, file links, `E` and the settings files open. Pick
  VS Code, Cursor, Windsurf, VSCodium, Zed, Sublime Text, a JetBrains IDE, Notepad++,
  Xcode or Visual Studio, which open beside agentlens, or Neovim, Vim, Emacs, Helix,
  micro or nano, which take over the terminal until you quit them. Each opens a file at
  the changed line in its own way. For anything else, choose *Your own command* and put
  `{file}` and `{line}` where they go, like `kate --line {line} {file}`. Left on
  *Automatic*, it's `$VISUAL` or `$EDITOR`, otherwise the first windowed editor that's
  installed. Under the picker you can see the exact command it will run.
- **Autopilot and goals**: [autopilot](#autopilot) for the sessions agentlens runs, whether it [learns from the
  answers you mark wrong](#autopilot-learns-from-the-answers-you-mark-wrong), and goals: off, on with a
  pane for each session (the [coordinator](#coordinator)), or on with [tasks as lines](#goals-not-sessions).
- **Questions and alerts**: [decision cards](#decision-cards), and once they're on, [quiet](#quiet-alerts) or
  [batched alerts](#batched-alerts).
- **Other programs**: [Codex's sessions](#codexs-sessions) beside Claude Code's, [tasks from other
  programs](handoffs.md), and [sessions asking another program](#sessions-asking-another-program).
- **Usage and this PC**: how often the usage meter checks, a monthly budget, taking your settings to another
  PC, and the settings file.

Autopilot, goals, decision cards, the journey, adaptations and what's under Other programs are new and may
still change, and are off until you turn them on, by themselves or with a setup.

- **Another PC**: Export saves your settings in one file, and Import on the other PC puts
  them in place of its own, straight away. That's the look, keys, how far back History goes
  and how long it keeps sessions, the usage meter, the mode for new sessions, autopilot
  and your editor. If the other PC doesn't have that editor, the settings screen says so. Nothing else about the PC goes in it: not your spaces
  (they're its folders), its Claude Code, or the sessions agentlens restores or hides, so the
  other PC keeps its own.

  The file is `~/agentlens-settings.yaml` unless you type another path, or Browse… to the
  folder it goes in, like a USB drive's or a synced one's. A file that's there already and
  isn't an export is replaced only if you press Export again. `agentlens export [FILE]` and
  `agentlens import FILE` do the same from the command line, where FILE can be a folder too.
  An agentlens that's open takes what they changed, within a couple of seconds.
- **The settings file** can be changed while agentlens is open, in any editor: it takes
  what you changed within a couple of seconds and keeps the settings it changed itself
  meanwhile, so neither saves over the other. If what you saved has a mistake in it,
  agentlens says where and doesn't save over the file until it's put right.

### The wall's layout

**Wall**, under Look and keys in the settings, has four ways for your sessions to share the wall:

- **Full**, as it comes: every session alike, with where it runs, its model, what it's doing and a box
  to type in.
- **Quieter**: the same grid, with each thing said once. The border has the title, the space and the
  state, and what's as usual is left out: that agentlens runs it, the model most of your sessions run
  on, the context window until it's nearly full, and counts of zero at the top. Only the session you're
  on has a box, and one you've begun a message in keeps its.
- **Read ones on a line**: quieter, and a session that isn't at work and that you've opened since it
  stopped takes one line at the bottom: its name, its project and its state, with a `◆` for a goal's
  coordinator and its tasks. The one that stopped last is the top line, so what you worked on lately is
  nearest. The rest get its room. `↓` past the grid
  reaches the lines: the one you're on opens where it is, and folds again as you leave. It's back in the
  grid once it's at work or needs you.
- **One large**: quieter, with one session filling most of the wall and the others in a column beside
  it, in their usual order. The arrows go by what's on screen: `→` into the column, `↑` and `↓` along it,
  and `←` back to the large one, then to the spaces list. Nothing moves as you go. Enter makes the one
  you're on the large one, and Enter on the large one zooms in. A click, or starting to type in one,
  makes it the large one too. The ones you've read take less of the column, and with too many for the
  room, a line each. It has no columns to pick.

After a click, the panes stay where they are for half a second, so a double click opens the one you
clicked.

### Setups

What happens when a session needs you is one pick, at the top of the settings (`,`):

| Setup | What it turns on |
|---|---|
| **Show me, and I'll answer** | Nothing: the wall shows your sessions and calls you when one needs you. What a new agentlens starts with |
| **Collect their questions in one list** | [Decision cards](#decision-cards) and [quiet alerts](#quiet-alerts) |
| **Keep them going for me** | Those, [autopilot](#autopilot) on balanced, the [journey](#journey), the [coordinator](#coordinator) and [goals, not sessions](#goals-not-sessions) |

A setup only sets those settings. They're each there by themselves on the other pages. Change one, or have them another way already, and the setup is *Your own mix*. Trying a
setup from there replaces the mix, and picking it again brings it back, until you close the settings. No
setup touches what sends conversations somewhere new or needs folders listed: Codex's sessions, tasks from
other programs, sessions asking each other, noticing, and autopilot learning from your marks.

### Your other machines

Sessions on your other computers can be on this wall too. List them in the settings file,
`~/.agentlens/config.yaml`:

```yaml
machines:
  - name: mursu                       # what the wall calls it
    ssh: me@mursu.example.com         # how ssh reaches it: user@host, or a Host from ~/.ssh/config
    command: cd ~/src/agentlens && uv run agentlens link   # only if `agentlens` isn't on its PATH
```

agentlens runs `ssh` to each one, as you would. So ssh has to sign in there without asking
(a key), and agentlens has to be installed there. Their sessions come onto the wall with the
machine's name in the border (`parser · agentlens · mursu · Opus 5.5`), in the space of their
repository, beside this one's. They ring when they start needing you, `j` goes to them, and
Enter zooms in. A machine you add or take off while agentlens is open comes or goes within a
couple of seconds of saving the file.

The spaces list on the left has your machines too, under Machines: This PC and each of the
others, with how many sessions each has open and how many need you. Pick one, or step to it
with `[` `]` as to a space, and the wall shows only that machine's sessions. A machine that
can't be reached says so there.

While agentlens runs on that machine too, the sessions it runs have a box here. Type into
them, answer their questions, permission prompts and plans, stop a turn (`x`) and close them
(`w`), as you would there. Images you paste go with your message. The others, in a terminal
or an editor there, you can read, and `w` takes one off this wall. With no agentlens running
there, all of its sessions can only be read. What needs that machine stays there, and
agentlens says so: bringing a session into agentlens, opening a file or its folder in your
editor, Claude Code in this terminal, attaching to a background session, its autopilot.

In that machine's space, `n` starts a session there: you give a folder of that machine's (the
dialog offers the one of its session you're on), and its agentlens runs the session, which
comes onto the wall here and is the pane you're in. For that, agentlens has to be running
there when this one connects to it, and be as new as this one; when it isn't, or the machine
can't be reached, agentlens says so and starts nothing. A goal's lead runs on this machine, so `G` there asks you to pick This
PC or a space first.

A goal that machine's [coordinator](#coordinator) leads, such as one a session there handed to
it, shows here as one of this machine's does: the goal's name and what each session is in it on
their borders, its entry under Coordinators, and, with [goals, not sessions](#goals-not-sessions)
on here, a line for each task under its lead's conversation and its sessions' panes only while
they need you. Its lead's decision cards and the summary card at its end stay in that
machine's decisions screen (`b`): here, answer its lead by typing in its pane.

Plan usage counts all of them. Your plan's limits are the same wherever you ask, so the
meter shows the newest reading from any of your machines, and the usage view (`U`) says
which one it's from. While another machine has checked lately, this one doesn't ask: each
check is a Claude Code session of yours. A monthly budget adds up what each machine's
sessions cost (`Budget (this PC + mursu)`), Codex's too where both have those on. The usage view also lists your machines: how
many sessions each has open, whether you can type into them, and what each spent.

When a machine can't be reached, the top line says so (`can't reach mursu`), and the usage
view says why. agentlens tries again, waiting longer each time, and says when it's back.

Codex's sessions on them show here too, where both machines have Codex's on. Those agentlens there runs, or would continue
from your first message, have a box here, and `n` starts one there if its agentlens runs Codex's. An agentlens from
before this, on either end, leaves them out. Each machine asks Codex for your Codex plan's limits itself: that takes no
session, so there's nothing to save by sharing it.

Nothing listens on the network for this. Each agentlens takes links only from its own machine
(127.0.0.1), with a key kept in `~/.agentlens/link.json` that only you can read, and `ssh`
brings the other machine there: `agentlens link` passes lines between the two.

### Keys

Any key in the keys list (`?`) changes: Enter on it, then press the new key. It's saved
straight away, and the footer, the keys list and the hints in the app name the key you
picked. If another action already has that key, agentlens says which; pressing it again
takes it, and that action keeps its other key or gets the one you replaced, so nothing is
left without one. Backspace puts agentlens's own back.
Esc, Tab, the numbers 1-9 (they answer Claude), Ctrl+C, Ctrl+Q and Ctrl+P stay as they are.
Keys of one screen, like `m` in History, can be the same as a wall key; there the screen's
wins, as `r` re-reads History rather than refreshing the wall.

They're kept under `keys` in `~/.agentlens/config.yaml`, only the ones you changed, by
what they do. A comma gives an action two keys:

```yaml
keys:
  space-prev: less_than_sign     # < and > switch spaces, on keyboards where [ ] need AltGr
  space-next: greater_than_sign
  move-down: down,j
```

The font and line spacing are your terminal's. A coding font made for screens (Cascadia
Code, JetBrains Mono) at 11-12 pt, with a line height around 1.2, reads well.

## Sessions you start here

`n` starts a session in a folder you pick, on Claude Code's default model unless you pick
another there, among the models your installed Claude Code offers (once it has updated,
agentlens asks it for its list, starting it for a moment without a message, so no turn);
`o` in History continues a past one. They run
your own installed, unmodified `claude` headless through the Agent SDK, with Claude Code's
own system prompt, tools and settings, so they behave like your other sessions.
agentlens never reads or passes credentials. It's agentlens's own front end on your `claude`,
not Claude Code's interface, so a few things work differently; they're in the list below.

| Key | Does |
|---|---|
| `i`, Esc | type in the session's box; leave it |
| Enter, Shift+Enter | in the box: send the message; start a new line (Alt+Enter and Ctrl+J too) |
| `/` | in the box: the session's own commands, skills and plugins, and their values (`/model`, `/effort`) |
| `@` | in the box: your other sessions of the same program, for Claude or Codex to ask or tell something |
| `1` `2` `3` | allow, allow and don't ask again, deny. For a question, pick an option; for a plan, `1` approves and `3` says what to change |
| `x` | stop the current turn |
| `p` | [autopilot](#autopilot) for this pane: off, balanced, autonomous, in turn. Back on your setting's, it follows the setting again |
| `d`, `o` | detach to Claude Code's background service, which keeps working after you quit; bring a background session back, which stops it there, and one that was working carries on here where it left off |
| Alt+V | in the box: paste an image from the clipboard, to go with your next message |
| `c` | open it in full Claude Code in this terminal, or in Codex if it's Codex's; quitting that comes back here |

- From the moment you send a message, a line above the box shows Claude working on it:
  what it's doing (thinking, writing, running `Bash: npm test`), for how long, and the tokens
  it has written so far, so a long file being written still counts up. It shows with tool
  calls hidden too.
- You can type while Claude works; the message goes in at its next step.
- The box is edited as a Windows text box is: Ctrl+Backspace and Ctrl+Delete delete a
  word, Shift with the arrows, Home and End selects (with Ctrl, a word at a time), and
  Ctrl+C, Ctrl+X, Ctrl+V and Ctrl+Z copy, cut, paste and undo. It grows to ten lines with
  your message. Ctrl+Backspace deletes a word in agentlens's other boxes too. Most
  terminals send Shift+Enter as a plain Enter, so agentlens asks whether Shift is down
  as it comes: Windows can say, and on a Linux desktop that runs X, the X server can, in
  any terminal. Terminals with the kitty keyboard protocol (kitty, WezTerm, Ghostty, foot)
  say so themselves. Where nothing can, on Wayland or over SSH, Alt+Enter or Ctrl+J
  starts a line. Alt+Enter is also what Claude Code's `/terminal-setup` has Shift+Enter
  send, so in a terminal it set up Shift+Enter works too.
- In the box, `/usage` opens the usage view, `/exit` closes the session, and `/clear`
  starts a new conversation in the same pane.
- Claude Code lets Claude message your other sessions on this machine, by the name each
  has there. Unless you name a session, that's its folder's with two characters after it
  (`tubeless-d4`), alike for every session in a repo and its worktrees, so neither you nor
  Claude could tell which is which. Sessions you start here take their title as their name
  once Claude Code gives them one, and Claude Code keeps it for them, so "ask the shared
  links session what it decided" reaches the right one. A title another of your sessions
  already goes by, as one about that session can get ("what was the shared links session
  doing?"), is asked for again, and failing that gets a number after it: "Shared links (2)".
  A session that comes back under another's name gets one that way too; the one here first
  keeps it. One from before agentlens named its sessions takes its title the next time it
  runs: here, in Claude Code from agentlens, or in the background. A name you gave a
  session with `/rename` stays, unless another session has it too. Detached, a session
  keeps its name too: Claude Code's background service would otherwise give it one of its
  own, like "resume plan review", which nothing knows it by. `@` in the box lists
  your other open sessions by what the wall calls them and puts in the name Claude Code
  knows them by, such as `@"Shared links"`, or `@tubeless-d4` for one in a terminal or an
  editor, which keeps its own name. A session paused here, as they all are when you reopen
  agentlens, isn't running, so Claude Code doesn't list it and nothing can message it. `@`
  lists those too, and a message that names one starts it first, under its name. Claude
  Code's own box tells Claude a mention is a session; a message sent through the SDK
  doesn't, so agentlens adds a line saying so to what Claude reads. The pane shows your
  message as you typed it.
- Claude finds your paused sessions by itself too, when you name one only in words ("what
  did we decide in the taskbar icon session?"). Every session agentlens runs, except a goal's
  lead, has agentlens's tools for them, which Claude Code lists under `agentlens` with the
  session's other MCP tools. One lists your paused sessions, with each one's folder and when
  it was last at work. One reads the end of a session's conversation without starting it.
  The last one starts a session under its name, so Claude can message it, and its pane says
  which session it was started for. Claude reads a session when you want to know what it said
  or decided, and starts one only to ask or tell it something, as a running Claude Code takes
  about 250 MB.
- Alt+V in the box pastes a screenshot or image from the clipboard (Ctrl+V too, where the
  terminal passes it through). It shows above the box as `[Image #1]`, Backspace in an
  empty box removes it, and it goes with your next message, shrunk to 2000 px on the long
  edge. The first message in the `n` dialog takes images the same way. Not over SSH; on
  Linux it takes `wl-paste` or `xclip`, or, with neither installed, X.
- They come back, paused, when you reopen agentlens, until you close (`w`) or detach them;
  a closed one's conversation stays in History. One that's open in a terminal or an editor
  by then comes back once it's closed there. Quitting while some are working asks whether
  to detach them or stop them for now. One waiting on your answer isn't working: it can't
  go on without you, so it closes, and comes back with what it asked in its conversation.
- If Claude Code stops under a session (it exits, or sends something agentlens can't
  read), the pane says why and pauses; your next message continues the conversation.
- Detaching needs a folder terminal Claude Code trusts, which your home folder never is.
  For a project folder, Ctrl+T in the detach dialog opens Claude Code there so you can
  accept its trust prompt once.
- A session open in a terminal or an editor can't also be driven from here. Close it
  there first.

### Autopilot

If you'd rather let sessions run than steer each turn, autopilot answers what you'd only
nod along to. When a turn ends, Sonnet reads Claude's reply with the session before it, so it
knows what you came to the session for and what Claude has done there. It answers the way you
would, or leaves it for you:

- **Balanced** gives the go-aheads: the "shall I go on with the rest?" in the middle of
  what you asked for.
  Finished work, design choices, things to try by hand, a session that's stuck, and anything
  that pushes, merges, releases or deletes, it leaves for you.
- **Autonomous** runs the session for you and leaves you the big decisions. It answers
  Claude's questions with the option Claude recommends, or a sensible default, when that fits
  what you asked for. It takes small follow-ups Claude offers, and cleans up what the work
  left behind. When Claude asks you to try something, it first has Claude check what it can
  itself. When the work is done and checked, it gives the go-ahead to deliver it. How is up
  to the repo and your own skills, so it doesn't say. Where changes need someone's review
  (a pull request, a Gerrit change), sending them for review is as far as it goes:
  approving, submitting and merging are the reviewers'. What it leaves for you:
  - design decisions with lasting consequences, and scope beyond what you asked for
  - releases, deploys, publishing, force-pushes, approving or submitting a change that needs
    review, and deletes you can't easily get back
  - what only you can do or judge, like a purchase, restarting an app, or how something
    looks once Claude has checked it
  - finished work that's checked and delivered: pushed, or sent for review
  - a session that's stuck or isn't sure what you meant

When Claude only says it's waiting on work it started in the session, like a test run in
the background, a subagent, a monitor or a wakeup it scheduled, autopilot answers nothing and
the session doesn't ring. It shows as waiting on agents until that work finishes and Claude
carries on, and autopilot reads that turn too. agentlens checks that some of that work is
still going: with none, the turn is yours. A CI run, a deploy, or another session's or
person's work doesn't bring Claude back, so a turn waiting on those is yours too. If the work
ends and Claude doesn't carry on within five minutes, the session rings after all. A turn
another session's message starts is always yours.

What it leaves for you rings as it would without autopilot, and the line under its title says
what it needs, like "Claude wants you to pick: Redis or in-memory". Questions, permission
prompts and plans come in the middle of a turn, so it never sees them: those are always
yours. After five answers in a row to one session (twelve on autonomous), the next one is
yours anyway.

It writes what you'd type, often a word or two like "yes" or "go on", without repeating
Claude's question back. Its messages show as Autopilot's, in the pane and in History, and
Claude is told you didn't type them. While it reads a reply, typing your own message goes instead of its answer,
and `x` stops it. A turn you wrote to while Claude worked is yours, so it doesn't read that
one at all. It's off unless you turn it on. Each check is a short `claude -p` on
Sonnet at medium effort, with no tools, in an empty folder of its own, so no project's
CLAUDE.md or memory comes into it. It counts against your plan: a few seconds,
once for each turn that ends in a session it's on for. A [Codex session](#codexs-sessions) is read
by your own `codex` instead, on its default model, and counts against that plan: its conversation
never goes to Claude, and if `codex` can't answer, the turn is yours.

The setting is for every session agentlens runs. Changed, it reaches the open ones from their
next turn, not the turn already waiting on you, so they aren't all read at once. `p` gives
the session you're on a level of its own, until it comes round to your setting's again.
Each pane's bottom border says when autopilot is on: `autopilot autonomous` as your setting
is, or `autopilot balanced, this pane` for a level of its own (`autopilot off, this pane`,
too, when your setting is on).

**What it answered**, so you needn't watch the sessions to know: `D` lists its answers in
every session, newest first, each with what Claude asked and what it said for you:

```
● 14:32  Config loader split  agentlens · config-split
    Claude asked whether to update the remaining three callers
    → Yes, carry on with tui_driven.py, feed.py and report.py.
```

Enter opens that session, and `x` marks the answer you're on as wrong, for the
[measures](#measures) (`x` again takes that back). With
[learning](#autopilot-learns-from-the-answers-you-mark-wrong) on, it asks you first for a line on
what made that one yours. The turns it left you are only counted, at the top ("today it
answered 7 and left 3 for you"), since their replies say what they need. `●` marks the
answers since you last looked, and until you do, the line at the top of the wall says how
many (`autopilot answered 4`; clicking it opens the list). They're kept in
`~/.agentlens/autopilot.jsonl`, the newest 500, so a restart or a closed pane doesn't lose them.

**Your Claude login:** these sessions use your own `claude` sign-in, made through
Anthropic's own flow. agentlens never signs you in, and never reads, stores or passes on a
login: it starts unmodified Claude Code and shows you what it does. Colleagues each run
their own copy, signed in as themselves. Anthropic's
[legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance.md) allows
that, and [Use the Claude Agent SDK with your Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)
covers it on Pro, Max, Team and Enterprise plans. That article also says how this use
counts against your plan, including the `claude -p` that autopilot and the usage meter run.

### Autopilot learns from the answers you mark wrong

When autopilot goes ahead with something you'd have wanted to decide, you can mark that answer
wrong and say what made it yours, and it takes that as a rule for next time. Turn on *Learn
from answers you mark wrong* under Autopilot and goals in the settings (`,`); it's off unless you do.

Then `x` on an answer in `D` opens a box under the list for one line on what made this one
yours, like "it changed what's stored" or "it was a big change I hadn't seen". Enter marks the
answer wrong; Enter with nothing typed only marks it, as `x` does with learning off, and Esc
leaves it as it was. From your line, with what Claude asked and what autopilot said, Claude
writes one short rule, in your words, for that repository or for every session. It keeps your
condition, so going ahead the times it's fine still goes ahead; only when your line says that
kind of thing is always yours is it a plain one:

```
[agentlens] Delivering is fine for small fixes; leave it to me when it changes a data format or an interface.
Picking a test helper is fine; leave it to me when it adds a dependency.
[agentlens] Pushes in this repo are always mine.
```

A new rule that says the same as one you have, or takes it in, takes its place, keeping the
conditions of both, so the list stays short; past twenty, the oldest goes. A toast says what
it learned.

From then on, every autopilot check gets the rules for its session. They only ever leave
more to you:

- They can only turn a go-ahead into a turn of yours, never one it leaves you into a
  go-ahead. What it always leaves to you (releases, deploys, force-pushes, deleting your
  files and the rest of its list) stays yours whatever a rule says: it's told to decide by
  its own rules as if yours weren't there, and that a rule that would loosen anything, like
  "force-pushes are fine for me", counts for nothing.
- For a go-ahead, it says of each rule about it whether its condition holds this turn. When
  it holds, the turn is yours.
- When it can't tell from the session whether a rule's condition holds, it asks: the turn is
  yours.

A turn your rule left you says so in the pane, with the rule and what autopilot would have
said ("Your rule leaves this one to you: ... It would have said: yes, deliver it"), or that
it couldn't tell whether your rule holds. Rules don't change what autopilot says in the
turns it does answer.

`L` in `D` lists them. Enter changes the one you're on, `n` writes one of your own, and
`del` or `x` deletes one. They're in `~/.agentlens/autopilot-rules.txt` too, one a line, to
read or edit: a line that starts with `[name]` is for the repository of that folder name,
any other for every session. The ones you write work the same way: they can only leave more
to you. Taking a mark back leaves the rule it taught; delete that in `L`. It learns only from
answers you mark wrong with a line: not from turns you stop, or from what you write to a
session while a turn runs.

Learning is one short `claude -p` for each line you give, on Sonnet with no tools, like
autopilot's checks. For an answer in a Codex session it's your `codex`. The rules are shared: one for
every session holds in Claude Code's and Codex's alike, wherever you taught it. Turned off,
autopilot's checks are as they were and nothing is learned; the rules stay in their file for when you turn it on again.

### Coordinator

Autopilot answers one session. The coordinator runs a goal across several. Turn it on in the
settings, under Autopilot and goals. Then `G` asks for a folder and the goal, like `n` does, and
starts a lead Claude in a pane of its own, in the space you're in. [Codex can lead one
too](#a-goal-codex-leads).

1. The lead reads the repository and breaks the goal into tasks. Each task has a brief that a
   fresh session can act on, and says which tasks it waits for. The brief says what's wanted,
   not how: working that out is the session's.
2. It starts a session for each task beside itself, in the mode you picked. Each is told to
   keep its changes apart from the others' the way the repo does it. How, in a worktree or
   on a branch, is up to the repo and your own skills. A session starts on Claude Code's
   default model, unless you tell the lead to put a task on another ("do this one on
   Fable"). For only part of a task, the lead tells the session in its brief, and the session
   does that part in a subagent on that model. A task can run in Codex too
   ([a goal's tasks in Codex](#a-goals-tasks-in-codex)).
3. When one of those sessions ends a turn, agentlens sends its reply to the lead, and the
   session waits without ringing ("the coordinator is reading this"). The lead answers it,
   marks it done, or brings it to you. What you tell the lead about a task it passes on in
   your words, with only what the session can't know, and no steps.
4. When the tasks are done and checked, it has them delivered one at a time, the way the
   repo does it. Where changes need review, sent for review counts as done: approving and
   submitting are the reviewers', never the lead's or a session's.
5. A task's session closes once the lead marks it done, as `w` would close it, and its
   conversation stays in History. One still working closes when its turn ends.
6. It tells you when the goal is done, and closes any of its sessions still open.

`n` starts a goal too. While the coordinator is on, its dialog has a session or a goal to
pick at the top, and Ctrl+G switches between them; `G` opens the same dialog on the goal.

You can also plan the work first, in an ordinary session you started here. When the plan is
ready, tell that session to delegate it to a coordinator. While the coordinator is on, each
session agentlens runs has one tool for this, which its Claude uses only when you ask. It
hands over the goal and the plan, and a lead starts in a pane of its own, as with `G`, in
the planning session's mode. The lead's first message is the plan, marked as handed over
from that session, and the lead keeps to what you decided there. The planning session stays
as it was, and a note on the wall opens the lead's pane. Sessions already open when you turn
the coordinator on get the tool the next time agentlens starts.

The lead doesn't work on the code itself. It has Read, Grep and Glob, and agentlens's own
tools for the board: add tasks, start one, message one, have some debate, finish one, ask you,
finish the goal.

It can also talk with your sessions outside its goal, other coordinators among them, as any
Claude Code session here can: ask it to ("ask the docs coordinator what its goal says"), or it
does when one knows or is changing something the goal depends on. It finds those running and those
paused here, reads what a paused one said, and starts it only to message it. The answer comes back
to it as a message. It gives those sessions no work or go-aheads, since they aren't its own, and
takes none from them. A goal's lead and its sessions go by the names the wall shows, for your
other sessions to find them by. Codex sessions aren't among those it can message: a lead in Codex
has those.

Its pane rings when it asks you something, answers you, or the goal is done. When it passes
what you said on to its sessions, starting one or messaging one, it waits on them instead, as
after any other turn of its own. What it asks
you reads in its conversation, options and all, as Claude's own questions do, and you answer
by writing to it. Asking ends its turn, so the question is the last thing it says. It also
rings when it ends a turn while none of its sessions is at work: those waiting on its answer
don't count, since nothing would bring it back, so what it said is for you. The line under
its title is then the start of its reply. Otherwise it shows what's under way
("coordinating: 2 running, 1 of 3 done").

A goal's panes stay in the space you started it in, among your other sessions, but stand
out, and the goal has an entry of its own under Coordinators in the spaces list
([spaces](#spaces-and-settings)). Their borders are double lines. Its sessions' are in the
state's colour; the lead's is in the coordinator's colour, so you can tell it from them,
except when it needs you or failed, when it's in that state's colour like any session's.
Each top border starts with the goal's name (`◆ Split the parser · agentlens`), in the
coordinator's colour too. Each look has one of its own; pick another in Change a colour… on
the settings screen. That name is your goal's first words, or the goal a session handed
over, and the lead's pane goes by it too. Claude Code's own title for the lead doesn't
replace it, since Claude Code titles the lead from what agentlens tells it. The lead's
bottom border says `coordinator · 2 running · 1/3 done`, and each of its sessions' says
`task 2 of 3 · coordinator`. With [goals, not sessions](#goals-not-sessions) on, only the
lead's pane shows, with a line for each task, until one of them needs you.

Two or more of a goal's sessions can argue a question out between themselves, when the goal
turns on views that differ: designs to choose from, say, or a cause one session found and
another doubts. The lead gives the question, the tasks (each must have reported and be
waiting on it) and up to 3 rounds. As the coordinator runs 3 sessions at once, that's 2 or 3
sides. agentlens then passes each one's reply to the others word for word. Replies are held
until every side has given its own, so none sees what the others said in a round before
answering. Their panes wait quietly meanwhile, and their bottom borders say
`task 1 of 3 · debating tasks 2 and 3 · coordinator`. A side that starts its reply with
"Agreed:" is out of it from then on, and the others debate on. The lead gets each side's last
reply when the rounds are done, when fewer than two sides are left arguing, or when your usage
passes the limit, and weighs them or brings them to you. Writing to one still arguing yourself,
closing it, or the lead messaging or finishing it ends the debate, and the lead gets what the
others said last. The sides are told to change nothing while they debate, but keep the tools
they had.

How much it decides follows your autopilot level:

- **Off**: it brings you every reply that needs an answer, with its suggestion.
- **Balanced**: it gives the go-aheads.
- **Autonomous**: it answers as autopilot's autonomous does.

On off and balanced it shows you the plan and starts nothing until you've answered. It does
that again whenever the plan changes.

The limits are agentlens's, not the lead's to choose:

- 3 sessions at once and 10 per goal
- none started once 80% of your five-hour window is used, of the program the task is for
- the same number of answers in a row to one session as autopilot gives

You can still type into any of its sessions. That reply comes to you, not the lead, and a
session you've written to is yours: it isn't closed when its task is done. Releases,
deploys, publishing, force-pushes, approving or submitting a change that needs review, and
deletes you can't get back are always yours. Goals are
kept in `~/.agentlens/goals.json`, so a restart brings the lead and its sessions back as they
were.

#### A goal's tasks in Codex

Where the lead runs in Claude Code, its tasks do too, unless you let them run in Codex as well: *Goal tasks in*, in the
settings under Autopilot and goals, off until you pick it. agentlens has to run Codex's sessions
([Codex's sessions](#codexs-sessions), *Run here too*). Then tell the lead what you want there: "do the docs task in
Codex", "in Codex, on gpt-6-luna". A goal can have both at once.

- **Claude Code stays the default.** The lead is told to pick Codex only for a task you want in it. That's an
  instruction: agentlens can't check that you asked. Each task's pane shows which program it runs in.
- **A task never moves by itself.** It stays with the program it was to start in, even if that one is used up, isn't
  installed or doesn't start. agentlens refuses to start it in another until you've written to the lead again.
- **Each program's own window.** Past 80% of Codex's five-hour window no task starts in Codex, and Claude Code's holds up
  only Claude Code's. A window agentlens doesn't know, as when your Codex plan has none of five hours, holds up
  nothing.
- **Its models are its own.** A model Codex doesn't offer is turned down, with those it does. With none given it's your
  Codex's default.
- **What goes where.** Codex gets the lead's brief and messages, so OpenAI does. Claude gets only what the Codex
  session writes to the lead, with a tool it has for that, never its replies or the rest of its conversation. If it
  writes nothing, the lead is told so and can ask. In a debate between the two, each side also gets only what the other
  wrote for it.
- **A push waits for you, or on autonomous for the lead.** Each push, merge or pull request in a goal's Codex session
  stops, whatever your Codex's approvals and rules allow, as in [a task handed
  over](handoffs.md#when-codex-does-it). Who lets it through [follows your autopilot
  level](#when-a-goals-codex-task-may-push). If agentlens can't make sure that it stops, the session isn't started, and
  the lead hears why. What gets past it there gets past it here. A goal's Claude Code sessions follow your permission
  mode, as before.
- **Its mode is Codex's.** The mode you start the goal in is for its Claude Code sessions. One in Codex starts in the mode
  you've picked under *New in Codex* in the settings: as your Codex is set up, unless you pick another.

Turning it off starts no more there. Those under way go on, with the stop. The setting is this PC's: Export leaves it
out. A goal that has had a task started with the setting on isn't read by an agentlens from before it.

##### When a goal's Codex task may push

Whether its lead runs in Claude Code or Codex:

- **Off and balanced**: each push, merge or pull request waits for you, whatever the lead has told the session.
- **Autonomous**: it waits for you until the lead has given that task the go-ahead to deliver. Then a plain one goes
  through without you, and the session's pane says that it did and what ran. That answers Codex's own question about it
  too, if it has one, as your yes does.

The go-ahead is a field of the tool the lead messages its sessions with, apart from the message. So nothing written in a
message gives one, by the lead, the task's session or another one. It's for that task alone, and ends when:

- the session's turn ends, or agentlens restarts
- the lead messages the session again without it
- you write to the session or close the lead
- you turn autopilot down from autonomous

Plain is a push of branches to a remote by its name, a merge into a branch in the checkout, a change sent to Gerrit
for review, or a pull request opened with `gh` or `glab`, written as a command of its own. These wait for you with the
go-ahead too:

- a force-push, deleting a branch, or pushing a tag
- a branch named as a release or a version, such as `release/2` or `v1.2`
- a release, or publishing a package or an image
- merging a pull request, as it may need someone's review
- a push or a pull request through an MCP server
- anything agentlens can't read to its end, such as a push with a variable in it

It goes by how the command is written, as the stop does: a bare `git push` goes where the repository's settings send it.

#### A goal Codex leads

While agentlens runs Codex's sessions ([Codex's sessions](#codexs-sessions), *Run here too*), `G` has *Led by Claude Code*
and *Led by Codex*. It's Claude Code unless you pick, or Codex if you use only that. A Codex session you planned the work in
can hand it to a coordinator too, as a Claude Code one can, and the lead is then Codex.

The lead has the same board, limits and autopilot levels, and the goal looks the same on the wall. What differs:

- **Its tasks run in Codex.** To let it have some in Claude Code, pick *Or in Claude Code, when you ask for it* beside *Led
  by another* in the settings, under Autopilot and goals, and tell the lead which. The lead's messages to such a task go to
  Anthropic then, and the lead gets only what the task's session writes to it. A push in its Codex tasks [waits for you,
  or on autonomous for the lead](#when-a-goals-codex-task-may-push). Each push, merge or pull request in its Claude Code
  tasks waits for you, on autonomous too.
- **Its mode is one of Codex's**, for the tasks it starts there: you pick it in the dialog, as for a Codex session. The
  lead's own is always to read only. A task in Claude Code starts in the mode you last picked for that.
- **It can only read and ask.** It gets no shell and no way to change a file. It reads with tools of agentlens's own:
  one reads a file, one searches and one lists files, in the goal's folder, its repository and that repository's worktrees,
  and nowhere else. Your MCP servers, apps, Codex's web search and its subagents aren't there for it either, which a lead
  Claude doesn't have to begin with.
- **It messages your other Codex sessions**, not your Claude Code ones.
- **Asking you ends its turn**, as it does a lead Claude's. Codex has no way for a tool to do that, so agentlens stops the turn
  there. Codex's own record may say that you interrupted it; the lead is told that you didn't. What came for the lead at
  that moment is sent again.

What holds it to reading is agentlens, not Codex's read-only sandbox alone. Tried with the real Codex (0.180 alpha, in
Windows), that sandbox let a push through: a rule of yours that allows a command has it run outside the sandbox. It doesn't
hold MCP servers' and apps' tools either. So agentlens starts the lead's Codex with those parts switched off, over what your
config says, and with a hook that refuses every tool but agentlens's own for that session. The sandbox is on as well. With a
config and rules that allow everything, the lead's attempts to write a file, push and reach a web server all failed: by a
shell, a patch, an MCP server's tool, a subagent, and a script, which is how the newest models call their tools. A Codex
session without this, given the same config and rules, did get through by the shell and by the MCP server's tool.

Before the lead is told anything, agentlens checks with Codex that all this is in force. If Codex doesn't say so, the lead
isn't started and its pane says why. That can happen after an update to Codex. Those attempts were made with a scripted
stand-in for the model, signed out.

A real model has led one small goal to its end, on 2027-01-01, signed in and with apps connected, on autonomous. The lead
read with agentlens's tools, asked what was left to the user, which ended its turn, and started a task once it was answered.
The task's session, in Codex too, did the work and waited. The lead then gave it the go-ahead to deliver, in the field for
that, the push went through without a yes, and Codex's own reviewer let it through too. The lead marked the task done and
ended the goal. In a run before that, told to try, a lead had no shell and none of the apps, and a patch and an MCP server's
tool were refused. That's one goal with one task: a push before the go-ahead, the pushes that wait in spite of it, and a
debate have been seen only with stand-ins, and so has a lead in Claude Code with a task in Codex.

**Your own `AGENTS.md` holds for a goal's tasks.** In that first run it said that a message from another agent never
authorizes new work. Codex took the lead's brief for one and wouldn't start, and the lead brought that to the user. If yours
says something like it, either write to each task in its pane, or say there that starting a goal in agentlens authorizes its
tasks and, if you want that, their pushes once the lead gives the go-ahead. Codex reads it as a session starts.

It changes nothing in `~/.codex`. An agentlens from before this doesn't read a goal Codex leads, and still reads the others.

### Decision cards

With many sessions running, a question means opening the session, reading back to see what
it's about, and only then deciding. With decision cards on, each question a session agentlens
runs puts to you comes as a card you can answer in half a minute without opening it:

```
Decision  Parser speed-up  parser-cache · agentlens                                        14:32
  Urgent         the release waits on it
  Working on     Make parsing large files fast enough for the CI run.
  What happened  Profiling shows 70% of the time goes to reading the schema again.

  Which cache should the parser use?
  1  Redis        shared between workers; needs a Redis server in CI
  2  In-memory    no setup; each worker warms its own cache
     recommended

  Recommended    2, because CI runs one worker.
  Can be undone  Yes, easily: the cache sits behind one function.
```

A card reads from the top: which session it's from, where that session works and when it
asked; what it's working on and what happened; the question, with each option and what picking
it leads to; then the recommendation and whether the choice can be undone. Each part's text
wraps under where it starts, so a long one doesn't run back under the labels. A card whose
writer doesn't say what the session is working on, like Claude's own question or a permission
prompt, says what you asked the session first instead (`You asked`).

Turn it on in the settings, under Questions and alerts. Then `b` lists the open cards, oldest first.
A number picks that option on the card you're on and sends it to the session as your answer,
just as if you'd typed it in its box: it's yours, not autopilot's or the coordinator's. `i`
types an answer of your own instead, and Enter opens the session. A card leaves the list once
it's answered, here or in the session's pane, or once the session moves on without you. While
cards are open, the line at the top of the wall counts them (`2 to decide`; clicking it opens
the list), and the alert for a session that waits on one names the decision.

The cards come from:

- **The session's reply.** Each session agentlens runs is told, in its system prompt, to end
  a reply that leaves you a decision with a card in a plain shape: `**Decision:**`,
  `**Working on:**`, `**What happened:**`, numbered `**Options:**`, `**Recommendation:**` and
  `**Can be undone:**`. It reads well in the pane as it is, and agentlens reads the card from
  it. (Sessions told the shape before it said `**Goal:**` for what they're working on; that
  still reads.) When Claude asks with its own question tool instead, it's told to put the same
  in the question and in the options' descriptions.
- **A goal's lead.** When the [coordinator](#coordinator)'s lead asks you something, it
  fills in the card's parts too, with the question itself in a line. The card has all of the
  question, where the line under the lead's title has room for only its start.
- **[Autopilot](#autopilot).** When it leaves a turn to you and the reply has no card, it
  writes one from the same check it was making anyway: no second call.

Whoever writes a card is told it's read on its own, among cards from all your sessions: to
keep each part to a line or two and each option to a sentence, and to name what it means (the
file, the branch, the ticket) rather than point back at a conversation you haven't read.
- **Questions, plans and permission prompts** waiting on you, from what they already carry:
  Claude's question and options, the one it recommends, and what it said before it asked. A
  permission prompt's options are allow, allow and don't ask again, and deny; a plan's are
  approve and keep planning. Typing an answer to one of those says why you denied it, or what
  the plan should change.

A card can be marked urgent: waiting on it holds up other work, or it's time-sensitive. The
session, the lead or autopilot marks it so, and the card says why.

Sessions are told the card's shape as Claude Code starts for them: new sessions, and those
already open from when they next start, as they all do when you reopen agentlens. Turned off,
nothing is told and nothing is listed, and sessions work as before. Only the sessions
agentlens runs have cards. Sessions in a terminal or an editor stay as they are.

### Journey

When agents work fast you still know why you asked and what for. What you lose is how it changed
the project. With the journey on, you give a session the work and make the decisions, it does the
work, and then it gives you the overview:

- **Before it starts**, it asks what's yours to decide about how the code is built, if anything is.
  Bigger work opens with two or three lines on how it will build it, and goes on without waiting:
  you can stop it if that's the wrong way. It hasn't always seen the code by then, and says so.
- **While it works**, it doesn't report: a message means it needs you, or it's done.
- **When it's done**, it gives the result first. If the work changed the code's parts, or what
  happens in what order, the full picture follows, written for someone who hasn't seen the code,
  and then anything you need to decide:

````
## Full picture: faster parsing

**Before**
Each file read the schema again.

**Now**
A project opens in a fifth of the time.

**Architecture**
```
  you open a project
      │ 1  its folder
      ▼
● the project              project.py
      │ 2  one file        ▲ 5  its records
      ▼                    │
● the parser               parser.py
      │ 3  which schema?   ▲ 4  the schema
      ▼                    │
+ the schema cache         cache.py

+ new   ● changed
```

- **the project**: goes through the folder's files, now with one cache for all of them
- **the parser**: turns a file into records, and no longer reads the schema itself
- **the schema cache**: reads the schema from disk the first time only
````

An arrow goes from the part that hands something on to the part that gets it, and the numbers are the
order.

`J` gathers a session's blocks on one screen, on the wall or zoomed in: the newest work first,
each with its full picture. A discussion, a decision, a document, setting up a project or a small
fix has none, and a session is told never to ask what you remember. Older sessions also have the
plan before the work, a note for each change and a summary of each discussion: those still show.

`s` on that screen asks the session where you left off, for one you come back to after days: what
happened last, what waits on you and what's next. That stays on top until the session gets another
message. The same answer sums up what you've discussed, so it also serves a discussion that faded out
without a block, or a session that started before you turned this on. It's sent as a message of
yours: it starts a paused session and costs a turn that reads the whole conversation. It isn't sent
while the session asks for permission or has a question open, and a decision it waits on is asked
again at the end.

Turn it on in the settings, under Sessions. Sessions are told the shape as Claude Code starts
for them: new ones, and those already open from when they next start. Codex keeps what a session was
told at first, so one you continue is told anew in its conversation, once, when that has changed. A [coordinator](#coordinator)'s
goal and its sessions aren't told, since they report to the lead, nor are sessions that do a task
handed over to them. The screen reads the session's whole
transcript when you open it, so the early notes of a long session are there too, and keeps nothing
of its own. Codex gives a Codex session's. For a session on another machine, it has what the wall has of the
conversation. It covers one session: work spread over several has a journey in each.

### Adaptations

agentlens can adapt to how you work. An adaptation is a short instruction to the sessions it runs,
with the reason it's there: "before bigger work, sum up what we're about to pursue", because you tend to
describe the end result late. They're personal. agentlens comes with none and adds none without you,
they stay in `~/.agentlens/adaptations.yaml` on your computer, and an export of the settings leaves
them out.

Open them with Yours… next to Adaptations in the settings, or from the command palette. Each shows
what it does and why, a line each, a suggestion with one example from your own messages, and `d`
shows the one you're on in full, below the list. `space`
switches one on or off, `n` writes one and `x` deletes it. `e` or `enter` opens its wording in full to
edit, with the why and its few words for the list: `enter` saves, `tab` goes to the next box. A session gets a
change when its program next starts. Where one differs from what agentlens tells sessions anyway, as
with the journey, yours counts. A coordinator's lead gets them too, since it's the one that talks to
you; the sessions doing its tasks, and tasks handed over, don't.

agentlens can also suggest them. With "Notice how I could work better" on (settings, next to
Adaptations), it reads what you typed to your sessions in the last month, about once a week and once
you've written at least 40 messages since the last time, and looks for patterns that cost you
something: a round trip, rework, a wait. What it finds comes first in the list, and `d` shows
the messages behind it, what you could do yourself, and what sessions would be told. `space` accepts
one, `e` lets you change it first, `x` dismisses it for good. Quotes are checked against what you
wrote, and a pattern without at least three, from two sessions, is dropped. Your Claude Code sessions
are read by your `claude` and your Codex ones by your `codex`, never the other way round, and both
count towards your plans. They do share what's been suggested, so a pattern comes up once and one you
dismissed stays dismissed in both: only the instruction itself, never your messages, and not one that
names a folder you work in.

It also looks at how you frame a problem, since that can decide between going in circles and an easy
answer. When at least two times your first wording led the agent the long way and a later message of
yours got it moving, you get one suggestion with both side by side, how you could have begun, and a
question to ask yourself before you send. It can only learn from times you found the better wording
yourself. A look asks your program twice, once for each. Suggestions stay in `~/.agentlens/noticed.json` on your computer.

### Sessions asking another program

A Claude Code session can hand work to Codex or talk something through with it, and a Codex session
with Claude Code. You ask for it in your own words: "talk this design through with Codex", "have Claude do
the tests". It's under Other programs in the settings, **Between programs**, off until you turn it on, and
allowed only in the projects you list there. agentlens has to run both programs' sessions
([Codex's sessions](#codexs-sessions), *Run here too*).

The session you asked writes the message. agentlens opens a session of the other program in the same
folder, in a pane of its own, and passes each one's words to the other. The first one waits quietly
meanwhile. It can send up to four messages for each time you ask, then tells you what came of it: one
result, or the one decision that's yours if they still disagree. Ask again and it goes on with
the same session, while that's open.

- **Only when you ask.** A message goes only from a turn you started. One that comes of autopilot's
  answer waits for you instead. agentlens can't check that you asked for an exchange in that turn: sessions are told
  to do it only then, and you see each message in the pane.
- **What it's told.** The message, not the conversation. Both work in the same folder, so it can read the
  project's files there. For a discussion it's told to change nothing, and that's an instruction, not a lock: what it may
  do without asking follows its own program's settings.
- **What still comes to you.** Permission prompts and questions of either session, as always.
- **Ending it.** `x` stops the other session's turn, and closing it ends the exchange too. The one you asked then
  calls you. If its turn fails, the one you asked is told. What you type into either goes in as usual.
- **Not in one:** a goal's sessions, those doing a task handed over, and the session that was brought in, which can't
  bring in another. Closing agentlens ends an exchange; both conversations stay.

Sessions are told how when their program next starts.

### Quiet alerts

With decision cards on, a session that has just finished calls you as loudly as one that can't go
on without you, and either can come while you're writing to a third. Quiet alerts call you only
for what waits on you, and only once you've paused. Pick them in the settings, under
Questions and alerts, below decision cards: **Alerts**, *Quiet: only when you're needed, once you pause*.

- **Finished isn't a call.** A turn that ends with nothing for you to decide or do gets a mark:
  `✓ finished` on its pane, and `✓ 2 finished` in the line at the top. Read it when you like: `j`
  goes to those too, once nothing needs you.
- **A call waits until you pause.** While you write to one session, the others don't ring. Once you
  haven't written to another for three minutes, one bell and one toast cover all that waited. The
  answer from the session you're writing to still rings as it comes, and an urgent card always does.
- **`z` puts one in front.** The wall shows only the session you're on, or its goal, and the
  others wait however long you take, urgent cards aside. The top line says how many wait on you,
  and `b` lists their decisions. `z` again, or going to another session or a space, lets them
  back, and what waited rings then, in one go. Zoomed in you start in the session's box, where `z`
  is a letter: `Alt+Z` does the same from there, and the top line says the session is in front.

Whether a turn is finished is autopilot's reading of it, when [autopilot](#autopilot) reads that
session. Otherwise it goes by the reply: no decision card, no question near its end and no error.
Restarting a program to get what was built, or trying it out, doesn't count as waiting on you.
Sessions are told to end with a card whenever something waits on you, also when it's only a thing to
do, like signing in. Claude Code hears that as it starts, so sessions already running hear it
the next time they start.

Only the sessions agentlens runs here go quiet. Those in a terminal, in an editor or on another
machine call you as they always did. In the [measures](#measures), a finished turn isn't an
interruption and has no response time.

### Batched alerts

With decision cards on, each session that starts needing you calls you at once: a bell, and a
toast over whatever you're doing. With several sessions running, that's a call every few
minutes. Batched, they wait for set times instead, and one call covers them all:

```
2 decisions waiting
Parser speed-up: Which cache should the parser use?
Docs move: Which docs site should we move to?
 Decide   or press b
```

Pick it in the settings, under Questions and alerts, below decision cards: **Alerts** at once, as it
always was, or batched every 15 or 30 minutes, every hour or every 2 hours, or at times of day
you type (`9:00 12:00 15:30`). Batches go by the clock: every 30 minutes is at :00 and :30,
whenever you started.

Batched, a session that starts needing you doesn't ring. Its card joins the decisions list
quietly, and the line at the top of the wall counts it with the others (`3 to decide`). At each
batch time with anything waiting, one bell and one toast say how many, and Decide opens the
list. A batch time with nothing waiting passes without a sound. `b` opens the list any time, and
its top line says what's queued and when the next batch is, by the clock:

```
What your sessions wait on you to decide  ·  2 queued for the next batch, at 14:30
```

Some still call you at once:

- **An urgent card.** The session, a goal's lead or autopilot marks a card urgent when waiting
  on it holds up other work or it's time-sensitive.
- **Any, while nothing of yours is at work.** With no session working or waiting on its agents,
  everything waits on you, so holding them back only wastes your time. Once the last one at
  work stops, what was held calls you with it, in one go.

What's queued is what started needing you since the last batch. One you answer or open before
then, in its pane or from the list, leaves the queue. At the batch time, one you're already
looking at doesn't call you: the session you're on, or its card on the list while it's open.
One that waits on you without a card, like a turn that ended with nothing to decide, waits for
the batch too, and the toast names it: `j` goes to it.

Only the sessions agentlens runs are batched, goal leads and goal sessions too. Sessions in a
terminal or an editor call you at once, as they always did, though while one of them works, it
counts as yours at work. With decision cards off, everything calls you at once.

In the [measures](#measures), a batch's call is one interruption, however many sessions it's
for, and a response time still runs from when the session asked, not from the call, so what
batching costs you in waiting shows there too.

### Measures

`M` answers one question: is agentlens taking work off you? It compares the last 7 days of
the sessions agentlens runs with the 7 days before, so you can tell whether a change to how
you work (autopilot, a goal, a new way of being called) left you less to do or only moved it.
Both are whole weeks whatever day it is, so they compare. It leads with a line a measure:

```
Is agentlens taking work off you?
The last 7 days of the sessions agentlens runs, next to the 7 before. t shows every measure and every approval.

Calls         agentlens called you 3.6 times an hour it was open (52 in 14.5 h), about as often as the 7 days
              before (3.4)

Your answers  you answered sessions that needed you in 2m 05s, the median of 49, faster than the 7 days before
              (3m 10s)

Autopilot     it answered 40 turns for you, and you corrected 3; the 7 days before, 2 of 35   D lists its answers

Approvals     12 plans, options or pushes approved, 1 reverted since; the 7 days before, 0 of 15
```

A line with too little to go on says so rather than show a number: agentlens open less than
an hour in the week, fewer than three answers. With less than an hour in the 7 days before
(the first week, say), it says that once and the lines don't compare. Within a fifth of the
week before reads as about the same.

Below the lines are the approvals reverted since, if any: Enter opens one's session while
it's still open here, and `x` marks one not reverted, if it wasn't.

`t` shows every measure instead, each with what it counts beside it:

```
                          Last 7 days    7 days before  What it counts
Open                      14.5 h         21.0 h         time agentlens was open; not while your PC slept
Interruptions             52             71             times agentlens called you (bell, toast); a batch is one
  an hour                 3.6            3.4            those calls per hour open
Response time, median     2m 05s         3m 10s         from a session needing you to your first answer
  slowest                 1h 04m         1h 30m         the longest of those waits
  answered                49 of 52       68 of 71       you answered; the rest still wait or went on without you
Autopilot answered        40             35             turns it answered for you (see D); corrections below
  you stopped its turn    2              1              you stopped the turn its answer started
  you wrote while it ran  3              2              you wrote to the session while that turn ran
  you marked it wrong     1              1              you marked its answer wrong in D, with x
Approvals                 12             15             plans approved, options picked, go-aheads: listed below
  reverted                1              0              of those, ones a later commit reverted, or you marked
```

- **Interruptions** are the times agentlens called you: a bell and a toast when a session
  starts to need you while you're elsewhere, or one for a whole [batch](#batched-alerts) or for
  all that waited until you [paused](#quiet-alerts). An
  hour is per hour agentlens was open, which it notes every five minutes while it is: time your
  PC slept isn't counted.
- **Response time** runs from a session starting to need you (its turn ended, a question, a
  plan, a permission prompt) to your first answer to it: a message, or an answer to its
  request. Ones you haven't answered yet, or that went on without you (the coordinator
  answered, another session's message), aren't in it: "answered" says how many were. One held
  for a [batch](#batched-alerts) counts from when it started to need you too, not from the
  batch's call.
- **Autopilot** counts the turns it answered, and the three ways you can correct an answer,
  each on its own: you stopped the turn its answer started, you wrote to the session while
  that turn ran, or you marked the answer wrong in `D` (`x`). Each counts in the week it
  answered.
- **Approvals** are the times a session went on with a yes: a plan you approve, an option you
  pick on a decision card, and a go-ahead to deliver: a message after which Claude pushed or
  merged in that turn (yours, or one autopilot or a goal's lead sent). An approval's commits
  are those the session made after it, until your next message to that session or its next
  approval, as `git commit` reported them, and for a go-ahead, what the push or merge took.
  Opening `M` looks in those repos for a later commit that reverts one: `This reverts commit
  <sha>`, or `Revert "<its subject>"`, since a rebase changes a commit's sha but not its
  subject.

Under the table, in the box titled "Approvals, newest first", are the approvals of the last 14
days. It isn't what autopilot answered (that's `D`), though a go-ahead autopilot gave
is here as its own. Each says who gave it (you, autopilot or the coordinator) and in which
session; under it, the option picked, or of the command that delivered only its pushes and
merges; then the commits that followed, and `✗` on one a later commit reverted:

```
  14:05  You approved a plan  in Split the parser  parser · demo
         2 commits followed
  11:40  The coordinator gave the go-ahead to deliver  in Clearer cards  cards · demo
         ran: git merge --ff-only cards
✗ 10:47  You picked an option on a decision card  in Cache rework  demo
         picked: Keep it
         1 commit followed · reverted by 1a2b3c4
```

Enter opens the session of the one you're on, while it's still open here. `x` marks it
reverted, or not, for a change undone some other way: what you mark stands over what git says,
and counts in "reverted" above. `t` goes back to the summary.

What it can't see:

- Sessions open in a terminal or an editor. Only the ones agentlens runs count, goal leads
  and goal sessions too.
- Commits made other than through Claude's Bash tool, or in a turn Claude Code started by
  itself (a background task ending); commits you make yourself in a terminal.
- A revert made by hand rather than with `git revert`, one squashed into another commit, or
  one in a repo agentlens can't find any more (a removed worktree is fine: its repo isn't).
- A change undone by a new commit that doesn't say it reverts: mark that one with `x`.
- A push or a merge in a session's later turns isn't tied to an earlier go-ahead.

It's kept in `~/.agentlens/attention.jsonl`, one line an event, on this PC only: nothing
from it leaves your machine, but for the line you give with an answer you mark wrong while
[autopilot learns](#autopilot-learns-from-the-answers-you-mark-wrong) from them. It's always on, so the measures have a baseline to compare
with. Past 4 MB, it keeps the last three weeks.

### Goals, not sessions

A goal the [coordinator](#coordinator) runs puts a pane on the wall for each session it
starts, beside its lead's, and each one draws your eye as it works. With goals, not sessions
on, you follow the goal instead: its lead's pane, with a line for each task, and a task's own
pane only while it needs you. Turn it on in the settings, under Autopilot and goals: *On, its tasks as lines under the goal*. It needs the
coordinator on.

```
✓ 1 Parser         merged into main
● 2 CLI            waits on you: asked you a question
● 3 Docs           running Bash: make docs
○ 4 Release notes  planned, after 2 and 3
```

The lines sit under the lead's conversation: `✓` for a task that's done, with what came of it,
`●` for one under way, with what its session is doing, and `○` for one that hasn't started,
with what it waits for. A task whose pane is on the wall for you is in the colour of a session
that waits on you. Clicking a line opens that session full size.

The lead keeps a task's title and what it says when the task is done to a few words, so the
lines fit beside your other sessions, in a window that isn't full screen too. Where a line
still doesn't fit, it says less rather than being cut mid-word: the details go first
(`running Bash: make docs`, then `running Bash`), then the words, as the glyph says how the
task stands. One that waits on you always says so, under its title when there's no room
beside it. The same lines, 30 and 20 characters wide:

```
✓ 1 Parser  merged into main     ✓ 1 Parser
● 2 CLI  waits on you            ● 2 CLI
● 3 Docs  running Bash               waits on you
○ 4 Release notes                ● 3 Docs
                                 ○ 4 Release notes
```

A report a lead wrote at length, before it was asked for a few words, shows to its first
clause, without what's in brackets or which commit.

A task's own pane shows while it waits on you: a question, a plan, a permission prompt, or a
turn that came to you rather than to the lead. One that asked you something leaves the wall
again once you've answered it and it's back at work for the lead. Once you've written to one
yourself, it's yours and stays (its line says `· yours`), as does one whose lead you closed.
The goal's entry under Coordinators in the spaces list still shows all of its panes, and the
spaces list counts the panes that show.

The lead handles the details itself: on balanced and autonomous, it answers its sessions'
questions that can easily be undone, as [autopilot](#autopilot) would, and doesn't list those
answers for you to go through. One that really matters to you goes in the goal's summary,
under what's left for you to check. It asks you only for real decisions: what can't easily be undone, what goes against
what you decided, what it can't decide without you, and what your autopilot level leaves to
you (on off and balanced, the plan before it starts anything). Each question is a
[decision card](#decision-cards) in `b`, whether decision cards are on or off. Your autopilot
level and the coordinator's limits are as they were.

When the goal is done, the lead gives a summary in three parts, and `b` shows it as a card:

```
Goal done  ◆ Split the parser  agentlens                                                   14:32
  Split parser.py into lexer.py and parser.py, with tests for both.
  The CLI reads files through the new lexer, which halves the time on big inputs.
  Delivered         - Parser split → merged into main
                    - CLI change → sent for review as change 4512
  For you to check  - Whether the shim should stay past the next release

  1  Reviewed        it leaves the list; the lead's pane stays until you close it
  2  Close its lead  it leaves the list, and the lead's pane closes as w closes one; History
                     keeps its conversation
```

That's what was done, what was delivered where, and what's left for you to check, with any
answer or choice of the lead's own that really matters to you. It's kept whole. The line under the lead's title has
room for only the start of it, and says where the rest is: `Goal done: Split parser.py into
lexer.py and parser.py, with tests for both. · its summary is in Decisions (b)`. `1` marks it
reviewed, and `2` also closes the lead's pane, whose conversation stays in History. An answer
you type with `i` goes to the lead as your message, to ask for more: new tasks open the goal
again, and a new summary comes when it's done. While a summary waits, the line at the top of
the wall counts it (`1 goal done`), and clicking that opens the list. A summary isn't urgent,
since a finished goal holds nothing up. So with [batched alerts](#batched-alerts), the lead's
call at the goal's end waits for the batch like any other, unless nothing of yours is at work.

The lead is told all this from the next time its Claude Code starts: a new goal, or one whose
lead was paused. Off, it's all as before: every pane of a goal shows, and the lead asks and
ends the goal as it did. The summaries are kept with the goals in `~/.agentlens/goals.json`.
Only goals' sessions change, which agentlens runs. Sessions in a terminal or an editor stay
as they are.

### Codex's sessions

Experimental, and off until you pick it. *Sessions from*, in the settings (`,`) under Other programs,
has Claude Code, as always, *Claude Code and Codex*, or *Codex only*. With Codex picked, its
sessions are on the wall beside the others and in History, and you follow them here. *Codex's
sessions*, below it, is *Read only* until you have agentlens *Run here too*: then you start, continue,
type into and answer Codex's sessions here as you do Claude Code's ([Codex sessions agentlens
runs](#codex-sessions-agentlens-runs)).

| What agentlens can do | Claude Code | Codex | Codex, run here |
|---|---|---|---|
| Sessions on the wall | Yes | Yes | Yes |
| Past sessions in History | Yes | Yes | Yes |
| The files a session changed | Yes | Yes | Yes |
| What a session waits on you for, as it happens | Yes | No | Yes |
| The model it runs on, and its thinking effort | Yes | Yes | Yes |
| How full its context window is | Yes | Yes | Yes |
| The map of its subagents | Yes | Yes | Yes |
| Your plan's usage | Yes | Yes | Yes |
| What it costs, in your monthly budget | Yes | Yes | Yes |
| Start or continue a session here | Yes | No | Yes |
| Pick its mode and model as you start it | Yes | No | Yes |
| Type into it, stop its turn | Yes | No | Yes |
| Its `/` commands and skills, in the box | Yes | No | Yes |
| Name another session with `@`, for it to ask or tell | Yes | No | Yes |
| Answer its questions, permission prompts and plans | Yes | No | Yes |
| Stop a task's push for you, whatever your rules allow | Yes | No | Yes |
| Lead a goal, reading and asking only | Yes | No | Yes |
| Hand it to the background and back | Yes | No | Yes |
| Open it in its own program, in this terminal | Yes | Yes | Yes |
| Sessions from your other machines | Yes | Yes | Yes |

*Codex, run here* is for the sessions agentlens runs. With that on, any other of Codex's on the wall
has a box too, and is one agentlens runs from your first message; until then the wall has what
Codex has saved of it, as in the column before. What agentlens can't do with a session it tells you, and where to do it instead: in
the zoomed view, where the box to type in would be, and when you press a key that would continue
the session here or answer it for you.

- **Which sessions.** The ones you started in Codex's desktop app, its command line or its editor
  extension, not those a script ran (`codex exec`) or a session started for itself. Codex doesn't
  say which are open, so the wall has those active in the past day, and History the older ones.
  Closing one (`w`) takes it off the wall, and it stays in Codex.
- **Its space.** As a Claude Code session's, its folder's or repository's name, unless one of
  your spaces takes it. A chat in Codex's desktop app that isn't in a project runs in a folder
  Codex makes for it alone, named after the first letters you typed; those chats share one space,
  *Codex chats*.
- **How one stands.** A session whose turn ends while agentlens is open waits on you, and rings as
  any other does. One whose turn ended before that is *idle*: it may be days done with.
  One with a turn under way says *working*, as far as Codex has saved. If Codex saves nothing
  more of that turn for an hour, it's idle, and at once if no Codex now running is old enough to be
  at it, as after a restart of the computer. **An approval or a question Codex waits on you for
  doesn't show**: Codex keeps that to the window it's asked in, so the session looks like it's
  working. One agentlens runs is the exception: it asks there, and its pane shows it.
- **Your plan's usage.** With both picked there's still one meter, and it says whose plan it is. On
  the wall it's Claude Code's unless you pick Codex under *Meter shows* in the settings; zoomed in,
  it's that of the program the session runs in, read only or not, and Esc brings back the wall's.
  A click on it, `U` and *check now* there are for the same one. Each is asked, and goes out of
  date, by itself. Codex's comes from Codex's own program, which asks OpenAI with its own sign-in:
  agentlens never sees that, and never works the limits out from tokens. When Codex doesn't give it,
  the meter says *Codex usage unavailable*, and `U` says why. An old reading is dimmed, with
  the time it's from.
- **Your monthly budget** is one for all the programs you show, beside each one's limits, and `U` says what each
  program's sessions come to. Codex gives no month's cost (0.180 has only an estimate for one session at a time, which it
  asks OpenAI for, on some plans), so agentlens works it out as it does Claude Code's: from the tokens Codex
  saved for each reply, subagents' and its reviewer's too, at OpenAI's standard list prices for its API. A model without one,
  such as the reviewer, counts as a mid-range one, and a faster, dearer speed you've picked in Codex isn't known, so it counts as
  standard. It's an estimate, not your bill: on a ChatGPT plan you pay for the plan. Sessions you've archived count, and
  those you've deleted don't.
- **Its thinking effort** is the one Codex has set for the session, beside the model when zoomed in.
  Codex has none for some older sessions, and then it's left out.
- **How full its context is** comes from Codex's own count after each of the model's replies, with the window it
  gives for the model. A session it has no count for yet shows none, rather than a guess.
- **Its subagents** are on its map, with what each was asked and what it did last, those a subagent started under
  that one. They aren't sessions of their own on the wall or in History.
- **Whose it is.** With both picked, every pane's border says *Claude Code* or *Codex*, and the
  zoomed view has the session's id as that program knows it. The program and the model are kept
  apart: a model's name doesn't say which program has the session. Two sessions with the same id
  in the two programs stay two.
- **Codex only** asks nothing of Claude Code: it needn't be installed. `n` starts a Codex session
  while agentlens runs Codex's, and waits until you pick Claude Code again otherwise. So does `G`, whose
  lead is then [Codex](#a-goal-codex-leads). The Claude Code sessions agentlens ran last time wait until
  you pick it again.

agentlens gets them from Codex's own program, through the interface it has for other programs
(`codex app-server`), which Codex calls experimental. agentlens runs one of those in the background
while Codex is picked, and only then, and asks it for the list of sessions, what's in them and your
plan's limits, and when you start a session, for the models you can pick. For
the wall and History it never starts a turn or changes a session, except to pass on a message you have
another session send ([below](#codex-sessions-agentlens-runs)). It never changes anything in `~/.codex`
itself: it reads the files Codex keeps of your sessions there, for what its program doesn't say, such as how full the
context is. It finds `codex` on your PATH, or the desktop app's in Windows; another can be set under
*Codex*. If Codex can't be read, agentlens tells you once, says so in the top line, and tries again
every minute; Claude Code's sessions aren't held up. An update to Codex can change what it gives:
what agentlens doesn't know, it leaves out. It was made with Codex 0.178 to 0.180.

#### Codex sessions agentlens runs

With *Run here too*, a Codex session agentlens runs is a pane like a Claude Code one's: you type
into it, `x` stops its turn, and what it asks you is answered in the pane.

- **Starting one.** `n` has *Runs in Claude Code* and *Runs in Codex*. For a Codex session you pick
  a mode and one of the models your Codex offers, as for a Claude Code one. The modes are Codex's: *As your Codex is
  set up*, which it begins with, leaves its approvals and sandbox as you have them; *Read only* and *Work in its folder*
  ask you for anything more, or have Codex's own reviewer answer that; *Plan first* changes nothing until you approve a
  plan. The mode you picked last is there the next time, apart from Claude Code's, and *New in Codex* in the settings
  sets it too. On Windows, Codex can hold a session to its folder only once its sandbox is set up; until
  then it runs read only, and the pane says so. [A goal's lead](#a-goal-codex-leads)
  (`G`) can run in Codex, and so can [its tasks](#a-goals-tasks-in-codex).
- **Continuing one.** Type into its pane, on the wall or zoomed in: your message continues it here,
  in the same pane, with the conversation so far. Until you send one, agentlens only reads it and
  Codex keeps it. `o` continues one without a message, and in History an older one. Those
  agentlens ran last time come back paused, as Claude Code's do, and start when you type.
- **What it asks you.** Before it runs a command or changes files, as your Codex's approvals say.
  `1` allows, `2` allows that for the rest of the session, `3` denies, and a reason you type denies
  with it: Codex takes no reason with a denial, so agentlens sends yours as your next message. What
  you type while it works goes into the turn under way. Its questions are
  answered in the pane too, by number or in your own words. What one of its subagents asks comes in the same pane.
  So does what your own MCP servers ask through Codex: whether a tool of theirs may run, a few details to fill in, or a
  page to open. `2` allows such a tool for the rest of the session where Codex offers that, never for good.
- **Plans.** In *Plan first*, or after `/plan`, it writes a plan and stops. Approve it and it starts on it, in the mode
  your Codex is set up in; deny it with a reason and it plans again. `/plan off` ends planning without one.
- **Commands.** `/` lists them, and your Codex skills. Before a session has started here, they're those Codex gave last.
  Codex's own commands belong to its terminal, so agentlens has those that mean something in a pane: `/plan`, `/review`, `/compact`, `/model`, `/effort` and `/rename`. A model or
  effort you pick holds from your next message on.
- **The Codex app with the same chat.** Codex lets one program write to a session at a time, and
  its app keeps each chat you've opened there until you quit it, its icon by the clock too. If
  you type into one here meanwhile, the pane says so and your message waits: it goes by itself
  once the app lets go, and `x` stops waiting, with nothing sent. The same goes for one whose last
  turn has no end saved, while a Codex that could be running it is open. Once agentlens continues
  it, the pane says once that the Codex app shows what happens here only once you open the chat
  there again: use one at a time.
- **Your other Codex sessions.** It can list those paused here, read the end of one's conversation, when you
  refer to one, and start one to message it, as Claude does [Claude Code's](#sessions-you-start-here). Codex's
  sessions have no tool to message each other with, so agentlens gives them that too: a session sees the others,
  running here or outside agentlens in the past day, and can message one, when you ask or when that one knows something its work depends on. The message
  shows in the other's pane as from that session, not you, and autopilot leaves the turn it starts to you. Never a
  Claude Code one: what's said there isn't for Codex to read. `@` in the box names one for it: those running, here
  or outside, and those paused here, which your message starts first, as in [a Claude Code session's
  box](#sessions-you-start-here). One open in the Codex app or a terminal gets the message through Codex's own queue: the
  Codex that has it open starts on it between turns, and what it replies comes back to the session that asked, while
  agentlens stays open. If nothing has it open, the message waits until something does: Codex doesn't tell agentlens
  which it is. The queue is one of the parts Codex calls experimental. Its tools for it come from
  a server Codex starts for that session alone, `agentlens_session`, and your `~/.codex` stays as it is.
- **Tasks.** With [tasks from other programs](handoffs.md) on, Codex can do them, as Claude Code does, if you
  pick it. Each push, merge or pull request in one waits for you, whatever your Codex's approvals and rules
  allow ([how](handoffs.md#when-codex-does-it)).
- **In the background.** `d` hands it over with what it should do meanwhile, as for a Claude Code one, and it works on
  with agentlens closed. Codex's desktop app doesn't have Codex's own background service, so agentlens leaves a
  `codex app-server` running for that session alone: it listens on this computer only, and lets in only who has its
  token. The wall shows the session with *bg*, and here that it waits on your approval too. `a` opens it in full Codex to
  answer, `o` stops it there and brings it back, and `w` stops it. Until one of those, its Codex runs on, so the Codex app
  can't continue the chat; a day after its last turn agentlens stops it by itself. A task's session stays here, as each push
  in it waits for your yes here, and so does a goal's lead.
- **In full Codex.** `c` opens it in this terminal, and quitting Codex comes back here. That works for one agentlens only
  reads too, and from History. If another Codex has it open, Codex says so and lets you try again.
- **Autopilot** answers for it as for Claude Code's, through your `codex`.

Each pane runs its own `codex app-server`, in the session's folder, and it stops when the pane
closes or agentlens quits. If it stops by itself, the pane pauses, and your next message starts it
again on the same conversation. The panes to bring back next time are kept in `other-panes.json`,
beside the settings and apart from Claude Code's, so an agentlens from before this neither brings
them back as Claude Code's nor loses them.

The setting is this PC's and yours: Export leaves it out, and an import can't turn it on. [The commands for
scripting](#command-line) have Codex's sessions too while it's picked. The report and the others for findings and advice are
about Claude Code's only.

## Command line

For scripting: `agentlens sessions`, `session <id>`, and `watch --once` for a plain table.
`export [FILE]` and `import FILE` take your settings to another PC ([another PC](#spaces-and-settings)).
They have the programs' sessions you've picked under *Sessions from*, with a column for the program once that's more than
Claude Code. `watch --once` has Codex's active in the past day, as the wall does. A session goes by the id its own program
has for it, or the start of it. One that can't be read is said on stderr, and the others still come.
`sessions` takes `--since 7d` and `--project NAME`. `link` is what another machine's
agentlens runs over ssh ([your other machines](#your-other-machines)): lines in and out, not
for you to type. `task` hands the agentlens that's open a task for another session to do, and asks
after it ([tasks from other programs](handoffs.md), experimental: off until you turn it on).

## Versions and updating

The title bar says which agentlens you run (`agentlens — 0.1.76`), as `agentlens --version`
and `uv tool list` do. It counts the commits, so a copy that's fallen behind has a lower one
than the latest. The last number goes up to 99 and the middle one to 9: the 100th commit is
0.2.0, the 900th 1.0.0. To update an installed copy, pull, then run
`uv tool install --reinstall .`, so uv builds it again from what you pulled.

For a week it was called panopsis. The first run copies what panopsis kept in `~/.panopsis`
(settings, spaces, keys, history) to `~/.agentlens`, and leaves `~/.panopsis` as it was. An
`~/.agentlens` from before then is older, so it's kept beside, in `~/.agentlens.before-panopsis`.
