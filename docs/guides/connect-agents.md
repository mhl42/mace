# Connect agents

MACE is an MCP server. Add its endpoint to your agent as a **Streamable HTTP** server, sign in, and approve the connection in your browser. The endpoint is shown in **Settings & agents**, normally `http://127.0.0.1:7820/mcp`. If you reach MACE through a private HTTPS proxy, use that address instead, for example `https://mace.example.ts.net/mcp`. MACE must be running and have at least one project.

## Sign-in methods

Each connection uses one of two methods. Both can be in use at the same time.

| Method | How | Credential |
| --- | --- | --- |
| **OAuth** (recommended) | Add the URL with no bearer token, then use the agent's sign-in action. | Browser approval. Access tokens last 15 minutes and refresh automatically. |
| **Client token** | Create a token under **Settings & agents → Agent connections → Manual client token** and give it to the agent. | A fixed token, valid for 30, 90 (default) or 365 days, or until revoked. |

### Approve an OAuth connection

1. Add the endpoint with no `Authorization` header. If the client shows a bearer-token field, leave it blank.
2. Save, then choose **Authenticate** or **Sign in**, or run the client's login command. Saving alone may not start sign-in.
3. MACE opens its approval page in your browser. If the browser isn't paired, enter a code from `mace pair`. Check that the address bar shows your MACE address before you type a code.
4. Check the client name and callback URL. The name comes from the client and isn't verified.
5. Under **What this agent can do**, reading is always allowed. Tick the extra capabilities you want. Under **Project access**, keep **All projects, including new ones** or choose **Selected projects only**. Then select **Allow access**.
6. In the agent, ask: "Use MACE to list my projects."

An approval page expires after ten minutes. If sign-in fails, start it again from the agent.

### Use a client token

Copy the token when it's shown: MACE stores only a hash. Paste it into the client's bearer-token field, or set this header:

```text
Authorization: Bearer YOUR_CLIENT_TOKEN
```

## What a connection can do

| Capability | Lets the agent | OAuth scope |
| --- | --- | --- |
| Read (always) | Search, read pages and sources, get context, see jobs and reviews | `mace:read` |
| Add sources | Send text, URLs and files for MACE to synthesize | `mace:write` |
| Propose page changes | Create, edit, move, retire or delete pages, as proposals you review | `mace:write` |
| Request vault access | Ask for vault fields or files, which you approve in the browser | `mace:vault` |
| Message your other agents | Exchange [messages](agent-messages.md) with the chats of your other agents | `mace:write` |

A new connection can only read until you tick more. An OAuth client must request a scope for MACE to offer the matching capability. No capability gives an agent settings, API keys or vault content without your approval. Page changes wait in **Reviews** unless you let a trusted connection publish directly, which never applies to pages you protected, moves or deletions.

Manage connections under **Settings & agents → Agent connections**: change capabilities and projects with **Access**, see **Activity**, and **Revoke** to cut access at once. Changes apply to the next request.

The full tool list is in the [MCP tools reference](../reference/mcp-tools.md), and rate limits and quotas in [limits](../reference/limits.md).

## Claude Code

The MACE plugin connects MACE and adds skills that teach Claude when to look things up, how to add knowledge and how to propose page edits:

```text
/plugin marketplace add mhl42/mace
/plugin install mace@mace
```

When asked, enter your MACE endpoint (keep the default on the same machine). Then run `/mcp`, pick MACE and sign in.

Without the plugin:

```bash
claude mcp add --transport http --scope user mace http://127.0.0.1:7820/mcp
```

Then sign in from `/mcp`. Don't add MACE both ways: if you install the plugin, remove the other entry with `claude mcp remove mace`.

## Claude Desktop

Claude Desktop starts local servers as commands, so it reaches a running MACE through the [`mcp-remote`](https://github.com/punkpeye/mcp-remote) bridge. Install Node.js, then open **Settings → Developer → Edit Config** and merge this into `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mace": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:7820/mcp", "--allow-http", "--transport", "http-only"]
    }
  }
}
```

With an HTTPS address, use it and drop `--allow-http`. Quit and reopen Claude Desktop, then approve the connection when the browser opens.

- If `npx` isn't found, use the full path from `command -v npx`, and add Node's `bin` directory plus `/usr/bin:/bin` to the entry's `env.PATH`. The config doesn't expand `~` or run shell commands.
- Logs are in `~/Library/Logs/Claude/` (`mcp.log` and `mcp-server-mace.log`). Adding `--debug` to the bridge writes its sign-in log under `~/.mcp-auth/`.
- To add MACE's skills, zip each folder under [plugins/mace/skills](https://github.com/mhl42/mace/tree/main/plugins/mace/skills) and upload it under **Settings → Capabilities → Skills**.

## Codex

```bash
codex mcp add mace --url http://127.0.0.1:7820/mcp
codex mcp login mace --scopes mace:read,mace:write,mace:vault
```

Or add this to `~/.codex/config.toml` and run the login command:

```toml
[mcp_servers.mace]
url = "http://127.0.0.1:7820/mcp"
```

The Codex app, CLI and IDE extension share this configuration. Requesting the scopes only makes the capabilities available on the approval page. To change them later, run `codex mcp logout mace` and log in again, then revoke the old connection in Settings if it isn't marked **Revoked**. For the skills: `codex plugin marketplace add mhl42/mace`, then install **MACE** from the plugin list.

## Other agents

**Pi:** `pi mcp add mace --url http://127.0.0.1:7820/mcp`, then `pi mcp login mace`.

**OpenCode:** add a remote server and run `opencode mcp auth mace`:

```json
{
  "mcp": {
    "servers": {
      "mace": {
        "type": "remote",
        "url": "http://127.0.0.1:7820/mcp",
        "oauth": { "scope": "mace:read mace:write mace:vault" }
      }
    }
  }
}
```

In OpenCode v1, entries go directly under `mcp`, not `mcp.servers`.

**Any MCP client:**

| Setting | Value |
| --- | --- |
| Transport | Streamable HTTP (not SSE) |
| URL | The exact endpoint, including `/mcp` |
| Authentication | OAuth authorization code with PKCE (S256) |
| Registration | Dynamic client registration |
| Scopes | `mace:read`, plus `mace:write` and `mace:vault` if wanted |

Clients discover OAuth from the server's `401` challenge, `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`. Callbacks must be HTTPS or loopback HTTP.

## Hosted chats: claude.ai and ChatGPT

A custom connector in claude.ai, Claude Desktop chat or ChatGPT connects from the provider's cloud, not from your computer. It can't reach `127.0.0.1` or a private tailnet address. It needs MACE on a public HTTPS address, which MACE doesn't provide; a public tunnel would expose your pairing page to the internet. Use an agent that runs on your computer instead.

The ChatGPT desktop app can connect locally under **Settings → MCP servers**: add a Streamable HTTP server with the endpoint, leave the token blank and choose **Authenticate**.

## Sending files

An agent with **Add sources** can send a local file unchanged: it calls `create_upload` and sends the file to the one-time link with `curl` or another HTTP client. This needs an agent that can run commands, such as Claude Code or Codex. A chat without a shell can send the file's text instead.

## Help agents use MACE

MACE tells each connection which projects it can read and to search MACE when an answer depends on what you saved there. The plugin skills reinforce this in Claude Code and Codex. To make an agent more or less eager, add a line to its instructions, such as "For questions about our clients, check MACE." In Claude chat you can also set a connector's tools to load only when needed, or switch MACE off for one chat.

## Problems

See [troubleshooting](./troubleshooting.md). The most common fixes:

- **No browser opens:** use the client's sign-in action, and remove any old `Authorization` header.
- **Only reading is offered:** the client didn't request `mace:write`. Request it and sign in again.
- **`FORBIDDEN` with a capability:** tick it under **Access** in Settings.
