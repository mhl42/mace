<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/public/assets-ui/brand/mace-logo-light.svg">
    <img src="frontend/public/assets-ui/brand/mace-logo.svg" alt="MACE" width="420">
  </picture>
</p>

# MACE — Multi-Agent Context Engine

MACE is a local, single-user MVP for sharing context between AI agents such as Claude Code, Pi, and Codex. It gives those agents a common knowledge workspace, so you can carry context between tools without repeatedly copying it into each one. It also organizes that knowledge logically by project in a cited Markdown wiki that humans can browse, search, and edit.

MACE turns captured documents and public URLs into wiki pages, serves a browser workspace, and exposes the same project-scoped application services through MCP.

Each project has its own portable wiki: `concepts/` holds reusable pages organized by topic and connected with Markdown links, `references/` holds extracted source material, and `assets/` preserves the original captures. An `index.md` provides a navigation overview, while `log.md` records changes. Pages carry types, tags, and source citations so people and agents can find related knowledge and trace it back to the evidence.

This follows [Andrej Karpathy's LLM Wiki idea](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f): retain sources and use an LLM to build and maintain interconnected knowledge over time. MACE stores its wikis using [Open Knowledge Format (OKF) v0.2](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md), an open specification that [standardizes the LLM wiki pattern](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing) through shared Markdown and metadata conventions, making knowledge portable across tools and agents.

The implementation includes projects, protected manual edits, full-text search, bounded context packs, durable ingestion and review, OpenAI settings, revocable client tokens, portable import/export, and named encrypted document vaults with reviewed field extraction and browser approval for agent access and imports. Agent connections can be limited to selected projects. Each concept page keeps a bounded local history that records who made each change, and the owner can restore an earlier version. Source captures remain available as citation evidence. Agent context includes relevant current concepts by default, with source text available on request. Runtime knowledge, vault files, and credentials live outside this repository.

## Run locally

Linux or macOS, Python 3.11+, and Node.js 22+ are required to build from source. Python 3.14 is used in CI. OCR requires Tesseract with English language data. Linux converters require `libseccomp2`; macOS uses the built-in `/usr/bin/sandbox-exec`. See the [macOS setup guide](docs/macos-setup.md) for Apple Silicon and Intel installation, background startup, and troubleshooting.

### macOS prerequisites

Install [Homebrew](https://brew.sh/) first, then run:

```bash
brew install python@3.14 node@22 tesseract
export PATH="$(brew --prefix node@22)/bin:$PATH"
python3.14 -m venv .venv
```

### Ubuntu/Debian prerequisites

```bash
# Ubuntu/Debian system prerequisites
sudo apt-get install python3-venv tesseract-ocr tesseract-ocr-eng libseccomp2
python3 -m venv .venv
```

### Install and start (both platforms)

Run from the repository directory after creating the virtual environment above:

```bash
.venv/bin/pip install --require-hashes -r requirements.lock
.venv/bin/pip install --no-deps --no-build-isolation -e .

cd frontend
npm ci
npm run build
cd ..

.venv/bin/mace serve
```

After updating MACE, rebuild the frontend and restart the foreground process or
configured user service so both the browser assets and MCP server use the new
code. See the background-service instructions below and the [macOS restart guide](docs/macos-setup.md#background-service-optional).

Open [the local workspace](http://127.0.0.1:7820) and enter the pairing code that the service prints at startup. Reading, searching, writing, and exporting work without an OpenAI key. Configure an OpenAI key and choose a synthesis model from the dropdown in **Settings & agents** to synthesize sources. Save settings, then test the saved connection to confirm model access. The connection test makes a small billable API request.

Default data directory: `~/Library/Application Support/MACE` on macOS and `~/.local/share/mace` on Linux. Setting `$XDG_DATA_HOME` selects `$XDG_DATA_HOME/mace` on either platform. Override it with `--data-dir /absolute/path`. MACE refuses a public bind address and refuses runtime data inside a Git repository. One process may own a data directory.

```bash
.venv/bin/mace serve --host 127.0.0.1 --port 7820 --data-dir /path/to/mace-data
```

For a new pairing code, run this on the same computer and with the same data directory:

```bash
.venv/bin/mace pair --data-dir /path/to/mace-data
```

Pairing codes expire after ten minutes and work once. The code travels through an owner-only Unix socket in the data directory, so only your operating-system account can read it. Loopback access alone gives no owner session: a local process or an agent that can send HTTP requests to the port cannot manage settings, create tokens, or approve its own access. Type the code yourself and do not give it to an agent. The browser stays paired across MACE restarts, and its one-year session is renewed when the workspace opens. **Disconnect this browser** in Settings forgets it. Host, Origin, Fetch Metadata, and CSRF checks reject foreign browser requests. Agent connections also require OAuth approval or a client token, and every vault disclosure requires unlocking and explicit consent.

## Persistent background service

After building and installing into a persistent virtual environment, stop any foreground MACE process with Ctrl-C. Run the installer as your normal user (without `sudo`):

```bash
.venv/bin/python scripts/install-user-service.py --start
```

On macOS, the installer writes `~/Library/LaunchAgents/local.mace.plist` and starts MACE at login. Check it with `launchctl print "gui/$(id -u)/local.mace"`. The service stops at logout; see the [macOS guide](docs/macos-setup.md#background-service-optional) for logs, restart, and uninstall commands.

On Linux, the installer writes a user systemd unit with restart-on-failure, owner-only file creation, and a writable data directory. It does not require an open terminal. User services normally stop after logout; enable user lingering through your system administrator if the service must survive logout or start before login. For a custom data location, pass the same `--data-dir` to the service installer and foreground server. Check status with `systemctl --user status mace`; stop with `systemctl --user stop mace`.

## Connect agents

See the [client connection guide](docs/agent-connections.md) for Claude Code/Desktop, Codex, Pi, OpenCode, and other MCP clients, with configuration examples and troubleshooting. It is also available under **Settings & agents → Connection setup** in the app.

MACE supports both OAuth and manual bearer tokens. For **OAuth**, add the endpoint from **Settings & agents** (normally `http://127.0.0.1:7820/mcp`) using Streamable HTTP without a fixed bearer token. Save the server, then use the agent's Authenticate/Sign in action or login command to open MACE’s browser approval page. An unpaired browser asks for the pairing code first; pairing does not approve the connection. Review and approve read-only or read/write access. An OAuth dropdown is not required in the local HTTP dialog. No external login account or copied token is required. Revoke approved connections in Settings.

For a **manual bearer token**, create a client token in Settings. Paste the raw token into a dedicated Bearer token field, or configure this HTTP header. No OAuth sign-in is required for this method:

```text
Authorization: Bearer YOUR_CLIENT_TOKEN
```

Read-only is the default. Write-enabled clients can ingest sources and create/update cited concepts; neither permission grants administration or API-key access. OAuth access tokens expire after fifteen minutes and refresh tokens rotate. OAuth adds local browser approval; hosted chats still require a separately configured reachable endpoint. Manual tokens are displayed once. Access/refresh tokens and authorization codes are stored as hashes, and connections are checked on every MCP request. OpenAI credentials are separate.

The pinned official Python SDK is **mcp 2.3.0**. Tests cover **2026-07-28** discovery/calls and **2025-11-25** initialization/tools/resources. Each project-scoped call requires `project_id`; there is no global current project. See [the protocol and storage notes](docs/architecture.md).

## Documents and retrieval

See [adding sources and knowledge](docs/ingestion.md) for browser and MCP intake, supported source types, direct agent-written pages, import bundles, limits, and which workflow uses MACE’s OpenAI key. The same guide is available on the **Add knowledge** screen.

The tested converters cover TXT, Markdown, HTML, text PDF, scanned PDF, DOCX, PPTX including notes, XLSX, CSV, JSON, XML, EPUB in spine order, and PNG/JPEG/TIFF OCR. Extraction runs in a separate process with kernel-enforced network denial, file confinement, and CPU, time, and output limits. The converter can write only to its temporary work directory and cannot read your home directory, mounted volumes, or the MACE data directory. macOS enforces this with `sandbox-exec`. Linux uses seccomp and Landlock; a kernel without Landlock (before 5.13) still extracts, but adds a warning to the job because the file confinement is absent. Linux additionally enforces a 1.5-GiB address-space limit; macOS has no equivalent hard memory cap in this implementation. ZIP-based formats and import bundles are inflated in bounded steps, and a member that is larger than its declared size is rejected. Office formulas and macros are never executed. See [validation and limitations](docs/validation.md) for the fixture coverage and release checks.

Sources publish with their concepts after validation. Conflicts and protected pages require review. A source that changes a page with evidence from other sources also requires review, whatever the model reports, so one document cannot silently rewrite knowledge that came from another. Rejected or cancelled work leaves the wiki unchanged. Source-library replacement uploads retain the source ID and previous captures. Public URL refreshes retain older versions; identical completed content is reused. Manual edits protect concepts by default; the page toolbar can explicitly permit automatic edits again.

Context uses **byte-v1**, an offline deterministic tokenizer with one token per UTF-8 byte. The complete compact JSON result, including provenance and token-count fields, is measured. Budgets are intentionally conservative and do not represent an LLM's tokenizer. Context defaults to 8,000 tokens, caps at 32,000, and reports truncation. Normalized source and configured input budgets also use byte-v1; output usage uses provider tokens.

Limits for knowledge ingestion can be overridden before startup with `MACE_MAX_INPUT_MIB`, `MACE_BATCH_ITEMS`, `MACE_PDF_PAGES`, `MACE_FETCH_SECONDS`, `MACE_REDIRECTS`, `MACE_EXTRACT_SECONDS`, and `MACE_SOURCE_TOKENS`. Defaults are 50, 20, 200, 60, 5, 300, and 100000 respectively. Values are bounded and validated at startup. Browser upload hints and server checks use the configured values. For persistent configuration, use a systemd user-unit environment override on Linux or the LaunchAgent’s `EnvironmentVariables` dictionary on macOS, then restart the service.

## Confidential document vaults

For passports, certificates, and confidential files, use **Vault**. Create up to
32 named vaults, each with its own passphrase, recovery key, and encrypted files
and metadata. Existing single vaults appear as **Personal**. Each vault supports
**20 MiB per document**, 200 documents, and 64 MiB of encrypted data. Oversized
files warn immediately. Vault names remain visible while locked.

Imports can read PDF text or use local OCR and ask the configured OpenAI model
for fields such as passport number, name, and expiry date. Review and edit the
suggestions before encryption and saving. This optional, billable step sends
extracted document text through MACE's API to OpenAI. Turn extraction off for
manual fields and storage without a model call. Ordinary vault encryption and
unlocking need no OpenAI key.

Extraction progress, errors, and the number of fields found appear beside the
import button. Empty recognition reports an explicit failure. OCR streams images
directly to Tesseract, supporting scans above the old 8 MiB temporary-image limit
within the 20 MiB upload limit. For a safe PNG/PDF OCR check using generated samples
and no private documents or model calls, run:

```bash
.venv/bin/python scripts/check-ocr.py
```

Agents call `request_vault_access`, optionally with a `vault_name`. MACE gives
the agent no approval link. The service itself opens the approval page in your
default browser (foreground server and macOS background service; at most one page
each 10 seconds; switch it off under **Settings & agents → Vault requests**). On
other setups, open the workspace yourself and select **Vault**: the sidebar and a
banner show that a request waits. The approval asks for the selected
vault's passphrase and requires explicit consent to share fields or a file. Never
type a vault passphrase on a page that an agent opened or linked. A vault name
that does not exist is reported to you only, not to the agent. Unlock secrets stay
in the browser. `collect_vault_response` collects the
approved data once, within at most 60 seconds; requests expire after five minutes.
Specific MCP errors report failed deliveries.

A writable agent can also call `request_vault_import` with the file and fields it
has extracted itself. The browser reviews and encrypts the import into a chosen
vault; MACE makes no additional model call. The agent receives an import receipt.

Vault documents stay separate from wiki jobs, indexing, context, and project
exports. Back up each vault separately, or include them all in an operational
data-directory backup. See the [vault guide](docs/vault.md) for import examples,
recovery, limits, and security boundaries.

## Backups and portability

Export an OKF bundle for portable Markdown and captured assets, or a full project ZIP to include current project metadata. Both exports include source captures and omit page history. Imports validate paths, expansion limits, frontmatter, and archive hashes before activation. Imports receive fresh project IDs. Unknown OKF metadata/types and v0.1 content are preserved; broken links produce warnings.

For an operational backup, stop MACE and copy the **entire data directory**, including SQLite. The search index is rebuildable; jobs and hashed client records are not disposable. Project exports exclude global settings, API keys, client credentials, and in-flight jobs. Keep operational backups private.

## Development and checks

```bash
.venv/bin/pytest -q
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
cd frontend
npm run build
npx playwright install chromium
npm run test:e2e
cd ..
.venv/bin/python scripts/benchmark.py
.venv/bin/python -m build --no-isolation
```

The wheel includes the built browser assets; installed usage needs only Python, the declared dependencies, and OCR system packages. Rebuild the frontend before building the wheel. CI runs storage, API, MCP, ingestion, converter, and browser tests with a deterministic mock synthesis provider. No live-model call is part of the default checks.

- [Specification](spec.md)
- [Architecture and recovery](docs/architecture.md)
- [Encrypted vault and agent approvals](docs/vault.md)
- [Validation, support, and remaining release checks](docs/validation.md)

## License

Copyright (c) 2026 [Mostly Harmless](https://mhl42.ai). Licensed under the [MIT License](LICENSE).
