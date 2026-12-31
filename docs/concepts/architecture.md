# Architecture

MACE is one Python process: a FastAPI application that serves the React UI, the owner's HTTP API, and an MCP server built with the official MCP Python SDK. It stores knowledge as Markdown files and everything else in one SQLite database. There is no separate database server, queue or vector store.

```mermaid
flowchart LR
  B[Browser UI] -->|/api, paired session| SV[Service]
  AG[Agents] -->|/mcp, OAuth or token| SV
  UP[Agent uploads] -->|/upload/<link>| SV
  WK[Waiting chats] -->|/inbox/<token>| SV
  SV --> ST[Store: Markdown + SQLite index]
  SV --> JB[Job worker]
  JB --> CV[Sandboxed converter]
  JB --> PR[Model provider]
  JB --> ST
```

## Components

| Module | Role |
| --- | --- |
| `api.py` | The FastAPI app, its routes, and the **Boundary** middleware: Host/Origin checks, authentication, body limits and security headers for every request. |
| `mcp_server.py`, `mcp_schemas.py` | The MCP tools, their descriptions and output schemas. |
| `service.py` | One entry point for every operation from HTTP or MCP: checks capability and project scope, rate-limits agents, writes the audit log, and turns agent writes into proposals. |
| `store.py`, `okf.py` | Projects and pages: reading, validation, publication, the search index and page history. |
| `jobs.py`, `synthesis.py` | The ingestion pipeline, proposals and reviews. |
| `extract.py`, `xmltext.py`, `fetch.py` | Document conversion (in a sandboxed subprocess) and URL capture. |
| `provider.py`, `anthropic_provider.py`, `budgets.py` | The OpenAI, Anthropic and local model clients, and their input and output budgets. |
| `auth.py`, `oauth.py` | Owner pairing and sessions, agent connections, the OAuth authorization server. |
| `workspace.py` | Everything that spans projects: connections, conflicts, topics, cross-project search. |
| `vault.py` | Encrypted vaults and agent access requests. |
| `messages.py` | Inboxes and messages between agents. |
| `schedule.py` | Scheduled upkeep. |

HTTP and MCP share the same `Service` and `Store`, so there is one write path and one set of rules for both.

## Storage

```text
<data-dir>/
  settings.json              model and budgets
  secrets.json               saved provider keys (mode 0600)
  state.sqlite               jobs, connections, OAuth grants, sessions, audit log, page history, search index
  control.sock               owner-only socket for `mace pair`
  vault/<id>.json            encrypted vaults
  projects/<uuid>/
    project.json
    wiki/                    the OKF bundle: index, log, concepts/, references/, assets/
    journal/                 publications in progress
    staging/<job-id>/        a job's capture, extraction and model reply
```

Markdown files and captured sources are the source of truth. In SQLite, the search index (FTS5), link graph and page cache are derived and rebuilt from the files; jobs, connections, grants, sessions, the audit log and page history are operational records that need backing up. The data directory is mode 0700, and files are written atomically with mode 0600. A file lock stops a second MACE process from using the same directory.

The default data directory is `~/Library/Application Support/MACE` on macOS and `~/.local/share/mace` on Linux.

## Publishing a change

Every change, whether from you, an agent, synthesis or an import, is published the same way, under a per-project lock:

1. Re-read the affected pages and check their revisions (a SHA-256 of the exact bytes) and protection. A stale revision is a conflict, never a silent overwrite.
2. Build the new pages, source captures, indexes and log entry.
3. Write and fsync a **journal** with the before and after images. This is the commit point.
4. Replace the files atomically.
5. Update the search index and page history in one database transaction, then delete the journal.

If MACE stops after the commit point, it replays the journal at startup before serving the project, so readers never see half a change. A journal that can't be replayed is set aside with a diagnostic rather than blocking every later start.

MACE also scans the files at startup and every five seconds, so edits made with another editor are indexed. Those editors don't take MACE's locks: if one writes a page while MACE is publishing it, MACE keeps the outside copy aside for you to reconcile.

## Jobs

A job moves through `queued → capturing → extracting → synthesizing → validating → publishing → completed`, or ends `failed`, `cancelled` or `needs_review`. A job **waits** when its proposal touches a page that another proposal holds in review: each page has at most one pending change. When that review is resolved, the waiting job is synthesized again against the new pages, and several jobs waiting on the same page run as one synthesis when they fit the model's budget.

Each stage's output (the capture, the extracted text, the model's reply) is saved in the job's staging folder, so a restart resumes without paying for the model call again. When a call's outcome is unknown after a crash, MACE says that a retry may be charged again. One synthesis runs per project and two at most across the service.

Synthesis input and output budgets follow the selected model's published limits, and you can lower them in Settings. A source larger than the input budget is refused with a clear error rather than cut silently.

## Requests and authentication

The **Boundary** middleware runs before any route:

- `/api/*`: owner only. Needs the paired browser's session cookie, and a CSRF header for changes.
- `/mcp`: agents. Needs a bearer token, either an OAuth access token or a client token, which maps to a **principal**: the connection's ID, capabilities and project scope.
- `/upload/<link>`: the one-time link is the credential; the file is queued as the connection that made the link.
- `/inbox/<token>`: the wake address of one chat is the credential. It answers only whether a message waits, after at most 10 seconds.
- OAuth endpoints (`/authorize`, `/token`, `/register`, `/revoke`) and metadata, per the MCP authorization spec.

Each path has its own body limit, checked before the body is read. The principal is resolved again on every request, so a revoked connection or a narrowed scope applies at once.

## Retrieval

Search uses SQLite FTS5 with title and tag weighting and deterministic ranking. `get_context` builds a context pack within a token budget: the best matching pages, expanded along links, with citations kept and sections cut whole. Draft and out-of-date pages are left out unless asked for, and an out-of-date page points to its replacement. Captured source text is never mixed into context unless an agent asks for that source.

## Limits

Inputs are capped at 50 MiB each, 20 per batch, 200 PDF pages, and five minutes of conversion; URL fetches at 60 seconds and five redirects. Most limits can be changed with `MACE_*` environment variables. See [Limits](../reference/limits.md).

## Design record

[spec.md](../../spec.md) holds the full design: the storage contract, the pipeline, the MCP contract, durability and security, with the decisions and their dates. [Teams and hosting](teams-and-hosting.md) describes the planned server setup for v1.
