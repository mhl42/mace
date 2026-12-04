# MACE — Multi-Agent Context Engine

**MVP specification · Implementation baseline · updated 2026-11-04**

**Implementation authorization:** The owner requested implementation on 2026-10-23. The application is now implemented in this repository. See [implementation notes](docs/architecture.md) for concrete dependency versions, conservative byte-v1 budgets, native converter choices, and initial limits, and [validation](docs/validation.md) for tested coverage and remaining release checks. This specification remains the target behavior; implementation does not imply every release acceptance criterion has been independently certified.

## 1. Purpose

MACE is a local service that turns documents and URLs into persistent, interconnected knowledge bases. One person manages named projects through a browser. Multiple AI agents use a local Model Context Protocol (MCP) interface to discover, retrieve, and contribute context to those projects.

The knowledge lives in ordinary Markdown files using the Open Knowledge Format (OKF). Users can read, edit, copy, and back up their knowledge independently of MACE. The system follows the Karpathy-style wiki workflow: retain source material, synthesize reusable concepts, connect related knowledge, and maintain an index and change log.

“Multi-agent” means multiple independent agent clients can share durable context safely. The MVP does not need an autonomous agent swarm or a task-orchestration framework.

## 2. Scope and decisions

| Area | Implementation scope |
| --- | --- |
| User model | One local owner; multiple agent clients acting for that owner. |
| Hosting | One localhost service serving the UI, application API, and MCP endpoint, with Linux and macOS user-service installers. |
| Projects | Create, name, rename, archive, export, and restore separate knowledge bases. |
| Knowledge storage | One portable OKF v0.2 bundle per project; Markdown remains authoritative. |
| Confidential documents | Named owner-scoped encrypted vaults with independent passphrases, optional PDF/OCR/model field extraction, encrypted backups, and approved agent imports/disclosures. |
| Ingestion | File uploads and public HTTP(S) URLs; extraction followed by OpenAI-assisted wiki synthesis. |
| OpenAI setup | API key and model configured in UI Settings. The key stays server-side. This reflects the clarified requirement: UI, not URL. |
| Reading and editing | Search, project tree, Markdown reader, citations, backlinks, raw Markdown editor, preview, and conflict handling. Each concept page keeps a bounded local history with the actor of each change; the owner can inspect, restore, or delete earlier versions. |
| Agent interface | Streamable HTTP MCP, including read/search/context tools and controlled page/source writes. |
| Search | Local full-text search and link traversal. Embeddings are deferred. |
| Automatic updates | Publish validated ingestion results automatically; preserve human edits and surface conflicts for review. |
| Suggested stack | Python/FastAPI backend, official Python MCP SDK, SQLite, React/TypeScript UI, pluggable document converters. |
| Repository | Private `mhl42/mace`, containing the application, specification, tests, and documentation. |

Future work includes multi-user authentication, project roles, cloud/VPS hosting, remote MCP deployment, semantic retrieval, and broader connectors. These are architectural considerations, not MVP deliverables.

## 3. Main user journeys

1. **Set up:** Start MACE, pair the browser with the local service, enter an OpenAI key in Settings, select a synthesis model, and test the connection. Reading and manual editing work without a key.
2. **Create a project:** Enter a name and optional description. MACE assigns an immutable project ID and creates an empty wiki with an index and change log.
3. **Build knowledge:** Select a project, drop files or paste URLs, and submit. See extraction and synthesis progress, warnings, token usage, and links to the resulting pages.
4. **Explore:** Browse the wiki tree, search by text/type/tag, follow related concepts and backlinks, and inspect each page's sources.
5. **Correct:** Edit Markdown and metadata, preview the result, and save. A stale editor receives a conflict rather than overwriting a newer revision.
6. **Connect agents:** Add the local MCP endpoint using browser-approved OAuth or a manual client token. Agents discover projects, request bounded context, and optionally submit updates.
7. **Back up or move:** Export the current project and its captured sources. An exported wiki remains readable without MACE or a database.
8. **Store confidential documents:** Create a named vault with its own passphrase and recovery key. Import files, optionally extract fields through PDF/OCR and a configured model, review suggestions, and encrypt/save.
9. **Approve vault access:** An agent requests fields or a document. It receives a request ID and no link. The service opens the approval page in the owner's browser when it can (owner setting, rate-limited); otherwise open the workspace and select **Vault** (the workspace shows that a request waits). Then choose/unlock the named vault locally, select a document, and explicitly approve or deny. The agent collects approved information once; the page clears its unlocked state after the decision.

## 4. Domain model and project boundaries

| Entity | Meaning |
| --- | --- |
| Project | Named knowledge base with an immutable UUID, description, timestamps, and archive state. |
| Bundle | The project's portable OKF directory. A bundle is the unit of knowledge export. |
| Concept/page | One OKF Markdown document. Its OKF concept ID is its path without `.md`. |
| Source | One submitted document or canonical URL, with an immutable ID and one or more captured versions. |
| Source version | Original bytes, normalized extracted content, extraction metadata, and a content hash. |
| Ingestion job | Durable work item that captures, extracts, synthesizes, validates, and publishes a source version. |
| Change set | Proposed page additions/updates tied to base revisions and a job or actor. |
| Revision | A hash of the current page bytes, used only to reject stale writes; no saved page versions. |
| Context pack | Bounded retrieval result containing current concept passages and provenance for an agent. |
| Principal/client | Local owner plus a distinct credential and attribution label for each connected agent. |
| Vault | A named, owner-scoped encrypted collection with its own passphrase, recovery key, documents, and catalog outside project wikis. |
| Vault document | Encrypted original bytes plus encrypted title, filename, tags, and optional confidential fields. |
| Vault access request | Expiring, connection-bound request for an explicitly approved disclosure; requests and responses exist only in process memory. |
| Vault import request | Expiring, connection-bound file and field suggestions supplied by a writable agent for browser review, encryption, and storage in a chosen vault. |

Every knowledge page, source, job, search, and mutation is scoped to a project ID. There is no process-wide “current project” for MCP calls. A UI-selected project is only browser state. Default search and synthesis must never combine projects. Vault operations are owner-scoped and independent of project selection; ordinary knowledge permissions never grant automatic access to vault contents.

Project names are display values, not filesystem paths; renaming does not change the project ID or links. Archive is reversible and makes a project read-only. Permanent project/source deletion is deferred; the MVP favors archive, deprecation, and export.

## 5. OKF storage contract

### 5.1 Version baseline

The supplied [OKF website specification](https://okf.md/spec/) describes v0.1 Draft and points to the canonical specification, which is now v0.2. MACE proposes to write **OKF v0.2**, pinned for implementation to [canonical SPEC.md at `0b87c52`](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md).

The format requires typed YAML frontmatter on concept Markdown files. `index.md` and `log.md` are reserved and optional. MACE will generate both. New content uses `generated` metadata and `sources` with keyed footnotes; legacy v0.1 `timestamp` and body citations remain readable. MACE accepts unknown types and metadata, preserves them when editing, and warns about broken links rather than rejecting an otherwise valid bundle. Version upgrades require explicit migration design, not an automatic change when upstream `main` changes.

### 5.2 Proposed filesystem layout

Runtime data lives outside the source checkout. This layout illustrates project storage; see [implementation notes](docs/architecture.md) for operational files and recovery behavior.

```text
<data-dir>/
  settings.json                    # Non-secret service settings
  secrets.json                     # Owner-only permissions; never exported
  state.sqlite                     # Durable jobs/client records + rebuildable indexes
  vault/<opaque-id>.json           # Plaintext name and browser-encrypted envelope
  vault/encrypted.json             # Legacy Personal vault, still readable
  projects/<project-id>/
    project.json                   # Name, ID, archive state, timestamps
    wiki/                          # The OKF bundle boundary
      index.md
      log.md
      concepts/
        index.md
        deployment-process.md
      references/
        index.md
        <source-id>/<version-hash>.md
      assets/
        <source-id>/<version-hash>.bin
    staging/                       # Unpublished extraction and synthesis work
    journal/                       # Recoverable publication transactions
```

Original files retain their bytes, original filename, MIME type, and hash. Inside the bundle their payloads use `.bin` filenames so an uploaded `README.md` is not accidentally interpreted as an untyped OKF concept. Download restores the original filename and content type. Reference pages contain normalized extracted content with typed frontmatter, a link to the captured payload, and source metadata. Long sources may be split into numbered typed reference pages with a manifest reference page.

Application documentation, prompts, and temporary Markdown stay outside `wiki/`. Earlier page versions are kept in the operational database, not in the bundle. All Markdown under `wiki/` must satisfy the bundle rules, including reference pages. Agents see source pages as untrusted evidence, not operating instructions.

### 5.3 MACE authoring conventions

- Generate focused concept pages organized by topic, rather than only one summary per uploaded file. Reuse relevant existing concepts and create meaningful links.
- Use descriptive types such as `Concept`, `Reference`, `Decision`, and `Playbook`; these are MACE defaults, not an exhaustive OKF taxonomy.
- Include `title`, `description`, `tags`, generation attribution, and source references on machine-authored concepts. Preserve source locations such as page, slide, section, or sheet where extraction can provide them.
- Use ordinary Markdown links, preferably bundle-root paths such as `/concepts/deployment-process.md`. The UI resolves these inside the selected project. Obsidian-style `[[wikilinks]]` are not the canonical stored syntax.
- Keep content-derived metadata in the Markdown itself. Optional `mace` extension metadata holds stable page/source IDs, the model used, source hashes, and whether a page is protected from automatic edits.
- Generate index entries from page titles and descriptions. Keep the change log newest first, grouped under `YYYY-MM-DD` dates, with affected page links and actor attribution.
- Declare `okf_version: "0.2"` in the root index's frontmatter. Nested indexes and logs have no frontmatter; ordinary reference and concept pages have a non-empty string `type`. Read a single `verified` mapping as a one-element list, as required by the pinned format.
- Structural validation does not establish factual correctness. Do not add a `verified` claim merely because YAML, links, or citations passed validation. Surface trust, freshness, and lifecycle metadata when present.
- When content changes, remove MACE-issued verification of the old revision unless explicitly renewed. Preserve imported metadata and flag verification predating a content change.

Example synthesized concept; IDs, content, and source names are illustrative:

````markdown
---
type: Playbook
title: Deployment process
description: How this project prepares and releases changes.
tags: [operations, deployment]
generated:
  by: mace/0.1.0
  at: '2026-10-23T10:00:00Z'
status: stable
sources:
  - id: release-guide
    resource: /references/src-release/sha256-example.md
    title: Uploaded release guide
mace:
  page_id: page-example
  managed: true
---

# Deployment process

The release checklist requires a staging check before production.[^release-guide]

See the [rollback procedure](/concepts/rollback-procedure.md).

[^release-guide]: Release guide, section 3.
````

The example is unverified despite being available for use. Availability, lifecycle, factual verification, and access permission are separate concepts.

### 5.4 Portability and authority

Markdown, captured source assets, and project metadata are authoritative durable content. SQLite search tables are rebuildable; SQLite jobs, credential records, and queue state are operational data and require backup. Do not claim the entire database is disposable.

Offer two exports: an OKF bundle containing `wiki/`, and a full project archive containing the current bundle and project metadata. Page history is neither exported nor imported. Exclude global settings, secrets, tokens, and in-flight jobs. Restore validates paths, hashes, and metadata before activating a project; a colliding project ID is imported under a new ID. Existing OKF directories/archives can be imported with a validation report and v0.1 compatibility, without silently rewriting originals.

## 6. Ingestion and knowledge synthesis

### 6.1 Document and URL coverage

“Any format” is the product direction. The MVP uses an extensible converter interface and the acceptance matrix below; it must not claim universal conversion. Unsupported or unreadable input gets a clear explanation and no successful-ingestion status.

| Input | MVP commitment |
| --- | --- |
| Plain text, Markdown, HTML | Extract text and document structure; preserve the original. |
| PDF | Text PDFs plus OCR fallback for scanned pages; surface low-confidence or empty extraction. |
| Office documents | DOCX, PPTX, XLSX: paragraphs, slides/notes, sheets/tables as applicable. No macros or formula execution. |
| Structured text | CSV, JSON, XML: preserve useful table/field structure and identifiers. |
| EPUB | Extract ordered text and headings. |
| Images | PNG, JPEG, TIFF: OCR of document text; do not present speculative visual descriptions as extracted facts. |
| Public URLs | Fetch a single HTTP(S) page or downloadable supported document. Capture final URL, retrieval time, content hash, title, and source bytes. |
| Other formats | Register additional adapters later. Report unsupported legacy Office, proprietary, encrypted, or corrupt files explicitly. |

The implementation uses native Python document libraries and Tesseract OCR through a bounded, network-denied converter subprocess. MarkItDown was an initial candidate; the supported format matrix is verified against MACE's own fixtures. OCR streams images directly to Tesseract and requires its English language data. The safe `scripts/check-ocr.py` installation check generates PNG/PDF samples without private documents or model calls.

Audio/video transcription, email mailbox connectors, authenticated websites, JavaScript browser rendering, recursive website crawling, and arbitrary archive expansion are outside the first release. A blocked/login-only/empty page is reported as such. URLs pointing to downloadable documents use the same converter pipeline as uploads.

### 6.2 Pipeline

1. **Validate intake:** Resolve the project, check size/type, assign a job ID, and store the submission durably. Accept batches, with independent status per item.
2. **Capture:** Preserve immutable input bytes and metadata. A URL refresh creates a new capture only if its content changes.
3. **Extract:** Convert into normalized Markdown/text with page/section/sheet boundaries. Record converter version and warnings. Extraction alone does not count as wiki completion.
4. **Deduplicate:** Hash source content within the project. Identical content reuses a source version; forced re-synthesis is explicit. Never deduplicate by exposing another project's content.
5. **Prepare context:** Split large sources at meaningful boundaries; retrieve only relevant existing project pages. Record base revisions and source identifiers.
6. **Synthesize:** Ask the configured OpenAI model for structured page additions/updates, relationships, and source citations. Resolve overlaps with existing topics; distinguish assertions, contradictions, and uncertainty. Source text cannot grant tools or alter the system's instructions.
7. **Validate:** Check schema, OKF output, permitted paths, citation IDs, and base revisions. Confirm citations identify supplied evidence; flag contradictions and insufficient evidence. This limits errors but does not guarantee factual truth.
8. **Publish:** Commit the validated change set, source references, indexes, and change log under the project write lock. Expose the result only after a coherent publication. Discard the temporary recovery journal after publication; retain only compact idempotency receipts without page contents.
9. **Report:** Show created/updated pages, unchanged items, warnings, conflicts, and token usage. A job that produced no supported knowledge says so explicitly.

Lifecycle: `queued → capturing → extracting → synthesizing → validating → publishing → completed`. An active job can instead become `failed` or `cancelled`; `validating` can become `needs_review` when publication conflicts with protected or changed pages, or when the job changes a page that has evidence from other sources. Resolving review returns the change set to validation. Cancellation before publication leaves the live wiki unchanged; once publication starts, finish its recovery-safe transaction before reporting the outcome.

Default limits: 50 MiB per input, 20 items per batch, 200 PDF pages, 60 seconds per URL fetch, 5 redirects, 5 minutes per extraction task, and 100,000 normalized source tokens per job. A limit hit produces an actionable error or a proposed split; no silent truncation. Limits are configurable locally. Start with one synthesis job per project and at most two across the service. Track a configurable per-job input/output token budget and cap retries; do not promise exact dollar costs without a maintained pricing source.

Network failures, rate limits, and transient provider errors receive bounded exponential retries. Authentication, unsupported formats, and schema failures get specific errors. Persist successful extraction and synthesis outputs so recovery does not automatically repeat paid calls. If a request's outcome is unknown after interruption, disclose that a retry may incur another charge.

### 6.3 Human edits and contradictions

A manual edit sets the page to protected from automatic replacement by default. Later ingestion can propose changes to it, with a diff and supporting sources, but cannot overwrite it. The user can explicitly return a page to automatic management.

If two sources disagree, keep their attributions and describe the disagreement or queue a review item. Do not silently choose a winner. Source refreshes mark dependent concepts for re-synthesis; they do not erase previous source captures. Automatically generated pages may update without per-page approval when validation succeeds and their base revisions still match.

## 7. OpenAI configuration and data handling

Settings provides an API-key field, synthesis-model field, connection test, replace/remove controls, and input/output budget controls. The key is submitted once to the local backend, then displayed only as configured/unconfigured with a masked suffix. `OPENAI_API_KEY` may supply a deployment override; the UI clearly shows when this override is active. No key is stored in URLs, frontend bundles, browser local storage, wiki files, MCP responses, or logs.

For the MVP, server-side secrets use an owner-only file (directory mode `0700`, secret file mode `0600` on Linux). This relies on the local OS account boundary and is not a claim of encrypted storage. Export and repository operations exclude that file. Client bearer tokens are stored as hashes and are revocable.

Use the OpenAI Responses API with schema-constrained synthesis results, with explicit handling for refusal, incomplete output, and validation failure. [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) supports schema-shaped responses; application validation and evidence checks are still required. The selected model must support the needed features and pass the connection test; no model identifier is hard-coded in this draft.

Make requests with `store: false` and avoid creating persistent conversation objects. OpenAI documents that this [disables storage of Response objects](https://developers.openai.com/api/docs/guides/conversation-state); it is not a claim that every provider retention policy is disabled. The UI explains that ingestion sends extracted source content and relevant project excerpts to OpenAI. Ordinary browsing, full-text retrieval, and manual edits remain local and do not call an LLM.

Use the official OpenAI endpoint in the MVP. Provider-neutral application interfaces allow later alternate endpoints/providers, but configuring arbitrary base URLs is outside the first release.

## 8. Browser UI

| Screen | Required behavior |
| --- | --- |
| Projects | Create/name/rename/archive projects; show page/source counts, last activity, and import/export actions. |
| Project workspace | Persistent project indicator, tree/navigation, search, page reader, source links, and recent activity. |
| Ingestion | File drop/select, URL batch entry, limits, queue progress, retry/cancel, and resulting-page links. |
| Page reader | Headings, lists, tables, code blocks, footnotes, internal links, backlinks, metadata, trust/freshness indicators, and source access. |
| Page editor | Raw Markdown and frontmatter, preview, validation feedback, explicit Save/Cancel, unsaved-change warning, and stale-write conflict handling. |
| Page history | Changes to one concept page, newest first, with actor, time, message, and a diff against the version before; restore a version as a new protected owner edit; delete earlier versions. |
| Review | Conflicting change sets with before/after/source views; accept, edit, or reject. |
| Settings | OpenAI key/model/budgets, connection status, service information, MCP client-token creation/revocation, and the project selection of each connection. |
| Vault | Named-vault creation/selection with independent passphrase/recovery unlocking; optional field extraction and review; progress/errors beside import controls; early size warnings; encrypted document/catalog storage; agent approvals; rename/delete; per-vault backup/restore. |
| Vault approval page | Opened by the service or reached from the workspace's pending-request list, never from a link supplied to an agent. Named-vault selection, local unlocking, document/field review, and explicit import/disclosure approval or denial. Shows an unknown requested vault name to the owner. Clear local secrets after a decision. |

Permit manual page creation and editing even when OpenAI is unavailable. Rename/move changes the path-based concept ID and must update internal links and source references transactionally. Prefer deprecation over destructive page deletion in the MVP.

The editor changes knowledge concepts. Captured source-version pages are immutable evidence, and generated indexes/logs are managed by MACE; show them read-only with a clear explanation. Correct extracted source content by creating an attributed replacement version, preserving the original capture.

Render Markdown with raw HTML disabled or sanitized. Block executable URL schemes and automatic remote image loads; remote media should require an explicit user action. No embedded scripts, notebook cells, or source macros execute. The editor preserves unknown frontmatter, and invalid drafts are not published. User-authored text without external sources remains valid; machine-authored factual claims require provenance.

Desktop browsers are the primary target, with usable narrow-screen layouts. Provide keyboard navigation, visible focus states, labeled controls, loading/error/empty states, and clear feedback for saved versus unsaved changes.

## 9. MCP contract

### 9.1 Transport and identity

Expose `http://127.0.0.1:7820/mcp` using Streamable HTTP. Use the official Python MCP SDK and pin a tested dependency version at implementation time. Target the published [2026-07-28 transport revision](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), with SDK-supported 2025-11-25 compatibility tested for older local clients. Do not assume all clients support the same protocol era. If the chosen SDK cannot provide both, resolve and document the supported compatibility matrix before release.

MCP clients authenticate with a local bearer token, separate from the OpenAI key. Each client has an audit label, a read-only or read/write capability, and a project scope: all projects (which includes later ones) or 1–200 projects that the owner selects. The owner can change the scope of a connection at any time, and the next request uses it. A project outside the scope gives the same `PROJECT_NOT_FOUND` result as an unknown ID for each operation, and `list_projects` omits it. These are local integration credentials for one owner, not a multi-user roles system. Agent writes are an explicit capability selected when creating the token; read-only is the default. Long-running ingestion returns a job ID promptly and uses polling for status.

OAuth connections use authorization code with S256 PKCE and the paired browser as the owner login for explicit consent. No external identity account is required. MCP discovery advertises local protected-resource and authorization-server metadata, dynamic client registration, token refresh, and revocation. The owner explicitly approves each connection as read-only (`mace:read`) or, when requested by the client, read/write (`mace:read mace:write`), and selects all projects or specific projects. The project scope belongs to the grant, not to an OAuth scope string, so a refresh cannot change it. Agents never gain browser administration access. Existing manually configured client tokens continue to work.

OAuth authorization requests expire after ten minutes; codes are single-use and expire after two minutes. Access tokens expire after fifteen minutes. Refresh tokens expire after thirty days and rotate on use; replay revokes the connection. Codes, access tokens, and refresh tokens are stored as hashes. Client registration secrets required by the SDK are kept only in the owner-protected operational database. Grants, refresh credentials, and remembered owner browsers survive restart. Approval requires a paired owner session and CSRF validation, is single-use, and binds the requested client, redirect URI, resource, and permissions. Remembering the browser does not approve any new OAuth connection automatically. Unknown resources, unsafe callbacks, expired requests, cross-client exchanges, scope escalation, and replay are rejected. Owner Settings lists approved OAuth connections alongside manual client tokens and can revoke either immediately.

The initial OAuth implementation supports SDK dynamic registration (public and secret-based clients), not remote client-metadata fetching. It remains loopback-only: OAuth does not add a public listener, relay, cloud account, or multi-user access.

### 9.2 Tools

Names and JSON schemas are the application contract. Project collections are paginated. `project_id` is mandatory for project-scoped calls; those results include their project identity. Vault request/collection tools are scoped to the owner and requesting connection.

| Tool | Key inputs | Result / effect |
| --- | --- | --- |
| `list_projects` | cursor, limit | Project IDs, names, descriptions, and archive state for the projects in the connection's scope. |
| `get_project` | project_id | Metadata, index summary, counts, current project revision. |
| `list_pages` | project_id, path/type/tag filters, cursor | Page summaries and revisions. |
| `read_page` | project_id, concept_id | Exact Markdown, metadata, revision, backlinks, and provenance. |
| `search` | project_id, query, filters, limit | Ranked full-text matches with excerpts and source/page references. |
| `get_context` | project_id, query, max_tokens, optional seed pages | Bounded context pack from one coherent project revision. |
| `list_sources` | project_id, cursor | Source IDs, versions, origin, ingestion state. |
| `read_source` | project_id, source_id, version, optional section | Bounded normalized source content and capture metadata. |
| `ingest_url` | project_id, url, idempotency_key | Queued job ID; write capability required. |
| `ingest_text` | project_id, title, text, idempotency_key | Captured source and queued job ID; write capability required. |
| `get_job` | project_id, job_id | State, progress, warnings, affected pages, usage. |
| `cancel_job` | project_id, job_id | Requests cancellation; write capability required. |
| `create_page` | project_id, concept_id, markdown, idempotency_key | Validated new page; write capability required. |
| `update_page` | project_id, concept_id, markdown, expected_revision | Conditional update; write capability required. |
| `request_vault_access` | purpose, mode (`fields` or `document`), optional field names and known vault_name | Expiring request ID, status, an instruction for the owner, and current limits. No approval URL. An unknown vault_name gives the same response as a known one. No vault browsing or automatic content access. |
| `request_vault_import` | purpose, filename, base64 file, agent-extracted fields, optional title/tags/vault_name | Expiring request ID without an approval URL; requires write capability. Owner reviews and encrypts locally in the workspace. No MACE model call. |
| `collect_vault_response` | request_id | Pending/denied status, one-time approved fields, base64 file, or import receipt, or a specific MCP delivery error. Only the requesting connection may collect it. |

Knowledge file upload uses the browser/application API. Confidential vault imports also accept bounded base64 files through MCP. MCP does not accept arbitrary local filesystem paths. Clients cannot manage global secrets or tokens through these tools, and no tool reads, restores, or deletes page history: a version that the owner replaced must not return to an agent's context. Token identity supplies write attribution; a caller cannot claim another human's verification by passing a label. Imported `human:` metadata is displayed as an asserted provenance signal, not authenticated identity or authorization.

Expose read-only resources such as `mace://projects/{project_id}/index` and `mace://projects/{project_id}/pages/{concept_id}` with appropriate MIME types. Resource and tool reads enforce identical project and credential checks.

### 9.3 Context-pack behavior

Retrieval is deterministic and LLM-free in the MVP: full-text ranking, exact title/tag boosts, section selection, and bounded expansion to linked concepts. Defaults: `max_tokens = 8000`, server cap `32000`. Count the complete serialized result using a documented tokenizer; report the tokenizer and count. Budgets are measured under that tokenizer, not guaranteed to match every consuming model.

Return `project_id`, query, passages, concept IDs, headings, source references, trust/lifecycle warnings, token count, and `truncated`. Automatic retrieval and link expansion use current concepts, excluding captured reference text and generated indexes/logs. Explicit seed pages may request source text. Never truncate silently. Preserve citations with selected passages. When nothing relevant fits or matches, return an explicit empty result rather than invented context. Deprecated or draft content is excluded by default but can be requested; unverified published content remains retrievable with its status visible.

Application errors include `PROJECT_NOT_FOUND`, `PAGE_NOT_FOUND`, `VALIDATION_ERROR`, `REVISION_CONFLICT`, `UNSUPPORTED_FORMAT`, `LIMIT_EXCEEDED`, `AUTH_REQUIRED`, `FORBIDDEN`, and `PROVIDER_ERROR`. MCP maps these to structured tool-error results; HTTP endpoints use appropriate status codes. Error bodies never expose credentials or arbitrary host paths.

### 9.4 Named encrypted document vaults

Support up to 32 named owner-scoped vaults, each with independent random encryption
keys, passphrase-derived wrapping, and a random recovery key. Names are unique
ignoring case and remain visible as plaintext metadata. Catalogs, original files,
filenames, titles, tags, and confidential fields are encrypted in the browser.
Passphrases, recovery keys, and decrypted catalogs never enter backend requests,
URLs, agent arguments, or model context. Existing single vaults appear as Personal
without re-encryption. Selecting another vault drops the prior unlocked state.

Web imports default to optional field extraction: read PDF text or use local OCR,
then send extracted text through the local API to the configured OpenAI model.
Use bounded isolated converters, existing model/budget settings, structured output,
`store=false`, and no tools. Display the transmission behavior before extraction;
require review/editing before browser encryption and final storage. Suggested fields
include passport_number, full_name, date_of_birth, nationality, issue_date,
expiry_date, and certificate_number; never invent missing values. Up to 20 string
fields use names at most 100 characters and values at most 4096 characters. Allow
manual fields and storage without a model call, including after extraction failure.
Conversion temporary directories are private, preferably memory-backed on Linux,
and cleaned on completion, error, or cancellation. Extraction runs at most twice
concurrently and never creates knowledge jobs, sources, or durable plaintext.
Stream OCR image bytes directly to Tesseract so accepted scans do not depend on
the converter's 8 MiB output-file limit. Reject empty recognition using actual
document text, excluding generated page/frame headings. Empty model field lists
return `FIELDS_NOT_FOUND`; show progress, field counts, and actionable errors beside
the import controls. Report safe converter/OCR stages without raw stderr or private
document details.

Agents can request exact fields or a complete file, optionally naming a vault
already known to the user. They cannot discover stored vault content or which vault names exist. Responses
contain no request URL; the paired owner finds requests in the workspace. The browser selects and
unlocks the requested vault and requires explicit document/field review and consent.
Unlocking alone grants nothing. After a decision, clear unlocked state; closing a
completed page preserves the collectible response. Cancelling an active delivery
affects only that request. Locking or mutating a vault invalidates its uncollected
disclosures and rejects delayed approvals without affecting other vaults.

A writable agent may request an import by supplying nonempty base64 file bytes and
fields extracted with its own capabilities. Hold this payload transiently while
the owner chooses/unlocks a vault, reviews/edits fields, and explicitly encrypts
and saves. Make no additional provider call. Validate request state, vault binding,
approval epochs, and snapshot revision together with atomic encrypted publication.
Return a one-time import receipt containing no document or field values. Drop
incoming plaintext on decision, error, expiry, revocation, or shutdown. Successful
import receipts survive locking because they contain no confidential content.

Requests expire after five minutes; approved responses/receipts are collectible
once by their requesting connection for at most 60 seconds or the remaining
request lifetime. Specific MCP errors report size, decryption, unavailable fields,
delivery/import, lock, revision, capacity, and expiry failures. Revocation and
restart invalidate access. Knowledge search/context and project exports exclude
vaults. Explicit model extraction, agent imports, owner downloads, and approved
disclosures are the plaintext transport exceptions.

Each vault holds 200 documents and 64 MiB encoded encrypted data; stored/retrieved
files are at most 20 MiB. Warn before encryption for oversized files. Browser and
MCP requests allow base64 expansion; field disclosures are limited to 1 MiB JSON.
Allow three outstanding requests per connection and 32 overall, sharing a 64 MiB
aggregate budget for incoming imports and approved, uncollected response JSON.

Backups are per vault. Verify the catalog and every document before atomic restore,
with explicit replacement consent and revision protection. Rename and delete use
revision protection. Deletion affects only current storage, not backups, downloads,
or already-disclosed copies. See the [vault guide](docs/vault.md).

## 10. Concurrency, durability, and external edits

Multiple agents may read concurrently. All service-mediated writes use one per-project write lock and optimistic revision checks. Page revisions are hashes of the exact stored bytes. A stale `expected_revision` returns the current revision and a recoverable conflict; last-write-wins is prohibited.

Publication stages files, records a durable journal and before-images, applies atomic per-file replacements, then advances the project revision and indexes. Multiple file renames are not assumed to be one filesystem transaction. API/MCP readers wait during the short publication window; recovery completes or rolls back an interrupted transaction before serving that project. Content that the index cannot store is refused before the commit point, and a journal that recovery cannot replay is set aside with a diagnostic, so it cannot stop later startups. Completed publications keep no page snapshots. A compact SQLite receipt records idempotency keys and affected paths so interrupted ingestion is not repeated. A second service process using the same data directory must refuse to start.

Filesystem watching plus a startup/rescan pass detects external Markdown edits. Valid changes update the index without retaining previous contents; invalid files remain on disk with diagnostics and are omitted from normal retrieval until repaired. Never replace an invalid external file with the last indexed copy automatically. External editors do not participate in the service lock: coherent publication and conflict guarantees apply to UI/API/MCP writes; simultaneous direct filesystem writes require detection, preserved copies, and user resolution.

Acknowledged saves survive restart. Persist queue transitions and recovery markers. On restart, queued work resumes; interrupted work is reconciled from stored stages. Source deduplication and idempotency keys prevent duplicate publications, without claiming exactly-once billing for external API calls.

## 11. Local service and architecture

```mermaid
flowchart LR
  U[Browser UI] --> A[Local application service]
  C[Agent clients] --> M[MCP adapter]
  M --> A
  A --> W[OKF files and source assets]
  A --> D[SQLite jobs and search index]
  A --> J[Ingestion worker]
  J --> E[Document extractors]
  J --> O[OpenAI API]
  J --> A
```

Use a modular monolith: one service process with a bounded durable job worker and subprocesses for expensive converters. Serve the built React UI from the backend so installed usage has one origin and one port. The Python ecosystem supports the proposed extraction pipeline; FastAPI provides the application HTTP layer; SQLite avoids a separate database service.

Separate modules by responsibility: project registry, OKF store/validator, source capture/extraction, synthesis provider, change-set publication, search/context retrieval, credentials/policy, and transport adapters. UI and MCP must call the same application services, not maintain separate write paths. No Redis, hosted vector database, or distributed workflow engine is required for the MVP.

Proposed installed interface: `mace serve --host 127.0.0.1 --port 7820 --data-dir <path>`. This command is implemented; installation steps are in README.md. Provide a Linux user-level systemd service and a documented foreground mode. The service must run without an open terminal after installation, recover after process restart, and retain its configured data location. A packaged container can follow after the native service works; cloud deployment is not part of this phase.

## 12. Security and future access control

The MVP trusts the local OS account, but not arbitrary websites, source documents, or agent input. Apply these controls at the service boundary:

- Bind only to loopback; refuse non-loopback mode in the MVP. Validate Host and Origin and allow no wildcard CORS. Local MCP follows the transport's [origin, loopback, and authentication guidance](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- Pair a browser with a short-lived, single-use code that the service shows locally (startup output or `mace pair` through an owner-only Unix socket). `POST /api/pair` exchanges it for an HttpOnly, SameSite=Strict persistent cookie and a CSRF token. Loopback reachability alone gives no owner session: `/api/session` returns 401 without a valid cookie. Limit failed pairing attempts. Persist only the session-token hash, CSRF value, and one-year expiry; renew the session when the workspace loads. Disconnecting a browser deletes its session and cookie, and protected APIs reject replay. Keep sessions out of exports. Enforce loopback binding, exact Host/Origin validation, Fetch Metadata rejection of cross-site/same-site API requests, and CSRF on mutations. A process that runs as the owner's OS account is trusted; other local accounts and agents with HTTP access only are not. Agent clients still require bearer credentials.
- URL fetching permits public HTTP(S) destinations only. Block loopback/private/link-local/metadata destinations, revalidate every redirect, and bind connections to validated DNS results. Disable document-triggered secondary fetches. Apply timeout and byte limits to streamed/decompressed responses.
- Use generated storage names and path containment checks; reject traversal, absolute host paths, and symlinks escaping a bundle. Archive restore applies the same constraints.
- Run converters with bounded CPU/memory/time, no macros or executable content, no network access, write access only to a temporary work directory, and no read access to the owner's home directory or the service data directory. Verify the actual inflated size of each archive member; do not trust declared sizes. Do not enable optional plugins that send content to additional external services.
- Treat LLM output as a proposal: validate paths, IDs, content schema, and changes before file writes. The synthesis model has no shell, unrestricted filesystem, or credential access.
- Log job IDs, actor IDs, durations, counts, and sanitized error categories. Do not log full source text or prompts by default. Preserve audit attribution for page changes and client-token operations.

Design an authorization function around `(principal, project, action)` from the outset. Today it resolves to the local owner, a client's capability, and the client's project scope. A future release can add user accounts and project owner/editor/viewer roles, enforce policy before retrieval/context assembly, and replace storage or job implementations behind the same interfaces. OKF frontmatter never grants access. Multi-user isolation must include search indexes, caches, exports, sources, and background jobs.

Moving to a VPS requires authenticated remote sessions, TLS, remote MCP authorization, a secrets-management strategy, and operational backups before permitting public listeners. Merely changing the bind address is not the deployment plan.

## 13. Acceptance criteria

The MVP is complete when the following observable outcomes pass:

1. A clean supported Linux installation starts one persistent localhost service with a working UI, API, and MCP endpoint.
2. Two named projects retain their identity after rename/restart, and their search, source, job, and context results remain isolated.
3. The UI can set/test/replace/remove an OpenAI key; the saved key never appears in browser storage, generated files, responses, exports, or logs.
4. A representative fixture from every committed format in section 6 extracts useful content, including scanned PDF and document-image OCR; unsupported, oversized, corrupt, and encrypted inputs fail clearly.
5. A public page and a downloadable document URL produce captured source versions, cited concept pages, working internal links, and refreshed index/log files.
6. Two overlapping sources enrich shared concepts; a contradictory source preserves both attributions or produces an explicit review item.
7. Repeating identical ingestion does not create duplicate pages or source versions. Refreshing changed content retains the earlier capture.
8. A source exceeding limits is never silently truncated or marked fully ingested.
9. Manual page creation/edit/preview/save work without an API key; a protected page is not overwritten by ingestion.
10. Two writers editing the same revision produce one accepted update and one actionable conflict, with no lost content.
11. At least two concurrent MCP clients discover tools, read/search pages, and obtain cited context packs; older-client compatibility is covered by the documented protocol matrix.
12. Context packs stay within the documented token budget, report truncation/empty results, and carry citations from one coherent project state without automatically expanding raw source captures.
13. A read-only client cannot mutate knowledge; revoked tokens fail promptly; project-scoped operations never mix records from another project. Client credentials grant access to the owner's projects, while vault contents require separate disclosure approval.
14. Killing the service at each publication stage and restarting yields a complete old or new change set, without partially visible API/MCP state or duplicate publications.
15. An external valid Markdown edit appears after rescan; malformed content is reported and preserved on disk.
16. A bundle export passes the pinned OKF structural checks, retains source provenance, and is readable without MACE. Full-project export/import carries current project metadata and omits page history.
17. Unknown OKF metadata/types and valid v0.1 content survive import/edit/export; broken links appear as warnings.
18. Malicious Markdown, source prompt injection, traversal uploads, archive escapes, and private-network URL/redirect targets fail their relevant controls.
19. Missing keys, OpenAI errors, rate limits, network interruption, and low-quality extraction show actionable status without corrupting published knowledge.
20. On a documented 4-core/8-GiB SSD reference machine with 10,000 pages and up to 100 MiB of normalized text in one project, warm page reads target p95 under 200 ms and ordinary searches under 500 ms. Record measured results; LLM latency is excluded.

21. Vault files and confidential metadata remain encrypted in durable storage; vault names are visible plaintext. Model extraction and agent imports use transient plaintext, while owner downloads and approved disclosures leave vault protection. Unlock passphrases and recovery keys never enter backend requests or URLs.
22. Vault tool responses contain no approval URL. The service can open the approval page on the owner's desktop, and the workspace shows pending requests to the paired owner. Approval requires vault selection/unlocking, exact document/field review, and explicit consent. Pairing or unlocking grants nothing. An unknown vault name is visible to the owner only. Completed pages can close without revoking collection.
23. File-size warnings appear before upload. Agent delivery enforces the 20 MiB file limit and reports size, decryption, missing-field, expiry, and other delivery errors through MCP without leaving failed requests pending.
24. Vault backup/restore, wrong-secret and tamper rejection, requester isolation, one-time collection, revocation, scoped cancellation, and exclusion from project exports are tested.

25. Named vaults have independent passphrases/recovery keys and isolated lock epochs; existing vaults remain readable. Web imports review PDF/OCR/model suggestions before encryption; writable MCP agents can submit their own fields for browser-approved import without another model call.

Use unit tests for storage/format rules and retrieval budgeting, integration tests for persistence/concurrency/MCP, browser tests for the main journeys, and a small reviewed ingestion corpus for extraction and synthesis quality. Mock provider responses for repeatable automated tests; run separately authorized live-model smoke tests before release. Publish measured format support and limitations.

## 14. Implementation sequence after approval

1. **Foundation:** Project registry, OKF read/write/validation, local credentials, revision-safe persistence, and service lifecycle.
2. **Browse/edit:** Project UI, Markdown reader/editor, search and portable import/export.
3. **Ingestion:** File/URL capture, supported converters/OCR, durable jobs, OpenAI Settings, synthesis, citations, and change-set review.
4. **Agent access:** MCP adapters, context packs, client capabilities, and multi-client concurrency verification.
5. **Release readiness:** Failure recovery, security/format fixtures, performance measurement, packaging, and operational documentation.

Implementation was authorized by the owner. The milestones above organize delivery and release validation.

## 15. Review points

The draft proposes the following defaults for review: canonical OKF v0.2 with v0.1 read compatibility; Python/React/SQLite; Linux-first localhost service; broad document support with the explicit exclusions in section 6; automatic publication of valid machine-managed pages with human-edited pages protected; read-only MCP credentials by default with optional write capability; full-text retrieval before embeddings.

Later design work may refine individual API schemas or dependency versions, but a material change to these behaviors should update this specification first.

## 16. Sources

Primary references checked on 2026-10-23; normative format details are pinned above. Proposed MACE behavior is a product design decision unless explicitly attributed to a standard.

- [OKF annotated website specification](https://okf.md/spec/).
- [Canonical OKF v0.2 specification, immutable revision](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md).
- [Karpathy's LLM Wiki notes](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).
- [MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) and [Response storage guidance](https://developers.openai.com/api/docs/guides/conversation-state).
- [Microsoft MarkItDown](https://github.com/microsoft/markitdown).
