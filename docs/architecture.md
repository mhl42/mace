# Implementation notes

MACE is one FastAPI process with a React/TypeScript UI and the official MCP Python SDK mounted at `/mcp`. HTTP and MCP share application policy and storage through `Service`. Browser administration requires a paired owner session; MCP clients connect through paired-browser OAuth or manual client tokens, with read-only or explicitly approved write access. Knowledge lookups are project-scoped; the encrypted vault belongs to the local owner independently of projects. No agent request accepts a host filesystem path.

## Durable files and operational state

```
<data-dir>/
  settings.json              model and budgets
  secrets.json               optional saved OpenAI key (0600)
  state.sqlite               jobs, retry receipts, OAuth grants/credentials, browser sessions, clients, derived pages/FTS/links
  control.sock               owner-only local pairing control
  vault/encrypted.json       opaque browser-encrypted vault snapshot (outside projects)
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

Public local metadata and `/register`, `/authorize`, `/token`, and `/revoke` endpoints support dynamic registration, authorization code with S256 PKCE, refresh rotation, and revocation. Authorize redirects to the normal UI with a ten-minute pending approval. Pairing establishes the owner session; the protected decision API additionally checks CSRF and requires an explicit allow/deny. Grants default to read-only and cannot exceed the scopes originally requested. The exact resource URL is persisted with each grant; moving MACE to a different endpoint requires a new approval. Registered HTTPS or loopback HTTP callbacks are validated by the SDK; the resource is always the canonical local `/mcp` URL. Issuer identifiers, including their trailing slash, match metadata and final redirects exactly.

Codes expire after two minutes and are consumed transactionally. Access tokens expire after fifteen minutes. Refresh tokens expire after thirty days, rotate transactionally, cannot expand scopes, and retain spent hashes until expiry to detect replay. Reuse revokes the entire grant. Settings revocation invalidates both kinds immediately. Tokens/grants and owner browser sessions survive restart. Browser sessions persist only a token hash, CSRF value, and wall-clock expiry in SQLite. The HttpOnly, SameSite=Strict cookie and server expiry last one year and renew together on `/api/session` when the workspace opens; ordinary API requests only validate the session. Disconnect deletes the stored session and clears its cookie, so even replaying an old cookie fails after restart. Expired sessions are pruned on startup and new pairing. Remembered browsers still explicitly approve each new OAuth connection. Sessions from the old in-memory implementation require one last pairing after upgrade. Expired ephemeral records are pruned during registration, authorization, and token issuance. OAuth request bodies are capped at 64 KiB; registrations and pending approvals are bounded. Client names are untrusted display strings and callbacks are shown before approval.

This is a single-owner local authorization server. It does not add remote ingress, third-party sign-in, identity assertions, or client-metadata fetching. Current clients use DCR; CIMD-only clients require a future addition. Host/Origin enforcement and loopback binding remain in place.

## Ingestion and trust

Jobs progress through queued, capturing, extracting, synthesizing, validating, publishing, and completed. Failure, cancellation, or review are explicit states. One job per project and at most two jobs across the service run concurrently. OpenAI retries are bounded by the SDK (two retries); source intake failures can be retried by the owner. Cancellation is checked before publication. Once a publication starts, it completes or recovers.

The provider uses the official OpenAI Responses API, schema-constrained output, `store=false`, no conversation object, and no tool permissions. Extracted sources and existing pages are explicitly untrusted data. Proposals are constrained to concept paths with known citation IDs and keyed footnotes. No structural check establishes factual correctness; generated knowledge remains unverified. Contradictions can be attributed in the text or sent to review. Live-model synthesis quality remains a separate release gate.

Manual edits protect pages. Accepting a reviewed change also protects it. Imported verifications are assertions, not authenticated identity. MACE-issued verification of a previous revision is removed when content changes; retained imported verifications are marked stale. Captured source pages and indexes/logs are read-only through write interfaces.

Native adapters use Python document libraries rather than MarkItDown, which the draft identified as a candidate. No conversion code fetches embedded URLs. A Linux seccomp filter denies socket operations; macOS starts the converter through `/usr/bin/sandbox-exec` with a network-denying Seatbelt profile inherited by OCR children. Missing isolation fails closed. Resource limits cap CPU and output on both platforms; Linux additionally caps address space at 1.5 GiB. macOS has no equivalent hard memory cap in this implementation. The parent enforces a five-minute wall-clock timeout. OCR uses Tesseract. Inputs are treated as documents, never executable programs. The OS account remains the trust boundary; this is not a multi-user hostile-code hosting sandbox.

## Bounds

- Knowledge inputs: 50 MiB each, 20 per batch; HTTP batch/archive limit 256 MiB.
- Archives: 512 MiB expanded, 20,000 entries, no symlinks/traversal/duplicate paths/encryption.
- Document containers: 200 MiB expanded, 10,000 entries.
- PDF and image documents: 200 pages/frames.
- Extraction: 280 CPU seconds, 300 wall seconds, 1.5 GiB address space, 8 MiB output.
- Normalized text and synthesis input: up to 100,000 byte-v1 tokens; no silent truncation.
- URL retrieval: 60 seconds, five redirects, public HTTP(S) ports 80/443, validated numeric DNS destinations, no proxy environment. Requests ask for uncompressed transfer; servers insisting on compression fail explicitly, avoiding decompression amplification.
- Context: 512–32,000 byte-v1 tokens; stable compact JSON serialization, whole-section fallback, citations retained, explicit truncation. Up to 200 initial search matches/seeds and bounded link expansion; search pagination remains available for larger result sets.
- MCP: 4 MiB transport request-body cap; larger documents use browser uploads.
- Vault: 20 MiB per file for storage and agent retrieval, 200 documents, and 64 MiB of encrypted data. Field disclosures are capped at 1 MiB of JSON. Full-file browser deliveries have a separate HTTP allowance for base64 expansion; the MCP inbound request cap does not set the outbound file limit. Approved, uncollected responses share a 64 MiB aggregate JSON budget.

Source/converter limits are configurable through validated `MACE_*` environment variables (see README); synthesis budgets are configurable in Settings. Context scores use FTS title/tag weighting, an exact-title preference, deterministic tie-breaking, and link expansion among current concepts. Captured reference text and generated indexes/logs are excluded from automatic context selection and expansion; a source can still be requested with explicit seed pages or `read_source`. Context packs omit change hashes; `read_page` retains the current hash for conditional writes. Draft/deprecated pages are excluded by default.

## Encrypted vault and agent approvals

The [encrypted vault](vault.md) has separate browser-side keys and a ciphertext
store outside project retrieval. Its two MCP tools request and collect explicit
owner-approved disclosures, without granting general vault browsing. Plaintext
disclosures are bounded, expire, and exist only in process memory; vault keys
remain in the unlocked browser. The vault is excluded from project ingestion,
search, automatic context, and project/OKF exports.

`request_vault_access` returns a request ID and `approval_url` constructed from the
configured local service origin. The URL opens a focused page that pairs the
browser if necessary, unlocks locally, and asks the owner to select a document and
approve the exact requested fields or file. Pairing and unlocking are separate
from consent. Owner-only `GET /api/vault/requests/{id}` returns request metadata
and status without granting access or exposing an approved plaintext payload.
Browser mutations require the usual paired session, Origin, and CSRF checks.

Requests expire after five minutes. Approved results can be collected once by
their requesting connection, within at most 60 seconds. Failures produce specific
MCP errors; expired plaintext is removed and a small error record is retained for
up to another 60 seconds. Revocation and process restart invalidate access.

The focused page drops its keys and decrypted metadata after a decision while
preserving the server's collectible result. An interrupted delivery uses a
request-scoped cancellation without invalidating other approvals. The normal
Vault screen's global lock clears uncollected approvals. Encrypted backups contain
the vault's ciphertext and protected keys; transient requests/results are omitted.

## Protocol references

- [Pinned OKF v0.2 specification](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md)
- [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses)
- [Official MCP SDK mounting](https://py.sdk.modelcontextprotocol.io/run/asgi/)
- [Official MCP protocol compatibility](https://py.sdk.modelcontextprotocol.io/protocol-versions/)
