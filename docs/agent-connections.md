# Connect your agents to MACE

MACE exposes project knowledge through MCP. Start MACE and create a project before connecting a client. These examples use `http://127.0.0.1:7820/mcp`; use the exact endpoint shown in **Settings & agents** if your host or port differs.

## Connect with OAuth

1. Add MACE's endpoint to your agent as a **Streamable HTTP** MCP server, with **OAuth** authentication. No copied token, external account, or OAuth client secret is needed for automatic registration.
2. Choose **Connect**, **Authenticate**, or the client's login command below. The client registers itself and opens MACE's approval page in your browser.
3. If the browser isn't paired, enter the code printed by MACE, or run `mace pair` for a fresh one. Pairing alone does not grant the agent access.
4. Check the client name, client ID, and callback URL. The name is supplied by the client. Choose **Read-only** or, if the agent requested it, **Read and write**, then click **Allow access**. **Deny** returns to the agent without granting access.
5. Return to the agent and ask: **“Use MACE to list my projects.”** An empty list means the connection worked but no projects exist yet.

Read-only grants `mace:read`: projects, pages, search, context, and captured sources. Read/write also grants `mace:write`: source ingestion and page creation/updates. Neither grants administration or access to API keys. Every connection can access all the owner's projects; explicitly select the intended project in your prompts. **Settings & agents → Agent connections** lists approved OAuth connections; **Revoke** immediately disables their access and refresh tokens.

Approval requests expire after ten minutes and authorization codes after two minutes. Access tokens last fifteen minutes; clients that request refresh support receive rotating refresh tokens lasting thirty days. Normal refresh needs no browser interaction. A reused refresh token revokes the connection and requires a new approval. Grants survive MACE restarts; browser sessions must pair again after a restart.

The browser pairing code proves ownership of this local MACE instance. It is separate from your agent's provider login and the OpenAI key used for MACE synthesis. OAuth does not use or expose that API key.

MACE must run on the same machine as the MCP client process. `127.0.0.1` inside SSH, a container, or a cloud agent refers to that environment. MACE remains loopback-only: hosted ChatGPT Work and Claude web connectors cannot reach it directly. OAuth adds browser approval, not a public endpoint or relay. Claude Cowork's plugin setup is also separate from the legacy Claude Desktop configuration below.

## Codex app and CLI

In the app, add a custom Streamable HTTP MCP server named `mace`, enter MACE's endpoint, select OAuth, and choose **Authenticate**. Complete MACE's browser approval and return to a new local chat.

Alternatively, merge this into your personal `~/.codex/config.toml`:

```toml
[mcp_servers.mace]
url = "http://127.0.0.1:7820/mcp"
```

For a new CLI connection:

```bash
codex mcp add mace --url http://127.0.0.1:7820/mcp
codex mcp login mace --scopes mace:read,mace:write
codex mcp list
```

Requesting both scopes makes both access choices available on MACE's approval page; read-only remains the default. For an existing connection, edit its entry and run login rather than adding a duplicate. Remove the old `http_headers.Authorization`, `env_http_headers.Authorization`, or `bearer_token_env_var` setting when switching from a manual token; an explicit header can bypass OAuth. Restart the app after configuration changes. The local app, CLI, and IDE extension share MCP configuration. [Official MCP setup](https://learn.chatgpt.com/docs/extend/mcp), [CLI login options](https://learn.chatgpt.com/docs/cli/reference).

MACE uses dynamic client registration. Current Codex selects that automatically; if diagnosing registration, `codex mcp login mace --oauth-client-registration dcr` explicitly selects it. Use `codex mcp logout mace` before a fresh authorization when changing permissions.

## Claude Code

Register a new local HTTP connection without an authentication header:

```bash
claude mcp add --transport http --scope user mace http://127.0.0.1:7820/mcp
claude mcp login mace
```

Complete the browser approval. Inside Claude Code, `/mcp` shows the connection and offers authentication/re-authentication. For an existing connection, remove its old Authorization header before logging in. User scope makes the connection available across your working directories. Headless runs should authenticate in an interactive session first. [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp).

## Claude Desktop

For local stdio MCP configuration, use the third-party `mcp-remote` bridge. It performs the OAuth flow and forwards calls to the running MACE service. Install Node.js first; initial launch downloads the npm package.

Open **Settings → Developer → Edit Config**. On macOS the file is `~/Library/Application Support/Claude/claude_desktop_config.json`. Merge this into its `mcpServers` object:

```json
{
  "mcpServers": {
    "mace": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote", "http://127.0.0.1:7820/mcp",
        "--allow-http", "--transport", "http-only"
      ]
    }
  }
}
```

Remove any previous `--header` arguments and token environment variables for this entry. Fully quit and reopen Claude Desktop, then complete MACE's browser approval when the bridge connects. If `npx` is missing, use the absolute path from `command -v npx` and ensure `node` is on the process PATH. For Homebrew Node 22, add its `bin` directory plus `/usr/bin:/bin` under the entry's `env.PATH`. JSON does not evaluate shell commands or expand `~` in executable paths.

This is a local desktop connection. Entering the localhost URL as a hosted web connector does not provide access to your computer. [Local MCP setup](https://modelcontextprotocol.io/docs/develop/connect-local-servers), [bridge documentation](https://github.com/punkpeye/mcp-remote).

## Pi coding agent

Use a recent Pi release with built-in MCP support:

```bash
pi mcp add mace --url http://127.0.0.1:7820/mcp
pi mcp login mace
pi mcp list
```

Inside Pi, `/mcp` offers sign-in and connection details; `/mcp login mace` starts authorization. Run `/reload` after editing configuration outside the session. If these commands are unavailable, update Pi and check whether an older MCP extension is overriding built-in support.

Alternatively, merge this into `~/.pi/agent/mcp.json`:

```json
{
  "mcpServers": {
    "mace": {
      "url": "http://127.0.0.1:7820/mcp",
      "oauth": { "scope": "mace:read mace:write" }
    }
  }
}
```

Remove any existing Authorization header to enable OAuth. Ask Pi to discover MACE's tools and list projects; tool discovery depends on Pi's exposure settings. [Pi MCP documentation](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md).

## OpenCode

OAuth is enabled for remote MCP servers by default. For OpenCode v2, merge this into your personal configuration (normally `~/.config/opencode/opencode.json` or `.jsonc`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mace": {
        "type": "remote",
        "url": "http://127.0.0.1:7820/mcp",
        "oauth": { "scope": "mace:read mace:write" }
      }
    }
  }
}
```

Run `opencode mcp auth mace`, or open `/mcps` and sign in. Remove `oauth: false` and any fixed Authorization header from an old token connection. For OpenCode v1, server entries live directly under `mcp` rather than `mcp.servers`; the remote server's `type` and `url` are the same. Start a fresh authorization when changing access levels. [OpenCode v2 MCP documentation](https://dev.opencode.ai/v2/docs/mcp-servers/), [v1 documentation](https://dev.opencode.ai/docs/mcp-servers/).

## Other agent clients

| Setting | Value |
| --- | --- |
| Name | `mace` |
| Transport | Streamable HTTP |
| URL | Exact endpoint from Settings, normally `http://127.0.0.1:7820/mcp` |
| Authentication | OAuth authorization code with S256 PKCE |
| Client registration | Automatic / dynamic registration (DCR) |
| Resource / audience | Exact MCP URL, including `/mcp` |
| Scopes | `mace:read`, optionally also `mace:write` |

MACE advertises discovery at `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`. Clients should discover endpoints from the MCP authentication challenge. Registration accepts HTTPS and loopback HTTP callbacks; registered callback matching, resource binding, and PKCE are enforced. Public clients need no secret; secret-based registered clients use their issued secret. This version does not fetch Client ID Metadata Documents (CIMD). Let the SDK negotiate the MCP protocol; do not append `/sse`.

After connecting, use `list_projects`, select the intended `project_id`, then call `search`, `read_page`, or `get_context`. The browser's current project does not select the agent's project. `get_context` retrieves current concepts without automatically including captured source text; use `read_source` or explicit `seed_pages` for evidence. Read a page before updating it to obtain its current conflict-check hash. Page history is not stored. Pagination uses `next_cursor`.

## Manual token fallback

For clients without usable OAuth support, create a separate client token in **Settings & agents → Agent connections → Manual client token**, choose its capability, and copy it immediately. Configure the HTTP header `Authorization: Bearer YOUR_MACE_CLIENT_TOKEN`. The token is shown once and stored as a hash. Existing tokens continue to work and can be revoked alongside OAuth connections. For OpenCode's fixed-header mode, set `oauth: false`. Keep credentials in private user configuration or environment variables, outside Git.

## Verify and troubleshoot

- **Connection refused:** start MACE, verify the port, and check that the client process runs on the same machine.
- **No browser opens:** choose Authenticate or run the client's login command. Remove old manual authentication headers if switching to OAuth.
- **Approval expired / already used:** restart the agent's login flow; don't reuse an old approval URL or callback.
- **Only read-only is offered:** the client requested only `mace:read`. Request both scopes and authorize a new connection for write access.
- **401 / refresh rejected:** reconnect after owner revocation, expiry, or refresh-token reuse. In manual-token mode, verify the Bearer prefix and token value instead.
- **Invalid target:** use the exact endpoint from MACE Settings as the MCP URL and OAuth resource. Don't switch between localhost aliases mid-authorization.
- **403:** check write permission, project state, and browser pairing. Unrecognized Host headers and cross-origin browser requests are rejected.
- **Tools unused:** explicitly ask the agent to use MACE, approve tool access in that client, and start a fresh session after configuration changes.
- **Synthesis provider error:** configure MACE's OpenAI settings separately; successful OAuth does not grant model API access.

Client recipes were checked against upstream documentation on 2026-10-30. Automated tests exercise MACE's HTTP/MCP OAuth contract and real browser pairing/approval/revocation; they do not establish that every external client has been run against this build.
