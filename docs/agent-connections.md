# Connect your agents to MACE

MACE exposes project knowledge through MCP. Start MACE and create a project before connecting a client. These examples use `http://127.0.0.1:7820/mcp`; use the exact endpoint shown in **Settings & agents** if your host or port differs.

MACE accepts OAuth and manually configured bearer tokens at the same time. Choose one method for each client connection; there is no global authentication mode to switch.

Confidential documents use a separate encrypted vault. Connected agents can call
`request_vault_access` and `collect_vault_response`, but every disclosure requires
approval in the browser. MACE returns no approval link to the agent. The service
opens the approval page in your browser itself when it can; otherwise open the
workspace and select **Vault** to unlock the vault locally and give
explicit consent. Do not type a vault passphrase on a page that an agent opened or linked. A writable connection can also request a browser-approved import with `request_vault_import`, supplying its own extracted fields; see the [vault guide](vault.md#agent-imports). Neither read nor write access
automatically exposes vault content. See the [vault guide](vault.md) for field and document requests, expiry,
and security boundaries.

| Method | Client setup | Access credentials |
| --- | --- | --- |
| OAuth | Add the URL without a fixed bearer token, then start authentication | Browser approval; expiring access tokens and automatic refresh when supported |
| Manual bearer token | Create a client token in MACE Settings and configure it in the agent | Fixed credential, valid until you revoke it |

## Connect with OAuth

1. Add MACE's endpoint to your agent as a **Streamable HTTP** MCP server without a fixed Authorization header. Leave an optional **Bearer token** field blank. If the client has an authentication selector, choose OAuth; a separate OAuth selector is not required. No copied token, external account, or OAuth client secret is needed for automatic registration.
2. Save the server, then choose **Authenticate**, **Sign in**, or the client's login command below. The client discovers OAuth from MACE's authentication challenge, registers itself, and opens MACE's approval page in your browser. Saving the URL alone may not start sign-in.
3. If the browser isn't paired, enter the code printed by MACE, or run `mace pair` for a new one. Before you type a code, check that the address bar shows your MACE address (normally `127.0.0.1:7820`). Pairing alone does not grant the agent access; review and approve the requested permissions.
4. Check the client name, client ID, and callback URL. The name is supplied by the client. Choose **Read-only** or, if the agent requested it, **Read and write**. Under **Project access**, keep **All projects, including new ones** or choose **Selected projects only** and tick the projects. Then click **Allow access**. **Deny** returns to the agent without granting access.
5. Return to the agent and ask: **“Use MACE to list my projects.”** An empty list means the connection worked but no projects exist yet.

Read-only grants `mace:read`: projects, pages, search, context, and captured sources. Read/write also grants `mace:write`: source ingestion and page creation/updates. Neither grants administration or access to API keys. A connection reaches only the projects that you selected; other projects do not appear in `list_projects` and answer `PROJECT_NOT_FOUND`. With more than one project in reach, explicitly select the intended project in your prompts. **Settings & agents → Agent connections** lists connections with their project access; **Projects** changes it for the next request, and **Revoke** immediately disables access and refresh tokens. Manual client tokens have the same **Project access** setting.

Approval requests expire after ten minutes and authorization codes after two minutes. Access tokens last fifteen minutes; clients that request refresh support receive rotating refresh tokens lasting thirty days. Normal refresh needs no browser interaction. A reused refresh token revokes the connection and requires a new approval. Grants and paired browsers survive MACE restarts. Pair each browser profile once; every new OAuth connection still requires explicit approval.

The browser pairing code proves that you control the operating-system account that runs this MACE instance. Loopback access alone does not: an agent or another local process can also reach the port. The code is separate from your agent's provider login and from the OpenAI key used for synthesis and optional vault field extraction. OAuth does not expose that API key. Never give a pairing code to an agent.

MACE must run on the same machine as the MCP client process. `127.0.0.1` inside SSH, a container, or a cloud agent refers to that environment. MACE remains loopback-only: hosted ChatGPT Work and Claude web connectors cannot reach it directly. OAuth adds browser approval, not a public endpoint or relay. Claude Cowork's plugin setup is also separate from the legacy Claude Desktop configuration below.

## ChatGPT app: local MCP connection

For an MCP connection executed locally on your Mac, open the app's **Settings → MCP servers**, add a Streamable HTTP server, and enter MACE's endpoint. Leave the optional bearer-token field blank, save, and restart the connection. Then use **Authenticate** beside the saved server if that action is available in your app version. OAuth sign-in is a separate step from entering the server URL; the local HTTP dialog need not have an OAuth dropdown.

If the app does not expose an authentication action and the Codex CLI is installed on that same Mac, use the URL-only configuration and `codex mcp login` command in the next section. Use exactly the server name saved in the app. OpenAI documents shared configuration for the app, CLI, and IDE extension on the same local Codex host. That configuration does not configure hosted ChatGPT Work or every chat mode. [Official local MCP setup](https://learn.chatgpt.com/docs/extend/mcp).

The **Plugins → Add custom MCP server → Create as a plugin** form, with **Server URL** and **Tunnel** choices, is a separate plugin-registration path. Do not assume that it connects locally just because the ChatGPT app is on the same Mac. Hosted connections require a reachable endpoint or a configured tunnel, with a working OAuth path too. MACE does not yet provide that gateway. [Custom MCP plugin setup](https://developers.openai.com/api/docs/guides/custom-mcp-server), [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).

## Codex app and CLI

In the local MCP settings, add a Streamable HTTP server named `mace`, enter MACE's endpoint, and leave the bearer-token field blank. Save/restart the connection, then choose **Authenticate** if available or run the login command below. Complete MACE's browser approval and return to a new local chat.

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

## Manual bearer token alternative

Create a separate client token in **Settings & agents → Agent connections → Manual client token**, choose its capability, and copy it immediately. If the agent has a dedicated **Bearer token** field, paste the token itself there; if it takes HTTP headers instead, set `Authorization: Bearer YOUR_MACE_CLIENT_TOKEN`. The token is shown once and stored as a hash. It requires no OAuth sign-in and remains valid until revoked. Existing tokens continue to work and can be revoked alongside OAuth connections. For OpenCode's fixed-header mode, set `oauth: false`. Keep credentials in private user configuration or environment variables, outside Git.

## Verify and troubleshoot

- **Connection refused:** start MACE, verify the port, and check that the client process runs on the same machine.
- **No browser opens:** choose Authenticate or run the client's login command. Remove old manual authentication headers if switching to OAuth.
- **Only a bearer-token field is shown:** for OAuth, leave it blank and save the URL first, then authenticate the saved connection. If the field is mandatory or the app has no login action, use the client's documented URL-only configuration/login command or a manual token; do not invent a token or assume the UI supports an OAuth selector.
- **Approval expired / already used:** restart the agent's login flow; don't reuse an old approval URL or callback.
- **Only read-only is offered:** the client requested only `mace:read`. Request both scopes and authorize a new connection for write access.
- **401 / refresh rejected:** reconnect after owner revocation, expiry, or refresh-token reuse. In manual-token mode, verify the Bearer prefix and token value instead.
- **Invalid target:** use the exact endpoint from MACE Settings as the MCP URL and OAuth resource. Don't switch between localhost aliases mid-authorization.
- **401 in the browser:** pair the browser again with `mace pair`.
- **403:** check write permission, project state, and browser pairing. Unrecognized Host headers and cross-origin browser requests are rejected.
- **Tools unused:** explicitly ask the agent to use MACE, approve tool access in that client, and start a fresh session after configuration changes.
- **Synthesis provider error:** configure MACE's OpenAI settings separately; successful OAuth does not grant model API access.

Client recipes were checked against upstream documentation on 2026-10-30. Automated tests exercise MACE's HTTP/MCP OAuth contract and real browser startup/approval/revocation; they do not establish that every external client has been run against this build.
