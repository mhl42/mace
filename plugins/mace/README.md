# MACE plugin for Claude Code and Codex

Connects your agent to a running MACE and teaches it how MACE works:

| Skill | When the agent uses it |
|---|---|
| `mace-lookup` | Questions about your work, clients, projects, processes or past decisions: it searches MACE first and cites the pages. |
| `mace-remember` | You ask it to save something, or you settle a decision or fact worth keeping and it offers once to save it (noting when that changes a page it read): it sends the material in as a source (`ingest_text`, `ingest_url`, or a file through `create_upload`), and MACE writes the cited pages. |
| `mace-edit-pages` | You ask it to fix, extend, create, move, retire or delete pages: it proposes the change (`patch_page`, `update_page`, `create_page`, `propose_page_move`, `propose_page_deprecate`, `propose_page_delete`) for your review. |
| `mace-reviews` | You ask what is pending or whether something went through. |

The skills hold no addresses or project names. MACE itself tells each connection which projects it can read, in the MCP server's instructions.

## Claude Code

```text
/plugin marketplace add mhl42/mace
/plugin install mace@mace
```

When you enable it, Claude Code asks for your MACE address: keep the default `http://127.0.0.1:7820/mcp` when MACE runs on the same machine, or enter your private `https://…/mcp` address (see [Agents on other devices](../../docs/guides/remote-access.md)). Then run `/mcp`, pick the MACE server and sign in: MACE opens its approval page in your browser.

The plugin adds its own MACE server. If you added MACE earlier with `claude mcp add`, remove that one (`claude mcp remove mace`) so Claude Code does not connect twice.

## Codex

```bash
codex plugin marketplace add mhl42/mace
```

Then install **MACE** from the plugin list. The Codex plugin adds the skills only: connect MACE as described under [Codex app and CLI](../../docs/guides/connect-agents.md#codex) if you have not yet.

## Other clients

The skills are plain [Agent Skills](https://agentskills.io) folders. In Claude Desktop or claude.ai, upload a skill folder as a zip under **Settings → Capabilities → Skills**; it helps only where that client is connected to MACE (see the [connection guide](../../docs/guides/connect-agents.md)).
