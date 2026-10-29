# Connect your agents to MACE

MACE exposes project knowledge through MCP. Start MACE and create a project before connecting a client. These examples use `http://127.0.0.1:7820/mcp`; replace the port if your service uses another one. The endpoint shown in **Settings & agents** is authoritative.

## Create a client credential

1. Open **Settings & agents → Agent connections** in MACE.
2. Enter a distinct client label, such as `Codex on my Mac`.
3. Choose **Read-only** for retrieval, or **Read and write** for ingestion and page editing.
4. Click **Create client token** and copy the token immediately; it is shown only once.
5. Configure the client below, then ask: **“Use MACE to list my projects.”** An empty list means the connection worked but no projects exist yet.

The MACE client token authenticates MCP calls. Your OpenAI API key pays for MACE synthesis, and the browser pairing code signs in a browser. These are three different credentials. Use a separate MCP token for each client; **Revoke** immediately disables it. Client tokens are not restricted to a single project, so explicitly name the intended project in your requests.

MACE must run on the same machine as the MCP client process. `127.0.0.1` inside an SSH session, container, or cloud agent refers to that environment, not your Mac. MACE binds only to loopback; hosted connectors cannot reach this address directly. Use a local client or arrange a private forwarding connection that preserves the local endpoint. Do not replace it with a public URL and expect the current local-only service to work.

## Codex app and CLI

Edit your personal `~/.codex/config.toml`, merging this entry with any existing configuration:

```toml
[mcp_servers.mace]
url = "http://127.0.0.1:7820/mcp"
http_headers = { Authorization = "Bearer YOUR_MACE_CLIENT_TOKEN" }
```

Replace the placeholder locally. This works when the Custom MCP form only offers OAuth or no authentication: the header lives in the configuration file. Fully quit and reopen the app, then start a new local chat. Ask it to list MACE projects. The app and CLI share MCP configuration. [Official Codex documentation](https://learn.chatgpt.com/docs/extend/mcp).

For a terminal client, you can instead keep the token in its environment:

```bash
export MACE_TOKEN='YOUR_MACE_CLIENT_TOKEN'
codex mcp add mace --url http://127.0.0.1:7820/mcp --bearer-token-env-var MACE_TOKEN
codex mcp list
codex
```

Choose one configuration method. An app opened from the Dock may not inherit terminal environment variables; use the static-header configuration there. Keep files containing tokens private and outside Git. No OAuth login is needed.

## Claude Code

Register the HTTP server in your user configuration:

```bash
export MACE_TOKEN='YOUR_MACE_CLIENT_TOKEN'
claude mcp add --transport http --scope user mace http://127.0.0.1:7820/mcp \
  --header "Authorization: Bearer $MACE_TOKEN"
claude mcp list
claude
```

Inside Claude Code, use `/mcp` to check the connection, then ask it to list MACE projects. User scope makes the connection available across your projects. If authentication fails, replace the MACE token; OAuth login will not fix a missing bearer header. [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp).

## Claude Desktop

For local stdio MCP configuration, use the third-party `mcp-remote` bridge to MACE's HTTP endpoint. This starts a bridge, not another MACE service. Install Node.js first; the initial bridge launch downloads the npm package.

Open **Settings → Developer → Edit Config**. On macOS the file is `~/Library/Application Support/Claude/claude_desktop_config.json`. Merge this into its `mcpServers` object:

```json
{
  "mcpServers": {
    "mace": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote", "http://127.0.0.1:7820/mcp",
        "--allow-http", "--transport", "http-only",
        "--header", "Authorization:${MACE_AUTH}"
      ],
      "env": {
        "MACE_AUTH": "Bearer YOUR_MACE_CLIENT_TOKEN"
      }
    }
  }
}
```

Fully quit and reopen Claude Desktop. If it cannot find `npx`, replace `command` with the absolute path printed by `command -v npx` in Terminal and ensure the bridge can also find `node` on its PATH. On macOS with Homebrew Node 22, add a PATH entry under `env`, using the output of `brew --prefix node@22` followed by `/bin:/usr/bin:/bin`. JSON does not evaluate shell commands or expand `~` in executable paths.

Use this local developer connection rather than a hosted connector pointed at localhost. See the [local-client setup guide](https://modelcontextprotocol.io/docs/develop/connect-local-servers) and [bridge documentation](https://github.com/punkpeye/mcp-remote).

## Pi coding agent

Use a recent Pi release with built-in MCP support:

```bash
export MACE_TOKEN='YOUR_MACE_CLIENT_TOKEN'
pi mcp add mace --url http://127.0.0.1:7820/mcp --bearer-token-env-var MACE_TOKEN
pi mcp list
pi
```

Inside Pi, inspect the server with `/mcp`; run `/reload` if you changed configuration during a session. If `pi mcp` is unavailable, update Pi first.

Alternatively, merge this into the user file `~/.pi/agent/mcp.json`:

```json
{
  "mcpServers": {
    "mace": {
      "url": "http://127.0.0.1:7820/mcp",
      "headers": { "Authorization": "Bearer ${MACE_TOKEN}" }
    }
  }
}
```

Set `MACE_TOKEN` before starting Pi with this configuration. Ask it to discover MACE tools and list projects; tools may be exposed through Pi's tool discovery rather than as an always-visible list. [Pi MCP documentation](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md).

## OpenCode

Merge this entry into your personal `~/.config/opencode/opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "mace": {
      "type": "remote",
      "url": "http://127.0.0.1:7820/mcp",
      "enabled": true,
      "oauth": false,
      "headers": { "Authorization": "Bearer {env:MACE_TOKEN}" }
    }
  }
}
```

Here `remote` means HTTP transport, even though MACE runs locally. Launch from the terminal that has the token:

```bash
export MACE_TOKEN='YOUR_MACE_CLIENT_TOKEN'
opencode mcp list
opencode
```

Ask: **“Use the mace tools to list my projects.”** For an app launched without that environment, replace `Bearer {env:MACE_TOKEN}` with `Bearer YOUR_MACE_CLIENT_TOKEN` in the private user configuration. Keep `oauth: false`: MACE uses client tokens. [OpenCode MCP documentation](https://opencode.ai/docs/mcp-servers/).

## Other agent clients

Use the client's supported fields for these values; configuration key names differ by product:

| Setting | Value |
| --- | --- |
| Name | `mace` |
| Transport | Streamable HTTP |
| URL | `http://127.0.0.1:7820/mcp` |
| Authentication | Static bearer token / custom HTTP header |
| Header name | `Authorization` |
| Header value | `Bearer YOUR_MACE_CLIENT_TOKEN` |

MACE supports MCP discovery and tool calls, plus the older initialize handshake. Let the client SDK negotiate the protocol. Do not choose legacy SSE or append `/sse` to the URL. A stdio-only client can use the Claude Desktop bridge example. An OAuth-only client needs custom-header configuration or a local bridge; MACE does not implement OAuth.

After connecting, use `list_projects`, select the intended `project_id`, then call `search`, `read_page`, or `get_context`. Project-scoped calls require that ID; the browser's current project does not select a project for the agent. Use `get_context` for bounded cited context from current concepts. It excludes captured source text by default; use `read_source` or explicit `seed_pages` when you need the underlying evidence. Read a page with `read_page` before updating it to obtain its current conflict-check hash; page history is not stored. Pagination uses `next_cursor`.

## Verify and troubleshoot

- **Connection refused:** start MACE, confirm its port, and check that the client runs on the same machine. Opening the browser workspace verifies the service is listening.
- **401 / authentication required:** send the MACE client token with the `Bearer ` prefix. Check for an unset environment variable, a revoked token, or an old duplicate server entry.
- **403:** check the token's write capability, project state, and endpoint. Cross-origin browser requests and unrecognized Host headers are rejected; use a local MCP client rather than a browser-side fetch from another website.
- **Connected but no tools used:** explicitly ask the agent to use MACE and approve tool access in the client. Reconnect or start a new chat after configuration changes.
- **Ingestion fails with a provider error:** the MCP connection may be fine. Configure and test MACE's OpenAI synthesis settings separately.

These recipes were checked against upstream documentation on 2026-10-23. MACE's API/MCP tests cover its server contract; these are setup instructions, not a claim that every external client was run in this workspace.
