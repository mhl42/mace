# Implementation notes

MACE is one FastAPI process with a React/TypeScript UI and the official MCP Python SDK mounted at `/mcp`. HTTP and MCP share application policy and storage through `Service`. Browser administration requires a paired owner session; MCP tokens can read or explicitly opt into writes. Every lookup is project-scoped. No agent request accepts a host filesystem path.

## Durable files and operational state

```
<data-dir>/
  settings.json              model and budgets
  secrets.json               optional saved OpenAI key (0600)
  state.sqlite               jobs, compact retry receipts, hashed clients, derived pages/FTS/links
  control.sock               owner-only local pairing control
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

Markdown and original source bytes are authoritative. Operational jobs/client records and compact idempotency receipts in SQLite must be backed up. Only current wiki pages are stored; completed page snapshots are not retained. SQLite FTS5, link edges, and page caches are derived. Schema migrations preserve operational records and rebuild derived tables; startup scans authoritative Markdown. The root directory is mode 0700 and atomic file writes create mode-0600 files. Tokens are random bearer credentials stored as SHA-256 hashes. An environment `OPENAI_API_KEY` overrides the saved key and is identified in Settings.

A process-wide advisory file lock rejects a second service on the same directory. Per-project reentrant locks serialize mutations and guard coherent reads; revision hashes are SHA-256 of exact bytes. Invalid external files are preserved and omitted from ordinary retrieval. A startup scan and five-second polling scan detect external modifications. Polling is used instead of an additional platform-specific watcher dependency.

## Publication and recovery

1. Under the project lock, rescan and validate exact base revisions and protection state.
2. Produce page changes, captured references/assets, index, log, and project revision.
3. Write and fsync a journal with complete before/after images. This is the commit point.
4. Apply atomic file replacements/deletions and fsync their directories.
5. Save a compact retry receipt containing affected paths and request metadata (no page contents), update derived indexes, remove the journal, and fsync the journal directory.

Readers cannot observe the intermediate service publication. After the commit point, startup recovery rolls the entire journal forward before serving projects. A publication error makes the project unavailable until restart/recovery rather than serving mixed state. Temporary before/after images exist only while the recovery journal is pending; completed edits do not retain them. If a direct filesystem write is observed between staging and replacement, its bytes are retained under `staging/external-conflicts`; direct editors do not participate in locks. Stop editing that bundle, inspect the saved copy, and reconcile it manually. Concurrent external writers cannot receive the transactional guarantees of API/MCP writers.

A service crash after publication but before job completion is reconciled using the job's publication receipt. On upgrade, retry metadata is migrated once from legacy history files into compact SQLite receipts. Existing legacy history files are left on disk but are no longer updated, exposed, or exported. Legacy full-project imports retain the current wiki and skip history files with a warning. Captures, extraction, and successful model proposals are persisted in job staging. An interrupted model call without a persisted proposal fails with an explicit warning that retry may incur another charge. A response cannot guarantee exactly-once provider billing.

## Ingestion and trust

Jobs progress through queued, capturing, extracting, synthesizing, validating, publishing, and completed. Failure, cancellation, or review are explicit states. One job per project and at most two jobs across the service run concurrently. OpenAI retries are bounded by the SDK (two retries); source intake failures can be retried by the owner. Cancellation is checked before publication. Once a publication starts, it completes or recovers.

The provider uses the official OpenAI Responses API, schema-constrained output, `store=false`, no conversation object, and no tool permissions. Extracted sources and existing pages are explicitly untrusted data. Proposals are constrained to concept paths with known citation IDs and keyed footnotes. No structural check establishes factual correctness; generated knowledge remains unverified. Contradictions can be attributed in the text or sent to review. Live-model synthesis quality remains a separate release gate.

Manual edits protect pages. Accepting a reviewed change also protects it. Imported verifications are assertions, not authenticated identity. MACE-issued verification of a previous revision is removed when content changes; retained imported verifications are marked stale. Captured source pages and indexes/logs are read-only through write interfaces.

Native adapters use Python document libraries rather than MarkItDown, which the draft identified as a candidate. No conversion code fetches embedded URLs. A Linux seccomp filter denies socket operations; macOS starts the converter through `/usr/bin/sandbox-exec` with a network-denying Seatbelt profile inherited by OCR children. Missing isolation fails closed. Resource limits cap CPU and output on both platforms; Linux additionally caps address space at 1.5 GiB. macOS has no equivalent hard memory cap in this implementation. The parent enforces a five-minute wall-clock timeout. OCR uses Tesseract. Inputs are treated as documents, never executable programs. The OS account remains the trust boundary; this is not a multi-user hostile-code hosting sandbox.

## Bounds

- Inputs: 50 MiB each, 20 per batch; HTTP batch/archive limit 256 MiB.
- Archives: 512 MiB expanded, 20,000 entries, no symlinks/traversal/duplicate paths/encryption.
- Document containers: 200 MiB expanded, 10,000 entries.
- PDF and image documents: 200 pages/frames.
- Extraction: 280 CPU seconds, 300 wall seconds, 1.5 GiB address space, 8 MiB output.
- Normalized text and synthesis input: up to 100,000 byte-v1 tokens; no silent truncation.
- URL retrieval: 60 seconds, five redirects, public HTTP(S) ports 80/443, validated numeric DNS destinations, no proxy environment. Requests ask for uncompressed transfer; servers insisting on compression fail explicitly, avoiding decompression amplification.
- Context: 512–32,000 byte-v1 tokens; stable compact JSON serialization, whole-section fallback, citations retained, explicit truncation. Up to 200 initial search matches/seeds and bounded link expansion; search pagination remains available for larger result sets.
- MCP: 4 MiB transport request-body cap; larger documents use browser uploads.

Source/converter limits are configurable through validated `MACE_*` environment variables (see README); synthesis budgets are configurable in Settings. Context scores use FTS title/tag weighting, an exact-title preference, deterministic tie-breaking, and link expansion among current concepts. Captured reference text and generated indexes/logs are excluded from automatic context selection and expansion; a source can still be requested with explicit seed pages or `read_source`. Context packs omit change hashes; `read_page` retains the current hash for conditional writes. Draft/deprecated pages are excluded by default.

## Protocol references

- [Pinned OKF v0.2 specification](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md)
- [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses)
- [Official MCP SDK mounting](https://py.sdk.modelcontextprotocol.io/run/asgi/)
- [Official MCP protocol compatibility](https://py.sdk.modelcontextprotocol.io/protocol-versions/)
