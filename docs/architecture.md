# Implementation notes

MACE is one FastAPI process with a React/TypeScript UI and the official MCP Python SDK mounted at `/mcp`. HTTP and MCP share application policy and storage through `Service`. Browser administration requires a paired owner session with CSRF protection; MCP clients connect through paired-browser OAuth or manual client tokens, with read-only or explicitly approved write access. Knowledge lookups are project-scoped; named encrypted vaults belong to the local owner independently of projects. No agent request accepts a host filesystem path.

## Durable files and operational state

```
<data-dir>/
  settings.json              model and budgets
  secrets.json               optional saved OpenAI key (0600)
  state.sqlite               jobs, retry receipts, OAuth grants/credentials, browser sessions, clients and their project scopes, page history, derived pages/FTS/links
  control.sock               owner-only (0600) local pairing control
  control.path               pointer to a short temporary socket path, only when the data path is too long
  vault/<opaque-id>.json     plaintext name plus browser-encrypted envelope
  vault/encrypted.json       legacy vault, automatically shown as Personal
  projects/<uuid>/
    project.json
    wiki/index.md
    wiki/log.md
    wiki/concepts/*.md
    wiki/references/<source-id>/<sha256>.md
    wiki/assets/<source-id>/<sha256>.bin
    journal/<transaction-id>.json
    journal/<transaction-id>.failed   journal that recovery could not replay (kept for inspection)
    staging/<job-id>/
    staging/external-conflicts/<transaction-id>/
```

Markdown and original source bytes are authoritative. Operational jobs/client records, OAuth grants and refresh credentials, remembered browser sessions, compact idempotency receipts, and page history in SQLite must be backed up. The wiki directory holds only current pages; earlier versions of concept pages are in the `revisions` table. SQLite FTS5, link edges, and page caches are derived. Schema migrations preserve operational records and rebuild derived tables; startup scans authoritative Markdown. The root directory is mode 0700 and atomic file writes create mode-0600 files. Manual tokens, OAuth access/refresh tokens, authorization codes, and OAuth pending-approval identifiers are random opaque values stored as SHA-256 hashes. The SQLite file is mode 0600; SDK-issued confidential client registration secrets are kept in this owner-protected database. OAuth tables are operational records and are never exported. An environment `OPENAI_API_KEY` overrides the saved key and is identified in Settings.

A process-wide advisory file lock rejects a second service on the same directory. Per-project reentrant locks serialize mutations and guard coherent reads; revision hashes are SHA-256 of exact bytes. Invalid external files are preserved and omitted from ordinary retrieval. A startup scan and five-second polling scan detect external modifications. Polling is used instead of an additional platform-specific watcher dependency.

## Publication and recovery

1. Under the project lock, rescan and validate exact base revisions and protection state. Validation includes a check that each page's metadata and links can be encoded for the index, so a page that the indexer cannot store is refused before the commit point.
2. Produce page changes, captured references/assets, index, log, and project revision.
3. Write and fsync a journal with complete before/after images. This is the commit point.
4. Apply atomic file replacements/deletions and fsync their directories.
5. Save a compact retry receipt containing affected paths and request metadata (no page contents), update derived indexes and append the page history in one database transaction, remove the journal, and fsync the journal directory.

Readers cannot observe the intermediate service publication. After the commit point, startup recovery rolls the entire journal forward before serving projects. A publication error makes the project unavailable until restart/recovery rather than serving mixed state. The indexer never raises for page content after the commit point: a page that it cannot index is stored with empty metadata and a diagnostic. If recovery cannot replay a journal for a reason other than an I/O error, it renames the journal to `.failed`, reports a diagnostic, and continues, so one bad journal cannot stop each later startup. I/O errors still stop startup, because a retry can succeed. `log.md` keeps the newest 1,000 entries; older entries are replaced with one marker entry. Temporary before/after images exist only while the recovery journal is pending; completed edits do not retain them. If a direct filesystem write is observed between staging and replacement, its bytes are retained under `staging/external-conflicts`; direct editors do not participate in locks. Stop editing that bundle, inspect the saved copy, and reconcile it manually. Concurrent external writers cannot receive the transactional guarantees of API/MCP writers.

A service crash after publication but before job completion is reconciled using the job's publication receipt. On upgrade, retry metadata is migrated once from legacy history files into compact SQLite receipts. Existing legacy history files are left on disk but are no longer updated, exposed, or exported. Legacy full-project imports retain the current wiki and skip history files with a warning. Captures, extraction, and successful model proposals are persisted in job staging. An interrupted model call without a persisted proposal fails with an explicit warning that retry may incur another charge. A response cannot guarantee exactly-once provider billing.

## OAuth connections

`OAuth` provides the authorization-server storage and owner approval; the installed MCP SDK handles authorization request validation, client authentication, PKCE verification, and standard token responses. The SDK's resource-server middleware verifies tokens and resource binding. MACE's outer boundary also maps each request to the existing per-connection principal, so write policy and attribution are shared by manual and OAuth clients. OAuth grants never map to the owner administration principal.

Public local metadata and `/register`, `/authorize`, `/token`, and `/revoke` endpoints support dynamic registration, authorization code with S256 PKCE, refresh rotation, and revocation. Authorize redirects to the normal UI with a ten-minute pending approval. Pairing establishes the owner session; the protected decision API additionally checks CSRF and requires an explicit allow/deny. Grants default to read-only and cannot exceed the scopes originally requested. At approval the owner also selects all projects or specific projects; an invalid selection is refused before the pending approval is consumed. The exact resource URL is persisted with each grant; moving MACE to a different endpoint requires a new approval. Registered HTTPS or loopback HTTP callbacks are validated by the SDK; the resource is always the canonical local `/mcp` URL. Issuer identifiers, including their trailing slash, match metadata and final redirects exactly.

Codes expire after two minutes and are consumed transactionally. Access tokens expire after fifteen minutes. Refresh tokens expire after thirty days, rotate transactionally, cannot expand scopes, and retain spent hashes until expiry to detect replay. Reuse revokes the entire grant. Settings revocation invalidates both kinds immediately. Tokens/grants and owner browser sessions survive restart. Browser sessions persist only a token hash, CSRF value, and wall-clock expiry in SQLite. The HttpOnly, SameSite=Strict cookie and server expiry last one year and renew together on `/api/session` when the workspace opens; ordinary API requests only validate the session. Disconnecting a browser deletes its session and clears its cookie, so a replay fails. `/api/session` returns 401 without a valid cookie; it never creates a session. A session is created only by `POST /api/pair` with a one-time code (18 random bytes, ten minutes, single use, compared in constant time, five failed attempts per minute). The code is printed at startup and issued again by `mace pair` through `control.sock`, which only the owning OS account can open. Loopback reachability is therefore not owner authority: a local process of another account, or an agent that can only send HTTP requests, cannot obtain an owner session. A process that runs as the owner's account can read the data directory and is inside the trust boundary. Expired sessions are pruned on startup and at pairing. Every new OAuth connection still requires explicit consent. Fetch Metadata checks reject cross-site and same-site requests to browser APIs, in addition to exact Origin and Host validation. Expired ephemeral records are pruned during registration, authorization, and token issuance. OAuth request bodies are capped at 64 KiB; registrations and pending approvals are bounded. Client names are untrusted display strings and callbacks are shown before approval.

This is a single-owner local authorization server. It does not add remote ingress, third-party sign-in, identity assertions, or client-metadata fetching. Current clients use DCR; CIMD-only clients require a future addition. Host/Origin enforcement and loopback binding remain in place.

## Project scopes

`clients.projects` holds `NULL` (all projects, which includes later ones) or a JSON list of 1–200 project IDs. Manual tokens and OAuth grants share this column, and connections from before this feature keep `NULL`. Each request resolves the principal again, so a change in Settings applies to the next call and to tokens that are already issued. `authorize(principal, project, action)` checks the scope before the capability and answers `PROJECT_NOT_FOUND`, the same result as for an unknown ID: a scoped client cannot use the difference between 403 and 404 to find other projects. `list_projects` filters before pagination. MCP resources use the same path. Vault requests are owner-scoped and not project-scoped; each one still needs an unlock and explicit consent.

## Page history

`_index_changes` appends to `revisions` in the transaction that updates the index, for service publications, recovery replays, and external edits that a scan finds. A row holds the exact bytes, their SHA-256, the time, the actor (`human:owner`, `agent:<connection id>`, `external:filesystem`), and the publication message. A deletion is a row without bytes. A replay does not add a second row, because a state equal to the newest row is skipped. The first change to a page from before this feature also stores the replaced content from the page cache, marked `unknown`. Generated `index.md`/`log.md` and immutable `references/` pages are not versioned.

Each page keeps at most 50 versions and 16 MiB (`MACE_PAGE_REVISIONS`, `MACE_REVISION_MIB`); the oldest go first and the newest always stays. A file above the 2 MiB page limit is recorded without bytes. History is local operational state: exports and imports do not carry it, and it is lost if `state.sqlite` is deleted. Only the owner's browser session can list, read, restore, or delete versions. Restore publishes the stored content through the normal page write, with the current revision as the base, as a new protected owner edit. An earlier version can hold content that the owner removed on purpose, such as a secret or injected instructions; **Delete earlier versions** removes those rows. This differs from the transaction-record history that commit `b17573f` removed: that one kept complete before/after images of each publication, with indexes, logs, and assets, and had no bound.

## Ingestion and trust

Jobs progress through queued, capturing, extracting, synthesizing, validating, publishing, and completed. Failure, cancellation, or review are explicit states. One job per project and at most two jobs across the service run concurrently. OpenAI retries are bounded by the SDK (two retries); source intake failures can be retried by the owner. Cancellation is checked before publication. Once a publication starts, it completes or recovers.

The provider uses the official OpenAI Responses API, schema-constrained output, `store=false`, no conversation object, and no tool permissions. Extracted sources and existing pages are explicitly untrusted data. Proposals are constrained to concept paths with known citation IDs and keyed footnotes. No structural check establishes factual correctness; generated knowledge remains unverified. Contradictions can be attributed in the text or sent to review. Live-model synthesis quality remains a separate release gate.

Manual edits protect pages. Accepting a reviewed change also protects it. Independently of the model's `needs_review` flag, the service sends a job to review when it changes an existing page whose sources are not all the job's own source. One hostile or mistaken document therefore cannot silently rewrite knowledge that other evidence supports. Imported verifications are assertions, not authenticated identity. MACE-issued verification of a previous revision is removed when content changes; retained imported verifications are marked stale. Captured source pages and indexes/logs are read-only through write interfaces.

Native adapters use Python document libraries rather than MarkItDown, which the draft identified as a candidate. No conversion code fetches embedded URLs. The converter is a separate process because the parsers (pypdf, pdfium, Pillow, Tesseract, Office readers) handle hostile bytes. Isolation covers network and files. macOS starts the converter through `/usr/bin/sandbox-exec` with a Seatbelt profile, inherited by OCR children, that denies network access, allows writes only to the temporary work directory, and denies reads of `/Users`, `/Volumes`, and the MACE data directory except for the interpreter and library paths that the converter needs. Paths are passed as profile parameters, not interpolated into the profile text. Linux applies a seccomp filter that denies socket operations, `io_uring`, `ptrace`, and cross-process memory calls, and a Landlock ruleset with the same file policy. Missing seccomp or `sandbox-exec` fails closed. Landlock is best effort: a kernel without it (before 5.13) still converts, and the job carries a warning that file confinement was absent. ZIP containers are inflated in bounded steps and a member that exceeds its declared size is rejected, so declared sizes cannot hide a decompression bomb. PDF pages are rendered for OCR at no more than 40 megapixels. Resource limits cap CPU and output on both platforms; Linux additionally caps address space at 1.5 GiB. macOS has no equivalent hard memory cap in this implementation. The parent enforces a five-minute wall-clock timeout. OCR streams PNG bytes to Tesseract's standard input, avoiding temporary image paths and their per-file size limit. Empty recognition is checked using actual document text, excluding generated page/frame headings. Inputs are treated as documents, never executable programs. The OS account remains the trust boundary; this is not a multi-user hostile-code hosting sandbox.

## Bounds

- Knowledge inputs: 50 MiB each, 20 per batch; HTTP batch/archive limit 256 MiB.
- Archives: 512 MiB expanded, 20,000 entries, no symlinks/traversal/duplicate paths/encryption.
- Document containers: 200 MiB expanded, 10,000 entries.
- PDF and image documents: 200 pages/frames.
- Extraction: 280 CPU seconds, 300 wall seconds, 1.5 GiB address space on Linux, and 8 MiB per output file. OCR image bytes travel through a pipe.
- Normalized text and synthesis input: up to 100,000 byte-v1 tokens; no silent truncation.
- URL retrieval: 60 seconds, five redirects, public HTTP(S) ports 80/443, validated numeric DNS destinations, no proxy environment. Requests ask for uncompressed transfer; servers insisting on compression fail explicitly, avoiding decompression amplification.
- Page history: 50 versions and 16 MiB per concept page; connection scopes: 200 projects.
- Context: 512–32,000 byte-v1 tokens; stable compact JSON serialization, whole-section fallback, citations retained, explicit truncation. Up to 200 initial search matches/seeds and bounded link expansion; search pagination remains available for larger result sets.
- MCP: about 26.7 MiB plus metadata for base64-expanded document imports, supporting 20 MiB decoded files.
- Vaults: at most 32 independently encrypted named vaults; each supports 20 MiB per file, 200 documents, and 64 MiB of encrypted data. Field disclosures are capped at 1 MiB of JSON. Full-file browser deliveries have a separate HTTP allowance for base64 expansion; MCP imports have a matching allowance. Pending imports and approved, uncollected responses share a 64 MiB aggregate JSON budget.

Source/converter limits are configurable through validated `MACE_*` environment variables (see README); synthesis budgets are configurable in Settings. Context scores use FTS title/tag weighting, an exact-title preference, deterministic tie-breaking, and link expansion among current concepts. Captured reference text and generated indexes/logs are excluded from automatic context selection and expansion; a source can still be requested with explicit seed pages or `read_source`. Context packs omit change hashes; `read_page` retains the current hash for conditional writes. Draft/deprecated pages are excluded by default.

## Named encrypted vaults and transient imports

Each [vault](vault.md) has independent browser-side encryption, passphrase and
recovery wrapping, and a ciphertext store outside project retrieval. Owner-visible
names are plaintext metadata. The legacy snapshot remains readable as Personal.
New vault snapshots contain `{name, envelope}` and use opaque filenames; each
write is atomic with SHA-256 optimistic concurrency. Renames/deletion use the same
revision protection. Each vault has its own in-memory approval epoch; locking or
mutating one vault preserves other vaults' disclosures. Disconnecting the browser
clears all uncollected disclosures.

Three MCP tools request access, request import, and collect one-time results.
Requests bind the requesting client, optional destination vault, purpose, scope,
and deadline. Tool responses contain no approval URL: a link that an agent shows
cannot be told apart from a look-alike page that collects the passphrase, so the
service shows the page itself. `Vault.opener` is set only by `mace serve`; it
starts `/usr/bin/open` (macOS) or `xdg-open` (Linux with a display, outside a
systemd unit) with the configured origin and the request ID, at most once each 10
seconds, and only while the `open_vault_requests` setting is on. The response does
not report whether a page opened. The workspace also lists pending requests
(sidebar count, banner, and the Vault request list), so a failed launch loses
nothing. A page that opens unasked is not proof of origin for the owner: an agent
with shell access on the same account can open tabs too, and that agent is inside
the OS-account trust boundary. A `vault_name` that matches no vault creates an
ordinary pending request, and only the owner sees the mismatch, so the tool is not
an oracle for vault names. Browser owner APIs validate the paired session, Origin,
Fetch Metadata, and CSRF.
Reading request details never approves access or consumes a result. Unlocking
happens locally and consent remains explicit. The approval page cancels only its
own in-progress delivery when hidden/closed; completed results survive closing.

For web imports, `POST /api/vault/extract-fields` accepts bounded in-memory base64
input, uses the existing isolated PDF/OCR/document converters, then requests
structured fields from the configured provider. At most two extractions run at
once. Conversion uses private temporary files, preferring memory-backed storage
on Linux; these are cleaned on completion, failure, or cancellation. Results are
not placed in knowledge jobs, wiki/FTS, or durable staging. The browser reviews
and edits the fields before encrypting and saving. Provider calls use the same
budgets and safe error handling as synthesis, with `store=false` and no tools.
An empty field result returns `FIELDS_NOT_FOUND`. Progress, field counts, and
errors appear beside the browser import controls. OCR failures expose safe stage
and reason codes, with raw engine stderr and document contents omitted. The
`scripts/check-ocr.py` diagnostic exercises PNG and scanned-PDF conversion using
generated samples without vault access or model calls.

For MCP imports, the calling agent provides extracted fields and file bytes to
`request_vault_import`. Bounded transient memory holds them while the owner opens
the approval page. An owner-only endpoint supplies the pending bytes to that page;
the agent cannot collect them through it. The browser encrypts locally, and one
locked server operation checks request state, vault binding, epochs, and revision,
then writes the encrypted snapshot and records a one-time import receipt. No
additional model call is made. Import payloads are dropped on decision, error,
expiry, revocation, or shutdown. Receipts contain no document or field data and
survive locking after successful import.

Disclosures likewise exist only in bounded process memory and are requester-bound,
single-use, and expiring. A five-second janitor runs even with ingestion workers
disabled. Errors are retained briefly after plaintext removal so MCP agents see
precise failures. Oversize, missing-field, decryption, and import failures reach
agents through structured MCP tool errors. Browser callbacks use fixed error codes,
never local exception messages. All vaults are excluded from ordinary knowledge
context, search, and project/OKF exports; operational data-directory backups include
the encrypted snapshots. Passphrases, recovery keys, and decrypted catalogs never
leave the browser. Explicit model extraction, incoming agent imports, and approved
disclosures are the plaintext transport exceptions.
