# Validation and release status

Latest runtime validation: 2026-11-04, commit `3489e73`, using the pinned `requirements.lock` and `frontend/package-lock.json`. The [complete validation run](https://github.com/mhl42/mace/actions/runs/41806873568) passed on Ubuntu 24.04, macOS 15 Apple Silicon, and macOS 15 Intel, including named vaults, extraction feedback, the OCR size fix, the synthetic OCR check, browser journeys, and packaging. Runtime documents and test credentials were isolated in temporary directories. No real OpenAI key or paid model call was used. Documentation updates after that commit do not change runtime behavior.

## Changes after that run (not yet validated in CI)

The security-review fixes that follow commit `a4d33fe` change runtime behavior: browser pairing is restored, vault tool responses contain no approval link and the service opens the approval page itself, unknown vault names are hidden from agents, the converter has file confinement, ZIP members are verified while they inflate, the indexer and recovery no longer cause a startup crash loop, review is required when a source changes pages with other evidence, the change log is bounded, and the lock file carries hashes. These changes passed the backend suite, the OCR check, and all seven browser journeys locally on macOS (Apple Silicon) only. The counts and run link in this document describe the earlier run.

Not yet run: the real desktop launch of the approval page (`/usr/bin/open`, `xdg-open`). Tests cover the launcher selection, the wiring, the throttle, and the setting with a recorded opener only. Also not yet run: the Linux converter path. The Landlock ruleset and the extended seccomp filter in `src/mace/extract.py`, and the two tests `test_kernel_denies_converter_network` and `test_kernel_confines_converter_files` on Linux, have not been executed on a Linux kernel. The `--require-hashes` install has not been executed on Linux or Intel macOS. Treat the Ubuntu and Intel jobs of the next CI run as the first validation of both.

Project scopes for agent connections and bounded page history follow commit `0cec09f`. The [CI run for commit `9da6b3f`](https://github.com/mhl42/mace/actions/runs/47083509117) passed on Ubuntu 24.04, macOS 15 Apple Silicon, and macOS 15 Intel: 196 backend tests and eight browser journeys on each platform, with `ruff`, the OCR check, Prettier, the TypeScript and Vite build, and packaging. The run page shows an earlier hash of that commit, from before a rewrite of author metadata that did not change the content. Not covered by a test: history for a job publication (the code path is the same as for a page write), and the scope selector with more than a few projects.

## Automated coverage

**167 backend tests and all seven browser journeys passed.** All OCR cases ran with the existing portable Tesseract runtime; no system installation was modified. The backend suite covers:

- Project naming, identity, archive/unarchive, restart persistence, and isolated page/source/job/search/context retrieval.
- Exact-byte optimistic revisions, simultaneous competing writers, bounded per-page history with actor attribution, restore, external edits and deletions, replay without duplicates, explicit page protection, idempotency, moves, relative links, and provenance preservation.
- Pages that the index cannot encode are refused before the commit point; an unreplayable journal is set aside at startup; the change log stays bounded.
- Seven actual process-exit fault points: before/after journal persistence, first/all file replacements, compact receipt persistence, and before/after index updates. Restart produces the full old or new change set, with a compact retry receipt and no retained page snapshots. A concurrent external edit is retained separately.
- Valid and malformed external Markdown, unknown OKF types/metadata, v0.1 timestamps, single-mapping verification, YAML alias rejection, and reserved pages.
- Full-project and OKF export/import, current-page portability, compact legacy-receipt migration, and omission of legacy page history, archive hash validation, traversal, duplicate paths, symlinks, and captured-source integrity checks.
- Browser pairing (single-use code, expiry, failed-attempt limit, no owner session from loopback access alone), remembered-browser restart persistence, cookie/server expiry renewal, durable logout and old-cookie rejection, independent browser sessions, exclusion from exports, same-origin/CSRF and Fetch Metadata enforcement, Host validation, redacted settings validation errors, secret-file permissions, client capability and revocation.
- OAuth discovery and dynamic registration, explicit paired-owner consent, read/write scope enforcement, PKCE and callback binding, authorization-code single use and expiry, access/refresh expiry, refresh rotation/downscoping/replay revocation, cross-client isolation, secret-based registration, issuer-bound errors, request size limits, manual-token compatibility, and restart persistence with resource binding across port changes.
- MCP 2026-07-28 discovery and tool calls; 2025-11-25 initialization, the 17-tool interface including vault requests/imports/collection, and nested page resources; simultaneous independent clients obtaining identical coherent context.
- Complete context-envelope budgeting, empty results, explicit truncation, keyed source provenance, and exclusion of captured source text unless explicitly requested.
- Durable ingestion, content deduplication, immutable replacement source versions, protected-page review, forced review when a second source changes a page with other evidence, cancellation, invalid provenance, saved-proposal reuse, and explicit retry after an unknown provider outcome.
- Mocked Responses API requests with the configured model, schema, official endpoint, no tools, `store=false`, bounded retries, refusal/incomplete handling, and sanitized provider errors.
- DNS answers containing private addresses, pinned numeric connections, public-to-private redirects, oversized transfers, compressed-response rejection, converter kernel-level network denial, and converter file confinement (no writes outside the work directory, no reads of the home or data directory; macOS run only). ZIP members that inflate past their declared size are rejected in archives and document containers.
- Platform-specific data defaults, missing macOS isolation failing closed, LaunchAgent plist round-tripping with paths containing spaces, mocked service install/reload, and network denial inherited by converter children. Native macOS checks passed on both Apple Silicon and Intel GitHub runners.

Playwright runs real Chromium against the built UI and backend, using a mock synthesis provider confined to the test harness. Journeys cover pairing through the screen (including a refused code), named vaults, field extraction, agent imports, projects, manual create/edit/preview, search, ingestion, source viewing, client creation/revocation, stale browser drafts, protected-page review, script/remote-image suppression, a 390-pixel viewport without horizontal overflow, synthesis-model selection and persistence, preservation of previously saved model IDs, the bundled client connection guide, and the OAuth consent/callback/token/revocation journey at a 390-pixel viewport.

`ruff check`, `ruff format --check`, TypeScript compilation, Vite production build, and Python wheel/sdist builds are included in the complete validation run linked above. The built wheel contains the UI assets; a separate installed-wheel smoke check passed for backend startup, asset serving, and the project API (historical check). The OCR fixtures exercise images and scanned PDFs through the real engine. OCR now streams image bytes directly to Tesseract, removing its dependence on generated image paths and their temporary-file size limit.

## Vault validation — 2026-11-04

Ruff, Prettier, TypeScript, the production frontend build, and wheel/sdist builds
passed. The wheel was checked for the current UI, vault/approval backend, and
Argon2 Web Worker.

Vault coverage includes opaque storage and file permissions, exclusion from
project exports, optimistic concurrency, invalid schemas/encodings, authenticated
owner APIs, matching disclosure scopes, requester isolation, one-time concurrent
collection, expiry, denial, revocation, and delayed approval rejection after lock.
Chromium exercises actual browser encryption, wrong-passphrase rejection,
recovery-key unlocking, plaintext-free uploads and durable storage, owner
downloads, field/file approvals through MCP, untrusted field names, tampered
backup rejection, restore after deletion or malformed storage, passphrase changes,
navigation and inactivity locking, and mobile layout. These checks are not an
independent cryptographic audit; see the [vault security boundaries](vault.md).

Retrieval checks cover the 20 MiB decoded-file boundary, delivery through
both the browser HTTP API and MCP beyond the old size caps, early upload warnings,
and browser-originated missing-field and decryption errors reaching the requesting
agent as MCP tool errors. The vault suite also checks precise lock/expiry errors,
error-result cleanup, and a bounded aggregate budget for uncollected responses.
Failed deliveries end the request with a specific error code visible to its agent.

Approval checks cover the absence of any link in tool responses, owner
authentication, side-effect-free request details without disclosure payloads,
expired/revoked requests, the owner-only view of an unknown vault name, the pending
count and banner in the workspace, and scoped cancellation that preserves unrelated
approvals. Chromium also opens the approval page in a fresh browser context, sees
the pairing screen without request details, pairs, rejects an incorrect passphrase,
unlocks without granting access, previews only requested fields, and approves
fields and complete files. Closing the finished page preserves collection;
subsequent pages remain locked. Denial without unlocking and unknown links are
covered, along with checks that unlock secrets never enter browser POST bodies.
Named-vault coverage checks legacy Personal vault compatibility, independent names,
passphrases, catalogs, revisions, and lock epochs; renaming/deletion; duplicate names;
and preservation of other vaults' approvals, including after legacy-vault saves.
MCP imports are tested with write permission, requester binding, transient payloads,
expiry/revocation/capacity cleanup, owner-only preview/download, atomic encrypted
publication, one-time receipts, and an actual 5 MiB import crossing the old inbound
transport cap.

The new Chromium journey reviews mocked model fields from a real converter,
corrects suggestions before saving, switches between different vault passphrases,
falls back to manual import after model failure, imports an agent-supplied file
through browser approval, corrects its fields, and retrieves only the approved
corrected field through MCP. It checks mobile layout, absence of passphrases in
POST bodies, and absence of document/field plaintext in durable runtime storage.
Extraction tests exercise a real text PDF through the isolated converter, missing
OCR dependency reporting (or OCR when installed), structured provider settings,
invalid/duplicate suggestions, safe errors, and concurrency-slot cleanup. Models
are mocked; no live confidential document or paid model request was used.

## Extraction feedback and scan-size regression — 2026-11-04

A deterministic 9 MiB synthetic PNG reproduced the generic converter error:
OCR rewrote it as a temporary image under the converter's 8 MiB per-file limit.
The regression now passes by streaming PNG bytes to Tesseract over standard input;
the converter's output-file limit remains enforced. Synthetic PDF/PNG cases also
check that generated page/frame headings cannot disguise empty OCR as evidence.
Empty model responses produce `FIELDS_NOT_FOUND`. OCR engine, language-data,
timeout, and output errors have specific safe messages without raw engine stderr
or document paths/content. Converter failures preserve their safe diagnostic stage.

A mobile Chromium regression first failed because errors were outside the scrolled
import panel. It now checks that errors and empty-result feedback stay visible
beside the import button, retry remains available, and manual encrypted storage
still works after failure. The safe `scripts/check-ocr.py` command generates its
own samples and exercises the real PNG/scanned-PDF converter without private files
or provider calls. The reported Mac documents were not accessed or reproduced.

## Extraction matrix

Fixtures are generated deterministically in `tests/test_ingestion.py` so their contents can be reviewed in source. Tests run the actual bounded subprocess converter, not mocked extraction.

| Format | Verified fixture behavior |
| --- | --- |
| TXT / Markdown | Text and headings preserved |
| HTML | Headings/text extracted; scripts removed; no resource fetching |
| CSV / JSON / XML | Field structure preserved; external XML entities rejected |
| DOCX | Paragraph text extracted |
| PPTX | Slide text and speaker notes retained |
| XLSX | Sheet names/cells retained; formulas remain literal text |
| EPUB | Chapters follow the package spine |
| Text PDF | Text and numbered page locations retained |
| Scanned PDF | Rendered page OCR recovers known document text |
| PNG / JPEG / TIFF | OCR recovers known document text |
| Bad inputs | Corrupt/encrypted/unsupported/empty documents and >200-page PDFs fail explicitly |

OCR was tested with Tesseract 5.5.0 and English trained data. This environment lacked system OCR packages, so the libraries and language data were unpacked into a temporary runtime for the tests; the operating system installation was not modified. A supported user installation must install the documented packages.

These are representative format checks, not a claim of flawless layout reconstruction. OCR, unusual Office layouts, malformed files, password protection, and low-quality scans can fail or produce warnings. Additional language packs and a broader real-document corpus require review before expanding support claims. Legacy Office, audio/video, authenticated websites, JavaScript rendering, recursive crawling, and arbitrary archive extraction are unsupported.

## Performance measurement

`scripts/benchmark.py` creates 10,000 pages totaling 101,815,680 UTF-8 bytes (about 97 MiB), builds the index, warms retrieval, and measures 50 iterations. The query `deployment` matches all pages. Results on this Linux/ext4 host with four visible logical CPUs (AMD EPYC 9354P) and about 15.6 GiB of visible RAM:

| Operation | Warm median | Warm p95 | Spec target |
| --- | ---: | ---: | ---: |
| Read page | 23.39 ms | 26.69 ms | <200 ms |
| Search, first 20 results | 166.54 ms | 175.94 ms | <500 ms |

The raw measured result is retained in `docs/benchmark.json`. These are application-service timings; they exclude HTTP/browser rendering, LLM latency, cold start/index construction, and concurrent ingestion load. The storage medium was not independently identified as SSD. Repeat on the intended 4-core/8-GiB installation before treating this as release certification.

## Remaining release validation and deliberate limits

- Run OAuth sign-in against the installed releases of external clients and test their credential-store/refresh behavior. HTTP integration and browser tests cover MACE itself, not every client implementation. OAuth is local-only; hosted chat access still requires a separate remote gateway.
- Run an explicitly authorized live-model smoke test and review grounded synthesis for overlapping and contradictory real sources. Mock tests prove pipeline behavior and validation, not model factual quality.
- Exercise the LaunchAgent on a real desktop, including login/logout and default data paths with spaces. Native macOS backend, OCR, browser, and packaging checks passed in CI; actual login-time service installation remains unverified. macOS extraction requires the deprecated but OS-provided `sandbox-exec`; it fails closed if unavailable and has no hard address-space cap.
- Exercise the user systemd installer on the intended Linux desktop, including logout/boot behavior. The foreground service and packaged UI are tested; a persistent user daemon was not installed on this machine.
- Run public-internet page/document captures against a reviewed live corpus. Redirect/DNS/transfer controls are tested deterministically; online website availability and extraction quality vary.
- Broaden the document corpus, accessibility/browser matrix, crash campaigns, and concurrent-load measurements before general release.
- Source/converter limits are configurable locally using environment variables; synthesis budgets are exposed in Settings. Byte-v1 is deliberately more conservative than typical model tokenizers. Oversized inputs fail with split guidance rather than automatic chunked synthesis.
- Archive import currently accepts ZIP. An existing OKF directory can be zipped and imported; direct arbitrary filesystem-path import is intentionally absent from agent tools.
- Browser pairing persists in the operational database. Pairing protects the owner APIs from agents and other local accounts; a process that runs as the owner's OS account can read the data directory and is not stopped by it. WebAuthn or a similar user-presence check for vault approval is not implemented. On a Linux kernel without Landlock the converter runs with network denial only and reports a warning. External filesystem edits are detected by polling, and simultaneous external-write conflicts require manual reconciliation of preserved copies.

The implementation is usable locally; completion of the specification's release acceptance checklist should not be inferred from code and mock tests alone.
