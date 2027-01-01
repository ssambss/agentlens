# agentlens

agentlens is one place to work with your AI coding agents, whichever company makes them. It runs in
your terminal, and it's built around you rather than the agents: it helps you focus on your work,
understand what's being built, and get better at working with AI.

It works with **Claude Code** and **Codex** today. The aim is that you can use any provider you like.

![The wall: a pane for each open session, and the spaces they're in on the left](docs/wall.svg)

## What it's for

### Focus on your work

Several agents at once can mean a day spent checking on them. agentlens keeps track of them for you.

- **One wall** shows every session you have open, what each is doing and which ones need you. `j`
  takes you to the next one that does.
- **Decision cards** bring a session's question to you with what it's working on, the options and what
  it recommends, so you can answer without reading back through the conversation.
- **Quiet alerts** call you only when something waits on you, and only once you pause.
- **Autopilot** can answer the "shall I go on?" questions for you, and leaves the big decisions to you.

### Understand what you're building

Agents change code faster than you can follow, and it's easy to lose the picture of your own project.

- **The journey** has a session tell you how it will build something before bigger work starts. When
  the work has changed how the code fits together, it ends with the full picture: what's different now,
  and a map of the parts and what passes between them, in plain words.
- **Decisions about how the code is built** are put to you before the work starts.

### Improve how you work with AI

The way you ask often decides between an easy answer and going in circles.

- **Noticing** looks through what you've typed to your sessions, about once a week, for habits that
  cost you time and for times a different first question would have got you there sooner. It shows you
  the messages it's going by.
- **Adaptations** turn what you learn into short instructions your sessions follow. You write them or
  accept a suggestion, and you can change or switch off each one.

### With the providers you choose

- **Side by side**: Claude Code's and Codex's sessions share one wall, or you can have Codex alone.
- **Together, when you ask**: a Claude Code session can hand work to Codex or talk a design through
  with it, and the other way round, in the projects you allow.
- **Your conversations stay with their provider**: when autopilot or noticing needs a model to read a
  session, it asks that session's own, through the program and plan you already have.

The wall works as soon as you open agentlens. The rest is new, may still change, and is off until you
turn it on in the settings (`,`).

## Start

You need [uv](https://docs.astral.sh/uv/), and [Claude Code](https://code.claude.com/docs/en/setup) or
[Codex](https://developers.openai.com/codex), signed in. From this folder:

```
uv tool install .      # or `uv run agentlens`, without installing
agentlens
```

**Using Codex?** agentlens starts with Claude Code's sessions only. Press `,`, and under *Other programs*
set *Sessions from* to *Claude Code and Codex* or *Codex only*. Then set *Codex's sessions* to *Run here
too*, to start and answer them here. Until then you only read them, and the wall can't tell when one
waits on you for an approval or a question.

1. **Your open sessions are there already**, from terminals, editors and the background. The border
   says how each stands: yellow needs you, green is working. Those in a terminal or an editor you
   read here and answer there.
2. **Press `n` to start one here.** You type into it, answer its questions and approve its commands
   without leaving the wall. It's your own `claude` or `codex`, with your settings.
3. **Press `,` to pick what happens when a session needs you**:
   - *Show me, and I'll answer*, as it starts: it calls you, and you answer each session yourself.
   - *Collect their questions in one list*: you answer them all in one place (`b`).
   - *Keep them going for me*: also, autopilot says yes when a session stops just to ask if it should
     go on, the journey is on, and a lead session can split a goal between several (`G`). Uses some of
     your plan.

## The keys to know

| Key | Does |
|---|---|
| `j` | go to the next session that needs you |
| arrows, Enter, Esc | move between panes, zoom in to the whole conversation, go back |
| `n`, `i` | start a session; type into the one you're on (Esc leaves the box) |
| `1` `2` `3` | answer what it asks: allow, always allow, deny, or pick an option |
| `w` | close a session; its conversation stays in History |
| `H` | History: read a past session, or continue it here with `o` |
| `,` `?` | settings; every key, and changing them |

Ctrl+P finds any command by name.

## What each provider has

| | Claude Code | Codex |
|---|---|---|
| See its sessions, past ones and your plan's usage | Yes | Yes |
| Start, continue and answer sessions here | Yes | Yes, with *Run here too* |
| Autopilot, the journey, adaptations | Yes | Yes, with *Run here too* |
| Do a task another program hands over | Yes | Yes, with *Run here too* |
| Do a task of a goal split between sessions | Yes | Yes, with *Run here too* |
| Lead a goal split between sessions (`G`) | Yes | Yes, with *Run here too* |
| Leave it working in the background, or open it in its own program | Yes | Yes, with *Run here too* |
| Sessions from your other computers, over SSH | Yes | Yes |

Codex support is newer and still experimental. The guide has [the full comparison](docs/guide.md#codexs-sessions).

## Good to know

- **It runs on your machine**, on the files your agents' programs keep there and what those programs
  tell it. There's no agentlens account or server. Some parts ask your own `claude` or `codex`
  something, like how much of your plan is used: [what leaves your machine](docs/privacy.md).
- **A provider's update can change what agentlens reads.** It skips what it doesn't know.

## More

- [The guide](docs/guide.md): everything it does, and how, with [updating it](docs/guide.md#versions-and-updating)
- [What leaves your machine](docs/privacy.md)
- [How it's built](docs/development.md), and running the tests
- Early parts, off until you turn them on: [tasks from other programs](docs/handoffs.md),
  [findings and advice](docs/findings-and-advice.md)

## License

[MIT](LICENSE): free to use, change and share, for anything, commercial or not. Keep the
copyright notice with copies. It comes with no warranty.
