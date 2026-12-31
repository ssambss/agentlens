# agentlens

Every Claude Code session you have open on this computer, on one screen in your terminal: which ones
need you, what each is doing, and how much of your plan's limits you've used.

![The wall: a pane for each open session, and the spaces they're in on the left](docs/wall.svg)

## Start

You need [Claude Code](https://code.claude.com/docs/en/setup), signed in, and [uv](https://docs.astral.sh/uv/).
From this folder:

```
uv tool install .      # or `uv run agentlens`, without installing
agentlens
```

1. **Your open sessions are there already**, from terminals, editors and the background. The border
   says how each stands: yellow needs you, green is working. Those in a terminal or an editor you
   read here and answer there.
2. **Press `n` to start one here.** You type into it, answer its questions and approve its commands
   without leaving the wall. It's your own `claude`, with your settings.
3. **Press `,` to pick what happens when a session needs you**:
   - *Show me, and I'll answer*, as it starts: it calls you, and you answer each session yourself.
   - *Collect their questions in one list*: you answer them all in one place (`b`).
   - *Keep them going for me*: also, when a session stops just to ask if it should go on, agentlens
     says yes for you, and a lead session can split a goal between several (`G`). Uses some of your plan.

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

## Good to know

- **It runs on your machine**, on the files Claude Code keeps there. A few parts ask your own `claude`
  something, like how much of your plan is used: [what leaves your machine](docs/privacy.md).
- **It reads files whose format Claude Code can change** in any release, and skips what it doesn't know.
- **Sessions on your other computers** can be on the wall too, over SSH, and Codex's beside Claude Code's.

## More

- [The guide](docs/guide.md): everything it does, and how, with [updating it](docs/guide.md#versions-and-updating)
- [What leaves your machine](docs/privacy.md)
- [How it's built](docs/development.md), and running the tests
- Early parts, off until you turn them on: [tasks from other programs](docs/handoffs.md),
  [findings and advice](docs/findings-and-advice.md)

## License

[MIT](LICENSE): free to use, change and share, for anything, commercial or not. Keep the
copyright notice with copies. It comes with no warranty.
