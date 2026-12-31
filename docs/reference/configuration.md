# Configuration

MACE is configured in three places: command-line flags of `mace`, environment variables read at
start-up, and Settings in the app. Restart MACE after changing a flag or an environment variable.

## Commands

| Command | What it does |
| --- | --- |
| `mace serve` | Run the service: the web app at `/`, the MCP endpoint at `/mcp`. |
| `mace pair` | Print a fresh pairing code for a browser, from a running service. |
| `mace install-service` | Start MACE at login: a systemd user service on Linux, a LaunchAgent on macOS. |
| `mace --version` | Print the version. |

### `mace serve`

| Flag | Default | Meaning |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Address to listen on: `127.0.0.1` or `::1`. MACE never listens on a public interface. |
| `--port` | `7820` | Port, 1–65535. |
| `--data-dir` | see [Data directory](#data-directory) | Where MACE keeps its data. Must not be inside a Git repository. |
| `--public-origin` | none | The exact `https://` origin of a trusted private reverse proxy, such as `tailscale serve`. MACE then also accepts requests for that host, and OAuth uses it. Never use a public tunnel. See [Remote access](../guides/remote-access.md). |

### `mace pair`

| Flag | Default | Meaning |
| --- | --- | --- |
| `--data-dir` | see [Data directory](#data-directory) | The data directory of the running service. |

### `mace install-service`

| Flag | Default | Meaning |
| --- | --- | --- |
| `--data-dir` | see [Data directory](#data-directory) | The data directory the service uses. |
| `--start` | off | Enable and start the service now. |
| `--public-origin` | none | Passed to `mace serve` as `--public-origin`. |

The service files are `~/Library/LaunchAgents/local.mace.plist` on macOS and
`~/.config/systemd/user/mace.service` on Linux.

## Environment variables

### Model provider keys

An environment variable takes precedence over a key saved in Settings; Settings then shows that
the key comes from the environment.

| Variable | Used for |
| --- | --- |
| `OPENAI_API_KEY` | The OpenAI provider. |
| `ANTHROPIC_API_KEY` | The Anthropic (Claude) provider. |

The local provider (LM Studio or another OpenAI-compatible server) takes its optional key in
Settings only.

### Limits

Each value is an integer in the range shown; MACE refuses to start with a value outside it.
What each limit means: [Limits](limits.md).

| Variable | Default | Range | Limits |
| --- | --- | --- | --- |
| `MACE_MAX_INPUT_MIB` | 50 | 1–200 | Size of one source, upload or fetched page, in MiB. |
| `MACE_BATCH_ITEMS` | 20 | 1–100 | Files or URLs in one batch from the app. |
| `MACE_PDF_PAGES` | 200 | 1–1000 | PDF pages converted per document. |
| `MACE_FETCH_SECONDS` | 60 | 1–300 | Time to fetch a URL. |
| `MACE_REDIRECTS` | 5 | 0–10 | Redirects followed when fetching a URL. |
| `MACE_EXTRACT_SECONDS` | 300 | 10–900 | Time to convert one document. |
| `MACE_SOURCE_TOKENS` | 1000000 | 512–1000000 | Hard cap on one source's tokens; the model's input budget usually allows less. |
| `MACE_PAGE_REVISIONS` | 50 | 2–500 | Revisions kept per page. |
| `MACE_REVISION_MIB` | 16 | 4–256 | Total size of kept revisions per page, in MiB. |
| `MACE_AGENT_ACTIVE_JOBS` | 20 | 1–1000 | Jobs one agent connection may have queued, waiting or running. |
| `MACE_AGENT_INPUT_MIB_PER_HOUR` | 200 | 1–10000 | Input one agent connection may send per hour, in MiB. |
| `MACE_AGENT_OPEN_PROPOSALS` | 50 | 1–1000 | Page changes one agent connection may have waiting for review. |
| `MACE_AGENT_CALLS_PER_MINUTE` | 120 | 1–100000 | MCP calls per minute per agent connection. |
| `MACE_AGENT_CALL_BURST` | 30 | 5–100000 | MCP calls one agent connection may make in a burst. |

### Paths

| Variable | Effect |
| --- | --- |
| `XDG_DATA_HOME` | When set, the default data directory is `$XDG_DATA_HOME/mace`. |
| `XDG_RUNTIME_DIR`, `RUNTIME_DIRECTORY` | Where MACE puts its control socket when the data directory's path is too long for one. |

## Data directory

The default is `~/Library/Application Support/MACE` on macOS and `~/.local/share/mace` on Linux,
or `$XDG_DATA_HOME/mace` when that is set. Only one MACE process may use a data directory.

| Path | Holds |
| --- | --- |
| `projects/<project-id>/wiki/` | The project's pages, as Markdown files. |
| `projects/<project-id>/journal/`, `staging/` | In-progress publications and captured sources being processed. |
| `projects/<project-id>/project.json` | The project's name and settings. |
| `state.sqlite` | Search index, jobs, connections, OAuth grants and the audit log. |
| `settings.json` | Settings from the app (provider, model, budgets). |
| `secrets.json` | Provider API keys saved in Settings. |
| `vault/` | Encrypted document vaults. |
| `control.sock`, `control.path` | The local control socket that `mace pair` uses. |
| `service.stdout.log`, `service.stderr.log` | Service logs on macOS. On Linux, use `journalctl --user -u mace`. |

Back up the whole directory while MACE is stopped, or export projects from the app:
[Backups and upgrades](../guides/backups-and-upgrades.md).

## Settings in the app

| Setting | Values |
| --- | --- |
| Provider | `openai`, `anthropic` or `local`. |
| Model | The model ID for the chosen provider. Changing provider clears the model. |
| Local server URL | For `local`: the OpenAI-compatible endpoint. Default `http://127.0.0.1:1234/v1` (LM Studio). |
| API key | Per provider; an environment variable above overrides it. |
| Input and output budgets | Tokens per model call. Automatic by default, from the model's limits; custom values must fit the model. |
| Open vault requests | Whether a vault request from an agent opens a page on this computer's desktop. On by default. |
| Agent connections | Each connection's capabilities (`ingest`, `pages`, `vault`, `messages`), projects, direct publishing and expiry. See [Connect agents](../guides/connect-agents.md). |
