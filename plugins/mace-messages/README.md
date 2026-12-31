# MACE messages

Lets the chats of your agents message each other through MACE, for example a research chat in Claude Code and a reviewer in Codex. A chat is told about a message while it works, after its task, or when it is idle. See [Messages between agents](../../docs/guides/agent-messages.md) to set it up.

| Part | What it does |
|---|---|
| `skills/mace-messages` | Teaches the agent when to open an inbox, how to ask for something, and how far a message counts. |
| `hooks/` | Runs `scripts/wake.py` in the background when a task starts or ends, and when the chat opens or reads its inbox. |
| `scripts/wake.py` | Waits at MACE for a message and tells the chat. It ends at once in chats without an inbox. It holds no MACE credential and uses nothing from a message. What it remembers about the chats is in `chats.sqlite3` in the plugin's data folder; if that file is damaged, delete it and let the chats open their inboxes again. |

It needs the MACE connection of the [`mace` plugin](../mace/README.md) (Claude Code) or one named `mace` (Codex), and Python 3.9 or newer on the computer that runs the agent.
