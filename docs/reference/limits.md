# Limits

MACE bounds what it accepts so that one large input or one busy agent cannot exhaust the
computer or the model budget. A request over a limit gets `LIMIT_EXCEEDED` (or `RATE_LIMITED`)
with a message that names the limit. Where a variable is listed, set it before starting MACE:
[Configuration](configuration.md#limits).

## Sources and ingestion

| Limit | Default | Variable |
| --- | --- | --- |
| One source: file, upload, text or fetched page | 50 MiB | `MACE_MAX_INPUT_MIB` |
| Files or URLs in one batch from the app | 20 | `MACE_BATCH_ITEMS` |
| Texts in one `ingest_texts` call | 20 | — |
| PDF pages converted per document | 200 | `MACE_PDF_PAGES` |
| Time to convert one document | 300 s | `MACE_EXTRACT_SECONDS` |
| Time to fetch a URL | 60 s | `MACE_FETCH_SECONDS` |
| Redirects followed when fetching | 5 | `MACE_REDIRECTS` |
| Tokens of one source | 1,000,000, and at most the model's input budget | `MACE_SOURCE_TOKENS` |
| Source title | 1–240 characters | — |

A source larger than the model's input budget fails with `LIMIT_EXCEEDED`; split it, or choose a
model with a larger context.

## Model budgets

Budgets are set per model call in **Settings**. By default they follow the selected model's
context window and output limit.

| Budget | Value |
| --- | --- |
| Smallest input or output budget | 512 tokens |
| Existing pages sent as context with each source | 16,000 bytes reserved, up to 160,000 when the budget allows |
| Project map sent with each source (page IDs, titles, descriptions) | 48,000 bytes |
| Unknown model, OpenAI | 128,000 context, 32,000 output tokens |
| Unknown model, Anthropic | 200,000 context, 32,000 output tokens |
| Unknown model, local | 32,768 context, 8,192 output tokens |

## Agent connections

Each agent connection (a client token or an OAuth grant) has its own allowance, counted across all
projects. The owner, in the browser, is not limited.

| Limit | Default | Variable |
| --- | --- | --- |
| MCP calls per minute | 120 | `MACE_AGENT_CALLS_PER_MINUTE` |
| MCP calls in a burst | 30 | `MACE_AGENT_CALL_BURST` |
| Jobs queued, waiting or running at once | 20 | `MACE_AGENT_ACTIVE_JOBS` |
| New input stored per hour | 200 MiB | `MACE_AGENT_INPUT_MIB_PER_HOUR` |
| Page changes waiting for review at once | 50 | `MACE_AGENT_OPEN_PROPOSALS` |
| Projects in a connection's scope | 1–200, or all | — |
| Message to another agent | 8,000 characters | — |
| Messages sent per hour | 30, counted anew when MACE restarts | — |
| Unread messages in one inbox | 50 | — |
| Messages returned by one `read_messages` | 10, and 24,000 bytes of text unless a single message is longer; `more` says that others wait | — |
| Inboxes per connection | 20; after 30 days without use, one is removed when an agent next opens an inbox | — |
| Client token lifetime | 30, 90 (default) or 365 days, or never | — |

Some calls count as several: `get_context` counts one per 8,000 tokens of budget, plus one when it
spans projects; `get_graph` counts 3, or 5 with depth above 1; `get_workspace_graph` counts 3 plus
one per 1,000 nodes; `search` across projects counts 2. A refused call says how many seconds to
wait (`retry_after`).

## Pages

| Limit | Value |
| --- | --- |
| One page | 2 MiB |
| Frontmatter nesting | 32 levels of mappings and lists, the top mapping included |

A write, an agent's proposal or an import with a deeper page gets `VALIDATION_ERROR`; an import
names the page. A page stored before this limit, or written on disk, gets a file diagnostic in the
project, like other pages that fail validation, and moves skip it until it is repaired.

## Reads

| Limit | Value |
| --- | --- |
| `get_context` budget | 512–32,000 byte-v1 tokens, default 8,000 |
| Search query | 32,000 characters |
| Tag filters in one search | 20 |
| Projects in one cross-project search or context | 20 |
| Results skipped in a cross-project search (offset) | 1,000 |
| Nodes in a project graph | 5,000; depth at most 3 |

## File upload links

`create_upload` gives an agent a link for one local file.

| Rule | Value |
| --- | --- |
| Uses per link | 1 |
| Lifetime | 15 minutes |
| File size | Same as one source: 50 MiB by default (`MACE_MAX_INPUT_MIB`) |
| Unused links per connection | 20 |

An empty or oversized body leaves the link unused. Links are kept in memory only: a restart ends
them.

## Request bodies

| Endpoint | Largest body |
| --- | --- |
| `/mcp`, read-only connection | 1 MiB |
| `/mcp`, connection with `ingest`, `pages` or `vault` | about 26.8 MiB (a 20 MiB vault import as base64) |
| `/upload/<link>` | One source (50 MiB by default) |
| Sign-in and pairing endpoints | 64 KiB |
| Vault documents and vault requests | 64 MiB |
| Project import (ZIP archive) | 256 MiB, expanding to at most 512 MiB |

## Vaults

| Limit | Value |
| --- | --- |
| One document | 20 MiB |
| Fields returned to an agent at once | 1 MiB |
| Vaults | 32 |
| Owner's time to approve a request | 5 minutes |
| Agent's time to collect an approved response | 60 seconds |

## Find evidence

| Limit | Value |
| --- | --- |
| Passages per paragraph | 3, from at most 8 sources |
| Paragraph and source-block comparisons in one estimate or run | 2,000,000 |
| Source blocks compared with a paragraph beyond that | 1,000, those holding its rarest words |

A paragraph beyond the comparisons budget may miss a better passage. The estimate then says it is
partial (`capped`, `capped_paragraphs`), and the run adds a warning.

## History and retention

| Item | Kept |
| --- | --- |
| Revisions per page | 50, and at most 16 MiB in total (`MACE_PAGE_REVISIONS`, `MACE_REVISION_MIB`) |
| Audit log of agent calls | 90 days |
| Failed jobs among items waiting for the owner | 7 days, unless dismissed |
| A completed job's captured original in staging | 7 days |
| Find connections runs | The latest 20 |
| Entries in a project's change log page | 1,000 |

A version's diff in page history is compared line by line when each side has at most 5,000 lines
and the changed parts of the two sides make at most 1,000,000 line pairs. A larger change is shown
as one block: every line from the first to the last changed line, removed and added, with a note
that says so.
