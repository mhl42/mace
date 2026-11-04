# Implementation notes

MACE is one FastAPI process with a React/TypeScript UI and the official MCP Python SDK mounted at `/mcp`. HTTP and MCP share application policy and storage through `Service`. Browser administration uses an automatically established localhost session with CSRF protection; MCP clients connect through explicitly approved OAuth or manual client tokens, with read-only or explicitly approved write access. Knowledge lookups are project-scoped; named encrypted vaults belong to the local owner independently of projects. No agent request accepts a host filesystem path.

## Durable files and operational state

```
<data-dir>/
  settings.json              model and budgets
  secrets.json               optional saved OpenAI key (0600)
  state.sqlite               jobs, retry receipts, OAuth grants/credentials, browser sessions, clients, derived pages/FTS/links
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
    staging/<job-id>/
    staging/external-conflicts/<transaction-id>/
```

Markdown and original source bytes are authoritative. Operational jobs/client records, OAuth grants and refresh credentials, remembered browser sessions, and compact idempotency receipts in SQLite must be backed up. Only current wiki pages are stored; completed page snapshots are not retained. SQLite FTS5, link edges, and page caches are derived. Schema migrations preserve operational records and rebuild derived tables; startup scans authoritative Markdown. The root directory is mode 0700 and atomic file writes create mode-0600 files. Manual tokens, OAuth access/refresh tokens, authorization codes, and OAuth pending-approval identifiers are random opaque values stored as SHA-256 hashes. The SQLite file is mode 0600; SDK-issued confidential client registration secrets are kept in this owner-protected database. OAuth tables are operational records and are never exported. An environment `OPENAI_API_KEY` overrides the saved key and is identified in Settings.

A process-wide advisory file lock rejects a second service on the same directory. Per-project reentrant locks serialize mutations and guard coherent reads; revision hashes are SHA-256 of exact bytes. Invalid external files are preserved and omitted from ordinary retrieval. A startup scan and five-second polling scan detect external modifications. Polling is used instead of an additional platform-specific watcher dependency.

## Publication and recovery

1. Under the project lock, rescan and validate exact base revisions and protection state.
2. Produce page changes, captured references/assets, index, log, and project revision.
3. Write and fsync a journal with complete before/after images. This is the commit point.
4. Apply atomic file replacements/deletions and fsync their directories.
5. Save a compact retry receipt containing affected paths and request metadata (no page contents), update derived indexes, remove the journal, and fsync the journal directory.

Readers cannot observe the intermediate service publication. After the commit point, startup recovery rolls the entire journal forward before serving projects. A publication error makes the project unavailable until restart/recovery rather than serving mixed state. Temporary before/after images exist only while the recovery journal is pending; completed edits do not retain them. If a direct filesystem write is observed between staging and replacement, its bytes are retained under `staging/external-conflicts`; direct editors do not participate in locks. Stop editing that bundle, inspect the saved copy, and reconcile it manually. Concurrent external writers cannot receive the transactional guarantees of API/MCP writers.

A service crash after publication but before job completion is reconciled using the job's publication receipt. On upgrade, retry metadata is migrated once from legacy history files into compact SQLite receipts. Existing legacy history files are left on disk but are no longer updated, exposed, or exported. Legacy full-project imports retain the current wiki and skip history files with a warning. Captures, extraction, and successful model proposals are persisted in job staging. An interrupted model call without a persisted proposal fails with an explicit warning that retry may incur another charge. A response cannot guarantee exactly-once provider billing.

## OAuth connections

`OAuth` provides the authorization-server storage and owner approval; the installed MCP SDK handles authorization request validation, client authentication, PKCE verification, and standard token responses. The SDK's resource-server middleware verifies tokens and resource binding. MACE's outer boundary also maps each request to the existing per-connection principal, so write policy and attribution are shared by manual and OAuth clients. OAuth grants never map to the owner administration principal.

Public local metadata and `/register`, `/authorize`, `/token`, and `/revoke` endpoints support dynamic registration, authorization code with S256 PKCE, refresh rotation, and revocation. Authorize redirects to the normal UI with a ten-minute pending approval. Opening `/api/session` establishes a local browser session without pairing; the protected decision API additionally checks CSRF and requires an explicit allow/deny. Grants default to read-only and cannot exceed the scopes originally requested. The exact resource URL is persisted with each grant; moving MACE to a different endpoint requires a new approval. Registered HTTPS or loopback HTTP callbacks are validated by the SDK; the resource is always the canonical local `/mcp` URL. Issuer identifiers, including their trailing slash, match metadata and final redirects exactly.

Codes expire after two minutes and are consumed transactionally. Access tokens expire after fifteen minutes. Refresh tokens expire after thirty days, rotate transactionally, cannot expand scopes, and retain spent hashes until expiry to detect replay. Reuse revokes the entire grant. Settings revocation invalidates both kinds immediately. Tokens/grants and owner browser sessions survive restart. Browser sessions persist only a token hash, CSRF value, and wall-clock expiry in SQLite. The HttpOnly, SameSite=Strict cookie and server expiry last one year and renew together on `/api/session` when the workspace opens; ordinary API requests only validate the session. Resetting a browser session deletes it and clears its cookie, so replaying it fails for protected APIs. Opening `/api/session` establishes a fresh session automatically. Expired sessions are pruned on startup and session creation. Every new OAuth connection still requires explicit consent. Fetch Metadata checks reject cross-site and same-site requests to browser APIs, in addition to exact Origin and Host validation. Expired ephemeral records are pruned during registration, authorization, and token issuance. OAuth request bodies are capped at 64 KiB; registrations and pending approvals are bounded. Client names are untrusted display strings and callbacks are shown before approval.

This is a single-owner local authorization server. It does not add remote ingress, third-party sign-in, identity assertions, or client-metadata fetching. Current clients use DCR; CIMD-only clients require a future addition. Host/Origin enforcement and loopback binding remain in place.

## Ingestion and trust

Jobs progress through queued, capturing, extracting, synthesizing, validating, publishing, and completed. Failure, cancellation, or review are explicit states. One job per project and at most two jobs across the service run concurrently. OpenAI retries are bounded by the SDK (two retries); source intake failures can be retried by the owner. Cancellation is checked before publication. Once a publication starts, it completes or recovers.

The provider uses the official OpenAI Responses API, schema-constrained output, `store=false`, no conversation object, and no tool permissions. Extracted sources and existing pages are explicitly untrusted data. Proposals are constrained to concept paths with known citation IDs and keyed footnotes. No structural check establishes factual correctness; generated knowledge remains unverified. Contradictions can be attributed in the text or sent to review. Live-model synthesis quality remains a separate release gate.

Manual edits protect pages. Accepting a reviewed change also protects it. Imported verifications are assertions, not authenticated identity. MACE-issued verification of a previous revision is removed when content changes; retained imported verifications are marked stale. Captured source pages and indexes/logs are read-only through write interfaces.

Native adapters use Python document libraries rather than MarkItDown, which the draft identified as a candidate. No conversion code fetches embedded URLs. A Linux seccomp filter denies socket operations; macOS starts the converter through `/usr/bin/sandbox-exec` with a network-denying Seatbelt profile inherited by OCR children. Missing isolation fails closed. Resource limits cap CPU and output on both platforms; Linux additionally caps address space at 1.5 GiB. macOS has no equivalent hard memory cap in this implementation. The parent enforces a five-minute wall-clock timeout. OCR streams PNG bytes to Tesseract's standard input, avoiding temporary image paths and their per-file size limit. Empty recognition is checked using actual document text, excluding generated page/frame headings. Inputs are treated as documents, never executable programs. The OS account remains the trust boundary; this is not a multi-user hostile-code hosting sandbox.

## Bounds

- Knowledge inputs: 50 MiB each, 20 per batch; HTTP batch/archive limit 256 MiB.
- Archives: 512 MiB expanded, 20,000 entries, no symlinks/traversal/duplicate paths/encryption.
- Document containers: 200 MiB expanded, 10,000 entries.
- PDF and image documents: 200 pages/frames.
- Extraction: 280 CPU seconds, 300 wall seconds, 1.5 GiB address space on Linux, and 8 MiB per output file. OCR image bytes travel through a pipe.
- Normalized text and synthesis input: up to 100,000 byte-v1 tokens; no silent truncation.
- URL retrieval: 60 seconds, five redirects, public HTTP(S) ports 80/443, validated numeric DNS destinations, no proxy environment. Requests ask for uncompressed transfer; servers insisting on compression fail explicitly, avoiding decompression amplification.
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
mutating one vault preserves other vaults' disclosures. Global session reset
clears all uncollected disclosures.

Three MCP tools request access, request import, and collect one-time results.
Requests bind the requesting client, optional destination vault, purpose, scope,
and deadline. Approval URLs use the configured local origin, not an incoming
Host. Browser owner APIs validate local session, Origin, Fetch Metadata, and CSRF.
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
