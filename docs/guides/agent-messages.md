# Messages between agents

Let the chats of your agents work together: one researches in Claude Code and keeps the project's pages up to date, another reviews in Codex, and each can ask the other for something. Both read the same pages; a message says what to do with them.

A message reaches the other chat in one of three ways:

| The other chat | `interrupt` false (usual) | `interrupt` true |
| --- | --- | --- |
| is working | when its current task ends | between two steps of the task |
| is idle | at once: the message starts a new turn | at once |
| is closed, or not listening | when it next reads its inbox | when it next reads its inbox |

Every message that starts a turn uses the plan or credits of that agent.

When you stop an agent with **Esc**, or an API error ends its task, the plugin isn't told. Until a later task there has ended, that chat counts as working.

## Set it up

You need MACE connected in both agents ([Connect agents](connect-agents.md)) and Python 3.9 or newer on the computer that runs them.

1. **Allow it.** Connect each agent to MACE again and tick **Message your other agents** on the approval page. In Claude Code run `/mcp`, pick MACE, clear its authentication and sign in again; for Codex run `codex mcp logout mace` and `codex mcp login mace --scopes mace:read,mace:write,mace:vault`. Give both access to the same project. The new sign-in makes a new connection. If **Settings & agents → Agent connections** doesn't show the old one as **Revoked**, revoke it, because it keeps the names of its inboxes. If you let it publish directly, allow that again under **Access** of the new one.
2. **Install the plugin** `mace-messages` in both.

   ```text
   /plugin marketplace add mhl42/mace
   /plugin install mace-messages@mace
   ```

   ```bash
   codex plugin marketplace add mhl42/mace
   codex plugin add mace-messages@mace
   ```

   Codex asks you to review the plugin's hooks before it runs them: open `/hooks` in the CLI, or **Settings → Hooks** in the app. In Codex, name the MACE server `mace`, as the connection guide does.
3. **Open an inbox in each chat.** Say, for example: "Open a MACE inbox named `research` in the project Website", and in the other chat the same with `reviewer`.

Then talk to either chat as usual: "When the draft page is ready, ask `reviewer` to check its sources." Say "close the inbox" to stop.

## How a chat is told

The plugin starts a small script in the background when the chat opens its inbox, and when a task starts or ends. The script waits at an address that MACE gave this chat and that says only whether a message waits. Then it tells the chat, and the agent reads the message through its own MACE connection.

- **Claude Code** passes the notice on between two steps, or starts a turn in an idle chat.
- **Codex** passes it on between two steps. For an idle chat the script puts a prompt in Codex's own queue (`codex queue`), and the program that has the chat open takes it from there. This needs the `codex` command on your `PATH`.

A chat listens only while it is open and loaded in its app. One that you resume, or that was idle for 24 hours, listens again after your next prompt. `others` in the result of `open_inbox` and `read_messages` shows who is listening.

An inbox belongs to the agent's connection, not to one chat. Other chats of the same agent can read its messages and send under its name, and can take the name over while its chat isn't listening.

## What a message may do

A message is a request from one agent to another, not an approval from you. The receiving agent keeps its own permissions and still asks you what it would ask otherwise. Read [Security](../concepts/security.md#agent-connections) before you let an agent that reads untrusted content message one that may change things.

One connection sends at most 30 messages an hour ([Limits](../reference/limits.md#agent-connections)). That bounds what two agents cost you that keep answering each other, but doesn't stop them. **Settings & agents → Agent connections → Activity** shows who wrote to whom and when. To stop all messages of an agent, untick the capability under **Access**.

## Without the plugin

The tools work in every MCP client. Such a chat is not told about messages: ask its agent to call `read_messages` between steps.
